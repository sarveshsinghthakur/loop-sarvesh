# LOOP — Autonomous AI Agent

Install LOOP with one command.

**Website:** https://loop-agentic-ai.vercel.app/
**PyPI:** https://pypi.org/project/loop-sarvesh/

## Quick install

### Linux / macOS (curl)

```bash
curl -fsSL https://raw.githubusercontent.com/sarveshsinghthakur/loop-sarvesh/main/install.sh | bash
```

### Windows (PowerShell)

```powershell
irm https://raw.githubusercontent.com/sarveshsinghthakur/loop-sarvesh/main/install.ps1 | iex
```

### Windows (Command Prompt)

```cmd
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://raw.githubusercontent.com/sarveshsinghthakur/loop-sarvesh/main/install.ps1 | iex"
```

### Or via pip directly

```bash
pip install loop-sarvesh
```

Then run:

```bash
loop            # interactive terminal agent
loop --gui      # local web GUI at http://127.0.0.1:8765
```

## Requirements

- Python 3.12 or newer.
- An API key from an OpenAI-compatible provider (OpenAI, Groq, Gemini, Anthropic, OpenRouter, …). You add it on your own machine; this repo never stores or asks for it.

## What is LOOP?

LOOP is a local-first autonomous AI agent platform: an agent runtime, a layered malware/vulnerability scanner, safe remediation, connectors/MCP, scheduling, voice, coding and image agents, and a local web GUI. Everything runs on your machine.

- Full documentation and source: the main LOOP project.
- Installable package: `pip install loop-sarvesh` (console command: `loop`).

## License

MIT — see LICENSE.
