# LOOP — Local API Reference

Base URL: `http://127.0.0.1:8765`. Interactive docs: `/api/docs`
(OpenAPI JSON at `/api/openapi.json`).

## Authentication

Every route under `/api/*` except `/api/health`, `/api/ready`, `/api/bootstrap`, and the
Google OAuth browser callback (`/api/connectors/google/callback`) requires the
per-install token:

```
X-LOOP-Token: <token>          (or  Authorization: Bearer <token>)
```

The OAuth callback is reached by Google's browser redirect, which cannot carry
a custom header; it is protected instead by the single-use, unguessable `state`
issued by the token-guarded `/google/auth-url` endpoint.

The token is generated on first run and stored in `<data_dir>/.api_token`
(also returned by `GET /api/bootstrap`, which is loopback-only). An empty
token fails closed: requests get `503`. Missing/wrong tokens get `401`.
The WebSocket `/ws?token=<token>` closes with code `4401` when invalid.

The GUI keeps the token in memory only and sends it on every request.

## Errors

| Status | Meaning |
|--------|---------|
| 400 | Invalid request / validation error |
| 401 | Missing or wrong token |
| 403 | Permission denied (e.g. path outside allowlist, tool permission) |
| 404 | Not found |
| 409 | Not configured (e.g. Gmail not connected, provider missing) / conflict |
| 422 | Request body validation failure |
| 502 / 503 | Upstream provider error / unavailable; service not ready (no token) |
| 504 | Tool timeout |

Error body: `{"detail": "..."}` (FastAPI) or `{"error": "<code>", "detail": "..."}` (`LoopError` handler).
All responses include standard security headers (`X-Content-Type-Options: nosniff`,
`X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cross-Origin-Resource-Policy: same-origin`).
`202` is returned when an action requires approval (body is the reason string).

---

## System

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/health` | Liveness (`{status, version}`). No auth. |
| GET | `/api/ready` | Readiness check (database `SELECT 1`, scheduler state). Returns `200` or `503`. No auth. |
| GET | `/api/bootstrap` | Returns `{token, version}` to loopback clients only (`403` otherwise). No auth. |
| GET | `/api/agents` | Agent persona list. |
| GET | `/api/agents/tools` | Registered tools with permissions/approval flags. |
| GET | `/api/settings` | Runtime flags, allowlist, data dir. |
| PATCH | `/api/settings` | Update `max_file_size_mb`, `local_only`, `cloud_content_consent`, `autonomous_mode`, `scheduler_enabled`. Persisted. |
| GET | `/api/settings/logs?limit=200` | Tail of `loop.log` (secrets redacted). |
| GET | `/api/settings/secrets` | Names of vault entries only — never values. |

## Storage

LOOP saves data in a local SQLite file by default. You can use a Neon or other
PostgreSQL database instead. The choice is stored in
`<data_dir>/database.json`; `LOOP_DATABASE_URL` overrides it. A change applies
after a restart.

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/storage` | `{active, source, stored, local, fresh_install, needs_choice, counts, restart_required}`. `source` is `env`, `file` or `default`. |
| POST | `/api/storage/test` | Body `{url}` → `{ok, error, version, latency_ms}`. Runs a real query. |
| POST | `/api/storage/apply` | Body `{url, copy_local}`. Tests the URL, creates the schema, copies rows only into an empty database, then saves the choice. `400` when the test or copy fails. |
| POST | `/api/storage/local` | Remove the saved URL and use the local file again. |

Passwords are never returned: `active.url` is rendered with `hide_password=True`.

