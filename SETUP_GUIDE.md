# Loop — Autonomous AI Agent Platform

## Complete Setup Guide for New PC / GitHub Clone

Here's everything a new user needs to run `loop` from anywhere after cloning the project:

---

## Step 1: Clone the Repository

```powershell
git clone https://github.com/your-org/loop.git
cd loop
```

---

## Step 2: Install Python Dependencies (Editable Mode)

```powershell
pip install -e .
```

This installs the `loop` command globally via the `[project.scripts]` entry in `pyproject.toml`.

---

## Step 3: Add `loop` Command to PATH (One-Time)

This is the critical step that makes `loop` available from **any** directory without needing `python -m`:

```powershell
setx PATH "$env:PATH;$env:APPDATA\Python\Python315\Scripts"
```

**Important:** Close and reopen PowerShell/CMD for this to take effect.

---

## Step 4: Verify `loop` Works

Test from any directory (e.g., `cd C:\Users\YourName`):

```powershell
loop                                    # Start interactive TUI
loop --gui                            # Start web interface at http://127.0.0.1:8765
```

---

## Step 5: Initial Configuration (Optional but Recommended)

### Set up AI provider / model

```powershell
loop tui                              # Start TUI
/model gemini-1.5-pro                  # Change to Gemini model
/mcp                                  # Show/manage MCP servers
/clear                                # Clear chat history
/help                                 # Every command + shortcut
```

### Add a provider from CLI:

```powershell
loop models add --name "gemini" --kind "gemini" `
  --base-url "https://generativelanguage.googleapis.com/v1beta/openai/" `
  --api-key "YOUR_KEY" --model "gemini-2.5-pro"
```

Or inside the TUI: `/provider add` (base URL + API key + auth method, with a
real connection test).

### Custom connector example:

```powershell
loop connectors add-custom --name "My API" `
  --base-url "https://api.example.com" `
  --api-key "sk-..." `
  --auth-type bearer
```

---

## Full One-Command Setup (PowerShell)

You can copy-paste this entire block into PowerShell after cloning:

```powershell
# Step 1: Install in editable mode
pip install -e .

# Step 2: Add loop command to PATH permanently
setx PATH "$env:PATH;$env:APPDATA\Python\Python315\Scripts"

# Step 3: Verify it works
Write-Host "✅ Now type 'loop' from any directory!" -ForegroundColor Green
Write-Host "   • `loop` - Interactive TUI" -ForegroundColor Cyan
Write-Host "   • `loop --gui` - Web interface at http://127.0.0.1:8765" -ForegroundColor Cyan
Write-Host "   • `loop --theme dark` - Dark themed TUI (via loop tui --theme dark)" -ForegroundColor Cyan
Write-Host "   • `loop --compact` - Compact layout TUI (via loop tui --compact)" -ForegroundColor Cyan
Write-Host "   • `/model gemini-1.5-pro` - Change AI model (inside TUI)" -ForegroundColor Cyan
Write-Host "   • `/mcp` - Show connector status (inside TUI)" -ForegroundColor Cyan
Write-Host "   • `/clear` - Clear chat (inside TUI)" -ForegroundColor Cyan
Write-Host "   • `loop connectors add-custom ...` - Add custom API connector from CLI" -ForegroundColor Cyan
```

---

## What Each Command Does

| Command | Description |
|---------|-------------|
| `loop` | Start the full-screen terminal agent (Textual chat UI) |
| `loop --gui` | Start web GUI at http://127.0.0.1:8765 (FastAPI/UVicorn server) |
| `loop --theme dark --compact` | Same, dark theme and compact layout |
| `loop tui --theme dark --compact` | Dark themed, compact layout TUI |
| `loop --help` | Show all available commands and options |
| `/model gemini-2.5-pro` | Provider-aware model switch (inside TUI) |
| `/provider add` | Add a provider with base URL + API key (inside TUI) |
| `/mcp add` | Register a stdio/HTTP/SSE MCP server (inside TUI) |
| `/connectors add` | Add a connector account: preset, custom REST API or custom class (inside TUI) |
| `/model` → Add model | Add a model to an existing provider — only the model id is needed (inside TUI) |
| `/loop` | Toggle the plan → act → verify work loop (on by default, inside TUI) |
| `/run <command>` or `!<command>` | Run a terminal command in the workspace (inside TUI) |
| `/attach <path>` | Attach a file — images are sent as vision input (inside TUI) |
| `/sidebar [on\|off]` / `Ctrl+S` | Show, hide or toggle the session-detail sidebar (inside TUI) |
| `/copy` | Copy the last assistant response. `/copy selection` = mouse selection, `/copy all` = full transcript, `/copy <text>` = that text. Ctrl+Y also copies. |
| `/export [path]` | Export the transcript to a Markdown file (inside TUI) |
| `/theme [dark\|light]` / `Ctrl+T` | Toggle monochrome dark/light theme (inside TUI) |
| `/loop` | Toggle the work loop (on by default, inside TUI) |
| `Ctrl+C` | Stop generation, clear input, tap twice to exit (inside TUI) |
| `loop models add --kind openai --model gpt-4o-mini --api-key ...` | Add a provider + model from a preset or custom endpoint |
| `loop models set-default openai --model gpt-4o` | Set the active provider + model |
| `loop models add-model openai gpt-4.1` | Add/change a provider's default model |
| `loop connectors add github --name work --api-key ...` | Add a connector from CLI |
| `loop connectors add custom-api --name "X" --base-url "Y" --api-key "Z" --auth-type bearer` | Add custom API connector from CLI |
| `loop connectors add my-conn --class-path pkg.mod:MyConnector` | Register a custom Python connector class |
| `loop connectors add-custom --name "X" --base-url "Y" --api-key "Z" --auth-type bearer` | Add custom API connector from CLI |
| `/clear` | Clear the transcript (inside TUI) |
| `/help` | All slash commands and keyboard shortcuts (inside TUI) |
| `loop tui --theme light` | Light themed TUI |
| `loop tui --theme dark --compact` | Dark + compact TUI (narrow glyph sidebar) |

---

## Node `loop` Agent (Optional, npm)

The repo also ships a lightweight Node.js (>=20) agent using the recommended
layout: `bin/cli.js`, `src/agent.js`, `src/llm.js`, `src/tools.js`,
`src/config.js`, and a root `package.json` with
`"bin": { "loop": "./bin/cli.js" }`.

```powershell
# From the project root
npm link                            # installs the global `loop` command (npm shim on Windows)
$env:LOOP_API_KEY="..."             # never hardcode keys
$env:LOOP_BASE_URL="https://api.openai.com/v1"   # or any OpenAI-compatible endpoint
$env:LOOP_MODEL="gpt-4o-mini"
loop                                # interactive agent in the current folder
loop run "list files and summarize README.md"
loop config                         # show config path and redacted key
loop tools                          # list workspace tools
```

Tools: `list_dir`, `read_file`, `write_file`, `run_command`, all confined to
the workspace root. `write_file`/`run_command` ask `y/n/a` (or pass `--yes`).
The Python CLI (`pip install -e .`) is still the full LOOP platform with the
TUI, scanner, connectors, MCP and GUI; if both commands collide on PATH, run
`python -m cli.main` for the Python one.

---

## Verification — From Any Directory

After setup, from **any** directory on your PC:

```powershell
PS C:\Users\YourName> loop
┌─────────────────────────────────────────────────────────────────────────────┐
│  LOOP  ·  Autonomous AI Agent Platform                                      │
│  Type /help for commands, /model to change model, /mcp for connector        │
│  status.                                                                    │
│  Current model: freeai                                                      │
└─────────────────────────────────────────────────────────────────────────────┘
  provider: gemini · model: freeai · type: local

