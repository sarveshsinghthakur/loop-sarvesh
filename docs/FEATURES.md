# LOOP — Multimodal AI Agent Expansion (v0.7)

This release extends the existing LOOP backend, agent engine, CLI and GUI. Nothing
was rebuilt: every new module uses the same service container, agent engine,
tool registry, encrypted vault, SQLite/Postgres database and WebSocket event bus.

| # | Module | Backend | API | GUI | CLI |
|---|--------|---------|-----|-----|-----|
| 1 | Scheduling agent | `backend/scheduling/` | `/api/schedules` | `/scheduler` | `/schedule`, `/tasks`, `loop schedule`, `loop tasks` |
| 2 | Voice (ElevenLabs) | `backend/voice/` | `/api/voice` | `/voice` (“Talk to LOOP”) | `/voice`, `loop voice` |
| 3 | Coding agent | `backend/coding/` | `/api/coding` | `/coding` | `/code`, `loop code` |
| 4 | Image generation | `backend/images/` | `/api/images` | `/images` | `/image`, `loop image` |
| 5 | Theme engine | `backend/themes/` | `/api/themes` | `/theme` | `/theme`, `loop themes` |
| 6 | Agent manager | `backend/agent_manager/` | `/api/agent-manager` | `/agent-manager` | `/agent`, `loop agents` |
| 7 | Workflow automation | `backend/workflows/` | `/api/workflows` | `/workflows` | `/workflow`, `loop workflows` |

New database tables: `schedule_tasks`, `schedule_runs`, `agent_profiles`,
`workflows`, `workflow_runs`, `image_generations` (Alembic revision
`a1b2c3d4e5f6`, after `77ec4d6183f2`).

---

## 1. Autonomous Scheduling Agent

Natural-language requests are parsed deterministically (offline, no model call):

- Intervals: “every 30 minutes”, “every 2 hours”
- Daily: “every day at 8 AM”, “every morning at 9”, “every evening at 6”
- Weekly: “every Sunday”, “every Friday at 4pm”, “weekly on Monday”
- Monthly: “monthly on the 5th at 8”
- One-time: “tomorrow at 5pm”, “in 2 hours”, “tonight”, “on 2026-01-05 at 9”
- Timezone aware (`--tz Asia/Kolkata`, default UTC; falls back to UTC if the
  timezone database is missing)

Behaviour:

- **Ambiguous requests are never saved silently.** The parser returns a preview
  with a stated reason; creation needs an explicit `confirm=true` (GUI Confirm
  button, `/schedule … --confirm`, `loop schedule … --confirm`).
- **Sensitive actions need approval.** Requests that send, post, publish,
  delete, modify or upload are saved disabled with `requires_approval=true`.
  Approve them in GUI → Scheduler or `POST /api/schedules/{id}/approve`.
- **Background execution.** Approved, enabled tasks run through a background
  loop (15 s tick) started by the server, independent of the older opt-in job
  scheduler.
- **Retries.** Failed tasks retry up to `retries` times (default 2) after
  `retry_delay_s` (default 60 s).
- **History and audit.** Every run is stored in `schedule_runs` with output,
  error, attempt and timestamps. Create/pause/resume/run/delete are written to
  the audit log.
- **Notifications.** `schedule.notification` events go over the WebSocket and
  show as toasts in the GUI.
- **Pause / resume / edit / delete / run-now** are available in API, CLI and GUI.

Task kinds: `reminder`, `agent` (runs the prompt through the shared agent
engine, persona `scheduling`), `scan`, `report`, `workflow`.

## 2. Voice Agent — Gemini (default) or ElevenLabs

Two speech providers share one configuration:

| Provider | Key in vault | TTS | STT |
|----------|--------------|-----|-----|
| **gemini** (default) | `voice:gemini` | `gemini-2.5-flash-preview-tts` with prebuilt voices (Kore, Puck, Charon, …) | `gemini-2.5-flash` transcribes the uploaded audio |
| elevenlabs | `voice:elevenlabs` | `eleven_multilingual_v2` and your voices | `scribe_v1` |

Use the same Gemini API key you use for chat and images. Gemini TTS returns raw
24 kHz PCM audio; LOOP wraps it in a WAV container so the browser plays it.
Switch provider in GUI → Voice; the matching defaults load automatically.

- Text-to-speech: `POST /api/voice/tts`
- Speech-to-text: `POST /api/voice/stt`
- Voice turn: `POST /api/voice/turn` — audio in → transcript → **existing agent
  engine** (`agent="voice"`, same provider, model, tools and conversation
  history) → spoken reply saved to `<data_dir>/audio/`
- Voices list, model IDs, output format, stability, similarity, style,
  speaker boost, voice selection
- Microphone permission is requested by the browser only when the user presses
  **Hold to talk**; the GUI records with `MediaRecorder`
- Optional outbound calls: `POST /api/voice/call` uses the ElevenLabs
  conversational-AI Twilio outbound endpoint. It requires an ElevenLabs key,
  `agent_id` and `phone_number_id`, and `authorized=true` on every call.

Current limits (not faked): the voice mode is push-to-talk, one turn at a
 time. It does **not** do continuous streaming or automatic voice-activity
