# Contributing to LOOP

Thanks for taking a look. LOOP is a local-first AI agent platform; the guiding
rules are that the CLI, GUI, and agent share one core, and that the code is
honest about what works.

## Development setup

```bash
python -m venv .venv
# Windows: .\.venv\Scripts\Activate.ps1
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
pip install -e ".[dev]"
cd frontend && npm install && cd ..
```

Run everything:

```bash
loop serve                 # API + (built) GUI on http://127.0.0.1:8765
cd frontend && npm run dev # dev GUI on :3000 with API proxy
```

## Tests

```bash
pytest -q
```

- Use an isolated data directory so tests never touch your real one:
  `LOOP_DATA_DIR=/tmp/loop-test pytest -q` (PowerShell:
  `$env:LOOP_DATA_DIR="C:\Temp\loop-test"; python -m pytest backend/tests -q`).
- The suite uses mocked providers and connectors; no network or credentials
  are required.
- The symlink-escape test is skipped on Windows unless the shell is elevated
  (creating symlinks needs that).

## Code conventions

- **One core.** Business logic lives in `backend/*` services. Routers and the
  CLI are thin callers. Never duplicate scanning/remediation/connector logic in
  a router or in the frontend.
- **Every filesystem access** goes through `backend/core/paths.py`
  (`resolve_safe_path` / `iter_files`). Do not add direct `open()` on
  user-supplied paths elsewhere.
- **Secrets** go through `SecretVault`. Never log a secret, never store one in
  the DB, never return one from an API response. New secrets should be
  `register_secret()`-ed so the log filter redacts them.
- **Tools declare themselves** in `ToolRegistry` with explicit permissions,
  timeout, `requires_approval`, and `modifies_external`. Prefer approval-gated,
  least-privilege tools.
- **No fake results.** If an engine is missing or a connector is unconfigured,
  return a clear error / `unavailable` status. Do not stub a success.
- **Original files are never modified.** New remediation logic writes a new
  file; quarantine copies before deleting.
- Use the existing error types (`LoopError`, `ApprovalRequired`,
  `NotConfigured`, `PathAccessError`) so routers map them consistently.

## Adding a scanner

1. Implement an adapter under `backend/scanner/adapters.py` (or a new module)
   exposing availability + `scan(path)`.
2. Wire it into `ScanEngine` so its status appears in `scanner_status()` and
   missing engines surface as `scanners_unavailable`.
3. Map results to findings with an honest `detection_status`
   (`confirmed` / `vulnerability` / `suspicious` / `info`) and `confidence`.
4. Add tests and a fixture.

## Adding a connector

1. Register a spec in `backend/connectors/manager.py` (`_REGISTRY`) with
   `id`, `name`, `auth_type`, `actions`, and `setup_help`.
2. Implement the client (OAuth/REST) in its own module. Store secrets/tokens in
   `SecretVault` under `{connector_id}:{account_id}:…`.
3. Mark modifying actions so they raise `ApprovalRequired` without `approved`.
4. Audit every executed action.
5. Add the UI entry dynamically — the Connectors page reads `/specs`, so no
   hard-coded UI list is needed.

## Adding an API endpoint

- Add the route to the right router, which already depends on `require_token`.
- Use Pydantic models for bodies and return JSON.
- Map domain errors to status codes: `ApprovalRequired → 202`,
  `NotConfigured → 409`, `PathAccessError → 403`, `LoopError → 4xx/5xx`.
- Update `docs/API.md`.

## Frontend

- Next.js App Router with the static export (`output: "export"` in production).
- All calls go through `lib/api.ts` (`api()`, `streamChat()`, `openEvents()`).
  Never store the token in `localStorage`.
- Use the existing CSS utility classes in `globals.css` (`.card`, `.badge-*`,
  `.btn`, `.modal`, `.field`, `.tabs`, `.empty-state`, …) to stay consistent.
- No dead buttons: every control must hit a real endpoint and handle errors
  with a toast.
- Run `npx tsc --noEmit` and `npm run build` before opening a PR.

## Documentation

If you add a feature, update the README status table (implemented /
needs-credentials / incomplete), `docs/API.md`, and `docs/TROUBLESHOOTING.md`
if it introduces a new failure mode.

## Pull requests

- Keep changes focused; include tests for behavioral changes.
- Describe what works and what is still credential-dependent or incomplete.
- Run `pytest -q` and `npm run build` first.
