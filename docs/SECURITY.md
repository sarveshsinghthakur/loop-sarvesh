# LOOP — Security Model

LOOP reads and reasons about potentially hostile files and lets an AI model
propose actions against your machine and cloud accounts. This document
describes the controls in place, what they can and cannot guarantee, and the
known limitations.

## Threat model

| Asset | Threat | Control |
|-------|--------|---------|
| Local files | Access outside what the user intended | Allowlist + realpath guard on every access |
| Local files | Being executed by the tool | Files are only read as bytes; no execution path exists |
| Local files | Silent destruction | Remediation writes a new copy; quarantine copies first |
| Secrets (API keys, OAuth tokens) | Leakage to disk/DB/logs/browser | Fernet vault; redaction filter; names-only listings |
| Local API | Other local processes or web pages calling it | Per-install token; loopback bind; CORS allowlist |
| Cloud accounts (Drive/Gmail) | Unreviewed upload/send | Approval gate on modifying actions; audit log |
| The host | Prompt injection from scanned files making the model act | Tools are bounded; gated tools need approval; no code exec |
| Your system | Computer-use going rogue | Disabled by default; allowlist; sensitive-action approval; emergency stop |

**Out of scope:** a compromised OS account, malware that is *already running*
on the machine, physical access, and supply-chain compromise of dependencies.
LOOP is a *supplementary* analysis tool and does **not** replace a maintained
antivirus. A clean scan does **not** prove a file is safe.

## 1. Local-only API

- Binds `127.0.0.1:8765` by default. Do not expose it to a network.
- A per-install token is generated on first run and stored at
  `<data_dir>/.api_token` with restrictive permissions (Windows `icacls`,
  POSIX `0600`).
- Every `/api/*` route except `/api/health`, `/api/bootstrap`, and the Google
  OAuth callback requires the token (`X-LOOP-Token` or
  `Authorization: Bearer`). An uninitialized token fails **closed** with `503`.
  The OAuth callback is a browser redirect target that cannot send a header; it
  is protected by the single-use, unguessable `state` minted by the
  token-guarded `/google/auth-url`, and it only redirects back to a validated
  loopback origin.
- The WebSocket `/ws` requires `?token=`; a bad token closes with `4401`.
- CORS allows only loopback origins (`http://127.0.0.1`, `http://localhost`,
  plus the configured port).
- The GUI fetches `/api/bootstrap` on load and holds the token **in memory
  only** — never `localStorage`/`sessionStorage`/cookies.

## 2. Filesystem allowlist

All filesystem reads/writes performed for the GUI, CLI, or agent go through
`backend/core/paths.py`:

- `resolve_safe_path()` resolves the **real path** (`os.path.realpath`) and
  requires it to sit inside an authorized root (`allowed_dirs` plus LOOP's own
  uploads/temp/quarantine/reports dirs). `..` traversal cannot escape because
  the comparison is done on the resolved path.
- `is_within()` compares normalized paths with `os.path.commonpath` and
  handles Windows drive differences.
- `iter_files()` does **not** follow directory symlinks and skips file symlinks
  whose target resolves outside the scanned root (prevents symlink escape).
- `check_size()` enforces `max_file_size_mb` before reading a file.
- Directories are only added by explicit user action (Settings or
  `loop files allow <path>`); the allowlist is persisted in the DB and shared
  by CLI and GUI.

Nothing in the scanner executes a scanned file, imports it, or shells out with
its contents. External scanners are invoked with the file path as an argument,
never through a shell built from file content.

## 3. Encrypted secret vault

`backend/core/secrets.py`:

- One Fernet-encrypted blob (`<data_dir>/secrets.enc`) holds all secrets. The
  master key comes from the OS keyring (Windows Credential Manager / macOS
  Keychain / Secret Service); if unavailable, from `<data_dir>/.vault_key`
  restricted with `icacls` (Windows) or `chmod 600` (POSIX).
- Writes go to a temp file, are permission-restricted, then atomically
  replaced.
- Provider API keys are stored **only** in the vault (`provider:<id>:api_key`);
  the DB stores non-secret config plus `has_key`. Connector client secrets and
  OAuth tokens are keyed as `{connector_id}:{account_id}:secret|tokens`.
- `GET /api/settings/secrets` returns **names only**. No endpoint returns a
  secret value. Masked previews are the only representation in the UI.
- Every secret registered with the vault is added to the log redaction filter,
  so even accidental formatting cannot write it to `loop.log`.

If the key changes or the vault cannot be decrypted, LOOP logs an error and
starts with an empty vault rather than crashing or exposing stale data.

## 4. Tool registry & approval gates

`backend/agents/registry.py`, `backend/agents/engine.py`:

- The model can only call tools registered in `ToolRegistry`. There is no
  arbitrary code execution tool.
- Each `ToolSpec` declares `permissions`, `timeout_s`, `requires_approval`, and
  `modifies_external`. `execute()` checks permissions → approval → runs with
  `asyncio.wait_for(timeout)`.
- The agent's default permission set is read-only (`filesystem.read`,
  `scanner.run`, `scanner.read`, `provider.read`, `connector.read`,
  `memory.read`). Write/send permissions are granted only in autonomous mode or
  by explicit approval of a **specific** call.
- An approval is bound to the exact `(tool name, canonical JSON args)` pair. It
  grants only that tool's declared permissions for that one invocation.
- When a tool needs approval, the engine returns `status: awaiting_approval`
  with a `proposal` list and executes **nothing**. Replaying the approval runs
  the tool and continues the loop.
- Tool results persisted in `tool_invocations` are JSON-sanitized; strings that
  look like secrets are already masked by the scanner.

### Prompt injection

Scanned file content is untrusted. LOOP treats it as data:

- The system prompt instructs the model to act only through tools and to be
  honest about uncertainty.
- Tools that modify external state never run without approval (unless the user
  explicitly enables autonomous mode, which we recommend against).
- Remediation requires an explicit apply step; the model cannot overwrite
  originals by design.

Residual risk: a cleverly crafted file could still influence what the model
*says* or *proposes*. Keep approval gates on and review proposals.

## 5. Safe remediation

`backend/remediation/engine.py`:

- Produces a **new** file `<name>_cleaned.<ext>` in a separate output
  directory; the original is never edited, renamed, or deleted.
- Edits are line-precise (replace a secret with `***REMOVED-BY-LOOP***`,
  remove a dangerous line) and shown as a real unified diff for review before
  applying.
- Binary files and archives are reported `not_possible` — no blind rewriting.
- Optional `verify` re-scans the sanitized output and records the result.

## 6. Quarantine

`backend/security/quarantine.py`:

- Quarantine **copies** the file into a protected store (SHA-256 recorded)
  before anything else.
- `move_original=True` deletes the source **only after** the stored copy's hash
  matches the original — a corruption or partial copy leaves the source intact.
- Restore never overwrites an existing file (raises instead).
- Deleting a quarantined copy does not touch the original path.

## 7. External actions (connectors, email, computer use)

- **Connectors:** every action is written to `audit_log` with actor, action,
  and params. Drive upload and Gmail send raise `ApprovalRequired` until the
  caller passes `approved: true` for that action. The UI always presents a
  confirmation first.
- **Email:** drafts are persisted and reviewed before sending. Sending is an
  explicit, separate call. The LLM can generate a draft but cannot send it
  without the approval endpoint being invoked by the user.
- **Computer use:** disabled by default. `enable()` requires an allowlist.
  `_check()` rejects every action while disabled, after an emergency stop, or
  when the target is not on the allowlist (`*` allows anything — discouraged).
  Sensitive action types (`purchase`, `submit_form`, `account_change`,
  `delete`, `download_executable`) require `approved=True`. Every action is
  audited. The browser runs headless in the Playwright adapter.

## 8. Scanner limits

- Archives are inspected with bomb guards: max entry count
  (`max_archive_entries`), max total uncompressed size (`max_archive_total_mb`),
  and max expansion ratio (`max_archive_ratio`). Entries are never extracted to
  disk by the archive inspector.
- Missing external engines are reported as `scanners_unavailable`; LOOP never
  claims a scan was performed by an engine that is not installed.
- Findings carry honest `detection_status` and `confidence`. Heuristics are
  labelled `suspicious`, not `confirmed`.

## 9. Privacy

- `local_only=true` blocks sending file content to cloud providers. Use it with
  a local provider (Ollama).
- `cloud_content_consent` is a separate, explicit opt-in for sending scanned
  snippets to cloud models.
- All data stays in the per-user data directory; nothing is uploaded to LOOP
  developers (there is no telemetry).

## 10. Defaults

| Setting | Default | Rationale |
|---------|---------|-----------|
| Bind address | `127.0.0.1` | Not reachable from other machines |
| `autonomous_mode` | `false` | Every modifying/external action needs approval |
| `local_only` | `false` | Set `true` to keep content off the cloud |
| `cloud_content_consent` | `false` | Explicit consent required |
| `scheduler_enabled` | `false` | Jobs run only when you opt in |
| Computer-use | `false` | Must be enabled with an allowlist |
| Quarantine `move_original` | `false` | Copy first; delete only if asked |

## Reporting a vulnerability

Please open a private report to the maintainers rather than a public issue.
Include reproduction steps and affected version.
