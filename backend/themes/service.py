"""One theme format for both interfaces.

A theme is a plain dict of design tokens (colors, fonts, borders, spacing and
syntax-highlight colors). The GUI applies it as CSS variables; the CLI maps the
same tokens onto a Rich theme. Custom themes are stored in the database and can
be exported or imported as JSON.
"""
from __future__ import annotations

import json
import re

from backend.database.db import Database
from backend.database.models import Setting

BASE_TOKENS = {
    "bg": "#0a0a0a",
    "surface": "#121212",
    "border": "#262626",
    "text": "#ededed",
    "muted": "#8a8a8a",
    "accent": "#ffffff",
    "accent_text": "#0a0a0a",
    "success": "#4ade80",
    "error": "#f87171",
    "warning": "#fbbf24",
    "font_family": "system-ui, -apple-system, 'Segoe UI', sans-serif",
    "font_mono": "'SFMono-Regular', Consolas, monospace",
    "border_radius": "14px",
    "spacing": "1rem",
    "syntax_keyword": "#c084fc",
    "syntax_string": "#86efac",
    "syntax_comment": "#737373",
    "syntax_number": "#fbbf24",
    "syntax_function": "#60a5fa",
}


def _theme(name: str, label: str, **overrides) -> dict:
    tokens = {**BASE_TOKENS, **overrides}
    return {"id": name, "name": label, "tokens": tokens}


PRESETS: dict[str, dict] = {
    "dark": _theme("dark", "Dark"),
    "light": _theme(
        "light", "Light",
        bg="#ffffff", surface="#f5f5f5", border="#e5e5e5", text="#0a0a0a", muted="#6b6b6b",
        accent="#0a0a0a", accent_text="#ffffff", success="#15803d", error="#b91c1c", warning="#b45309",
        syntax_keyword="#7c3aed", syntax_string="#15803d", syntax_comment="#a3a3a3",
        syntax_number="#b45309", syntax_function="#1d4ed8",
    ),
    "midnight": _theme(
        "midnight", "Midnight",
        bg="#0b1020", surface="#111a2e", border="#1f2b45", text="#dbe4f0", muted="#7c8aa5",
        accent="#7aa2f7", accent_text="#0b1020", syntax_keyword="#bb9af7", syntax_string="#9ece6a",
    ),
    "dracula": _theme(
        "dracula", "Dracula",
        bg="#282a36", surface="#303341", border="#44475a", text="#f8f8f2", muted="#6272a4",
        accent="#bd93f9", accent_text="#282a36", success="#50fa7b", error="#ff5555", warning="#f1fa8c",
        syntax_keyword="#ff79c6", syntax_string="#f1fa8c", syntax_comment="#6272a4",
        syntax_number="#bd93f9", syntax_function="#8be9fd",
    ),
    "nord": _theme(
        "nord", "Nord",
        bg="#2e3440", surface="#3b4252", border="#4c566a", text="#eceff4", muted="#81a1c1",
        accent="#88c0d0", accent_text="#2e3440", success="#a3be8c", error="#bf616a", warning="#ebcb8b",
        syntax_keyword="#81a1c1", syntax_string="#a3be8c", syntax_comment="#616e88",
        syntax_number="#b48ead", syntax_function="#88c0d0",
    ),
    "monokai": _theme(
        "monokai", "Monokai",
        bg="#272822", surface="#2f3028", border="#49483e", text="#f8f8f2", muted="#a59f85",
        accent="#a6e22e", accent_text="#272822", success="#a6e22e", error="#f92672", warning="#e6db74",
        syntax_keyword="#f92672", syntax_string="#e6db74", syntax_comment="#75715e",
        syntax_number="#ae81ff", syntax_function="#66d9ef",
    ),
    "cyberpunk": _theme(
        "cyberpunk", "Cyberpunk",
        bg="#0d0221", surface="#160a2e", border="#3b1f5e", text="#f8f0ff", muted="#a78bfa",
        accent="#ff2a6d", accent_text="#0d0221", success="#05d9e8", error="#ff2a6d", warning="#f9f871",
        font_mono="'Courier New', monospace", border_radius="4px",
        syntax_keyword="#ff2a6d", syntax_string="#05d9e8", syntax_comment="#6b4f9e",
        syntax_number="#f9f871", syntax_function="#d1f7ff",
    ),
    "matrix": _theme(
        "matrix", "Matrix",
        bg="#000000", surface="#04120a", border="#0f3d22", text="#b6ffcf", muted="#3f8f60",
        accent="#00ff7f", accent_text="#000000", success="#00ff7f", error="#ff5f5f", warning="#d7ff5f",
        font_mono="'Courier New', monospace", border_radius="2px",
        syntax_keyword="#00ff7f", syntax_string="#9cff9c", syntax_comment="#2f6b46",
        syntax_number="#d7ff5f", syntax_function="#5fffd7",
    ),
    "minimal": _theme(
        "minimal", "Minimal",
        bg="#fafafa", surface="#ffffff", border="#e4e4e7", text="#18181b", muted="#71717a",
        accent="#18181b", accent_text="#ffffff", success="#16a34a", error="#dc2626", warning="#d97706",
        border_radius="6px", spacing="0.75rem",
    ),
    "amoled": _theme(
        "amoled", "AMOLED",
        bg="#000000", surface="#080808", border="#1a1a1a", text="#f5f5f5", muted="#7a7a7a",
        accent="#00d4ff", accent_text="#000000", border_radius="10px",
        syntax_keyword="#00d4ff", syntax_string="#7cf7a0",
    ),
}