detection, and it does not open a live ElevenLabs realtime socket. Playback is
interrupted when you start a new recording, so you can talk over LOOP.

## 3. Advanced Coding Agent

Works on any authorized folder (`loop files allow <dir>`):

- `analyze` — file/folder counts, size, languages, manifests, sample files, git status
- `tree` — bounded folder tree
- `plan` — asks the active model for a JSON plan of complete files, validates
  paths, stores the plan; **nothing is written**
- `preview` — real unified diffs for every file
- `apply` — requires `approved=true`; backs up existing files to
  `<data_dir>/backups/<timestamp>-<plan>/` before writing; unsafe paths rejected
- `run` — requires `approved=true`; runs inside the workspace with
  `LOOP_*`, `OPENAI*`, `ANTHROPIC*`, `GEMINI*`, `GOOGLE*` env vars stripped
- `git` — status / diff / log / init

The Coding Agent persona (and custom agents) can also edit files directly with
the existing workspace tools, which already require approval.

## 4. Image Generation Agent

Providers are independent of the chat model:

| Provider | Default model | Notes |
|----------|---------------|-------|
| **`gemini`** (default) | `gemini-2.5-flash-image` | Nano-Banana style `generateContent`; `imagen-4.0-generate-001` uses `predict` |
| `openai` | `gpt-image-1` | text-to-image and image edit (reference image) |
| `stability` | `core` | Stability v2beta; reference image = image-to-image |
| `generic` | custom | any OpenAI-compatible image endpoint |

Keys live in the vault as `image:<provider>`. The same Gemini key works for
chat (AI Models), images (`image:gemini`) and speech (`voice:gemini`) — each is
stored once per provider. The Images page shows an animated placeholder
(drifting color orbs, scan line, shimmer) while the provider is working, then
reveals the image with a short fade. Features: ratio selection
(1:1, 16:9, 9:16, 4:3, 3:4, 3:2, 2:3), resolution mapping, variations (1–4),
reference image (base64 or file upload), saved files in `<data_dir>/images/`,
history table, preview gallery, export to an authorized folder (requires
approval), delete. Failed provider calls are recorded with the real error.

## 5. Theme Engine

One theme format (tokens: colors, fonts, border radius, spacing, syntax
colors) stored in the database, used by both GUI and CLI:

- 10 built-in themes: Dark, Light, Midnight, Dracula, Nord, Monokai, Cyberpunk,
  Matrix, Minimal, AMOLED
- Custom themes: create, edit, save, delete; built-ins cannot be overwritten
- Live preview in the GUI editor (CSS variables)
- Import/export JSON (`/api/themes/{id}/export`, `/api/themes/import`)
- GUI applies the active theme as CSS variables; CLI maps the same tokens to
  Rich colors. `/theme set <id>` changes the active theme everywhere; the GUI
  updates on the next event or reload.

## 6. Agent Manager

Ten built-in agents are seeded: General Assistant, Coding, Research, Security,
Scheduling, Voice, Image, Email, File Management, Browser (plus the legacy
Computer agent). Each has its own instructions, tool list, permissions,
optional provider/model override and conversation history (history is stored
per conversation with the agent id as before).

The engine reads the profile on every turn: instructions are appended to the
system prompt, the tool list is narrowed to the profile's tools (empty = all),
and the profile permissions are added to the granted set. Custom agents are
created from the GUI or `/agent create <name>`, then edited with instructions,
tools and permissions.

## 7. Workflow Automation

Steps (JSON array):

- `{"type": "agent", "agent": "research", "prompt": "...", "include_previous": true}`
- `{"type": "scan", "path": "..."}`
- `{"type": "connector", "account_id": "...", "action": "...", "params": {...}}`
- `{"type": "condition", "contains": "error"}` — skips the step when the text is absent
- `{"type": "approval", "message": "Send it?"}` — stops the run with status
  `awaiting_approval`; resume with `approved=true` continues from the next step
- `{"type": "output", "label": "summary"}`

Triggers: `manual` or `schedule` (interval or daily). Schedule triggers create
a scheduling-agent task of kind `workflow`. Every run stores a step log,
status, context and error. Connector steps never run without approval.

---

## 8. Local Computer Runtime and CLI Speech

The computer-use area now has two parts that both fail loudly when something is
missing:

- **Browser automation (Playwright)** — the existing adapter: allowlist, plan,
  approve, execute, emergency stop.
- **Local computer runtime** (`backend/computer/local_runtime.py`) —
  - permissions stored in the settings table (`computer_permissions`):
    `enabled`, `apps`, `folders`, `urls`, `allow_screenshots`
  - desktop screenshot: PowerShell `CopyFromScreen` on Windows;
    `scrot`, `gnome-screenshot`, ImageMagick `import` or `grim` on Linux
  - visible window list: PowerShell `Get-Process` on Windows, `wmctrl` on Linux
  - open an allowlisted URL or application (needs `--approve` / `approved=true`)
  - every action is written to the audit log
