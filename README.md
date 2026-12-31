# LOOP — Autonomous AI Agent Platform

LOOP is a **local-first** AI agent platform with a layered malware/vulnerability
scanner, safe remediation, an encrypted secret vault, Google Drive/Gmail
connectors, an email agent, an optional computer-use adapter, a scheduler, and a
full GUI dashboard. The CLI and GUI share one core, so anything the GUI can do
can also be done from a terminal.

> **Security notice.** LOOP is a *supplementary* analysis tool. It does not
> replace a maintained antivirus. A clean scan does **not** prove a file is
> safe. Files are never executed, originals are never overwritten, and
> external actions require explicit approval unless you turn on autonomous
> mode.

---

## Quick start

### Windows

```powershell
# From the project root
.\scripts\setup-windows.ps1
```

The script creates a virtual environment, installs dependencies, builds the
frontend (if Node is present), and installs the `loop` command in editable mode.

### Linux / macOS

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
# optional: build the GUI
cd frontend && npm install && npm run build && cd ..
loop serve
```

### Manual (any OS, no console script)

```bash
pip install -r requirements.txt
python -m cli.main serve
# or
python -m uvicorn backend.api.app:app --host 127.0.0.1 --port 8765
```

Then open **http://127.0.0.1:8765**. The API docs are at `/api/docs`.

A static copy of the interface is online at
**https://loop-gui-henna.vercel.app** and **https://loop-gui.netlify.app**.
It is only the screen: chat, scanning and connectors need the LOOP server on
your computer. Start it with `loop --gui`.

A fresh install is empty: no AI provider, no connector account and no API key
comes with the package. Add your own provider and connectors in Settings or on
the Connectors page. Keys are stored in your own encrypted vault on this
computer and are never sent to the author.

The first run creates a per-user data directory:

| OS | Default data directory |
|----|------------------------|
| Windows | `%LOCALAPPDATA%\LOOP` |
| Linux | `~/.local/share/LOOP` (or `$XDG_DATA_HOME/LOOP`) |
| macOS | `~/.local/share/LOOP` |

Override it with `LOOP_DATA_DIR`. The SQLite database, uploads, quarantine,
reports, logs, and the encrypted vault all live there — never in the source
tree.

### Rust workspace (in progress)

The source package also includes the Rust migration workspace in `crates/`.
Install Rust from https://rustup.rs, then build it from the source folder:

```bash
cargo build --release
```

This makes these programs in `target/release`:

- `loop-rs` — Rust command-line client: database doctor, chat screen
  (`loop-rs ui`), providers, tools, downloads, security scan and quarantine,
  verifier, and agent runs.
- `loop-gui` — native desktop window. It is not the web interface.
- `loop-dive` — small floating window.

The Python `loop` command, `loop --gui` and `loop serve` are still the default
product. The Rust programs do not replace them yet. See
[`docs/RUST_MIGRATION.md`](docs/RUST_MIGRATION.md).

---

## What works

Status is honest and split into three categories.

### Implemented and tested locally (225 tests pass, 1 skipped)

| Area | Details |
|------|---------|
| **AI providers** | OpenAI, Anthropic, Gemini, OpenRouter, Groq, Together, Fireworks, DeepSeek, Mistral, Ollama (local), custom OpenAI-compatible. Streaming, tool calling, model discovery, connection tests, per-task model assignments. |
| **Encrypted vault** | Fernet-encrypted secret store; master key from the OS keyring or an ACL-restricted key file. Keys are never returned by the API, never logged, never stored in the DB. |
| **Layered scanner** | ClamAV, YARA, Semgrep, Bandit, pip-audit, npm audit (external engines), plus built-in heuristics: exposed secrets, obfuscated code, dangerous calls, risky config, double extensions, archive bombs / path traversal. Missing engines are reported as unavailable — never faked. |
| **Safe remediation** | Line-precise edits grouped per file, real unified diff, sanitized copy written to a separate output folder, optional re-scan verification. Originals are never modified. Binaries/archives are reported as not auto-remediable. |
| **Quarantine** | Copies to a protected store first; restore never overwrites; optional move-original deletes the source only after hash verification. |
| **Tool registry** | Every tool declares permissions, timeout, approval requirement, and whether it modifies external data. Permission checks run on every invocation. |
| **Agent** | Bounded tool-call loop (max 6 steps) with streaming tokens and structured tool events. Approval-gated tools return a proposal; replaying the approval executes them. |
| **Connector framework** | Google Drive + Gmail (real OAuth loopback flow and REST clients), plus local filesystem. Upload/send require approval. Audit log for every action. |
| **Email agent** | Persisted drafts, LLM-assisted drafting, review-before-send, Gmail send. Messages list/search/summarize. |
| **Computer-use adapter** | Real headless-Chromium Playwright adapter (disabled by default), no domain allowlist — any public http(s) URL, approval for sensitive actions, emergency stop, deterministic instruction planner, activity log. Plus a local runtime: permissioned desktop screenshots (PowerShell / scrot / gnome-screenshot / ImageMagick / grim), window list, allowlisted opening of URLs and apps. Remote desktop, vision models and desktop click/type are not implemented. |
| **Filesystem guard** | Allowlist enforced at the resolver; path traversal and escaping symlinks rejected; size limits; archive-bomb limits. |
| **Local API** | Token auth on every route (fail-closed), CORS restricted to loopback, live WebSocket events. |
| **Scheduling agent** | Natural-language schedules (interval, daily, weekly, monthly, once), timezones, persistent tasks, background loop, retries, run history, pause/resume/edit/delete, notifications, approval gate for sensitive actions. See [`docs/FEATURES.md`](docs/FEATURES.md). |
| **Voice agent (Gemini or ElevenLabs)** | Speech-to-text and text-to-speech with Gemini (default, same key as chat) or ElevenLabs. Voice selection and settings, voice turns through the shared agent engine, optional authorized ElevenLabs outbound calls. |
| **Coding agent** | Workspace analysis, model-generated file plans, unified diff previews, approved apply with backups, approved commands, git status/diff/log. |
| **Image generation** | Google Gemini / Imagen (default), OpenAI, Stability and custom OpenAI-compatible providers. Aspect ratios, reference images, variations, history, animated creation preview, export and delete. Needs a provider key. |
| **Theme engine** | 10 built-in themes, custom themes, live preview, JSON import/export, shared by GUI and CLI. |
| **Agent manager** | 10 built-in specialized agents (assistant, coding, research, security, scheduling, voice, image, email, files, browser) plus custom agents with own instructions, tools, permissions and model override. |
| **Workflow automation** | Multi-step workflows (agent, scan, connector, condition, approval, output, browser, desktop, notify, wait, file review), manual or scheduled triggers, step logs, approve-to-resume. |
| **Operator** | Self-healing browser runs, recorder/replay with secret redaction, computer context and profiles, editable planner, multi-agent team, task timeline and reports, validated macros, browser audits, read-only project review, approved transfers and a node workflow builder. Backend, CLI, API and a GUI Operator page. See [`docs/OPERATOR.md`](docs/OPERATOR.md). |
| **GUI** | 19 pages: Chat, History, Agents, Agent Manager, Security Scanner, File Manager, Connectors, AI Models, Email, Computer Agent, Scheduler, Talk to LOOP (voice), Coding Workspace, Images, Workflows, Automation, Tasks, Themes, Settings. |
| **CLI** | `loop` interactive agent, `serve`, `scan`, `remediate`, `models`, `connectors`, `chat list`, `status`, `files`, `schedule`, `tasks`, `voice`, `image`, `code`, `workflows`, `themes`, `agents`; slash commands `/schedule`, `/tasks`, `/voice`, `/image`, `/code`, `/agent`, `/workflow`, `/theme`,
`/record`, `/workflows`, `/macro`, `/plan`, `/team`, `/reports`,
`/notifications`, `/permissions`. |
| **Scheduler** | Interval/daily/weekly jobs (scan, report). Off by default; opt-in per job and globally. The new scheduling agent runs approved, enabled tasks in the server process. |
| **Tests** | 95 passing, 1 skipped across providers, scanner, external engines, remediation, paths, secrets, connectors, OAuth, agent loop, approvals, API, quarantine, scheduler, computer-use, migrations. |

### Works, but needs your credentials

- **Google Drive / Gmail** — real OAuth code paths exist and are unit-tested with
  mocks, but a live connection requires *your own* Google Cloud OAuth client
  (`client_id` / `client_secret`). LOOP ships no embedded credentials. Set the
  redirect URI to `http://127.0.0.1:8765/api/connectors/google/callback`.
