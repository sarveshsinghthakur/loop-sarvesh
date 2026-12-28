"""Persisted runtime settings (allowed_dirs + toggles) stored in the Setting
table, loaded on startup so CLI and GUI share the same authorization state."""
from __future__ import annotations

from sqlalchemy import select

from backend.database.db import Database
from backend.database.models import Setting


def load_persisted(db: Database, settings) -> None:
    with db.session() as s:
        row = s.get(Setting, "allowed_dirs")
        if row and isinstance(row.value, list):
            settings.allowed_dirs = list(row.value)
        row = s.get(Setting, "runtime_flags")
        if row and isinstance(row.value, dict):
            for k in ("local_only", "cloud_content_consent", "autonomous_mode", "scheduler_enabled", "max_file_size_mb", "work_loop", "max_agent_iterations", "max_agent_rechecks"):
                if k in row.value:
                    setattr(settings, k, row.value[k])


def persist_allowed_dirs(db: Database, dirs: list[str]) -> None:
    with db.session() as s:
        row = s.get(Setting, "allowed_dirs")
        if row:
            row.value = dirs
        else:
            s.add(Setting(key="allowed_dirs", value=dirs))


def persist_flags(db: Database, settings) -> None:
    flags = {
        "local_only": settings.local_only,
        "cloud_content_consent": settings.cloud_content_consent,
        "autonomous_mode": settings.autonomous_mode,
        "scheduler_enabled": settings.scheduler_enabled,
        "max_file_size_mb": settings.max_file_size_mb,
        "work_loop": getattr(settings, "work_loop", True),
        "max_agent_iterations": getattr(settings, "max_agent_iterations", 12),
        "max_agent_rechecks": getattr(settings, "max_agent_rechecks", 3),
    }
    with db.session() as s:
        row = s.get(Setting, "runtime_flags")
        if row:
            row.value = flags
        else:
            s.add(Setting(key="runtime_flags", value=flags))