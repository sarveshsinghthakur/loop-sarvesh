# LOOP — Troubleshooting

## First checks

1. Is the service running? `loop serve` (or `python -m uvicorn backend.api.app:app --port 8765`).
2. Does `http://127.0.0.1:8765/api/health` return `{"status":"ok"}`?
3. `loop status` prints the data dir, providers, scans, findings, and quarantine counts.

---

## The GUI shows "Cannot reach the LOOP local service"

- Start the backend: `loop serve`.
- The GUI and API must agree on the port. If you changed `LOOP_PORT`, rebuild
  the frontend (`cd frontend && npm run build`) — the static export talks to the
  same origin.
- In development (`npm run dev` on :3000), the dev server rewrites `/api/*` to
  `http://127.0.0.1:8765`; the WebSocket connects to `:8765` directly.
- If you get `401`, the browser fetched a stale token. Reload the page; the
  token is read from `/api/bootstrap` on load and kept in memory.

## "Path is outside the authorized directories"

LOOP only reads inside authorized roots. Authorize the folder first:

```bash
loop files allow "C:\Users\You\Downloads\project"
loop files list
```

or Settings → Filesystem permissions. Uploads, quarantine, reports and temp
folders under the data directory are implicitly allowed.

### Why was my path rejected?

- It contains `..` that resolves outside the root.
- It is a symlink whose target resolves outside the root (skipped by `iter_files`).
- On Windows, `C:` vs `c:` or a different drive mapping — the comparison is
  case-insensitive and drive-aware.

## "No AI provider configured" / provider test fails

- Add a provider in **AI Models** (or `loop models add`). API keys go to the
  vault; nothing is stored in the DB.
- Use **Ollama** for a no-key local test:
  `kind: ollama`, base URL `http://localhost:11434/v1`, model `llama3.2`, and
  make sure `ollama serve` is running.
- `ProviderUnavailable: network error` — the host/port is unreachable or DNS
  failed. Check the base URL and your network/proxy.
- `ProviderUnavailable (401)` — bad or expired API key. Re-enter it in the
  provider edit dialog.
- `ProviderUnavailable (404)` — model name not found. Use *Discover models* to
  pick a valid one.

## Streaming chat shows an error but non-streaming works

- Streaming with tool calls is fully supported for **OpenAI-format** providers
  (OpenAI, OpenRouter, Groq, Together, Fireworks, DeepSeek, Mistral, Ollama,
  custom compatible). Anthropic and Gemini fall back to the non-streaming path
  inside the stream endpoint (the answer arrives in one piece at the end).
- If a proxy buffers SSE, disable buffering for `/api/chat/stream` on that
  proxy.

## Scanners show "unavailable"

LOOP only uses engines that are actually installed and never fakes results.

| Scanner | Install (Windows) | Install (Linux) |
|---------|-------------------|-----------------|
| ClamAV | `winget install ClamAV.ClamAV`; seed the DB — see below | `sudo apt install clamav && sudo freshclam` |
| YARA | `pip install yara-python` | `pip install yara-python` |
| Bandit | `pip install bandit` | `pip install bandit` |
| Semgrep | `pip install semgrep` | `pip install semgrep` |
| pip-audit | `pip install pip-audit` | `pip install pip-audit` |
| npm audit | install Node.js (npm on PATH) | same |

`GET /api/security/scanners` shows each engine's `available`, `reason`, and
`version`. `pip` user-script installs (e.g. `%APPDATA%\Python\Python315\Scripts`)
are found even when that folder is not on `PATH`.

**ClamAV on Windows:** `clamscan.exe` needs a writable signature database.
LOOP points ClamAV at `%LOCALAPPDATA%\LOOP\clamav\database` if it exists, and
uses `clamscan` because the `clamd` service is not running. To seed/update it:

```powershell
# once, if %LOCALAPPDATA%\LOOP\clamav\freshclam.conf does not exist
New-Item -ItemType Directory -Force "$env:LOCALAPPDATA\LOOP\clamav\database" | Out-Null
@"
DatabaseDirectory $env:LOCALAPPDATA\LOOP\clamav\database
DatabaseMirror database.clamav.net
"@ | Set-Content "$env:LOCALAPPDATA\LOOP\clamav\freshclam.conf"
& "$env:ProgramFiles\ClamAV\freshclam.exe" --config-file="$env:LOCALAPPDATA\LOOP\clamav\freshclam.conf"
```

Without the daemon each ClamAV scan pays roughly 25–30 s of startup cost;
that is a ClamAV limitation, not a LOOP hang.

**Running a subset of engines:** set `LOOP_EXTERNAL_SCANNERS=false` to use only
the built-in heuristics (fast; the default test fixture does this).

**Semgrep on Windows:** the `semgrep` wrapper needs the Scripts folder on
`PATH`; LOOP prefers `pysemgrep` directly for that reason. If both fail, add
the pip Scripts folder to `PATH` and restart.

