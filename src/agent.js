/**
 * LOOP Node agent core: plan → act (tools) → verify loop.
 *
 * The agent keeps calling the model until it produces a final answer or the
 * iteration budget runs out. Destructive tools (write_file, run_command) ask
 * for confirmation through the provided `approve` callback.
 */
import { chat } from "./llm.js";
import { DESTRUCTIVE_TOOLS, TOOL_DEFINITIONS, executeTool } from "./tools.js";

const SYSTEM_PROMPT = `You are LOOP, a concise, capable terminal AI agent.
You work inside the user's current workspace folder. Use the provided tools to
inspect files, write files and run commands when they help answer the request.
Prefer reading before editing, keep answers short and concrete, and verify your
work before finishing. Never claim a command succeeded unless its tool result
says it did.`;

function safeParseArguments(raw) {
  if (raw && typeof raw === "object") return raw;
  try {
    return JSON.parse(raw || "{}");
  } catch {
    return {};
  }
}

function summarizeArgs(name, args) {
  if (name === "run_command") return args.command || "";
  if (name === "write_file") return `${args.path || ""} (${String(args.content ?? "").length} chars)`;
  if (name === "read_file" || name === "list_dir") return args.path || ".";
  return JSON.stringify(args).slice(0, 80);
}

/**
 * Run the agent on one user task.
 *
 * @param {object} opts
 * @param {string} opts.task                User prompt.
 * @param {Array}  [opts.messages]          Existing conversation history (mutated).
 * @param {string} [opts.workspace]         Workspace root (defaults to cwd).
 * @param {object} [opts.config]            LLM config override.
 * @param {(tool:string,args:object,summary:string)=>Promise<boolean>|boolean} [opts.approve]
 * @param {(event:object)=>void} [opts.onEvent]
 * @returns {Promise<{content:string, iterations:number, messages:Array}>}
 */
export async function runAgent({ task, messages = [], workspace = process.cwd(), config, approve, onEvent } = {}) {
  const emit = (event) => {
    try {
      onEvent?.(event);
    } catch {
      /* UI listeners must never crash the agent */
    }
  };
  const history = messages;
  if (!history.some((m) => m.role === "system")) {
    history.unshift({ role: "system", content: SYSTEM_PROMPT });
  }
  if (task) history.push({ role: "user", content: task });

  const maxIterations = Math.max(1, Number(config?.maxIterations) || 12);
  let iterations = 0;

  while (iterations < maxIterations) {
    iterations += 1;
    emit({ type: "thinking", iteration: iterations });
    const message = await chat(history, { config, tools: TOOL_DEFINITIONS });
    const toolCalls = Array.isArray(message.tool_calls) ? message.tool_calls : [];

    if (!toolCalls.length) {
      const content = typeof message.content === "string" ? message.content : "";
      history.push({ role: "assistant", content });
      emit({ type: "final", content, iterations });
      return { content, iterations, messages: history };
    }

    history.push({
      role: "assistant",
      content: message.content ?? "",
      tool_calls: toolCalls.map((call) => ({
        id: call.id,
        type: "function",
        function: { name: call.function?.name, arguments: call.function?.arguments ?? "{}" },
      })),
    });

    for (const call of toolCalls) {
      const name = call.function?.name || "unknown";
      const args = safeParseArguments(call.function?.arguments);
      const summary = summarizeArgs(name, args);
      let allowed = true;

      if (DESTRUCTIVE_TOOLS.has(name) && approve) {
        allowed = await approve(name, args, summary);
      }
      if (!allowed) {
        history.push({
          role: "tool",
          tool_call_id: call.id,
          content: JSON.stringify({ ok: false, error: "The user declined this action." }),
        });
        emit({ type: "tool", name, args, ok: false, denied: true, summary });
        continue;
      }

      emit({ type: "tool_start", name, args, summary });
      const result = await executeTool(name, args, { workspace });
      emit({ type: "tool", name, args, summary, ok: Boolean(result.ok), result });
      history.push({ role: "tool", tool_call_id: call.id, content: JSON.stringify(result) });
    }
  }

  const content = `Stopped after ${maxIterations} steps without a final answer.`;
  history.push({ role: "assistant", content });
  emit({ type: "final", content, iterations });
  return { content, iterations, messages: history };
}
