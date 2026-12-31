# LOOP → Rust migration

Status: **Phase 1 (audit) done. Phase 2 (foundation) started.**
Date of audit: December 29, 2026.
Measured on branch `main` at commit `1e53d3e`.

## 0. What exists in Rust now

Rust 1.101.0 is installed (`stable-x86_64-pc-windows-msvc`).

```text
Cargo.toml            workspace
crates/loop-core      shared types, errors, data-folder paths
crates/loop-storage    read access to the real loop.db (SQLx + SQLite)
crates/loop-cli       binary `loop-rs`
```

`loop-rs` runs today and reads the real database:

```text
$ loop-rs doctor
loop-rs 0.1.0
data folder   C:\Users\SarveshSingh\AppData\Local\loop
database      C:\Users\SarveshSingh\AppData\Local\loop\loop.db
status        ok
conversations 14
messages      163
providers     1

$ loop-rs history --limit 2
$ loop-rs models
```

Checks that pass: `cargo fmt --all -- --check`, `cargo test --workspace`
(5 tests), `cargo clippy --workspace --all-targets -- -D warnings`.

This is 3 crates of about 25 planned crates. The GUI, the interactive CLI
screen, agents, providers and Loop-Dive are **not** ported yet. The Python app
is still the production app and still runs.

## 1. What the repository has today

Counted with `git ls-files` and `wc -l`. No Rust code exists yet.

| Area | Files | Lines | Notes |
| --- | --- | --- | --- |
| `backend/` (Python, FastAPI) | 198 | ~41,000 (whole tree) | 33 API routers, agent engine, providers, connectors, scanner, scheduler, workflows, voice, images, MCP, storage |
| `cli/` (Python, Textual-style UI) | 12 | included above | `main.py`, `ui/app.py`, `ui/commands.py`, `ui/dialogs.py`, `ui/modals.py`, `ui/session.py`, `ui/sidebar.py`, `ui/theme.py`, `ui/widgets.py` |
| `frontend/src` (Next.js + React) | 33 | 13,445 | 22 route pages, `components/Shell.tsx`, `lib/api.ts`, `lib/store.tsx` |
| `site/` (static site) | 21 | — | marketing site |
| `backend/tests` | 42 test files | — | pytest suites for agent, chat, CLI, computer, connectors, providers, scheduler, storage, themes, workflows |
| legacy JS (`src/*.js`, `bin/cli.js`) | 5 | — | old Node CLI, not the primary path |

### GUI screens to port (22 routes)

`/` chat, `/history`, `/agents`, `/agent-manager`, `/security`, `/files`,
`/connectors`, `/models`, `/email`, `/computer`, `/operator`, `/scheduler`,
`/voice`, `/coding`, `/images`, `/icons`, `/workflows`, `/automation`,
`/tasks`, `/theme`, `/settings`, `/setup`.

### API surface to port (33 routers)

`agent_manager, agents, chat, coding, commands, computer, computer_local,
connectors, custom_connector, email, files, history, icons, images, mcp,
memory, models, operator, providers, quarantine, quick, remediation,
scheduler, schedules, security, settings, skills, storage, system, tasks,
themes, voice, workflows`.

### Backend packages to port

`agent_manager, agents, api, automation, coding, computer, connectors, core,
database, email, filesystem, images, mcp, operator, providers, remediation,
scanner, scheduling, schemas, security, services, skills, themes, voice,
workflows`.

### Persistence

- `backend/database/storage.py` holds the schema and the migration runner
  (`alembic_version` is created there).
- Storage backend can be SQLite (default) or PostgreSQL (`loop` database on
  Neon is configured). The Rust port must read the same files and tables.
- There is no `migrations/` directory yet. The Rust port must add one.

## 2. Honest scope estimate

This is a rewrite of about 55,000 lines of Python and TypeScript into Rust.
It is not a one-day task. A realistic order of work:

| Phase | Work | Realistic effort |
| --- | --- | --- |
| 1 | Audit and inventory | done (this file) |
| 2 | Cargo workspace, shared types, errors, tracing, config, SQLx storage | 1–2 weeks |
| 3 | Providers, agent engine, connectors, scheduler | 3–4 weeks |
| 4 | CLI in Ratatui (`loop` binary) | 2 weeks |
| 5 | GUI in egui/eframe, 22 screens | 4–6 weeks |
| 6 | Loop-Dive floating window, screen capture, input | 3–4 weeks |
| 7 | Recursive verifier and critic agents | 2 weeks |
| 8 | Parity tests, data migration, remove legacy code | 2 weeks |

Total: roughly 4 to 6 months of full-time work. Any claim of a finished
Rust GUI and CLI in one session would be false.

## 3. Environment blocker

`cargo` and `rustc` are **not installed** on this Windows machine.
Phase 2 needs them:

```bash
winget install Rustlang.Rustup
# or: curl https://sh.rustup.rs -sSf | sh
rustup default stable
```

Then:

```bash
cargo fmt --all -- --check
cargo clippy --workspace --all-targets --all-features -- -D warnings
cargo test --workspace
cargo build --workspace --release
```

## 4. Planned workspace

```text
crates/
  loop-core/        shared types, errors, events, config, permissions
  loop-storage/     SQLx + SQLite/PostgreSQL, migrations, backups
  loop-providers/   OpenAI-compatible, Gemini, Anthropic, DeepSeek,
                    OpenRouter, Groq, Mistral, Ollama, custom
  loop-agent/       orchestrator, tool registry, task controller
  loop-reasoning/   plan, act, observe, evaluate, revise
  loop-verifier/    acceptance criteria, evidence, critic agent
  loop-connectors/  OAuth, MCP bridge, Composio-style connectors
  loop-computer/    typed desktop actions, screen capture, input
  loop-dive/        floating window, hotkeys, compact/expanded states
  loop-cli/         Ratatui CLI (replaces cli/)
  loop-gui/         egui/eframe GUI (replaces frontend/)
  loop-scheduler/   persistent jobs
  loop-workflows/   node graph
  loop-tests/       parity and integration tests
```

The Python backend stays the running product until the Rust CLI and GUI pass
parity tests. Decommissioning is the last step, not the first.

## 5. Database facts for the port

The live database is `%LOCALAPPDATA%\loop\loop.db` with 30 tables:
`agent_profiles, audit_log, connector_accounts, connector_audit, conversations,
email_drafts, findings, image_generations, memory_items, messages,
operator_macros, operator_notifications, operator_profiles,
operator_recordings, operator_task_events, operator_tasks, operator_transfers,
providers, quarantine, remediations, scans, schedule_runs, schedule_tasks,
scheduled_jobs, settings, skills, tasks, tool_invocations, workflow_runs,
workflows`.

Key columns already used by `loop-storage`:
`conversations(id, title, agent, model, archived, updated_at)`,
`messages(id, conversation_id, role, content, model, created_at)`,
`providers(id, name, kind, default_model, enabled, is_local, last_status)`,
`settings(key, value)`.

`scripts/audit_db.py` prints this schema again at any time.

## 6. What the Rust port does today

| Crates | State | Proof |
|---|---|---|
| `loop-core` | done for now | `cargo test -p loop-core` |
| `loop-storage` | reads the live DB, writes new chats | 2 tests; `loop-rs doctor` on the real file |
| `loop-providers` | openai, anthropic, gemini; stream and non-stream; retry; key redaction; tool calls and tool results in all three formats | 15 tests against a local mock server |
| `loop-agent` | work loop with a judge, round budget, tool calling behind the approval gate | 6 tests, including a tool call and a denied tool |
| `loop-tools` | read, write, edit, list, mkdir, copy, move, delete, search, run a program; approval gate | 8 tests; ran `tool` commands by hand |
| `loop-download` | URL checks, redirect checks, size limit, quarantine, SHA-256 | 12 tests; one real download from example.com |
| `loop-security` | type from bytes, name against bytes, file end, headers, locked archives, text hints, ClamAV, YARA and Windows Defender engines, JSON report, verdict with exit code, quarantine with a manifest | 26 tests on synthetic files; real scans of a page, a text file and a fake program |
| `loop-verifier` | acceptance criteria checked with real evidence: file exists, text found, SHA-256 match, program exit code; paths stay in the root; commands ask first | 12 tests on a temp folder |
| `loop-tui` | chat screen: sessions, turns, input line, command palette, keys, streaming answer from one worker thread | 9 tests, drawn with the Ratatui test backend |
| `loop-gui` | egui/eframe desktop: 23 tabs for all screens; chat with slash commands, history, models, settings, security scan, files, theme, setup; saved rows for the other screens; streams answers from a worker thread | builds; `loop-gui` binary opens a window |
| `loop-cli` | `doctor`, `history`, `models`, `provider`, `chat` with slash commands, `ui`, `verify`, `agent run`, `tool`, `download`, `security`, `commands` | ran against a mock server and a temp folder |
| `loop-gui`, tools, connectors | not started | — |
| `loop-dive` | small always-on-top window reusing the GUI app | builds; `loop-dive` binary opens a window |

