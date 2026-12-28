/**
 * User configuration for the LOOP Node agent.
 *
 * Resolution order (highest wins):
 *   1. Environment variables (LOOP_API_KEY, LOOP_BASE_URL, LOOP_MODEL, ...)
 *   2. ~/.loop/config.json  (or the file in LOOP_CONFIG)
 *   3. Safe defaults (no API key is ever hardcoded)
 */
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

export const DEFAULT_CONFIG = {
  baseUrl: "https://api.openai.com/v1",
  model: "gpt-4o-mini",
  apiKey: "",
  maxTokens: 2048,
  temperature: 0.2,
  maxIterations: 12,
};

export function configPath() {
  return process.env.LOOP_CONFIG || path.join(os.homedir(), ".loop", "config.json");
}

export function loadConfigFile() {
  const file = configPath();
  try {
    const raw = fs.readFileSync(file, "utf8");
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

export function loadConfig() {
  const file = loadConfigFile();
  const env = process.env;
  const merged = { ...DEFAULT_CONFIG, ...file };

  if (env.LOOP_API_KEY) merged.apiKey = env.LOOP_API_KEY;
  if (env.LOOP_BASE_URL) merged.baseUrl = env.LOOP_BASE_URL;
  if (env.LOOP_MODEL) merged.model = env.LOOP_MODEL;
  if (env.LOOP_MAX_TOKENS) merged.maxTokens = Number(env.LOOP_MAX_TOKENS);
  if (env.LOOP_TEMPERATURE) merged.temperature = Number(env.LOOP_TEMPERATURE);
  if (env.LOOP_MAX_ITERATIONS) merged.maxIterations = Number(env.LOOP_MAX_ITERATIONS);

  merged.baseUrl = String(merged.baseUrl || DEFAULT_CONFIG.baseUrl).replace(/\/+$/, "");
  merged.apiKey = String(merged.apiKey || "");
  merged.model = String(merged.model || DEFAULT_CONFIG.model);
  merged.maxTokens = Number.isFinite(merged.maxTokens) ? merged.maxTokens : DEFAULT_CONFIG.maxTokens;
  merged.temperature = Number.isFinite(merged.temperature) ? merged.temperature : DEFAULT_CONFIG.temperature;
  merged.maxIterations = Number.isFinite(merged.maxIterations) ? merged.maxIterations : DEFAULT_CONFIG.maxIterations;
  return merged;
}

export function saveConfig(patch) {
  const file = configPath();
  const current = loadConfigFile();
  const next = { ...current, ...patch };
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, JSON.stringify(next, null, 2) + "\n", "utf8");
  return file;
}

export function redactKey(key) {
  const text = String(key || "");
  if (!text) return "(not set)";
  if (text.length <= 8) return "****";
  return `${text.slice(0, 3)}…${text.slice(-4)}`;
}