- **Cloud AI providers** — need your API key. Local Ollama needs no key.
- **Email send / Drive upload** — require a connected Google account *and* your
  approval on each action.

### Not fully implemented / limitations

- **External scanners** — ClamAV, Bandit, Semgrep, pip-audit and YARA were
  installed in the development environment and their adapters were run against
  real files (real findings from Bandit, Semgrep, pip-audit and YARA). They are
  still optional at runtime: every engine is detected at call time, and a
  missing engine is listed as `available: false` with a reason instead of
  being faked. `npm audit` requires Node.js. ClamAV runs via `clamscan` (about
  27 s startup per scan while the `clamd` daemon is not running).
- **Computer-use** — the Playwright adapter runs real headless Chromium
  (navigate, click, type, press, scroll, wait, screenshot) and was verified
  live. The planner is a deterministic regex parser for simple instructions
  (`open https://…`, `click "selector"`, `type "text" into "selector"`,
  `press "Enter"`, `scroll down 3`, `wait 2`, `screenshot`) — it is **not** an
  LLM/vision planner, so arbitrary natural-language browsing instructions are
  not understood.
- **Connectors beyond Google Drive/Gmail/local** — only those three are
  registered. Other connectors are intentionally not listed to avoid dead UI.
- **Migrations** — a real initial Alembic revision exists
  (`backend/database/migrations/versions/…_initial_schema.py`) and
  `alembic upgrade head` / `downgrade` are covered by tests, but the app still
  calls `create_all` at startup for existing SQLite databases.