`loop-rs chat` streams the answer. Add `--save` to keep the chat in the
`conversations` and `messages` tables. The API key comes from `--api-key` or
the `LOOP_API_KEY` environment variable; it is never written to disk.

`loop-rs agent run` answers, then asks a judge model for `DONE` or
`CONTINUE: <what is left>`. It stops after `--rounds` (default 4) and exits
with code 2 when the work is not done.

The worker can use the tools: read, write, edit, list, mkdir, copy, move,
delete, search and run a program, inside `--root` (default: the current
folder). A sensitive tool asks on the terminal before it runs; `--yes`
approves every call, and `--no-tools` turns the tools off. A refused tool
comes back to the model as an error, so the model can see that it was stopped.

### Chat commands

The chat screen takes slash commands. `loop-rs commands` lists them with a
state: `ready` for a command the Rust CLI can run, `later` for one that still
works only in the Python app. The list has the same 43 names as
`cli/ui/commands.py`, so nothing is forgotten, and a command that is not ported
says so instead of doing nothing quietly.

Ready today: `/help`, `/model [name]`, `/new`, `/clear`, `/history [id]`,
`/status`, `/scan <path>`, `/run <program> [args]`, `/export [path]` and
`/exit` (also `/quit`). `/run` asks `y/n/a` before it starts a program, and a
refused run does not end the session. `/export` writes the turns to a Markdown
file.

`loop-rs tool` gives the same file and shell tools to a human. Every tool
stays inside `--root` (default: the current folder): a path that leaves it is
refused, before any approval question. A write, edit, move, delete or program
run asks for approval; without `--yes` it is denied. A program runs as
executable plus argument list, never as one shell string.

`loop-rs download <url> --dir <folder>` puts the file in quarantine with a
random name and prints its size, type and SHA-256. Only http and https are
allowed. A link to `localhost`, a loopback, private, link-local or cloud
metadata address is refused, and every redirect is checked again. The size
limit stops a runaway download, and a refused or cancelled download leaves no
file behind. Nothing scans the file yet, so the command says so.

Ready also: `/provider` (list, set active, and `test [name|id]` against the
provider's `/models` endpoint with its vault key; it saves `last_status`,
`last_error` and `last_checked`), `/agent`, `/connectors`, `/tasks` (list,
history, report, `pause|resume|stop <id>` on operator tasks, and
`pause|resume|delete|run <id>` on scheduled tasks), `/reports`,
`/notifications`, `/workflows` (library, show, run, runs),
`/workflow` (list, create, delete, show, run, runs, resume), `/plugins`, `/mcp` (list, add,
remove, enable, disable, test, tools), `/code` (analyze, plan, preview, apply, run, git), `/theme` (list, set, show), `/voice`
(status, on, off, voices, say, test), `/image` (config, history, and `<prompt> [--ratio W:H]` through Gemini/Imagen, OpenAI or Stability with the vault key `image:<provider>`), `/record` (start, pause, resume,
stop, add, save, list, show, script, instruction), `/macro` (list, show,
create, delete, run), `/schedule` (list, parse, pause, resume, delete, run, tick) and
`/computer` (status, permissions, on, off, stop, url, app, folder, screenshots,
applications, profiles, windows, open, screenshot, local, inspect, plan) and
`/plan` (new plan, show, approve, run). `/connectors` supports list, add, test, run,
remove and audit.

