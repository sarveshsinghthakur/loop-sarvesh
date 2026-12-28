# LOOP — Architecture

LOOP is a local-first AI agent platform. Everything is built around one
principle: **the CLI, the GUI, and the agent share a single service layer.**
There is no second implementation of scanning, remediation, or connector logic.

```
             +--------------------------------------------------+
             |  GUI (Next.js static export)  |  CLI (Typer)      |
             +-------------------+-----------+-------------------+
                                 |  HTTP + WS (token auth)
             +-------------------v-------------------------------+
             |  FastAPI app  (backend/api/app.py)                |
             |  routers: chat, security, remediation, quarantine |
             |           files, connectors, email, computer,     |
             |           scheduler, tasks, settings, history,    |
             |           providers, models, agents               |
             +-------------------+-------------------------------+
                                 |
             +-------------------v-------------------------------+
             |  Service container (backend/services/container.py)|
             |  get_services() -> single source of truth         |
             +--+--------+--------+--------+--------+--------+-----+
                |        |        |        |        |        |
           Provider   ScanEngine  Remediation  Quarantine  Connector
           Manager       |       Engine        Manager     Manager
                |        |          |            |            |
           adapters   scanners   proposals     store       google/local-fs
                |        |          |            |            |
             +--v--------v----------v------------v------------v----+
             |  SQLAlchemy (SQLite default / PostgreSQL optional)    |
             |  + Fernet SecretVault (keyring / key file)            |
             |  + EventBus (in-process pub/sub -> WebSocket)         |
             +-------------------------------------------------------+
```

## Layers

### `backend/core` — foundation
| Module | Responsibility |
|--------|----------------|
| `config.py` | `Settings` loaded from `LOOP_*` env vars. Data dir holds DB, uploads, quarantine, reports, logs. |
| `logging.py` | Structured logging with a redaction filter so API keys/tokens never reach log files. |
| `secrets.py` | `SecretVault` — Fernet-encrypted KV store. Master key from OS keyring, else an ACL/0600 key file. |
| `paths.py` | Allowlist guard: `resolve_safe_path`, `iter_files`, size checks. Every FS access goes through it. |
| `events.py` | `EventBus` for live task/scan progress to WebSocket subscribers. |
| `errors.py` | Domain errors: `ApprovalRequired`, `NotConfigured`, `PathAccessError`, `LoopError`. |

### `backend/database`
SQLAlchemy models (`providers`, `scans`, `findings`, `remediation_records`,
`quarantine_items`, `connector_accounts`, `conversations`, `messages`,
`tool_invocations`, `email_drafts`, `scheduled_jobs`, `tasks`, `settings`,
`audit_log`, `file_permissions`) on a sync engine. Tables are created at
startup (`create_all`) for fresh SQLite databases. Alembic is configured
(`alembic.ini`, `migrations/env.py`) with a real initial revision
(`versions/*_initial_schema.py`); `alembic upgrade head` and `downgrade base`
are covered by `backend/tests/test_migrations.py`. Run migrations from
`backend/` with the virtualenv Python, or pass `-x db_url=...` to override the
database URL.

### `backend/providers`
A provider is stored as non-secret config in the DB plus a **secret reference**
in the vault (`provider:<id>:api_key`). Adapters translate to three wire
formats:
- **OpenAI** — OpenAI, OpenRouter, Groq, Together, Fireworks, DeepSeek,
  Mistral, Ollama, custom OpenAI-compatible.
- **Anthropic** — Messages API with system separated.
- **Gemini** — `generateContent`, including its own SSE chunk parser.

`ProviderManager` handles CRUD, secret vaulting, connection tests, model
discovery, streaming (`stream_chat`), and per-task model assignments
(`chat`, `security_analysis`, `email`, `planning`).

### `backend/scanner`
The scan engine orchestrates layers and records findings with an honest
`detection_status`:
- `confirmed` — a signature match from a real engine (ClamAV, YARA).
- `vulnerability` — SAST/dependency findings (Bandit, Semgrep, pip-audit, npm audit).
- `suspicious` — built-in heuristics (secrets, obfuscation, dangerous calls, double extensions, risky config, archive issues).
- `info` — informational file-type notes.

Each scanner reports availability; missing engines are surfaced as
`scanners_unavailable` in the scan stats — never silently skipped or faked.
External adapters (ClamAV, YARA, Bandit, Semgrep, pip-audit, npm audit) are
only registered when `LOOP_EXTERNAL_SCANNERS=true` (default). Tools are
resolved through `backend/scanner/tools_resolve.py` (checks `PATH` and pip
user-script directories), receive long-path-resolved file paths, and fall back
to stdin/data input where a tool rejects 8.3 short paths. `pip-audit` rows are
deduplicated per `(package, vuln id)`; Semgrep is invoked via `pysemgrep` when
present. Long scans run through the `JobManager` and publish `scan.progress` /
`scan.done` events.

### `backend/remediation`
For each finding that is `auto_remediable`, the engine computes a **line-level
edit** (replace a secret with `***REMOVED-BY-LOOP***`, drop a dangerous line),
groups edits per file into one `Proposal` with a real unified diff, writes a
sanitized copy to a separate output directory, and optionally re-scans the
output to verify. The original is never modified. Binaries and archives return
`not_possible` with a reason.