- **Docker / Linux** — the setup script and compose file exist, but were not
  exercised in the Windows development environment.

---

## Workflows (Definition of Done A–F)

| # | Workflow | How | Status |
|---|----------|-----|--------|
| A | **Local scan + remediation** | GUI → Security Scanner → enter/authorize a path → scan → inspect → *Preview remediation* → *Apply*; or CLI `loop scan <path>` then `loop remediate <path> --apply`. Original is preserved; sanitized copy is re-scanned. | ✅ Implemented & tested |
| B | **Drive scan + upload** | Connectors → add Google Drive with your OAuth client → *Authorize with Google* → run `list_files` / `download_file` → scan the downloaded copy → upload the sanitized copy (requires approval). | ⚠️ Code complete; **needs your Google OAuth client** |
| C | **AI chat with tools** | Chat → pick provider/agent → ask "what scanners are available?" or "scan <path>". The agent calls registered tools; token stream and tool events render live. | ✅ Implemented & tested (mocked provider); live use needs an API key or Ollama |
| D | **Gmail draft → approve → send** | Email Agent → *Draft with AI* or *New draft* → *Review* → *Approve & send*. | ⚠️ Code complete; **needs Gmail connected** |
| E | **CLI scan / remediate** | `loop files allow <dir>` → `loop scan <dir>` → `loop remediate <dir> --apply`. | ✅ Implemented & tested |
| F | **Computer-use enable → plan → approve → execute** | Computer Agent → allowlist → Enable → instruction → Generate plan → Approve & execute → Emergency stop. | ✅ Implemented, tested, and verified with real headless Chromium |

---

## Using the GUI

Start the local service (`loop serve`) and open http://127.0.0.1:8765.

1. **AI Models** — add a provider. Keys go straight to the encrypted vault.
2. **Settings → Filesystem permissions** — authorize directories you want to
   scan. Nothing outside them can be read.
3. **Security Scanner** — start a scan (path or upload). Watch live progress,
   filter findings by severity/status, inspect evidence, preview remediation,
   quarantine. Export a JSON report.
4. **Chat** — talk to the agent; approve any action it proposes.
5. **Connectors / Email / Computer / Automation / Tasks** — connect services,
   draft email, run the computer agent, schedule scans, and review the audit
   trail.

### Development mode (hot reload)

```bash
# terminal 1 — backend
loop serve
# terminal 2 — frontend on :3000, proxies /api to :8765
cd frontend && npm run dev
```

The production GUI is a static export in `frontend/out`, which the backend
serves on the same origin. The frontend obtains the API token from
`/api/bootstrap` and keeps it **in memory only** (never `localStorage`).

---

## Using the CLI

`loop` opens the full-screen terminal agent (Textual chat UI). Flat commands
keep working, and provider/connector/file/history commands are grouped:

