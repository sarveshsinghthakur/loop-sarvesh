#!/usr/bin/env node
/**
 * LOOP — terminal AI agent (Node entry point).
 *
 *   loop                     interactive chat (stateful, tools enabled)
 *   loop run "<task>"        one-shot task
 *   loop config              show resolved configuration (key redacted)
 *   loop tools               list available tools
 *   loop help                usage
 */
import readline from "node:readline/promises";
import { stdin as input, stdout as output } from "node:process";
import { runAgent } from "../src/agent.js";
import { loadConfig, redactKey, saveConfig, configPath } from "../src/config.js";
import { LLMError } from "../src/llm.js";
import { DESTRUCTIVE_TOOLS, TOOL_DEFINITIONS } from "../src/tools.js";

const VERSION = "0.1.0";
const HELP = `loop v${VERSION} — minimalist terminal AI agent

Usage:
  loop                     interactive chat (tools enabled)
  loop run "<task>"        run a single task and print the answer
  loop "<task>"            same as: loop run "<task>"
  loop tools               list available tools
  loop config [set k v]    show or update configuration
  loop help                show this help
  loop --version           print version

Environment:
  LOOP_API_KEY             API key for the provider (never hardcoded)
  LOOP_BASE_URL            OpenAI-compatible base URL (default https://api.openai.com/v1)
  LOOP_MODEL               model name (default gpt-4o-mini)
  LOOP_CONFIG              path to config JSON (default ~/.loop/config.json)

Interactive commands:
  /help  /clear  /model <name>  /config  /tools  /exit

Workspace tools: ${TOOL_DEFINITIONS.map((t) => t.function.name).join(", ")}
${[...DESTRUCTIVE_TOOLS].join(" and ")} ask for confirmation unless --yes is passed.
`;

class Approver {
  constructor({ autoYes = false, rl = null } = {}) {
    this.autoYes = autoYes;
    this.rl = rl;
    this.always = false;
  }
  async approve(tool, args, summary) {
    if (this.autoYes) return true;
    if (this.always) return true;
    if (!this.rl) return false;
    const answer = (await this.rl.question(`  allow ${tool}: ${summary}? [y]es / [n]o / [a]lways › `)).trim().toLowerCase();
    if (answer === "a") this.always = true;
    return answer === "y" || answer === "yes" || answer === "a" || answer === "always";
  }
}

function makePrinter(verbose = true) {
  return (event) => {
    if (!verbose) return;
    if (event.type === "tool_start") {
      console.log(`  ◐ ${event.name} ${event.summary}`.trimEnd());
    } else if (event.type === "tool") {
      const mark = event.denied ? "⊘" : event.ok ? "✓" : "✗";
      console.log(`  ${mark} ${event.name}${event.denied ? " (declined)" : ""}`);
    }
  };
}

async function runOnce(task, autoYes) {
  const approver = new Approver({ autoYes });
  try {
    const result = await runAgent({
      task,
      workspace: process.cwd(),
      approve: (tool, args, summary) => approver.approve(tool, args, summary),
      onEvent: makePrinter(true),
    });
    console.log(`\n${result.content}\n`);
    return 0;
  } catch (err) {
    console.error(`\nError: ${err instanceof LLMError ? err.message : err.stack || err.message}`);
    return 1;
  }
}

async function interactive(autoYes) {
  const rl = readline.createInterface({ input, output });
  const approver = new Approver({ autoYes, rl });
  const messages = [];
  console.log(`LOOP v${VERSION} — type a message, /help for commands, /exit to quit.`);
  try {
    while (true) {
      let line;
      try {
        line = (await rl.question("\n❯ ")).trim();
      } catch {
        break;
      }
      if (!line) continue;
      if (line === "/exit" || line === "/quit" || line === "exit") break;
      if (line === "/help") {
        console.log(HELP);
        continue;
      }
      if (line === "/clear") {
        messages.length = 0;
        console.log("Conversation cleared.");
        continue;
      }
      if (line === "/tools") {
        console.log(TOOL_DEFINITIONS.map((t) => `- ${t.function.name}: ${t.function.description}`).join("\n"));
        continue;
      }
      if (line === "/config") {
        printConfig();
        continue;
      }
      if (line.startsWith("/model")) {
        const name = line.slice(6).trim();
        if (!name) {
          console.log(`Current model: ${loadConfig().model}`);
        } else {
          saveConfig({ model: name });
          console.log(`Model set to ${name} (saved to ${configPath()}).`);
        }
        continue;
      }
      if (line.startsWith("/")) {
        console.log("Unknown command. Use /help.");
        continue;
      }
      try {
        const result = await runAgent({
          task: line,
          messages,
          workspace: process.cwd(),
          approve: (tool, args, summary) => approver.approve(tool, args, summary),
          onEvent: makePrinter(true),
        });
        console.log(`\n${result.content}`);
      } catch (err) {
        console.error(`Error: ${err instanceof LLMError ? err.message : err.message}`);
      }
    }
  } finally {
    rl.close();
  }
  return 0;
}

function printConfig() {
  const cfg = loadConfig();
  console.log(`config file : ${configPath()}`);
  console.log(`base URL    : ${cfg.baseUrl}`);
  console.log(`model       : ${cfg.model}`);
  console.log(`api key     : ${redactKey(cfg.apiKey)}`);
  console.log(`max tokens  : ${cfg.maxTokens}`);
  console.log(`temperature : ${cfg.temperature}`);
  console.log(`max steps   : ${cfg.maxIterations}`);
}

async function main() {
  const argv = process.argv.slice(2);
  const flags = new Set(argv.filter((a) => a.startsWith("--")));
  const args = argv.filter((a) => !a.startsWith("--"));
  const autoYes = flags.has("--yes") || flags.has("-y");
  const command = args[0];

  if (flags.has("--version") || flags.has("-v") || command === "version") {
    console.log(VERSION);
    return 0;
  }
  if (flags.has("--help") || flags.has("-h") || command === "help") {
    console.log(HELP);
    return 0;
  }
  if (command === "tools") {
    console.log(TOOL_DEFINITIONS.map((t) => `- ${t.function.name}: ${t.function.description}`).join("\n"));
    return 0;
  }
  if (command === "config") {
    if (args[1] === "set" && args[2] && args[3] !== undefined) {
      saveConfig({ [args[2]]: args[3] });
      console.log(`Saved ${args[2]} to ${configPath()}.`);
    } else {
      printConfig();
    }
    return 0;
  }
  if (command === "run") {
    const task = args.slice(1).join(" ").trim();
    if (!task) {
      console.error('Usage: loop run "<task>"');
      return 1;
    }
    return runOnce(task, autoYes);
  }
  if (args.length) {
    // `loop "do something"` → one-shot task.
    return runOnce(args.join(" "), autoYes);
  }
  return interactive(autoYes);
}

main()
  .then((code) => {
    process.exitCode = code ?? 0;
  })
  .catch((err) => {
    console.error(err?.stack || String(err));
    process.exitCode = 1;
  });