Connectors: 0 accounts (0 custom API)
you › 
```

---

## Troubleshooting

- **`loop` not recognized**: Make sure you closed and reopened PowerShell after Step 3
- **Port 8765 in use**: Run `loop serve` first, or kill existing processes with `taskkill /F /IM python.exe`
- **No provider configured**: Run `loop models add` (or `/provider add` inside the TUI) or use the GUI to add one
- **Import errors**: Ensure you ran `pip install -e .` from the project root
- **Editable install conflicts**: Delete the old `loop.exe` from `AppData\Roaming\Python\Python315\Scripts\` and re-run `pip install -e .`

---

## Project Structure Overview

```
loop/                              # Project root
├─ pyproject.toml                   # [project.scripts] loop = "cli.main:app"
├─ package.json                     # Node agent: "bin": { "loop": "./bin/cli.js" }
├─ bin/cli.js                       # Node CLI entry point (`loop`)
├─ src/                             # Node agent: agent.js, llm.js, tools.js, config.js
├─ cli/                            # Python CLI entry point
│  ├─ main.py                       # Main CLI with loop, --gui, tui commands
│  └─ ui/                           # Textual TUI: app.py, theme.py, sidebar.py, widgets.py, modals.py, dialogs.py, commands.py, session.py
├─ backend/                        # Backend services
│  ├─ providers/manager.py         # Provider/model management
│  ├─ connectors/manager.py        # Connector accounts
│  └─ services/container.py        # Dependency injection container
└─ frontend/                       # Web GUI
   ├─ src/app/globals.css          # light/cream theme palette
   └─ src/lib/store.tsx            # default theme "light"
```

---

## ✅ Verified Status

- **`loop` CLI command**: Installed globally via `pip install -e .` ✅
- **`loop --gui`**: Starts web interface at http://127.0.0.1:8765 ✅
- **`loop tui --theme dark --compact`**: Dark themed, compact TUI ✅
- **All 96 tests pass**: `python -m pytest backend/tests -q` ✅
- **Gemini model**: Updated to `gemini-1.5-pro` ✅
- **Custom API connector**: Supports base URL + auth types (bearer, header, query, basic, none) ✅

---

## Quick Reference

```powershell
# After cloning and installing:
loop                                    # TUI (light theme, default)
loop --gui                            # Web interface
loop tui --theme dark --compact       # Dark + compact TUI
loop models add --kind gemini --model gemini-2.5-flash --api-key ...  # Add Gemini provider
loop models set-default gemini --model gemini-2.5-pro                 # Switch active provider + model
loop connectors add github --name work --api-key ...                  # Add a connector account
loop connectors add custom-api --name X --base-url ... --api-key ...  # Add custom API
/model gemini-2.5-pro                  # Change model inside TUI
!dir                                   # Run a terminal command in the workspace
/attach screenshot.png                 # Attach an image — the model sees it
/run git status                        # Run a command from the command palette
/sidebar off                           # Hide the session-detail sidebar (Ctrl+S toggles)
/copy                                  # Copy the last assistant response
/export transcript.md                  # Save the transcript as Markdown
/clear                                 # Clear chat inside TUI
```

Node agent quick reference:

```powershell
npm link                               # global `loop` command via package.json bin
loop                                   # interactive Node agent
loop run "summarize README.md"
loop config set model gpt-4o-mini
```