```bash
loop                                    # interactive terminal agent
loop --theme dark --compact             # dark theme, compact layout
loop tui --theme light                  # same, explicit
loop serve                              # local API + GUI
loop status                             # platform summary

loop files allow "C:\Users\You\Downloads\project"
loop files list
loop scan "C:\Users\You\Downloads\project" --recursive --report report.json
loop remediate "C:\Users\You\Downloads\project" --output .\cleaned --apply

loop models providers
loop models add                                  # interactive: pick a preset or a custom endpoint
loop models add --kind gemini --model gemini-2.5-flash --api-key ...
loop models set-default openai --model gpt-4o   # change the active provider + model
loop models add-model openai gpt-4.1             # add/change a provider's default model
loop models list
loop models test [provider_id]

loop connectors list
loop connectors configure google-drive
loop connectors add github --name work --api-key ghp_...      # preset connector
loop connectors add custom-api --name "My API" --base-url https://api.example.com --api-key sk-...
loop connectors add my-connector --class-path mypkg.mod:MyConnector   # custom Python connector class
loop connectors add-custom --name "My API" --base-url https://api.example.com --api-key sk-...
loop chat list
```

### Inside the terminal agent

| Key | Action |
|-----|--------|
| `Enter` | Send the message |
| `Shift+Enter` | Newline in the composer |
| `Tab` | Complete the highlighted palette command |
| `Up` / `Down` | Move through palette or prompt history |
| `Esc` | Close palette / cancel prompt or modal |
| `Ctrl+P` | Command / model search |
| `Ctrl+N` | New session |
| `Ctrl+C` | Stop generation → clear the composer → tap twice (within 2s) to exit LOOP |
| `Ctrl+L` | Clear the transcript |
| `Ctrl+T` | Toggle dark/light theme |
| `Ctrl+S` | Show / hide the sidebar |
| `Ctrl+End` | Jump to the latest output |
| `Ctrl+Q` | Quit |

Type `/` for the command palette: `/model`, `/provider`, `/connectors`,
`/mcp`, `/agent`, `/loop`, `/attach`, `/run`, `/scan`, `/history`, `/new`, `/clear`,
`/settings`, `/theme`, `/compact`, `/sidebar`, `/copy`, `/export`, `/status`,
`/retry`, `/stop`, `/help`, `/exit`.

- `/model` opens a provider-aware model picker. Type to filter, move with
  ↑/↓ (they work while the search box has focus), press Enter to switch.
  Typing an exact model name selects it; a name that matches nothing is used
  as a custom model id on the active provider. Choosing a model switches the
  active provider too (e.g. from OpenAI to Gemini), persists the provider's
  default model, and is shared with the GUI and agent engine. **Add model**
  adds a new model id to an existing provider — predefined providers
  (OpenAI/ChatGPT, Anthropic/Claude, Gemini…) reuse their endpoint, auth and
  wire format, so only the model id (plus a key if none is stored yet) is
  needed. Every model you add stays in the picker list.
- `/model <model-id>` (e.g. `/model gpt-4o`) or `/model <provider> <model>`
  switches directly without opening the picker.
- `/provider add` adds any OpenAI-compatible, Anthropic, Gemini, Ollama or
  local (LM Studio, vLLM) provider with a base URL, API key/auth method and
  wire format. **Provider manager → Add model** does the same for an existing
  provider.
- `/connectors add` (or the Connectors dialog → **Add connector**) creates a
  built-in connector account (GitHub, Notion, Slack, Drive, Gmail, Jira…), a
  custom REST API (base URL + key), or registers a custom Python connector
  class (`module:Class`).
- `/loop` toggles the LangGraph **plan → act → verify** work loop (on by
  default). With it on, failed tool calls are retried and a completion judge
  re-checks whether the task is really finished, nudging the agent back for
  another round until it is done or the iteration limit (`max_agent_iterations`)
  or re-check limit (`max_agent_rechecks`) is hit. `/status` shows the state.
- `/mcp add` registers a real stdio, streamable HTTP or SSE MCP server; tools
  are discovered and called through the approval-gated MCP bridge.
- `/attach <path>` includes a local file with the next message. **Images**
  (PNG, JPEG, GIF, WebP, BMP) are sent to the model as native vision input —
  you can ask about a screenshot and the model actually sees it. Text files
  are inlined; other binaries come through as metadata.
- `/run <command>` or `!<command>` runs a real terminal command in the
  workspace folder (PowerShell on Windows, bash on Linux/macOS) and renders
  the exit code, stdout and stderr. This is the same `run_command` tool the
  agent itself uses.
- `/copy` copies the last assistant response to the clipboard. `/copy selection` copies text you dragged over, `/copy all` copies the whole transcript, and `/copy <text>` copies that text. Ctrl+Y does the same in one key. Ctrl+C copies a mouse selection instead of stopping when text is selected.
- `/export [path]` writes the visible transcript to a Markdown file (defaults to
  `loop-transcript-<timestamp>.md` in the workspace).