- API: `GET /api/computer/local`, `PUT /api/computer/local/permissions`,
  `POST /api/computer/local/screenshot`, `GET /api/computer/local/screenshot/file`,
  `GET /api/computer/local/windows`, `POST /api/computer/local/open`,
  `POST /api/computer/stop`.
- Tools: `computer_screenshot`, `computer_list_windows`, `computer_open`.
- GUI: Computer Agent page → **Local computer** card (permissions, screenshot
  preview, window list, open target).
- CLI: `/computer status | on [url] | off | stop | url | app | folder |
  screenshots on|off | windows | screenshot | open <target> --approve |
  plan <text> | run <text> --approve`, and `loop computer <action>`.
  `/computer on <domain>` also enables browser runs: the URL list is saved, and
  the Playwright adapter reads it in each new process.

CLI speech commands (shared backend, same voice service as the GUI):

- `/stt <audio-file>` / `loop stt <audio-file>` — transcribe a file
- `/mic [seconds] [--send]` / `loop mic [seconds] [--send]` — record the
  microphone and transcribe it; `--send` passes the text to the voice agent.
  Recording needs the optional packages: `pip install sounddevice numpy`.
  Without them LOOP says so and does nothing.
- `/call <number> [:: first message] --yes` / `loop call <number> --yes` —
  outbound ElevenLabs call; refuses without `--yes`.

Not implemented (stated honestly): remote desktop sessions, visual screenshot
understanding through a vision model, desktop click/type input, and
accessibility-tree inspection. The Playwright adapter still does browser
interaction only.

## Configuration

Everything is configured in the GUI or with CLI commands; secrets are written
only to the encrypted vault.

1. **Gemini speech** — GUI → Voice → provider “Google Gemini” → paste your Gemini
   API key → Save → turn voice mode on. Pick a voice (Kore is the default).
2. **Gemini images** — GUI → Images → provider “Google Gemini / Imagen” →
   model `gemini-2.5-flash-image` → paste the same Gemini key → Save.
3. **ElevenLabs (optional)** — GUI → Voice → provider “ElevenLabs” → save its
   key separately. Only outbound calls require ElevenLabs.
4. **Coding workspace** — `loop files allow <project-folder>` (or Settings →
   Filesystem permissions), then GUI → Coding Workspace → Analyze.
5. **Schedules** — GUI → Scheduler, or `/schedule …` in the terminal.
6. **Themes** — GUI → Themes, or `/theme set dracula`.
7. **Agents** — GUI → Agent Manager.
8. **Workflows** — GUI → Workflows, or `POST /api/workflows`.

No new environment variables are required. Existing `LOOP_*` variables still
apply. The server must run (`loop serve`) for the GUI; the scheduling loop runs
inside the server process.

## Commands

```bash
loop serve                                   # local API + GUI at http://127.0.0.1:8765
loop                                         # terminal agent (Textual TUI)
loop schedule "remind me to check email every morning at 9" --tz Asia/Kolkata
loop schedule                                # list scheduled tasks
loop tasks run <id-prefix>                   # pause | resume | run | delete
loop voice status                            # on | off | voices | test
loop image "a lighthouse at dusk" --ratio 16:9
loop code analyze ./project
loop code plan ./project -i "add a README"   # prints plan id
loop code preview <plan-id>
loop code apply <plan-id> --approve
loop code run ./project --instruction "pytest -q" --approve
loop workflows list
loop workflows run <id-prefix> --approve
loop themes list
loop themes set dracula
loop agents list
loop agents create "Docs Writer"
loop computer status                         # on | off | stop | screenshot | windows | open <target> --approve
loop stt ./note.wav                          # transcribe an audio file
loop mic 5 --send                            # record, transcribe, ask the agent (needs sounddevice)
loop call +15551234567 -m "Hello" --yes      # outbound call through ElevenLabs
```

Slash commands inside the terminal: `/schedule`, `/tasks`, `/voice`, `/stt`,
`/mic`, `/call`, `/computer`, `/image`, `/code`, `/agent`, `/workflow`,
`/theme` (plus all existing commands). Typing a prefix such as `/s` or `/sche`
and pressing Enter completes the command in the composer and keeps the cursor
at the end, so you can type the arguments right away. Pressing Enter on a full
command name (`/schedule`) runs it as before.

`loop` must point at this project. If an older `loop-sarvesh` install left a
`cli`/`backend` copy in `site-packages`, the terminal runs that stale copy
(for example `/schedule` answers “Unknown command”). Fix:

```bash
pip uninstall -y loop loop-sarvesh
pip install -e .
```

## Security notes

- No fake integrations: every provider call is a real HTTP request; missing
  keys and providers return explicit errors.
- Writes, command execution, exports and outbound calls require explicit
  approval. Sensitive scheduled tasks stay disabled until approved.
- All new API routes require the local `X-LOOP-Token`.
- Audit log entries are written for schedule create/update/pause/resume/run/
  delete/approve, coding apply/run, and outbound voice calls.

## Tests

New tests: `test_scheduling.py`, `test_voice.py`, `test_coding.py`,
`test_images.py`, `test_themes.py`, `test_agent_manager.py`,
`test_workflows.py`, `test_new_api.py`; migrations updated and covered by
`test_migrations.py`.
