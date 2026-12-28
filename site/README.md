# LOOP — Official Website

[![Live Site](https://img.shields.io/badge/Live%20Site-loop.vercel.app-000000?style=for-the-badge&logo=vercel&logoColor=white)](https://loop-kappa-rouge.vercel.app)

The official website and download page for **LOOP**, an autonomous AI agent platform that runs on your own machine: an agent runtime, a layered malware/vulnerability scanner, safe remediation, connectors/MCP, and a local web GUI.

**Live site:** [https://loop-kappa-rouge.vercel.app](https://loop-kappa-rouge.vercel.app)

---

## Download and install the LOOP agent

The website is the landing/download page; the agent itself is distributed as the Python package **`loop-sarvesh`** on PyPI.

**Requirements:** Python 3.12 or newer.

### 1. Install from PyPI

```bash
pip install loop-sarvesh
```

This installs LOOP and the `loop` command.

### 2. Open the local web GUI

```bash
loop --gui
```

The GUI/API starts at **http://127.0.0.1:8765**.

### 3. Or use the terminal agent

```bash
loop
```

Chat with the agent, run tasks, scan files, and manage providers without leaving the shell.

### 4. Add your API key

LOOP works with OpenAI-compatible providers (bring your own key). Add your provider API key in the GUI under **Settings → Providers**, or through the CLI's provider/model commands.

### Install from source (full LOOP project)

If you have the full LOOP source checkout instead of the PyPI package:

```bash
pip install -e .
loop --gui
```

### Useful CLI commands

| Command | What it does |
| --- | --- |
| `loop` | Open the interactive terminal UI (TUI) |
| `loop --gui` | Start the local server (API + web GUI) on `127.0.0.1:8765` |
| `loop serve` | Start the LOOP local server (API + GUI) |
| `loop tui` | Launch the interactive terminal agent |
| `loop scan <path>` | Scan a file or directory for threats and vulnerabilities |
| `loop remediate <path>` | Generate sanitized copies of files with findings |
| `loop status` | Show LOOP status |
| `loop models` | AI provider and model commands |
| `loop connectors` | Connector and account commands |
| `loop files` | Authorized directory commands |
| `loop chat` | Chat history commands |

Examples:

```bash
loop scan "C:\Users\You\Downloads\project" --recursive --report report.json
loop remediate "C:\Users\You\Downloads\project" --apply
```

PyPI package: [pypi.org/project/loop-sarvesh](https://pypi.org/project/loop-sarvesh/)

---

## About this website

This repo contains the source for the LOOP landing page. It is a fast, single-page React site built with Vite, TypeScript, Tailwind CSS, Framer Motion, and a Three.js hero scene.

Highlights:

- **Hero** with an interactive 3D scene
- **Features** — agents, malware scanner, safe remediation, connectors & MCP, TUI + CLI, local web GUI, bring-your-own-key, automation
- **Quick Start** — download and run LOOP in minutes
- **CLI showcase** and **provider** section
- Fully static output in `dist/` — deployed on Vercel as project **`loop`**

### Run the site locally

```bash
npm install
npm run dev       # start Vite dev server
npm run build     # type-check and build production bundle to dist/
npm run preview   # preview the production build
npm run lint      # run oxlint
```

### Project structure

```
.
├── index.html
├── package.json
├── vite.config.ts
├── tsconfig*.json
├── public/
│   ├── favicon.svg
│   └── icons.svg
└── src/
    ├── main.tsx
    ├── App.tsx
    ├── App.css
    ├── index.css
    ├── assets/
    └── components/
        ├── Logo.tsx
        └── Scene3D.tsx
```

### Deployment

- **GitHub:** [sarveshsinghthakur/loop](https://github.com/sarveshsinghthakur/loop)
- **Vercel:** project `loop` — live at [https://loop-kappa-rouge.vercel.app](https://loop-kappa-rouge.vercel.app)

Pushing to `main` triggers a production deployment on Vercel (framework preset: Vite, build command `npm run build`, output directory `dist`).

---

## License

MIT © Sarvesh Singh