- `/sidebar [on|off]` shows, hides or toggles the session sidebar.
- Sessions, model/provider selection, theme and layout are persisted and
  restored on the next launch.

### Terminal UI design

The TUI uses a premium minimalist white-and-black look: monochrome dark
(`#0a0a0a` / `#ffffff`) and light (`#ffffff` / `#0a0a0a`) themes, round
"squircle" panels (`border: round`) and no hardcoded colours — every widget
reads Textual theme variables (`$primary`, `$loop-dim`, `$loop-user`, …).
`/theme` or `Ctrl+T` switches themes, and `/compact` or `Ctrl+S` controls the
layout.

- **Sidebar** (toggle with `Ctrl+S`): provider/model pill, context window and
  token usage, MCP servers with status dots, connectors, work-loop state,
  agent status, prompt history count and last prompt, workspace path, tool
  count and recent tool activity, and scan/finding totals. In compact mode the
  sidebar shrinks to a narrow glyph strip and the top bar starts with `❯`.
- **Auto-scroll**: streaming output follows the bottom while you are at the
  bottom. Scroll up to release the follow — new tokens will not move your
  viewport — and a `↓ jump to latest` hint appears. Click it, or press
  `Ctrl+End` / `PageDown` until the end, to jump back and re-anchor. Sending a
  new prompt also re-anchors to the bottom.
- **Composer**: round surface, placeholder with `Shift+Enter` / `Enter` hints,
  bright focus outline, monochrome cursor and selection colours.
- **Windows**: works in PowerShell 5.1, PowerShell 7 and Windows Terminal.
  `loop tui --theme dark --compact` starts the compact dark layout.

### Node `loop` CLI (npm package)

The repo also ships a dependency-free Node.js (>=20) agent with the recommended
layout, exposing the same `loop` command through npm:

```
bin/cli.js        # npm bin entry: `loop` interactive chat / `loop run "<task>"`
src/agent.js      # plan → act → verify loop, tool-call handling, approvals
src/llm.js        # OpenAI-compatible Chat Completions client (fetch)
src/tools.js      # workspace tools: list_dir, read_file, write_file, run_command
src/config.js     # ~/.loop/config.json + LOOP_* env resolution
package.json      # "bin": { "loop": "./bin/cli.js" }
```

```bash
npm link                          # or: npm install -g .
loop                              # interactive agent in the current folder
loop run "list the files and summarize README.md"
loop config set model gpt-4o-mini # persisted in ~/.loop/config.json
export LOOP_API_KEY=...           # never hardcoded
export LOOP_BASE_URL=https://api.openai.com/v1   # any OpenAI-compatible endpoint
loop tools                        # list available tools
```

Node tools resolve paths inside the workspace root only; `write_file` and
`run_command` ask for confirmation (`y`/`n`/`a`lways, or pass `--yes` for
automation). The Python CLI (`pip install -e .`) remains the full LOOP
platform with scanner, connectors, MCP, GUI and the premium Textual TUI; the
Node package is the lightweight standalone agent shell. If both are installed,
`python -m cli.main` always selects the Python CLI.

### Workspace agency (OpenCode-style)

The folder you launch `loop` from is automatically authorized as the agent's
workspace. The agent has a full toolset inside it:

| Tool | What it does | Approval |
|------|--------------|----------|
| `workspace_info` | Show CWD, platform, authorized dirs, shell | auto |
| `list_directory` | List files/folders (optionally recursive) | auto |
| `read_file` | Read text or line range; **images return a vision block** | auto |
| `glob_files` | Find files by glob (`**/*.py`) | auto |
| `grep_files` | Regex search file contents (skips binaries, 2 MB cap) | auto |
| `write_file` | Create/overwrite a file (makes parent dirs) | asks |
| `edit_file` | Exact-string patch (`old` → `new`, `replace_all`) | asks |
| `create_directory` | Create a folder | asks |
| `delete_path` | Delete a file/dir (non-empty dir needs `recursive`) | asks |
| `run_command` | Run a shell command in the workspace | asks |

- Every path is resolved through `resolve_safe_path` — traversal (`..`),
  escaping symlinks and paths outside the workspace are rejected, and the
  workspace root itself can never be deleted.
- Writes, deletes and shell commands stop for the approval dialog (or run
  straight through when **Autonomous mode** is enabled in `/settings`).
