"""Persisted permissions for the local computer runtime.

Nothing here grants access by itself: the runtime checks these lists before it
captures the screen or opens an application. Lists are stored in the settings
table so the CLI and the GUI share one configuration.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from backend.database.db import Database
from backend.database.models import AuditLog, Setting

SETTING_KEY = "computer_permissions"

DEFAULT_PERMISSIONS: dict = {
    "enabled": False,
    "apps": [],
    "folders": [],
    "urls": [],
    "allow_screenshots": False,
}

_LIST_KEYS = ("apps", "folders", "urls")


def load_permissions(db: Database) -> dict:
    with db.session() as s:
        row = s.get(Setting, SETTING_KEY)
        stored = row.value if row and isinstance(row.value, dict) else {}
    merged = {**DEFAULT_PERMISSIONS, **stored}
    for key in _LIST_KEYS:
        value = merged.get(key) or []
        merged[key] = [str(v) for v in value if str(v).strip()]
    merged["enabled"] = bool(merged.get("enabled"))
    merged["allow_screenshots"] = bool(merged.get("allow_screenshots"))
    return merged


def save_permissions(db: Database, values: dict) -> dict:
    allowed = set(DEFAULT_PERMISSIONS)
    with db.session() as s:
        row = s.get(Setting, SETTING_KEY)
        current = load_permissions(db)
        for key, value in values.items():
            if key not in allowed:
                continue
            if key in _LIST_KEYS:
                current[key] = sorted({str(v).strip() for v in (value or []) if str(v).strip()})
            elif key in ("enabled", "allow_screenshots"):
                current[key] = bool(value)
        if row:
            row.value = current
        else:
            s.add(Setting(key=SETTING_KEY, value=current))
    return load_permissions(db)


def url_allowed(url: str, entries: list[str]) -> bool:
    """Match a URL against domain or URL-prefix allowlist entries."""
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    for raw in entries or []:
        entry = (raw or "").strip().lower()
        if not entry:
            continue
        if entry.startswith("http://") or entry.startswith("https://"):
            base = entry.rstrip("/")
            low = url.lower().rstrip("/")
            if low == base or low.startswith(base + "/") or low.startswith(base + "?") or low.startswith(base + "#"):
                return True
            continue
        if "." in entry:
            if host == entry or host.endswith("." + entry):
                return True
            continue
        if entry in url.lower():
            return True
    return False


def path_allowed(path: str | Path, folders: list[str]) -> bool:
    """True when `path` resolves inside one of the allowlisted folders."""
    try:
        target = Path(path).resolve()
    except Exception:
        return False
    for folder in folders or []:
        try:
            root = Path(folder).resolve()
        except Exception:
            continue
        if target == root or target.is_relative_to(root):
            return True
    return False


def app_allowed(app: str, apps: list[str]) -> bool:
    """Match an application by name or path (case-insensitive on Windows)."""
    needle = (app or "").strip()
    if not needle:
        return False
    low = needle.lower().replace("\\", "/")
    for entry in apps or []:
        e = (entry or "").strip().lower().replace("\\", "/")
        if not e:
            continue
        if e == low:
            return True
        if Path(e).name and Path(e).name == Path(low).name:
            return True
    return False


def audit(db: Database, action: str, detail: dict, ok: bool = True) -> None:
    try:
        with db.session() as s:
            s.add(AuditLog(actor="computer", action=action, detail={**detail, "ok": ok}))
    except Exception:  # noqa: BLE001 - audit failure must not block the action
        pass


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
