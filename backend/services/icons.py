"""Central icon registry, discovery and cache.

Priority (highest first):
1. a user override or uploaded icon,
2. an official brand icon from Simple Icons (through Iconify),
3. a Lucide icon for features and generic entities,
4. an Iconify search result when no local match exists,
5. a local fallback icon.

Downloaded SVGs are sanitized before they are stored or returned, and cached
under the user's data directory so the app does not call the network on every
page load. If the network is unavailable the local registry still resolves an
icon, so the UI never shows a broken image.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

import httpx

from backend.core.logging import get_logger
from backend.database.models import Setting

log = get_logger("icons")

ICONIFY = "https://api.iconify.design"
CACHE_TTL = 60 * 60 * 24 * 30  # 30 days
MAX_SVG_BYTES = 200_000
OVERRIDE_KEY = "icon_overrides"

# Entity -> icon key. Simple Icons keys are official brand artwork.
REGISTRY: list[dict] = [
    # AI providers
    {"entity": "openai", "name": "OpenAI", "category": "provider", "icon": "logos:openai", "aliases": ["gpt", "chatgpt"]},
    {"entity": "anthropic", "name": "Anthropic", "category": "provider", "icon": "logos:anthropic", "aliases": ["claude"]},
    {"entity": "gemini", "name": "Gemini", "category": "provider", "icon": "logos:google-gemini", "aliases": ["google gemini", "bard"]},
    {"entity": "deepseek", "name": "DeepSeek", "category": "provider", "icon": "logos:deepseek", "aliases": ["deep seek"]},
    {"entity": "elevenlabs", "name": "ElevenLabs", "category": "provider", "icon": "logos:elevenlabs", "aliases": ["eleven labs", "voice"]},
    {"entity": "ollama", "name": "Ollama", "category": "provider", "icon": "simple-icons:ollama", "aliases": ["local model"]},
    {"entity": "mistral", "name": "Mistral", "category": "provider", "icon": "logos:mistral-ai", "aliases": ["mistral ai"]},
    {"entity": "groq", "name": "Groq", "category": "provider", "icon": "logos:groq", "aliases": []},
    {"entity": "openrouter", "name": "OpenRouter", "category": "provider", "icon": "logos:openrouter", "aliases": []},
    # Connectors
    {"entity": "google-drive", "name": "Google Drive", "category": "connector", "icon": "logos:google-drive", "aliases": ["drive", "gdrive"]},
    {"entity": "gmail", "name": "Gmail", "category": "connector", "icon": "logos:google-gmail", "aliases": ["google mail", "email"]},
    {"entity": "google-calendar", "name": "Google Calendar", "category": "connector", "icon": "logos:google-calendar", "aliases": ["calendar"]},
    {"entity": "google-sheets", "name": "Google Sheets", "category": "connector", "icon": "simple-icons:googlesheets", "aliases": ["sheets"]},
    {"entity": "github", "name": "GitHub", "category": "connector", "icon": "logos:github-icon", "aliases": ["git hub"]},
    {"entity": "slack", "name": "Slack", "category": "connector", "icon": "logos:slack-icon", "aliases": []},
    {"entity": "discord", "name": "Discord", "category": "connector", "icon": "logos:discord-icon", "aliases": []},
    {"entity": "notion", "name": "Notion", "category": "connector", "icon": "logos:notion", "aliases": []},
    {"entity": "onedrive", "name": "OneDrive", "category": "connector", "icon": "logos:microsoft-onedrive", "aliases": ["microsoft onedrive"]},
    {"entity": "outlook", "name": "Outlook", "category": "connector", "icon": "vscode-icons:file-type-outlook", "aliases": ["microsoft outlook", "microsoft mail"]},
    {"entity": "microsoft-calendar", "name": "Microsoft Calendar", "category": "connector", "icon": "logos:microsoft-icon", "aliases": ["outlook calendar"]},
    {"entity": "teams", "name": "Microsoft Teams", "category": "connector", "icon": "logos:microsoft-teams", "aliases": ["microsoft teams"]},
    {"entity": "linear", "name": "Linear", "category": "connector", "icon": "logos:linear-icon", "aliases": []},
    {"entity": "jira", "name": "Jira", "category": "connector", "icon": "logos:jira", "aliases": ["atlassian"]},
    {"entity": "telegram", "name": "Telegram", "category": "connector", "icon": "logos:telegram", "aliases": []},
    {"entity": "composio", "name": "Composio", "category": "connector", "icon": "logos:composio", "aliases": ["1000 apps", "one click login"]},
    {"entity": "custom-api", "name": "Custom API", "category": "connector", "icon": "lucide:globe", "aliases": ["rest api", "api key"]},
    {"entity": "openai-compatible", "name": "OpenAI-compatible API", "category": "connector", "icon": "lucide:brain-circuit", "aliases": ["compatible api"]},
    {"entity": "mcp", "name": "MCP Server", "category": "connector", "icon": "lucide:server", "aliases": ["model context protocol"]},
    {"entity": "local-fs", "name": "Local Filesystem", "category": "connector", "icon": "lucide:folder-open", "aliases": ["files"]},
    # Agents / tools
    {"entity": "computer-agent", "name": "Computer Agent", "category": "agent", "icon": "lucide:monitor", "aliases": ["computer use", "desktop"]},
    {"entity": "security-agent", "name": "Security Agent", "category": "agent", "icon": "lucide:shield-check", "aliases": ["security", "scanner"]},
    {"entity": "coding-agent", "name": "Coding Agent", "category": "agent", "icon": "lucide:code-2", "aliases": ["code", "developer"]},
    {"entity": "research-agent", "name": "Research Agent", "category": "agent", "icon": "lucide:search", "aliases": ["research"]},
    {"entity": "scheduler", "name": "Scheduler", "category": "agent", "icon": "lucide:calendar-clock", "aliases": ["schedule", "automation"]},
    {"entity": "voice-agent", "name": "Voice Agent", "category": "agent", "icon": "lucide:audio-waveform", "aliases": ["voice", "speech"]},
    {"entity": "image-generation", "name": "Image Generation", "category": "tool", "icon": "lucide:image", "aliases": ["images"]},
    {"entity": "playwright", "name": "Playwright", "category": "tool", "icon": "logos:playwright", "aliases": ["browser"]},
    {"entity": "python", "name": "Python", "category": "tool", "icon": "logos:python", "aliases": ["py"]},
    {"entity": "vscode", "name": "VS Code", "category": "tool", "icon": "logos:visual-studio-code", "aliases": ["visual studio code"]},
    {"entity": "terminal", "name": "Terminal", "category": "tool", "icon": "lucide:terminal", "aliases": ["shell", "console"]},
    {"entity": "scanner", "name": "Scanner", "category": "tool", "icon": "lucide:scan-search", "aliases": ["security scan"]},
    {"entity": "workflow", "name": "Workflow", "category": "tool", "icon": "lucide:workflow", "aliases": ["automation"]},
    {"entity": "email", "name": "Email", "category": "tool", "icon": "lucide:mail", "aliases": ["mail"]},
    {"entity": "memory", "name": "Memory", "category": "tool", "icon": "lucide:brain", "aliases": ["knowledge"]},
    {"entity": "files", "name": "Files", "category": "tool", "icon": "lucide:folder", "aliases": ["file manager"]},
    {"entity": "settings", "name": "Settings", "category": "nav", "icon": "lucide:settings", "aliases": ["preferences"]},
    {"entity": "dashboard", "name": "Dashboard", "category": "nav", "icon": "lucide:layout-dashboard", "aliases": ["home"]},
    {"entity": "models", "name": "AI Models", "category": "nav", "icon": "lucide:cpu", "aliases": ["model"]},
    {"entity": "connectors", "name": "Connectors", "category": "nav", "icon": "lucide:plug", "aliases": ["integrations"]},
    {"entity": "operator", "name": "Operator", "category": "nav", "icon": "lucide:sparkles", "aliases": ["tasks"]},
    {"entity": "icons", "name": "Icons", "category": "nav", "icon": "lucide:shapes", "aliases": []},
    # File types
    {"entity": "file-pdf", "name": "PDF", "category": "file", "icon": "vscode-icons:file-type-pdf2", "aliases": [".pdf"]},
    {"entity": "file-doc", "name": "Word document", "category": "file", "icon": "vscode-icons:file-type-word", "aliases": [".doc", ".docx"]},
    {"entity": "file-xls", "name": "Excel sheet", "category": "file", "icon": "vscode-icons:file-type-excel", "aliases": [".xls", ".xlsx"]},
    {"entity": "file-image", "name": "Image", "category": "file", "icon": "lucide:image", "aliases": ["png", "jpg"]},
    {"entity": "file-code", "name": "Code file", "category": "file", "icon": "lucide:file-code-2", "aliases": ["source"]},
    {"entity": "file-text", "name": "Text file", "category": "file", "icon": "lucide:file-text", "aliases": ["txt", "md"]},
    {"entity": "file-archive", "name": "Archive", "category": "file", "icon": "lucide:file-archive", "aliases": ["zip", "tar"]},
    # Automation actions
    {"entity": "action-navigate", "name": "Navigate", "category": "action", "icon": "lucide:navigation", "aliases": ["go to"]},
    {"entity": "action-click", "name": "Click", "category": "action", "icon": "lucide:mouse-pointer-click", "aliases": []},
    {"entity": "action-type", "name": "Type", "category": "action", "icon": "lucide:type", "aliases": ["input"]},
    {"entity": "action-screenshot", "name": "Screenshot", "category": "action", "icon": "lucide:camera", "aliases": ["capture"]},
    {"entity": "action-approval", "name": "Approval", "category": "action", "icon": "lucide:shield-check", "aliases": ["confirm"]},
    {"entity": "action-notify", "name": "Notify", "category": "action", "icon": "lucide:bell", "aliases": ["notification"]},
]

_BY_ENTITY = {row["entity"]: row for row in REGISTRY}
_CATEGORY_FALLBACK = {
    "provider": "lucide:sparkles",
    "connector": "lucide:plug",
    "agent": "lucide:bot",
    "tool": "lucide:wrench",
    "nav": "lucide:circle",
    "file": "lucide:file",
    "action": "lucide:zap",
    "model": "lucide:cpu",
    "app": "lucide:app-window",
}
_DEFAULT_ICON = "lucide:box"


def _norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (value or "").lower())


def _cache_dir(settings) -> Path:
    folder = (Path(settings.data_dir) / "icons").resolve()
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def load_overrides(db) -> dict:
    with db.session() as s:
        row = s.get(Setting, OVERRIDE_KEY)
        return dict(row.value) if row and isinstance(row.value, dict) else {}


def save_override(db, entity: str, icon: str) -> dict:
    overrides = load_overrides(db)
    if icon:
        overrides[entity] = icon
    else:
        overrides.pop(entity, None)
    with db.session() as s:
        row = s.get(Setting, OVERRIDE_KEY)
        if row:
            row.value = overrides
        else:
            s.add(Setting(key=OVERRIDE_KEY, value=overrides))
    return overrides


def registry(db=None) -> list[dict]:
    overrides = load_overrides(db) if db is not None else {}
    rows = []
    for entry in REGISTRY:
        row = dict(entry)
        if entry["entity"] in overrides:
            row["icon"] = overrides[entry["entity"]]
            row["source"] = "custom"
        rows.append(row)
    return rows


def resolve(name: str, category: str = "", db=None) -> dict:
    """Find the best icon for a name using entity, aliases and category."""
    overrides = load_overrides(db) if db is not None else {}
    wanted = _norm(name)
    best, best_score = None, 0
    for entry in REGISTRY:
        candidates = [entry["entity"], entry["name"], *entry.get("aliases", [])]
        score = 0
        for candidate in candidates:
            c = _norm(candidate)
            if not c:
                continue
            if wanted == c:
                score = max(score, 100)
            elif wanted and (wanted in c or c in wanted):
                score = max(score, 60)
            elif category and entry.get("category") == category:
                score = max(score, 5)
        if category and entry.get("category") == category:
            score += 5
        if score > best_score:
            best, best_score = entry, score
    if best:
        icon = overrides.get(best["entity"], best["icon"])
        return {
            "entity": best["entity"], "name": best["name"], "category": best["category"],
            "icon": icon, "source": "custom" if best["entity"] in overrides else _source(icon),
        }
    fallback = _CATEGORY_FALLBACK.get(category, _DEFAULT_ICON)
    return {"entity": "", "name": name, "category": category or "other", "icon": fallback, "source": "fallback"}


def _source(icon: str) -> str:
    if icon.startswith("simple-icons:"):
        return "simple-icons"
    if icon.startswith("lucide:"):
        return "lucide"
    if icon.startswith(("logos:", "vscode-icons:", "devicon:", "flat-color-icons:")):
        return "color"
    if icon.startswith("custom:"):
        return "custom"
    return "local"


def sanitize_svg(raw: str) -> str:
    """Remove scripts, event handlers and external references from an SVG."""
    if not raw or "<svg" not in raw.lower():
        raise ValueError("The file is not an SVG image")
    if len(raw.encode("utf-8")) > MAX_SVG_BYTES:
        raise ValueError("The SVG is too large")
    svg = re.sub(r"<\?xml[^>]*\?>", "", raw, flags=re.IGNORECASE)
    svg = re.sub(r"<!DOCTYPE[^>]*>", "", svg, flags=re.IGNORECASE)
    svg = re.sub(r"<!--.*?-->", "", svg, flags=re.DOTALL)
    svg = re.sub(r"<\s*(script|foreignObject|iframe|object|embed|audio|video)\b.*?<\s*/\s*\1\s*>", "", svg, flags=re.IGNORECASE | re.DOTALL)
    svg = re.sub(r"<\s*(script|foreignObject|iframe|object|embed|audio|video)\b[^>]*/?>", "", svg, flags=re.IGNORECASE)
    svg = re.sub(r"\son[a-z]+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", "", svg, flags=re.IGNORECASE)
    svg = re.sub(r"(href|xlink:href)\s*=\s*(\"|')(?!#)[^\"']*(\"|')", 'href="#"', svg, flags=re.IGNORECASE)
    svg = re.sub(r"url\(\s*(\"|')?(?!#)[^)]*(\"|')?\s*\)", "none", svg, flags=re.IGNORECASE)
    if "<svg" not in svg.lower():
        raise ValueError("The SVG is invalid after sanitizing")
    return svg.strip()


def _cached_path(settings, key: str) -> Path:
    safe = re.sub(r"[^a-zA-Z0-9_.-]+", "_", key)
    return _cache_dir(settings) / f"{safe}.svg"


def get_svg(settings, key: str, *, allow_network: bool = True) -> tuple[str, str]:
    """Return (svg, source). Reads cache first; downloads and caches on a miss."""
    if key.startswith("custom:"):
        path = _cache_dir(settings) / "custom" / f"{re.sub(r'[^a-zA-Z0-9_-]+', '_', key[7:])}.svg"
        if path.is_file():
            return path.read_text(encoding="utf-8"), "custom"
        raise FileNotFoundError("Custom icon not found")
    if not re.match(r"^(simple-icons|lucide|mdi|ph|carbon|logos|vscode-icons|devicon|flat-color-icons):[a-z0-9-]+$", key):
        raise ValueError("Unsupported icon key")
    path = _cached_path(settings, key)
    if path.is_file():
        return path.read_text(encoding="utf-8"), _source(key)
    if not allow_network:
        raise FileNotFoundError("Icon is not cached")
    prefix, name = key.split(":", 1)
    url = f"{ICONIFY}/{prefix}/{name}.svg"
    try:
        res = httpx.get(url, timeout=8, headers={"User-Agent": "LOOP-icons"})
        if res.status_code != 200:
            raise FileNotFoundError(f"Icon {key} not found")
        svg = sanitize_svg(res.text)
    except Exception as exc:  # noqa: BLE001
        log.debug("icon download failed for %s: %s", key, exc)
        raise FileNotFoundError(f"Icon {key} is unavailable") from exc
    path.write_text(svg, encoding="utf-8")
    try:
        old = time.time() - CACHE_TTL
        if path.stat().st_mtime < old:
            pass
    except OSError:
        pass
    return svg, _source(key)


def search_icons(settings, query: str, limit: int = 32) -> list[dict]:
    q = (query or "").strip()
    if not q:
        return registry()
    local = []
    wanted = _norm(q)
    for entry in REGISTRY:
        hay = _norm(" ".join([entry["entity"], entry["name"], *entry.get("aliases", [])]))
        if wanted in hay:
            local.append({**entry, "source": _source(entry["icon"])})
    remote: list[dict] = []
    try:
        res = httpx.get(f"{ICONIFY}/search", params={"query": q, "limit": limit}, timeout=8)
        if res.status_code == 200:
            for key in (res.json().get("icons") or [])[:limit]:
                remote.append({"entity": "", "name": key.split(":", 1)[-1].replace("-", " ").title(),
                               "category": "search", "icon": key, "source": _source(key)})
    except Exception as exc:  # noqa: BLE001
        log.debug("icon search failed: %s", exc)
    seen = {row["icon"] for row in local}
    return (local + [r for r in remote if r["icon"] not in seen])[:limit]


def store_custom(settings, db, name: str, svg: str, entity: str = "") -> dict:
    clean = sanitize_svg(svg)
    safe = re.sub(r"[^a-zA-Z0-9_-]+", "-", name.strip().lower()).strip("-") or "custom-icon"
    folder = _cache_dir(settings) / "custom"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{safe}.svg").write_text(clean, encoding="utf-8")
    key = f"custom:{safe}"
    if entity:
        save_override(db, entity, key)
    return {"key": key, "name": name, "entity": entity}