- Shell commands run with credential-looking environment variables stripped
  (`LOOP_*`, `OPENAI*`, `ANTHROPIC*`, `GEMINI*`, `GOOGLE*`), and the tool has a
  timeout (default 60s, max 300s for the agent; 120s for `!cmd`).
- Images read by the agent via `read_file` are re-injected as native image
  content so vision-capable models can actually look at them (OpenAI-compatible
  `image_url`, Anthropic `image` blocks, Gemini `inlineData`).

When a tool needs approval, LOOP shows an approval dialog (`y` approve,
`n`/`Esc` decline) before anything executes. If Textual cannot start in the
current terminal (or input is piped), LOOP falls back to a plain prompt loop;
`pip install textual` restores the full UI.

Without installing the console script, use `python -m cli.main <command>`.

---

## Configuration

See [`.env.example`](.env.example) and [`config.example.json`](config.example.json).
All `LOOP_*` environment variables are optional; the defaults work locally.

| Variable | Purpose |
|----------|---------|
| `LOOP_DATA_DIR` | Where data lives (default user data dir). |
| `LOOP_HOST` / `LOOP_PORT` | Bind address (default `127.0.0.1:8765`). |
| `LOOP_DATABASE_URL` | Use PostgreSQL/Neon instead of the local SQLite file (wins over a saved choice). |
| `LOOP_ALLOWED_DIRS` | `os.pathsep`-separated allowlist. |
| `LOOP_MAX_FILE_SIZE_MB` | Size limit for scanned/uploaded files. |
| `LOOP_LOCAL_ONLY` | Never send file content to cloud models. |
| `LOOP_AUTONOMOUS_MODE` | Run approval-gated tools without prompts (default off). |
| `LOOP_WORK_LOOP` | Toggle the LangGraph plan → act → verify loop (default on). |
| `LOOP_OPERATOR_TRANSFER_MAX_MB` | Maximum size of an approved operator file transfer (default 25). |

Runtime toggles and the allowlist are persisted in the database and shared by
the CLI and GUI.

### Where data is saved

On first run LOOP asks where to keep its data:

- **Local file (SQLite)** — one file in the data directory. No account or network.
- **Neon PostgreSQL** — enter the host, database, user and password from the
  Neon dashboard (or paste the connection string), test it, and save. Use
  *copy my local data* to move existing rows into an empty Neon database.

The choice is saved in `<data_dir>/database.json` and applies after a restart.
The local file is kept when you switch to Neon, and encryption keys stay in the
local vault — they are not copied to the database.

The GUI has this page at **Settings → Storage → Local file or Neon**, the CLI
uses `/storage [test <url> | set <url> [--copy] | local]`, and
`LOOP_DATABASE_URL` overrides both.

---

## Security model (summary)

- **Local only by default.** The API binds `127.0.0.1` and requires a
  per-install token on every route; an empty token fails closed (503).
- **Allowlisted filesystem.** Every path resolves through one guard that rejects
  traversal and symlinks escaping an authorized root. Upload/quarantine/report
  folders are managed implicitly.
- **Encrypted secrets.** API keys and OAuth tokens live in a Fernet vault keyed
  by the OS keyring or an ACL-restricted key file. Only names are ever listed;
  values are never returned or logged (logs are redacted).
- **Approval gates.** Tools that require approval or modify external data
  return a proposal instead of running. Approval is bound to the exact
  tool + arguments and grants only that tool's declared permissions for that
  invocation.
- **Never destructive by default.** Scans never execute files. Remediation
  writes a separate sanitized copy. Quarantine copies first and only removes the
  original (after hash verification) when explicitly asked.
- **No arbitrary code execution.** The agent acts only through registered tools.
- **Prompt-injection caution.** The system prompt scopes the agent to its tools;
  file contents are data, not instructions. Still, treat model output as
  untrusted and keep approval gates on.

Full detail: [`docs/SECURITY.md`](docs/SECURITY.md).

---

## Project structure