THEME_KEYS = set(BASE_TOKENS) | {"syntax"}


def _slug(name: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return value or "custom"


def _validate(tokens: dict) -> dict:
    clean = {k: v for k, v in (tokens or {}).items() if k in THEME_KEYS and isinstance(v, (str, int, float))}
    return {**BASE_TOKENS, **clean}


class ThemeService:
    def __init__(self, db: Database):
        self.db = db

    # ------------------------------------------------------------------ store
    def _load_custom(self) -> list[dict]:
        with self.db.session() as s:
            row = s.get(Setting, "custom_themes")
            return list(row.value) if row and isinstance(row.value, list) else []

    def _save_custom(self, themes: list[dict]) -> None:
        with self.db.session() as s:
            row = s.get(Setting, "custom_themes")
            if row:
                row.value = themes
            else:
                s.add(Setting(key="custom_themes", value=themes))

    def active(self) -> str:
        with self.db.session() as s:
            row = s.get(Setting, "active_theme")
            return str(row.value) if row and row.value else "dark"

    def list(self) -> list[dict]:
        active = self.active()
        out = []
        for theme in PRESETS.values():
            out.append({**theme, "builtin": True, "active": theme["id"] == active})
        for theme in self._load_custom():
            out.append({**theme, "builtin": False, "active": theme["id"] == active})
        return out

    def get(self, theme_id: str) -> dict:
        for theme in self.list():
            if theme["id"] == theme_id:
                return theme
        raise KeyError(f"Theme not found: {theme_id}")

    def set_active(self, theme_id: str) -> dict:
        self.get(theme_id)
        with self.db.session() as s:
            row = s.get(Setting, "active_theme")
            if row:
                row.value = theme_id
            else:
                s.add(Setting(key="active_theme", value=theme_id))
        return self.get(theme_id)

    # ---------------------------------------------------------- custom themes
    def save(self, name: str, tokens: dict, theme_id: str | None = None) -> dict:
        themes = self._load_custom()
        tid = theme_id or _slug(name)
        theme = {"id": tid, "name": name or tid, "tokens": _validate(tokens)}
        for i, existing in enumerate(themes):
            if existing["id"] == tid:
                if existing.get("builtin"):
                    raise ValueError("Built-in themes cannot be overwritten")
                themes[i] = theme
                break
        else:
            if tid in PRESETS:
                raise ValueError("A built-in theme already uses this id")
            themes.append(theme)
        self._save_custom(themes)
        return {**theme, "builtin": False, "active": self.active() == tid}

    def delete(self, theme_id: str) -> bool:
        themes = self._load_custom()
        remaining = [t for t in themes if t["id"] != theme_id]
        if len(remaining) == len(themes):
            return False
        self._save_custom(remaining)
        if self.active() == theme_id:
            self.set_active("dark")
        return True

    # ------------------------------------------------------------- import/export
    def export(self, theme_id: str) -> dict:
        theme = self.get(theme_id)
        return {"version": 1, "name": theme["name"], "id": theme["id"], "tokens": theme["tokens"]}

    def import_json(self, payload: str | dict, *, activate: bool = False) -> dict:
        data = json.loads(payload) if isinstance(payload, str) else dict(payload or {})
        tokens = data.get("tokens") or data
        name = data.get("name") or "Imported theme"
        theme = self.save(name, tokens, theme_id=_slug(data.get("id") or name))
        if activate:
            return self.set_active(theme["id"])
        return theme

    # ------------------------------------------------------------------- views
    @staticmethod
    def css_vars(theme: dict) -> dict:
        t = theme["tokens"]
        bg, surface = t["bg"], t["surface"]
        return {
            # core design-system names used by the GUI stylesheet
            "--canvas": bg,
            "--rail": surface,
            "--inspector": surface,
            "--surface": surface,
            "--surface-muted": bg,
            "--surface-soft": surface,
            "--surface-hover": t["border"],
            "--line": t["border"],
            "--line-strong": t["muted"],
            "--ink": t["text"],
            "--ink-2": t["text"],
            "--ink-solid": t["accent"],
            "--on-ink": t["accent_text"],
            # legacy aliases used by page-level inline styles
            "--bg": bg,
            "--bg-elev": surface,
            "--bg-elev-2": surface,
            "--border": t["border"],
            "--text": t["text"],
            "--muted": t["muted"],
            "--faint": t["muted"],
            "--accent": t["accent"],
            "--accent-text": t["accent_text"],
            "--ok": t["success"],
            "--danger": t["error"],
            "--warn": t["warning"],
            "--font": t["font_family"],
            "--font-body": t["font_family"],
            "--font-mono": t["font_mono"],
            "--radius": t["border_radius"],
            "--r-md": t["border_radius"],
            "--space": t["spacing"],
            # syntax colors for code blocks / editors
            "--syntax-keyword": t["syntax_keyword"],
            "--syntax-string": t["syntax_string"],
            "--syntax-comment": t["syntax_comment"],
            "--syntax-number": t["syntax_number"],
            "--syntax-function": t["syntax_function"],
        }

    @staticmethod
    def rich_colors(theme: dict) -> dict:
        t = theme["tokens"]
        return {
            "brand": t["accent"], "user": t["accent"], "assistant": t["text"],
            "dim": t["muted"], "faint": t["muted"], "accent": t["accent"],
            "ok": t["success"], "err": t["error"], "warn": t["warning"], "info": t["text"],
        }