Also ready: `/stt <audio-file>`, `/mic [seconds] [--send]`, `/call <number>
[:: first message] --yes` and `/team <objective>`. Speech uses Gemini or
ElevenLabs with the key from the encrypted vault (`voice:gemini`,
`voice:elevenlabs`). `/mic` records the default microphone with `cpal` as mono
16-bit 16 kHz WAV (0.5 to 120 s) and `--send` passes the transcript to the
agent. `/team` runs the needed specialist roles through `loop-agent`, writes
the `operator_tasks`, `operator_task_events` and `operator_notifications` rows
and prints the report. No slash command is left `later`.

`/image <prompt> [--ratio W:H]` calls the configured image provider (Gemini /
Imagen, OpenAI, Stability or a custom OpenAI-compatible base URL) with the
vault key `image:<provider>`. Each image is saved as
`<data>/images/img-<unix>-<hex>.<ext>` and written to `image_generations`,
including an `error` row when the call fails. The provider call is not tested
against the live APIs in the migration checks.

`/mcp test <name>` and `/mcp tools <name>` open a real MCP JSON-RPC session
(stdio, streamable HTTP or SSE), call `tools/list`, save `last_status`,
`last_error` and `tool_count`, and hide secret header/env values in errors.
The HTTP path is tested against a local mock server; stdio and SSE are not
tested against a live MCP server yet.

`/code plan <root> :: <instruction>` sends the folder analysis to the active
provider and stores the JSON plan in the `code_plans` setting (the newest 20
plans are kept). The provider key comes from the vault (`provider:<id>`).
`/code preview <plan>` shows the planned file contents or a unified diff
against the current files. `/code apply <plan> --approve` copies every file
it changes to `<data>/backups/<time>-<plan>` first, then writes the files and
adds a `coding.apply` row to `audit_log`. `/code run <root> :: <cmd> --approve`
runs one shell command in the folder with credential-looking environment
variables removed, a 120 s limit, and a `coding.run` audit row. Unsafe paths
(rooted, drive-letter or `..`) are rejected before any file is touched.
`/code git <root>` runs `git status --short --branch`. The plan call is not
tested against a live provider in the migration checks.

`/workflow create <json>` validates the steps, saves the workflow and, for a
schedule trigger, creates or updates the matching `schedule_tasks` row.
`/workflow run <id> [--approve]` and `/workflow resume <run>` run the steps in
order and save the log, status, context and `next_index` in `workflow_runs`.
Supported steps: `agent` (through `loop-agent` and the active provider),
`scan` (the Rust security scan), `condition`, `approval`, `output`, `notify`
(an `operator_notifications` row), `wait`, `desktop` (through the same local
computer rules as `/computer open`: local computer use must be on, and the run
needs `--approve`) and `file_review` (read-only folder review ported from
`file_review.py`: duplicates, large files, categories, project checks and an
`audit_log` row; the folder must be inside the authorized directories -
the data folder's `uploads`, `tmp`, `quarantine`, `reports` folders or the
saved `allowed_dirs` list). A run that stops at an approval step gets status
`awaiting_approval`, and `/workflow resume <run>` continues from the next step.
A `connector` step needs `--approve`, an `account_id` and an `action`. It runs
the connector actions ported to Rust: `local-fs` (`list_files`, inside the
authorized directories), `custom-api` (`ping`, `request`), `ollama`
(`list_models`, `chat`), `openai-compatible` (`list_models`, `chat`), `slack`
(`list_channels`, `post_message`, `files_upload`), `discord`
(`list_text_channels`, `send_message`, `files_upload`), `notion` (`query_db`,
`create_page`, `update_page`), `github` (`get_user`, `list_repos`,
`list_issues`, `create_issue`), `linear` (`list_issues`, `create_issue`),
`jira` (`search_issues`, `get_issue`, `create_issue`), `telegram`
(`get_me`, `get_updates`, `send_message`), `google-drive` (`list_files`,
`download_file`, `upload_copy`), `gmail` (`list_messages`, `get_message`,
`send_message`), `google-calendar` (`list_events`, `create_event`),
`google-sheets` (`get_values`, `append_row`), `onedrive` (`list_files`,
`get_file`, `upload_file`), `outlook` (`list_messages`, `get_message`,
`send_message`), `microsoft-calendar` (`list_events`, `create_event`) and
`teams` (`list_chats`, `send_chat_message`). A write action needs approval.
Each successful action writes a `connector_audit` row, and the secret is
hidden from error text. The OAuth connectors read access tokens from the
vault (`<connector>:<id>:tokens`) and refresh an expired token with the saved
refresh token (`<connector>:<id>:tokens` holds the new token JSON). Google
needs `client_id` in the account config and its client secret in the vault;
Microsoft uses the account config `client_id` or `LOOP_MICROSOFT_CLIENT_ID`
and `LOOP_MICROSOFT_CLIENT_SECRET` when no config or secret is set. Workflow
`browser` steps and macro browser steps run through the Rust browser runtime.
The actions and token refresh were tested against local mock servers; they
were not tested against live vendor APIs.

