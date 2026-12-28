/**
 * Workspace tools for the LOOP Node agent.
 *
 * Every path is resolved inside the workspace root; attempts to escape it are
 * rejected. `write_file` and `run_command` are marked `destructive: true` so
 * the agent can ask for confirmation before running them.
 */
import fs from "node:fs";
import path from "node:path";
import { spawn } from "node:child_process";

const MAX_OUTPUT = 12_000;

export function safeResolve(workspace, target = ".") {
  const root = path.resolve(workspace || process.cwd());
  const resolved = path.resolve(root, target || ".");
  const rel = path.relative(root, resolved);
  if (rel.startsWith("..") || path.isAbsolute(rel)) {
    throw new Error(`Path escapes the workspace: ${target}`);
  }
  return resolved;
}

function truncate(text, limit = MAX_OUTPUT) {
  const value = String(text ?? "");
  return value.length > limit ? `${value.slice(0, limit)}\n… (${value.length - limit} more characters)` : value;
}

function runCommandIn(workspace, command, timeoutMs = 120_000) {
  return new Promise((resolve) => {
    const isWin = process.platform === "win32";
    const shell = isWin ? process.env.ComSpec || "cmd.exe" : "/bin/sh";
    const args = isWin ? ["/d", "/s", "/c", command] : ["-c", command];
    const child = spawn(shell, args, { cwd: workspace, env: process.env, windowsHide: true });
    let stdout = "";
    let stderr = "";
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      try {
        child.kill();
      } catch {
        /* ignore */
      }
    }, timeoutMs);
    child.stdout.on("data", (d) => {
      stdout += d.toString();
    });
    child.stderr.on("data", (d) => {
      stderr += d.toString();
    });
    child.on("error", (err) => {
      clearTimeout(timer);
      resolve({ ok: false, error: err.message, stdout, stderr });
    });
    child.on("close", (code) => {
      clearTimeout(timer);
      resolve({ ok: !timedOut && code === 0, exit_code: code, timed_out: timedOut, stdout, stderr });
    });
  });
}

export const TOOL_DEFINITIONS = [
  {
    type: "function",
    function: {
      name: "list_dir",
      description: "List files and folders inside the workspace.",
      parameters: {
        type: "object",
        properties: { path: { type: "string", description: "Directory relative to the workspace (default '.')" } },
      },
    },
  },
  {
    type: "function",
    function: {
      name: "read_file",
      description: "Read a UTF-8 text file inside the workspace.",
      parameters: {
        type: "object",
        properties: { path: { type: "string", description: "File path relative to the workspace" } },
        required: ["path"],
      },
    },
  },
  {
    type: "function",
    function: {
      name: "write_file",
      description: "Create or overwrite a text file inside the workspace.",
      parameters: {
        type: "object",
        properties: {
          path: { type: "string", description: "File path relative to the workspace" },
          content: { type: "string", description: "Full file contents" },
        },
        required: ["path", "content"],
      },
    },
  },
  {
    type: "function",
    function: {
      name: "run_command",
      description: "Run a terminal command in the workspace and return stdout/stderr.",
      parameters: {
        type: "object",
        properties: { command: { type: "string", description: "Command line to execute" } },
        required: ["command"],
      },
    },
  },
];

export const DESTRUCTIVE_TOOLS = new Set(["write_file", "run_command"]);

export async function executeTool(name, args = {}, { workspace = process.cwd() } = {}) {
  const root = path.resolve(workspace);
  try {
    switch (name) {
      case "list_dir": {
        const dir = safeResolve(root, args.path || ".");
        const entries = fs.readdirSync(dir, { withFileTypes: true }).slice(0, 400);
        const lines = entries.map((e) => (e.isDirectory() ? `${e.name}/` : e.name));
        return { ok: true, path: path.relative(root, dir) || ".", entries: lines };
      }
      case "read_file": {
        const file = safeResolve(root, args.path);
        const stat = fs.statSync(file);
        if (stat.size > 1_000_000) return { ok: false, error: "File is larger than 1 MB" };
        return { ok: true, path: path.relative(root, file), content: truncate(fs.readFileSync(file, "utf8")) };
      }
      case "write_file": {
        const file = safeResolve(root, args.path);
        fs.mkdirSync(path.dirname(file), { recursive: true });
        fs.writeFileSync(file, String(args.content ?? ""), "utf8");
        return { ok: true, path: path.relative(root, file), bytes: Buffer.byteLength(String(args.content ?? "")) };
      }
      case "run_command": {
        const result = await runCommandIn(root, String(args.command || ""), Number(args.timeout_ms) || 120_000);
        return {
          ok: Boolean(result.ok),
          exit_code: result.exit_code ?? null,
          timed_out: Boolean(result.timed_out),
          stdout: truncate(result.stdout),
          stderr: truncate(result.stderr),
          ...(result.error ? { error: result.error } : {}),
        };
      }
      default:
        return { ok: false, error: `Unknown tool: ${name}` };
    }
  } catch (err) {
    return { ok: false, error: err.message };
  }
}