## Providers

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/providers` | List providers (no keys; `has_key` bool). |
| POST | `/api/providers` | Create a provider. `api_key` is vaulted, never stored in DB. |
| GET | `/api/providers/{id}` | Get one. |
| PATCH | `/api/providers/{id}` | Update config; send `api_key` to rotate. |
| DELETE | `/api/providers/{id}` | Remove provider + vault entry. |
| POST | `/api/providers/{id}/test` | Test connectivity; returns `{ok, models, error}`. |
| GET | `/api/providers/{id}/models` | Discover models from the provider. |
| GET | `/api/providers/catalog/all` | Built-in catalog (kinds + models). |
| GET | `/api/models/assignments` | Task→model assignments. |
| POST | `/api/models/assignments` | Set a task assignment. |

Provider body (`ProviderCreate`): `name`, `kind`, `base_url`, `auth_method`,
`api_format`, `default_model`, `api_key`, `is_local`, `enabled`, `headers`,
`timeout_s`, `temperature`, `max_tokens`, `fallback_model`.

`kind` values: `openai`, `anthropic`, `gemini`, `openrouter`, `groq`,
`together`, `fireworks`, `deepseek`, `mistral`, `ollama`, `openai_compatible`.

## Chat / Agent

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/chat/conversations` | List conversations. |
| GET | `/api/chat/conversations/{id}` | Conversation with messages. |
| PATCH | `/api/chat/conversations/{id}` | Rename / change agent. |
| DELETE | `/api/chat/conversations/{id}` | Delete conversation. |
| POST | `/api/chat/conversations/{id}/branch` | Copy a chat (or the first N messages) into a new chat. Body: `{keep?: number, title?: string}`. |
| POST | `/api/chat/conversations/{id}/trim` | Delete stored messages from position `keep` on. Body: `{keep: number}`. Used by regenerate and edit. |
| POST | `/api/chat/run` | Run one agent turn (non-streaming). |
| POST | `/api/chat/stream` | Run one agent turn as SSE. |
| POST | `/api/chat` | Alias of `/api/chat/run`. |

`RunRequest`: `message`, `conversation_id?`, `agent?`, `provider_id?`,
`model?`, `approvals?` (list of `{tool, args}`), `resume?` bool.

`/api/chat/run` returns:

```json
{
  "conversation_id": "...",
  "status": "done | awaiting_approval | error",
  "content": "assistant text",
  "proposal": [{"tool": "...", "args": {}, "description": "...", "modifies_external": true}],
  "model": "...",
  "created": true
}
```

`/api/chat/stream` emits SSE `data:` frames:

| Event | Shape |
|-------|-------|
| token | `{"token": "..."}` |
| tool | `{"tool": "scan_file", "args": {...}, "phase": "start" \| "done", "result_ok": true}` |
| done | `{"done": true, "result": <same as /run>}` |

To approve a proposal: `POST /api/chat/run` with
`{"conversation_id": "...", "message": "...", "approvals": [{"tool": "...", "args": {...}}], "resume": true}`.

## Security scanner

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/security/scanners` | Scanners and availability (`available`, `reason`, `version`). |
| GET | `/api/security/scans?limit=50` | Recent scans. |
| POST | `/api/security/scans` | Start a scan. Body `{path, recursive}`. Returns `{scan_id, task_id?}`. |
| GET | `/api/security/scans/{id}` | Scan with findings + stats. |
| GET | `/api/security/dashboard` | Aggregate stats. |

Finding shape: `id`, `scan_id`, `file_path`, `file_name`, `scanner`,
`threat_category`, `severity` (Critical/High/Medium/Low/Informational),
`detection_status` (`confirmed`/`vulnerability`/`suspicious`/`info`),
`confidence`, `title`, `description`, `evidence` (with masked snippets),
`auto_remediable`, `line`.

## Remediation

| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/remediation/propose` | Body `{finding, output_dir}` or `{findings, output_dir}`. Returns a proposal with `automatable`, `patch` (unified diff), `reason`. |
| POST | `/api/remediation/apply` | Body `{proposal, scan_id?, verify?}`. Writes sanitized copy; option to re-scan. Returns `{status, output_path, verification}`. |
| GET | `/api/remediation/records` | History of applied remediations. |

Originals are never modified; `output_dir` is auto-authorized for that write.