`/connectors` lists the accounts and MCP servers, and also supports
`add <connector> <name> [config-json]`, `test <account>`, `run <account>
<action> [params-json] [--approve]`, `remove <account>` and `audit [account]`.
`add` stores an `api_key`, `token` or `client_secret` field from the JSON
config in the encrypted vault (`<connector>:<id>:secret`), not in the DB; the
Rust vault writer uses the same Fernet file as the Python app and needs an
existing vault master key. `test` saves `status` and `last_error` on the
account. The connector calls and token refresh were tested against local mock
servers, and the account test against `local-fs`; they were not tested
against live vendor APIs. The OAuth account tests call the token helper and
the vendor API, so they were not checked live either.

Parts that still say "not ported" in the Rust CLI:
- The browser runtime and desktop actions (`switch_window`, `focus_window`,
  `desktop_click`, `desktop_type`, `desktop_press`, `desktop_scroll`,
  `save_document`, `uia_invoke`, `uia_set_value`, `desktop_screenshot`) are
  ported (see below).
- `/schedule` parses requests with the same rules as `nl.py` and computes the
  next run time in the named timezone. `/schedule run` and `/schedule tick`
  run `reminder` tasks, `report` tasks (a summary of the saved scan, finding,
  quarantine and remediation rows), `scan` tasks (the Rust security checks on
  every file under `params.path`, saved as a new scan row with `loop-rust`
  findings), `workflow` tasks (through `/workflow run` with approval) and
  `agent` tasks (through `loop-agent` on the named agent profile and the
  active provider, with the turn saved as a conversation). The agent task
  call is not tested against a live provider in the migration checks. The
  background scheduler loop runs in Rust through `loop-rs scheduler`: it runs
  the enabled, approved, unpaused tasks whose `next_run` has come, every 15 s
  (or with `--interval`), or once with `--once`. Like Python, it saves a
  `schedule_runs` row, retries a failed task while `retry_count < retries`
  with `retry_delay_s`, moves `next_run` for scheduled runs, disables a `once`
  task that succeeded, and writes an `audit_log` row with `manual: false`.
  `/schedule run` is a manual run: it does not move `next_run`. The loop was
  tested in the migration checks only by calling `run_due` in tests, not as a
  long-running process.
