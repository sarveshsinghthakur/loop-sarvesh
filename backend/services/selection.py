"""Persisted active provider/model selection shared by CLI, GUI and the agent engine.

The selection lives in the ``settings`` table under ``active_selection`` so the
terminal CLI and the browser GUI always agree on which provider/model is active.
"""
from __future__ import annotations

from typing import Any

from backend.database.models import Setting

SETTING_KEY = "active_selection"


def _load_raw(db) -> dict:
    with db.session() as s:
        row = s.get(Setting, SETTING_KEY)
        if row and isinstance(row.value, dict):
            return dict(row.value)
    return {}


def _save_raw(db, value: dict) -> None:
    with db.session() as s:
        row = s.get(Setting, SETTING_KEY)
        if row:
            row.value = value
        else:
            s.add(Setting(key=SETTING_KEY, value=value))
        s.flush()


def _find_provider(providers: list, ref: str | None):
    if not ref:
        return None
    needle = str(ref).strip()
    lower = needle.lower()
    for p in providers:
        if p.id == needle:
            return p
    for p in providers:
        if (p.name or "").lower() == lower:
            return p
    for p in providers:
        if (p.kind or "").lower() == lower:
            return p
    for p in providers:
        if p.id.startswith(needle):
            return p
    return None


def resolve_selection(db, provider_manager) -> dict:
    """Return the current selection, falling back to the first enabled provider."""
    providers = provider_manager.list_providers()
    enabled = [p for p in providers if getattr(p, "enabled", True)]
    raw = _load_raw(db)

    target = None
    if raw.get("provider_id"):
        target = next((p for p in enabled if p.id == raw["provider_id"]), None)
    if target is None and raw.get("provider_name"):
        target = _find_provider(enabled, raw.get("provider_name"))
    if target is None and enabled:
        target = enabled[0]

    if target is None:
        return {
            "provider_id": None,
            "provider_name": "",
            "provider_kind": "",
            "model": raw.get("model") or "",
            "configured": False,
        }

    if raw.get("provider_id") == target.id:
        model = raw.get("model") or ""
    else:
        # Selection points at an older/removed provider — fall back to the
        # provider's own default model.
        model = target.default_model or ""

    return {
        "provider_id": target.id,
        "provider_name": target.name,
        "provider_kind": target.kind,
        "model": model,
        "configured": True,
    }


def set_selection(db, provider_manager, *, provider_id: str | None = None, model: str | None = None) -> dict:
    """Persist a new selection. Omitted fields keep their current value."""
    providers = provider_manager.list_providers()
    current = resolve_selection(db, provider_manager)

    pid = current.get("provider_id")
    if provider_id is not None:
        if provider_id == "":
            pid = None
        else:
            p = _find_provider(providers, provider_id)
            pid = p.id if p else provider_id

    target = next((p for p in providers if p.id == pid), None)
    if model is not None:
        new_model = model.strip()
    elif provider_id is not None and pid != current.get("provider_id"):
        new_model = (target.default_model or "") if target else ""
    else:
        new_model = current.get("model") or ""

    _save_raw(db, {
        "provider_id": pid,
        "provider_name": target.name if target else "",
        "model": new_model,
    })
    return resolve_selection(db, provider_manager)