### `backend/security/quarantine.py`
Quarantine copies a file into a protected store and records its hash. Restore
never overwrites an existing file. An explicit `move_original=True` deletes the
source **only after** the stored copy's hash matches.

### `backend/agents`
- `registry.py` — `ToolRegistry`: every tool declares permissions, timeout,
  approval requirement, and whether it modifies external data. `execute()`
  checks permissions, then the approval gate, then runs with a timeout.
- `engine.py` — `AgentEngine`: a bounded (max 6 steps) OpenAI-style tool-call
  loop. Streaming requests aggregate tool-call deltas into complete calls.
  Tools execute only through the registry. Approval-gated tools return an
  `awaiting_approval` result with a `proposal`; replaying the approval (exact
  tool + args key) grants that tool's declared permissions for that single
  invocation. Conversations and messages are persisted.

Built-in tools: `scan_file`, `list_scans`, `get_scan`, `security_dashboard`,
`list_scanners`, `quarantine_file` (approval, `filesystem.write`),
`list_providers`, `list_connectors`, `list_tasks`, `propose_remediation`,
`apply_remediation` (approval), `list_quarantine`, `list_email_drafts`,
`create_email_draft`, `send_email_draft` (approval), `computer_plan`,
`computer_execute` (approval), `memory_store`, `memory_search`.

### `backend/connectors`
A registry of connector specs with a common action interface. Registered:
- `google-drive` — real OAuth 2.0 installed-app loopback flow + Drive REST.
- `gmail` — same OAuth client, Gmail REST (list/get/send).
- `local-fs` — no OAuth; operates on allowlisted local paths.

Credentials (`client_secret`) and OAuth tokens are stored in the vault keyed
by `{connector_id}:{account_id}:…`. Every executed action is written to
`audit_log`. Upload/send actions raise `ApprovalRequired` until approved.

### `backend/email`
`EmailService` persists drafts (`email_drafts`), can draft with the LLM, and
sends only when explicitly approved. Reading/summarizing uses the connected
Gmail account.

### `backend/computer`
`ComputerAdapter` base plus `PlaywrightAdapter` (headless Chromium). Disabled
by default; `enable()` requires and stores an allowlist; pre-flight validation
checks enabled/emergency-stop/allowlist for every action **before** the browser
is launched; sensitive action types require `approved=True`. `available()`
checks both the `playwright` package and an installed Chromium build. Supported
action types: `navigate`, `click`, `type`, `press`, `scroll`, `wait`,
`screenshot`. The planner is a deterministic regex parser for simple
instructions (URL, `click "sel"`, `type "txt" into "sel"`, `press "Key"`,
`scroll down N`, `wait N`, `screenshot`) — not an LLM vision planner. Every
action is audited.

### `backend/automation`
`JobManager` runs background work with status/progress persisted in `tasks`.
`Scheduler` supports `interval`, `daily`, `weekly` schedules for `scan` and
`report` jobs. It is **opt-in**: `scheduler_enabled=False` by default.

## Data flow: a scan

1. GUI/CLI calls `POST /api/security/scans` (or `ScanEngine.create_scan`).
2. Engine resolves the path through `resolve_safe_path` — rejected if outside
   the allowlist.
3. Files are enumerated with `iter_files` (escaping symlinks skipped).
4. Each file goes through the heuristics + available external engines; the file
   content is treated strictly as data.
5. `scan.progress` events stream over the WebSocket; findings are persisted.
6. `scan.done` carries stats and `by_severity`.

## Data flow: an agent turn

```
user message
   -> AgentEngine.run()
      -> provider.stream_chat(messages, tools)
         -> tokens (on_token) and/or tool_calls
      -> for each tool_call:
           ToolRegistry.execute(name, args, granted, approved)
           -> read-only: runs
           -> gated: returns awaiting_approval (proposal) — nothing runs
      -> append tool result message, loop (<= 6 steps)
   -> final assistant message persisted, returned or streamed as SSE
```

## Frontend

Next.js (App Router) + React + Tailwind, built as a **static export** into
`frontend/out`, which the FastAPI app serves at `/`. In development, `npm run
dev` runs on `:3000` and rewrites `/api/*` to the local service; the WebSocket
connects directly to `:8765` with the token. The token comes from
`/api/bootstrap` and is held in memory only.

Pages: `/` chat, `/history`, `/agents`, `/security`, `/files`, `/connectors`,
`/models`, `/email`, `/computer`, `/automation`, `/tasks`, `/settings`.

## Process model

Single process by default:
- The API server runs on `127.0.0.1:8765`.
- Background jobs run in a worker thread pool inside the same process.
- The scheduler (if enabled) is an asyncio task in the API process.
- The CLI opens the same data directory directly (no server required) for
  `scan`, `remediate`, `files`, `models`, `chat list`, `status`.

Because the CLI and a running server may both touch SQLite, writes are short
and transactional; for heavier multi-user use, point `LOOP_DATABASE_URL` at
PostgreSQL.