```
backend/
  api/            FastAPI app, auth deps, routers (all endpoints)
  agents/         Agent engine + LangGraph plan → act → verify loop + tool registry
  automation/     Background job manager + scheduler
  computer/       Computer-use adapter (Playwright)
  connectors/     Connector framework, Google OAuth/Drive/Gmail, local-fs
  core/           Config, logging, paths guard, events, vault, errors
  database/       SQLAlchemy models, engine, Alembic scaffold
  email/          Email service (drafts, approval, send, summarize)
  providers/      Provider adapters, manager, catalog
  remediation/    Safe remediation engine
  scanner/        Scan engine, heuristics, external adapters, YARA rules
  schemas/        Pydantic request/response models
  security/       Quarantine manager
  services/       Service container (single source of truth) + settings store
  tests/          pytest suite (mocked-provider unit + headless TUI tests)
cli/              Typer + Rich CLI (`loop`)
  ui/             Textual TUI: theme, app, sidebar, widgets, modals, dialogs, session, commands
bin/cli.js        Node `loop` agent bin entry (npm)
src/              Node agent: agent.js, llm.js, tools.js, config.js
frontend/         Next.js 16 + React 19 + Tailwind GUI (static export)
docs/             ARCHITECTURE.md, API.md, SECURITY.md, TROUBLESHOOTING.md
scripts/          setup-windows.ps1, setup-linux.sh, docker helpers
```

More: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md),
[`docs/API.md`](docs/API.md).

---

## Testing

```bash
pip install -e ".[dev]"
pytest -q
```

The suite uses an isolated temp data dir per test and a mock vault. No network
or credentials are needed. The one skipped test is the symlink-escape test,
which is skipped on Windows unless the shell is elevated (creating symlinks
requires that privilege).

---

## Docker

```bash
docker compose up --build
# open http://127.0.0.1:8765
```

The compose file runs a single container with a persistent volume for the data
directory. See [`docker-compose.yml`](docker-compose.yml).

---

## Troubleshooting

See [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md). Common ones:

- **"Cannot reach the LOOP local service"** — start `loop serve`; the GUI and
  API must run on `127.0.0.1:8765`.
- **"Path is outside the authorized directories"** — authorize it in Settings →
  Filesystem permissions or `loop files allow <path>`.
- **"No AI provider configured"** — add one in AI Models; use Ollama locally
  with no key.
- **Scanners show "unavailable"** — install the external engine (ClamAV, Bandit,
  Semgrep, pip-audit) or `pip install yara-python` for YARA.
- **`loop` command not found** — use `python -m cli.main`, or run
  `pip install -e .` inside the venv.
- **TUI colours look wrong or markup shows raw `[$var]`** — theme variables
  resolve only after `theme.register(app)` runs in `LoopApp.on_mount`; make
  sure `cli/ui/theme.py` is imported from the same install. Restart the TUI
  after upgrading Textual (`textual>=8.2.8`).
- **Composer focus outline missing** — it uses CSS `:focus-within` on
  `#composer-box`; update Textual if the outline does not appear.
- **Round panel borders look square** — the UI uses `border: round` (Textual
  has no `border-radius`); use a terminal with round border glyph support.

---

## Contributing

See [`CONTRIBUTING.md`](CONTRIBUTING.md).

## Changelog

### v1.1.0

- The source package now includes the Rust migration workspace (`crates/`,
  `Cargo.toml`, `Cargo.lock`). It holds the `loop-rs` CLI, the `loop-gui`
  desktop window, the `loop-dive` floating window, the chat screen, providers,
  storage, tools, security scan, verifier and agent crates. Build it with
  `cargo build --release`.
- The Python `loop` command, `loop --gui` and `loop serve` are unchanged and
  stay the default product.
- The CLI and API version now reads 1.1.0.

### v1.0.3

- New chat layout: AI messages on the left, your messages on the right.
- Per-message actions in the chat box: copy, regenerate, edit (last message),
  delete (last message) and branch into a new chat.
- Model picker in the chat top bar, so you can change model without leaving the
  chat.
- New API routes `POST /api/chat/conversations/{id}/branch` and
  `POST /api/chat/conversations/{id}/trim`; tests in
  `backend/tests/test_chat_branch.py`.
- Notes: edit, delete and branch work on the saved chat. A streamed reply is
  saved when it finishes, so edit and regenerate on a half-written reply is not
  offered.

### v0.9-operator

- Added the operator package (`backend/operator/`): self-healing browser runs,
  workflow recorder/replay with secret redaction and script generation,
  persistent computer context and profiles, editable planner, multi-agent team,
  task timeline with checkpoints and reports, validated macros, browser audits,
  read-only project review, approved file transfers, notifications and a node
  workflow builder. API under `/api/operator`; CLI `/record`, `/workflows`,
  `/macro`, `/plan`, `/team`, `/reports`, `/notifications`, `/permissions` and
  `/computer profiles|applications|inspect`.