- Browser runtime (`crates/loop-cli/src/browser.rs`): `/computer run`,
  workflow `browser` steps, macro `browser` steps and `/record replay` start
  an installed Chrome or Edge in a temporary profile over the DevTools
  protocol (`tokio-tungstenite`). Actions: navigate, search, click, type,
  press, scroll, wait, screenshot (saved to the data folder's `reports` folder),
  verify, `fill_form`, browser `open_app`, and `desktop_screenshot` (saved to
  `reports`). Desktop actions run through `crates/loop-cli/src/desktop.rs`:
  `switch_window`/`focus_window`, `desktop_click` (`target` or `value` has
  `x, y`; "double" in the description clicks twice), `desktop_type`,
  `desktop_press`, `desktop_scroll`, `save_document` (opens Save As, types the
  path under `reports` for relative paths, and reports whether the file
  exists), `uia_invoke` and `uia_set_value` (Windows UI Automation). On
  Windows this uses PowerShell Win32 `user32` calls and UI Automation, like
  `backend/computer/desktop.py`; on Linux it uses `xdotool` and needs
  `xdotool` installed. `fill_form` fills visible form fields from the saved
  `user_profile` setting with the same field matching as
  `backend/computer/profile.py`; it stops the run for manual review and never
  submits the form. It needs computer-use enabled; sensitive actions need
  approval; navigation allows only public http(s) targets. Set
  `LOOP_COMPUTER_HEADLESS=1` to hide the window and `LOOP_BROWSER_CHROME` to
  pick a browser executable. Macro `browser` steps interpolate variables in
  their actions. This was tested with a local page and headless Chrome
  (navigate, type, click navigation, wait, scroll, screenshot, verify,
  `fill_form`); live websites, `desktop_screenshot`, the visible-window mode
  and a real browser `select` field were not checked. For desktop actions,
  key mapping, coordinate parsing, scroll parsing and the active-window query
  on a real Windows session were checked; input injection (`desktop_click`,
  `desktop_type`, `desktop_press`, `desktop_scroll`), UI Automation,
  `save_document` and the Linux `xdotool` path were not checked live.
- `/computer` reads and writes the shared `computer_permissions` setting,
  the saved profiles in `operator_profiles` and the shared `operator_context`
  setting. It lists visible windows, opens an approved URL or allowlisted app,
  and saves a screenshot (with consent) to the data folder's `screenshots`.
  `/computer plan <instruction>` builds the same browser actions as
  `PlaywrightAdapter.plan`: navigation, search, app open, desktop document
  creation, form fill, click/type/press, wait, scroll and a final screenshot.
  `/computer run` runs the plan through the browser runtime.
- `/macro run` runs `notify`, `output`, `wait`, `approval`, `condition`,
  `loop`, `open` and `browser` steps. An `open` step uses the same local
  computer rules as `/computer open` (local computer use must be on, and the
  run needs `--approve`). A `browser` step uses the browser runtime.
- `/record save` writes a workflow row with a `browser` step, and
  `/record replay` replays recorded browser actions through the browser
  runtime (redacted input is refused with approval).
- `/plan <objective>` builds the plan with the same deterministic rules as
  `planner.py` and writes the `operator_tasks`, `operator_task_events` and
  `operator_notifications` rows. `/plan show` and `/plan approve` mark steps
  approved and move the task to `PENDING`. `/plan run <task-id> [--approve]` runs
  the plan steps in the Rust CLI. This
  is a Rust-only addition: Python `/plan approve` stops at `PENDING` and has no
  plan executor. A step that needs approval stops the run before it starts
  unless `--approve` is given, which marks every step approved first.
  `computer_execute` steps run the browser/desktop plan built from the
  objective through the browser runtime (the result is reused by later
  `computer_execute` steps), `operator_report` steps summarize the outputs so
  far, and other steps go to the `assistant` agent profile through `loop-agent`.
  The run updates `current_step` and the step status, writes a checkpoint after
  each step, marks the task `COMPLETED` or `FAILED` with the result, and writes
  an `operator_notifications` row on success. The step state, approval gate and
  report step were tested with a temporary database; a live browser step and a
  live agent step were not tested.

### GUI screens

`loop-gui` has all 23 screens from the web app as tabs: Chat, History, Agents,
Manager, Files, Security, Connectors, Models, Email, Computer, Operator,
Scheduler, Voice, Coding, Images, Icons, Workflows, Automation, Tasks, Theme,
Settings, Setup and Skills.

- Living screens: Chat (with slash commands and saved turns), History (open,
  rename, delete, search by title or text), Models (switch active model),
  Settings (read and write settings), Security (real scan of one file), Files
  (browse a folder and start a scan), Theme (save the active theme) and Setup
  (app, database, engines and row counts).
- Data screens: Agents, Manager, Connectors, Email, Computer, Operator,
  Scheduler, Voice, Coding, Images, Icons, Workflows, Automation, Tasks and
  Skills read and show the saved rows from the real database. They show a clear
  line when the backend for that screen is not ported to Rust yet.

The compact window (Loop-Dive) uses the chat screen only.

### Security scan

`loop-rs security scan-file <path>` reads one file and says what it is.
`loop-rs security scan-url <url>` fetches the link into quarantine first, then
scans the file there. Add `--json` for the full report. The exit code tells a
script the answer: 0 for no finding, 2 for suspicious, 3 for malware, 4 for a
cut off or locked file, 5 for an unknown type, 1 for a failed scan.

The scan looks at structure: the type from the first bytes, the name against
those bytes, the end of the file, program headers, locked archives, and text
hints such as an encoded PowerShell line. A text hint is a hint, not proof.

The scan also runs the malware engines. `loop-rs security status` shows which
engines are ready, and why the others are not.

- ClamAV: `clamscan` on the PATH, or `LOOP_CLAMAV` to name the program.
- YARA: `yara`/`yara64.exe` on the PATH or `LOOP_YARA`, plus a rules file in
  `LOOP_YARA_RULES`. Without rules the engine fails; it does not say clean.
- Windows Defender: `MpCmdRun.exe` in the usual Windows folder, or
  `LOOP_MPCMDRUN`. The scan runs with `-DisableRemediation`, so Defender never
  changes the file. Defender exits with code 2 both for a detection and for a
  failed scan, so the adapter needs a threat name, or a line that says the scan
  found threats, before it reports a hit. Otherwise the engine is listed as
  not run.

An engine hit gives `MALICIOUS_DETECTED` and a `CRITICAL` finding with the
signature name.

On this machine Windows Defender is found, but its scan stops with
`0x80508023`. The report then says that the engine did not run, and the
verdict stays `SUSPICIOUS` or `PARTIALLY_SCANNED`. No engine result is made up.

A report never says that a file is safe unless an engine really ran and found
nothing. Without an engine the verdict is `PARTIALLY_SCANNED`, and the report
lists the engines that did not run. `NO_DETECTIONS` is reserved for a clean
result from an engine. An engine that fails makes the verdict no better.

### Verification

`loop-rs verify <criteria.json>` reads a JSON list of acceptance criteria and
checks each one against the workspace. A criterion passes only when a check
ran and saw the expected result, and the check writes what it saw into
`actual` and `evidence`. Three methods work today:

- `file <path>` — the file is there.
- `text <path> contains <text>` — the file holds that text.
- `hash <path> is <sha256>` — the file has that hash.
- `command <program> [args]` — the program exits 0. It runs in the root, with
  no stdin, a 120 s limit and its output saved as evidence. A person approves
  each program first: the CLI asks `y/N`, and `--yes` approves every one.
  Without an approver the criterion is `BLOCKED`, and it never runs.

Any other method is `BLOCKED` with a reason: it is not checked, so it never
counts as passed. A path that goes up a folder, or points
outside the root, is blocked before anything is read. Exit code 0 means every
criterion passed, 2 means a check failed, 3 means a criterion could not be
checked.

### Chat screen

`loop-rs ui` opens the chat screen. It shows the saved sessions in a sidebar,
the turns of the newest session, an input line and a status line. Type `/` to
open the command palette, `Tab` to complete a command, `Up`/`Down` to move,
`Esc` to clear or quit.

The screen reads the sessions from the database and sends the input line to
the saved provider. One worker thread owns the chat with the model, so a slow
answer does not freeze the screen: the answer arrives in steps and the status
line shows `answering` until it is complete. Without a provider the screen
says that no model is connected, and Enter sends nothing.

The screen was drawn in tests with the Ratatui test backend, and the answer
steps were tested with a channel. It was not yet opened in a real terminal
window: this machine gave `winpty` no console size, so the interactive run is
still unproven.

### Quarantine

`loop-rs security remediate <path>` scans the file, then moves it into the
quarantine folder. It refuses a file that the scan found nothing wrong with,
unless `--force` is given. The bytes do not change, the new name ends with
`.quarantine` so the file cannot run by accident, and one line is added to
`manifest.jsonl`: the original path, size, SHA-256, verdict, reason and time.
`loop-rs security quarantine` prints that list. A file that is already in the
quarantine folder is refused.

## 7. Next actions

1. Open the chat screen in a real terminal, and fix what that run shows.
2. Wire the GUI data screens that still say "not ported" to the CLI backends
   that now exist (operator, scheduler, workflows, coding, voice, images,
   computer, connectors).
3. Run `/plan run` on a real plan with a browser step and an agent step, and
   fix what that run shows.

The Python backend stays the running product until the Rust CLI and GUI pass
parity tests. Decommissioning is the last step, not the first.