## Quarantine

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/quarantine` | List quarantined items. |
| POST | `/api/quarantine` | Body `{path, reason, move_original?}`. Copies first; deletes source only after hash verification. |
| POST | `/api/quarantine/{id}/restore` | Restore to original path; never overwrites. |
| DELETE | `/api/quarantine/{id}` | Delete a quarantined copy. |

## Files

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/files/allowed-dirs` | List authorized directories. |
| POST | `/api/files/allowed-dirs` | Body `{path}` — authorize an existing directory. |
| DELETE | `/api/files/allowed-dirs?path=...` | Revoke authorization. |
| GET | `/api/files/list?path=...` | List directory contents (allowlisted). |
| POST | `/api/files/upload` | Multipart upload into the managed uploads dir. |
| POST | `/api/files/upload-batch` | Multiple files. |

## Connectors

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/connectors/specs` | Connector catalog with actions and `setup_help`. |
| GET | `/api/connectors/accounts` | Configured accounts (no secrets; `has_secret`). |
| POST | `/api/connectors/accounts` | Create account (secrets vaulted). |
| PATCH | `/api/connectors/accounts/{id}` | Update config/credentials. |
| DELETE | `/api/connectors/accounts/{id}` | Remove account + vault entries. |
| POST | `/api/connectors/accounts/{id}/test` | Test connection. |
| POST | `/api/connectors/accounts/{id}/execute` | Body `{action, params, approved?}`. Returns `202` if approval required. |
| GET | `/api/connectors/audit` | Connector action audit log. |
| POST | `/api/connectors/google/auth-url` | Body `{account_id, return_to?}` → `{url}` to start OAuth. Requires the token. `return_to` must be a loopback dev origin (`http://localhost:3000` etc.) or it is ignored. |
| GET | `/api/connectors/google/callback?code=&state=` | **Public** (Google's browser redirect carries no token header); protected by the single-use `state`. Exchanges the code, stores tokens, then 303-redirects to the originating page with `?oauth=ok` (or `?oauth=error&message=`). Pass `format=json` for a JSON payload `{ok, account_id, status}`. |

Google actions: Drive `list_files`, `download_file`, `upload_file`;
Gmail `list_messages`, `get_message`, `send_message`. `upload_file` and
`send_message` require approval.

### Composio apps

One browser sign-in opens the Composio MCP session. Every app (Gmail, Drive,
Slack, GitHub…) is connected separately inside Composio; these routes report
that real state and start the link for one app.

| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/mcp/composio/connect` | Sign in to Composio. Returns `{status, authorize_url, server, apps?}`; `apps` lists the real per-app state once connected. |
| GET | `/api/mcp/composio/apps` | `{signed_in, server, apps, error}`. Each app has `toolkit`, `label`, `status` (`connected`/`pending`/`failed`/`unknown`), `accounts` and `icon`. |
| POST | `/api/mcp/composio/apps/{toolkit}/connect` | Start (or restart) the browser sign-in for one app. Returns `{ok, status, redirect_url, error, app}`. Toolkit slugs: `gmail`, `google_drive`, `google_calendar`, `google_sheets`, `slack`, `github`, `notion`, `linear`, `jira`, `outlook`. |

## Email agent

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/email/messages?query=&max_results=25` | Gmail search. `409` if not connected. |
| GET | `/api/email/messages/{id}` | Full message. |
| GET | `/api/email/messages/{id}/summary` | LLM summary. |
| POST | `/api/email/drafts` | Body `{to, subject, body, cc?}`. Creates a draft only. |
| POST | `/api/email/drafts/llm` | Body `{instruction}`. LLM drafts To/Subject/Body → saved as a draft. |
| GET | `/api/email/drafts` | List drafts. |
| GET | `/api/email/drafts/{id}` | Get draft. |
| POST | `/api/email/drafts/{id}/send` | Sends **only** on explicit call (approved). `202`/`409` as applicable. |
| DELETE | `/api/email/drafts/{id}` | Delete a draft. |

## Computer use

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/computer/status` | `{enabled, emergency_stop, allowlist, available, reason, adapter}`. |
| POST | `/api/computer/enable` | Body `{allowlist: [...]}` (non-empty; `400` otherwise). Also saves `enabled` + `urls` to the shared computer permissions. |
| POST | `/api/computer/disable` | Disable. |
| POST | `/api/computer/emergency-stop` | Halt immediately until re-enabled. |
| POST | `/api/computer/plan` | Body `{instruction}` → `{actions: [...]}` (does **not** execute). Deterministic parser: URL → `navigate`, `click "<sel>"`, `type "<text>" into "<sel>"`, `press "<key>"`, `scroll down|up <n>`, `wait <n>`, `screenshot`. |
| POST | `/api/computer/execute` | Body `{actions, approved}`. Returns `{results, ok}`. `202` if a sensitive action needs approval; `409` if Playwright/Chromium missing or disabled; `400` for a disallowed URL. |
| GET | `/api/computer/activity` | `{activity, available, reason, enabled, emergency_stop, allowlist}`. |

Allowlist entries: a bare host (`example.com`) matches that host and its
subdomains; an `http(s)://` prefix matches URLs on a path boundary
(`https://example.com/docs` matches `/docs/x` but not `/docs-evil`).

The agent exposes the same capability as tools: `computer_plan` and
`computer_execute` (approval-gated). Other new agent tools:
`propose_remediation`, `apply_remediation` (approval-gated),
`list_quarantine`, `list_email_drafts`, `create_email_draft`,
`send_email_draft` (approval-gated), `memory_store`, `memory_search`.

## Automation & tasks

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/scheduler` | List scheduled jobs. |
| POST | `/api/scheduler` | Body `{name, kind, schedule, params, enabled?}`. `kind`: `scan` \| `report`. |
| PATCH | `/api/scheduler/{id}?enabled=true` | Enable/disable a job. |
| DELETE | `/api/scheduler/{id}` | Delete a job. |
| GET | `/api/tasks?limit=50` | Background tasks (progress, status). |
| GET | `/api/tasks/{id}` | One task. |

Schedule objects: `{"type":"interval","minutes":60}`,
`{"type":"daily","hour":9,"minute":0}`,
`{"type":"weekly","weekday":0,"hour":9,"minute":0}` (UTC).

## History

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/history/audit?limit=100` | Audit log entries. |
| GET | `/api/history/tool-invocations?limit=100` | Tool invocations with args/results. |

## WebSocket

`ws://127.0.0.1:8765/ws?token=<token>` pushes JSON events:

```json
{"type": "scan.progress", "ts": 1700000000.0, "data": {"scan_id": "...", "progress": 0.5, "scanned": 5, "total": 10, "current": "a.py", "findings": 2}}
{"type": "scan.done", "data": {"scan_id": "...", "stats": {...}}}
{"type": "ping", "ts": 123.45}
```

The WebSocket also pushes `operator.task` (task status/step events) and
`operator.notification` (new notification) events.

The CLI does not need the server; it calls the same service container directly.

## Skills

A skill is a reusable instruction pack. Enabled skills are added to the system
prompt of the agents they list. A skill never grants permissions.

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/skills?agent=` | All skills; `for_agent` names the skills an agent gets. |
| GET | `/api/skills/{id}` | One skill. |
| POST | `/api/skills` | Body `{name, instructions, description, category, agents, enabled}`. |
| PATCH | `/api/skills/{id}` | Edit any field, including `enabled`. |
| DELETE | `/api/skills/{id}` | Delete a custom skill. Built-ins return `400`; disable them instead. |
| GET | `/api/skills/{id}/export` | JSON package `loop.skill/1`. |
| POST | `/api/skills/import` | Body `{skill, overwrite}`. Invalid packages return `400`. |

The CLI has the same feature through `/skills`. Built-in skills: `code-review`,
`weekly-report`, `email-etiquette`, `research-citations`.

## Operator

All routes need the `X-LOOP-Token` header. Bad input returns `400`, approval
required returns `202`, a missing Playwright/permission returns `409`.

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/operator/tasks?status=&kind=&limit=` | Task timelines (real step counts, no fake percent). |
| POST | `/api/operator/tasks` | Body `{name, objective, kind, agent, environment, steps}`. |
| GET | `/api/operator/tasks/{id}` | Task plus timeline events. |
| POST | `/api/operator/tasks/{id}/status` | Body `{status, message}`. |
| POST | `/api/operator/tasks/{id}/pause|resume|stop` | Control a running task. |
| GET | `/api/operator/tasks/{id}/report` | Markdown and JSON execution report. |
| GET | `/api/operator/recordings` | Recordings plus the active one. |
| POST | `/api/operator/recordings/start` | Body `{name}`. |
| POST | `/api/operator/recordings/{id}/pause|resume|stop` | Control the recorder. |
| POST | `/api/operator/recordings/{id}/events` | Body `{type, target, value, description, url}`. |
| POST | `/api/operator/recordings/{id}/save` | Body `{name, description, tags}` → workflow with approval + browser steps. |
| POST | `/api/operator/recordings/{id}/replay` | Body `{approved}`; refuses redacted input. |
| GET | `/api/operator/recordings/{id}/script` | Generated Playwright/Python script. |
| GET | `/api/operator/recordings/{id}/instruction` | Natural-language instruction. |
| GET/PUT | `/api/operator/context` | Saved computer context. |
| GET | `/api/operator/context/search?q=` | Search context and profiles. |
| POST | `/api/operator/context/forget` | Query `key` and optional `value`. |
| POST | `/api/operator/context/resolve-project` | Query `request`; resolves only an unambiguous project. |
| GET/POST | `/api/operator/profiles` | List or create a computer profile. |
| GET/PUT/DELETE | `/api/operator/profiles/{id}` | Read, edit or delete a profile. |
| POST | `/api/operator/profiles/{id}/activate` | Load the profile; opens nothing. |
| GET/POST | `/api/operator/macros` | List or create a validated macro. |
| GET/PUT/DELETE | `/api/operator/macros/{id}` | Manage a macro. |
| POST | `/api/operator/macros/{id}/run` | Body `{inputs, approved}`. |
| POST | `/api/operator/plans` | Body `{objective, agent}` → editable plan task. |
| POST | `/api/operator/plans/{task_id}/approve` | Body `{indexes, approve_all}`. |
| POST | `/api/operator/plans/{task_id}/edit` | Body `{steps, skip_index, instruction}`. |
| GET | `/api/operator/team/roles` | Collaboration roles and their agents. |
| POST | `/api/operator/team/run` | Body `{objective, agent, approved}`. |
| POST | `/api/operator/browser/audit` | Body `{url, check_links, screenshot}`; allowlist enforced. |
| POST | `/api/operator/browser/compare` | Body `{first, second, output}`; needs Pillow. |
| GET/POST | `/api/operator/browser/sessions` | List or open a browser session. |
| POST | `/api/operator/browser/sessions/{id}/tabs` | Open a tab. |
| POST | `/api/operator/browser/sessions/{id}/tabs/{tab}` | Switch tab. |
| DELETE | `/api/operator/browser/sessions/{id}` | Close the session. |
| POST | `/api/operator/files/review` | Body `{path}`; read-only project report. |
| POST | `/api/operator/files/rename/preview` | Body `{path, new_name}`. |
| POST | `/api/operator/files/rename` | Body `{path, new_name, approved}`. |
| GET/POST | `/api/operator/transfers` | List or propose an approved file transfer. |
| POST | `/api/operator/transfers/{id}/approve|deny` | Approve (copies with hash check) or deny. |
| GET | `/api/operator/notifications?unread_only=` | In-app notifications and unread count. |
| POST | `/api/operator/notifications/read` | Mark one or all as read. |
| DELETE | `/api/operator/notifications` | Clear the inbox. |
| POST | `/api/operator/builder/validate|compile|save` | Body `{graph, name, description}`. |
| POST | `/api/operator/builder/from-text` | Body `{text}` → graph and compiled workflow. |
| GET | `/api/operator/permissions` | Computer, local, filesystem and per-agent permission summary. |