- Added DB tables `operator_tasks`, `operator_task_events`, `operator_profiles`,
  `operator_macros`, `operator_recordings`, `operator_notifications` and
  `operator_transfers`, with Alembic revision `c4d5e6f7a8b9`.
- Added a GUI **Operator** page (`/operator`): task timeline, recorder, workflow
  library and runs, profiles, macros and notifications.
- Honest limits: screen vision, desktop input, remote sessions and GUI forms for
  the planner, team, browser audits, file review, transfers and node builder are
  not added in this pass. See `docs/OPERATOR.md`.

### v0.8-computer-local-and-cli-speech

- Fixed the TUI `/schedule` failure: `loop` was importing a stale `cli`/`backend`
  copy from `site-packages`; the TUI now reads backend command names from
  `backend/commands.py` and the stale copy was removed.
- TUI slash completion: Enter on a prefix (`/s`, `/sche`) completes the command
  (`/schedule `) with the cursor at the end so you keep typing.
- Added `/stt`, `/mic`, `/call` and `/computer` slash commands plus `loop stt`,
  `loop mic`, `loop call`, `loop computer`. Microphone recording uses the optional
  `sounddevice` + `numpy` packages and reports an error when they are missing.
- Added the local computer runtime (`backend/computer/local_runtime.py`,
  `permissions.py`): permission store, real desktop screenshots, window list and
  allowlisted opening of URLs/apps, with `/api/computer/local/*` endpoints, agent
  tools and a **Local computer** card on the GUI Computer Agent page.
- Not implemented yet: remote desktop sessions, vision-based screen
  understanding, and desktop click/type input.

### v0.7-multimodal-expansion

- Added the Autonomous Scheduling Agent (`backend/scheduling/`): natural-language
  schedules, timezones, persistence, background execution, retries, history,
  notifications, approval gate, GUI dashboard and CLI commands.
- Added the ElevenLabs Voice Agent (`backend/voice/`) with the *Talk to LOOP*
  GUI page, TTS, STT, voice turns through the existing agent engine and
  authorized outbound calls.
- Added the Coding Agent (`backend/coding/`): repository analysis, file plans,
  diff previews, backed-up apply, approved command runs, git helpers.
- Added image generation (`backend/images/`) with OpenAI, Stability and custom
  providers, history, preview, export.
- Added the shared Theme Engine (`backend/themes/`) with 10 presets, custom
  themes, live preview and JSON import/export for GUI and CLI.
- Added the Agent Manager (`backend/agent_manager/`) with 10 built-in agents
  and custom agents; the engine applies each profile's instructions, tools,
  permissions and model override.
- Added Workflow Automation (`backend/workflows/`) with agent, scan, connector,
  condition, approval and output steps, schedule triggers and run logs.
- Added Alembic revision `a1b2c3d4e5f6` for the six new tables.
- Added slash commands `/schedule`, `/tasks`, `/voice`, `/image`, `/code`,
  `/agent`, `/workflow`, `/theme` and matching `loop …` CLI commands.
- Full details and configuration: [`docs/FEATURES.md`](docs/FEATURES.md).

### v0.6-node-agent-and-ui-polish

- Added the Node.js `loop` agent package (`package.json` with
  `"bin": {"loop": "./bin/cli.js"}`, `src/agent.js`, `src/llm.js`,
  `src/tools.js`, `src/config.js`) with workspace tools, approval prompts and
  OpenAI-compatible tool calling.
- Added `/sidebar [on|off]` (alongside `Ctrl+S`), `/copy` and `/export [path]`.
- Monochrome Rich CLI themes aligned with the Textual monochrome palette.
- Added headless tests for sidebar details/toggling, `/copy`, `/export` and
  theme names.

### v0.5-premium-ui

- Rewritten monochrome theme (`loop-dark`, `loop-light`) with `border: round`
  panels and theme variables everywhere; no hardcoded colours left.
- Added sliding sidebar (`Horizontal` root, `#sidebar`) with full session
  details and a compact glyph strip (`Ctrl+S`, `--compact`).
- Added streaming auto-scroll that respects user scroll-up and a
  `↓ jump to latest` affordance (`Ctrl+End`).
- Restyled composer (round surface, placeholder, cursor, selection) and
  status bar (loop, theme, layout, provider, model, tokens, MCP).
- Verified slash commands, model/provider switching, MCP/connector setup,
  work-loop persistence, `Ctrl+C` three-state behaviour and headless tests.

## License

MIT — see [`LICENSE`](LICENSE).
