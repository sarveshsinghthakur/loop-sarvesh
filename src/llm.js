/**
 * LLM client for the LOOP Node agent.
 *
 * Speaks the OpenAI-compatible Chat Completions protocol, so it works with
 * OpenAI, OpenRouter, Groq, Together, Mistral, DeepSeek, Ollama, LM Studio,
 * vLLM and any other compatible endpoint by changing LOOP_BASE_URL.
 */
import { loadConfig } from "./config.js";

export class LLMError extends Error {
  constructor(message, status) {
    super(message);
    this.name = "LLMError";
    this.status = status;
  }
}

export function buildHeaders(config) {
  const headers = { "Content-Type": "application/json" };
  if (config.apiKey) headers.Authorization = `Bearer ${config.apiKey}`;
  return headers;
}

function extractError(body, status) {
  if (body && typeof body === "object") {
    if (body.error?.message) return body.error.message;
    if (typeof body.error === "string") return body.error;
    if (body.message) return body.message;
  }
  return `request failed with status ${status}`;
}

/**
 * Send a chat completion request and return the assistant message object
 * ({ role, content, tool_calls? }).
 */
export async function chat(messages, options = {}) {
  const config = { ...loadConfig(), ...(options.config || {}) };
  const needsKey = !/^https?:\/\/(localhost|127\.0\.0\.1|\[::1\])/i.test(config.baseUrl);
  if (needsKey && !config.apiKey) {
    throw new LLMError(
      "No API key configured. Set LOOP_API_KEY or add {\"apiKey\": \"...\"} to " +
        "~/.loop/config.json (run `loop config` to see the path)."
    );
  }

  const payload = {
    model: config.model,
    messages,
    temperature: config.temperature,
    max_tokens: config.maxTokens,
  };
  if (options.tools && options.tools.length) {
    payload.tools = options.tools;
    payload.tool_choice = options.toolChoice || "auto";
  }

  let response;
  try {
    response = await fetch(`${config.baseUrl}/chat/completions`, {
      method: "POST",
      headers: buildHeaders(config),
      body: JSON.stringify(payload),
      signal: AbortSignal.timeout(120_000),
    });
  } catch (err) {
    throw new LLMError(`Could not reach ${config.baseUrl}: ${err.message}`);
  }

  const text = await response.text();
  let body;
  try {
    body = text ? JSON.parse(text) : {};
  } catch {
    body = text;
  }
  if (!response.ok) {
    throw new LLMError(extractError(body, response.status), response.status);
  }
  const message = body?.choices?.[0]?.message;
  if (!message) {
    throw new LLMError("The model returned an empty response.");
  }
  return message;
}

/** List model ids exposed by the configured endpoint (best effort). */
export async function listModels(options = {}) {
  const config = { ...loadConfig(), ...(options.config || {}) };
  const response = await fetch(`${config.baseUrl}/models`, {
    headers: buildHeaders(config),
    signal: AbortSignal.timeout(30_000),
  });
  if (!response.ok) throw new LLMError(`Could not list models (HTTP ${response.status})`, response.status);
  const body = await response.json();
  return (body?.data || []).map((m) => m.id).filter(Boolean);
}