**pip-audit:** reports one row per fix version; LOOP deduplicates by
`(package, vulnerability id)`.

Built-in heuristics (exposed secrets, obfuscation, dangerous calls, double
extensions, risky config, archive safety) always run even with no external
engines.

## Remediation says "not automatable"

- Only text-based files with a line-level fix are automatable. Binaries,
  archives, images, PDFs, and findings that need semantic judgment return
  `not_possible` with a reason.
- Verify the finding has `auto_remediable: true`. Informational findings are
  not remediable.

## A sanctioned copy looks wrong / "verify failed"

- `apply` writes to `<output>/<name>_cleaned.<ext>`, never the original.
- If the re-scan verification fails, inspect the diff in the proposal. You can
  always discard and quarantine instead.

## Google Drive / Gmail connection fails

- You need your **own** Google Cloud OAuth client (Desktop app type).
- Add the redirect URI exactly: `http://127.0.0.1:8765/api/connectors/google/callback`.
- Enable the **Google Drive API** and **Gmail API** in the Cloud console.
- In OAuth consent, add your Google account as a test user (for an unverified
  app) or publish it.
- `400 Set client_id and client_secret first` — open the account → Edit
  credentials and save both.
- `400 Invalid OAuth state` — the server restarted between starting and
  finishing the flow, or you reused an old callback URL. Start again.
- `403` from Google — the API is not enabled for the project or the scope is not
  granted. Re-authorize after enabling the API.
- Gmail features return `409` / "not configured" when no Gmail account is
  connected. Connect Gmail in Connectors first.

## "Approval required" never goes away

- An approval is bound to the exact tool name and arguments. If the model
  changes the arguments (e.g. a different path), it is a new request and needs
  fresh approval.
- In the GUI, approve the proposal card in Chat. In the CLI, answer `y` at the
  prompt. Via API, `POST /api/chat/run` with `approvals` and `resume: true`.

## Computer-use returns "not configured" / "Playwright is not installed"

```bash
pip install playwright
python -m playwright install chromium
```

`GET /api/computer/status` reports `{available, reason}`; `available` is true
only when both the `playwright` package and a Chromium build under
`%LOCALAPPDATA%\ms-playwright` are present. Restart `loop serve` afterwards.
The allowlist must include the target (`example.com` matches the host and its
subdomains; `https://example.com/docs` matches that path prefix and below;
`*` allows everything). Enable it from the Computer Agent page, or run
`/computer on google.com` in the CLI. The enable state and URL list are saved,
so a new `loop` process keeps them. If a browser task still reports "disabled"
with no allowlist, run `/computer status` and add the site with
`/computer url <domain>`. Emergency stop persists until you re-enable.

The planner only understands simple instructions: `open https://example.com`,
`click "#submit"`, `type "hello" into "input[name=q]"`, `press "Enter"`,
`scroll down 2`, `wait 1`, `screenshot`. Anything else returns no actions
rather than guessing.

## `loop` command not found

- Run `pip install -e .` inside the active venv, or use `python -m cli.main`.
- On Windows PowerShell, activate first: `.\.venv\Scripts\Activate.ps1`. If
  scripts are blocked: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

## PowerShell / Windows quirks

- `tail` is not available in PowerShell; use `Get-Content ... -Tail 20` or
  `Select-Object -Last 20`.
- `.venv` scripts are blocked by the default execution policy until you allow
  RemoteSigned as above.
- The symlink test is skipped on Windows unless the shell is elevated.

## Database is locked / corrupted

- SQLite is a single-file DB at `<data_dir>/loop.db`. Do not run heavy parallel
  writers. If the CLI and the GUI both write, writes are short and
  transactional; for parallel use set `LOOP_DATABASE_URL` to PostgreSQL.
- To reset flow-only data, stop the server and remove the DB (this also removes
  scans, conversations, and settings, but **not** the vault or the authorized
  allowlist is reset too). Back up `<data_dir>` first.

## Reset the vault

- If the master key is lost (reinstalled OS, deleted keyring entry), the vault
  cannot be decrypted and LOOP starts with an empty vault. Delete
  `<data_dir>/secrets.enc` and re-enter provider keys / OAuth secrets. Old
  tokens are gone and must be re-authorized.

## Frontend build issues

- Requires Node.js 20+. `cd frontend && npm install && npm run build`.
- The production build is a static export into `frontend/out`; the backend
  serves that folder. If you see the API JSON at `/`, the frontend is not built.
- Clear `.next` and `out` and rebuild after changing `next.config.ts`.

## Logs

- `<data_dir>/logs/loop.log` (also Settings → Logs). Secrets are redacted.
- Default data dir: Windows `%LOCALAPPDATA%\LOOP`, Linux/macOS
  `~/.local/share/LOOP` (override with `LOOP_DATA_DIR`).

## Getting more detail

Run the server with `--reload` and check the console, or run the failing
operation directly with `loop ...` — the CLI uses the same services and prints
domain errors cleanly.
