"""Safe backup & restore for LOOP configuration, conversations, workflows,
schedules, and memories.

Plaintext secrets, vault contents, and ``secret_ref`` values are NEVER exported.
Backups include a SHA-256 integrity checksum and are written atomically.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select

from backend.database.db import Database
from backend.database.models import (
    AgentProfile,
    Conversation,
    MemoryItem,
    Message,
    ScheduleTask,
    Setting,
    Workflow,
)
from backend.services.redact import redact_data, redact_text

BACKUP_SCHEMA_VERSION = 1

# Setting keys considered safe to back up (excludes secrets/tokens).
_BLOCKED_SETTING_SUBSTRINGS = ("secret", "token", "password", "api_key", "apikey", "credential")


def _iso(val: datetime | None) -> str | None:
    return val.isoformat() if val else None


def _parse_dt(val: str | None) -> datetime | None:
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(val)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _compute_checksum(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _backups_dir(data_dir: str | Path) -> Path:
    d = Path(data_dir) / "backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def create_backup(db: Database, data_dir: str | Path, *, label: str = "") -> dict[str, Any]:
    """Export non-secret LOOP state into an atomic JSON backup archive."""
    with db.session() as s:
        settings_rows = s.execute(select(Setting)).scalars().all()
        safe_settings: dict[str, Any] = {}
        for row in settings_rows:
            kl = (row.key or "").lower()
            if any(bad in kl for bad in _BLOCKED_SETTING_SUBSTRINGS):
                continue
            safe_settings[row.key] = redact_data(row.value)

        conversations = [
            {
                "id": c.id,
                "title": c.title,
                "agent": c.agent,
                "provider_id": c.provider_id,
                "model": c.model,
                "archived": bool(c.archived),
                "created_at": _iso(c.created_at),
                "updated_at": _iso(c.updated_at),
            }
            for c in s.execute(select(Conversation)).scalars().all()
        ]
        messages = [
            {
                "id": m.id,
                "conversation_id": m.conversation_id,
                "role": m.role,
                "content": redact_text(m.content or ""),
                "model": m.model,
                "agent": m.agent,
                "tool_calls": redact_data(m.tool_calls or []),
                "attachments": redact_data(m.attachments or []),
                "created_at": _iso(m.created_at),
            }
            for m in s.execute(select(Message)).scalars().all()
        ]
        memories = [
            {
                "id": m.id,
                "key": m.key,
                "content": redact_text(m.content or ""),
                "source": m.source,
                "tags": m.tags or [],
                "source_thread": m.source_thread,
                "enabled": bool(m.enabled),
                "created_at": _iso(m.created_at),
            }
            for m in s.execute(select(MemoryItem)).scalars().all()
        ]
        workflows = [
            {
                "id": w.id,
                "name": w.name,
                "description": w.description,
                "trigger": redact_data(w.trigger or {}),
                "steps": redact_data(w.steps or []),
                "enabled": bool(w.enabled),
                "created_at": _iso(w.created_at),
                "updated_at": _iso(w.updated_at),
            }
            for w in s.execute(select(Workflow)).scalars().all()
        ]
        schedules = [
            {
                "id": st.id,
                "name": st.name,
                "kind": st.kind,
                "prompt": redact_text(st.prompt or ""),
                "schedule": st.schedule or {},
                "params": redact_data(st.params or {}),
                "timezone": st.timezone,
                "enabled": bool(st.enabled),
                "paused": bool(st.paused),
                "requires_approval": bool(st.requires_approval),
                "approved": bool(st.approved),
                "retries": st.retries,
                "retry_delay_s": st.retry_delay_s,
                "created_at": _iso(st.created_at),
            }
            for st in s.execute(select(ScheduleTask)).scalars().all()
        ]
        agent_profiles = [
            {
                "id": ap.id,
                "name": ap.name,
                "description": ap.description,
                "instructions": ap.instructions,
                "tools": ap.tools or [],
                "permissions": ap.permissions or [],
                "provider_id": ap.provider_id,
                "model": ap.model,
                "enabled": bool(ap.enabled),
                "builtin": bool(ap.builtin),
            }
            for ap in s.execute(select(AgentProfile)).scalars().all()
        ]

    payload: dict[str, Any] = {
        "settings": safe_settings,
        "conversations": conversations,
        "messages": messages,
        "memories": memories,
        "workflows": workflows,
        "schedules": schedules,
        "agent_profiles": agent_profiles,
    }
    checksum = _compute_checksum(payload)
    now = datetime.now(timezone.utc)
    slug = "".join(ch for ch in (label or "backup").lower() if ch.isalnum() or ch in ("-", "_"))[:32] or "backup"
    filename = f"loop-{slug}-{now.strftime('%Y%m%dT%H%M%SZ')}.json"
    archive = {
        "schema_version": BACKUP_SCHEMA_VERSION,
        "created_at": now.isoformat(),
        "secrets_excluded": True,
        "checksum_sha256": checksum,
        "counts": {k: len(v) for k, v in payload.items()},
        "data": payload,
    }

    folder = _backups_dir(data_dir)
    dest = folder / filename
    fd, tmp_name = tempfile.mkstemp(prefix=".loop-backup-", suffix=".tmp", dir=str(folder))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(archive, fh, indent=2, ensure_ascii=False)
        os.replace(tmp_name, dest)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    return {
        "path": str(dest),
        "filename": filename,
        "schema_version": BACKUP_SCHEMA_VERSION,
        "created_at": archive["created_at"],
        "checksum_sha256": checksum,
        "counts": archive["counts"],
        "secrets_excluded": True,
    }


def list_backups(data_dir: str | Path) -> list[dict[str, Any]]:
    folder = _backups_dir(data_dir)
    out: list[dict[str, Any]] = []
    for p in sorted(folder.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            stat = p.stat()
            out.append({
                "filename": p.name,
                "path": str(p),
                "size_bytes": stat.st_size,
                "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
            })
        except OSError:
            continue
    return out


def restore_backup(db: Database, backup_path: str | Path, *, data_dir: str | Path | None = None, overwrite: bool = False) -> dict[str, Any]:
    """Verify checksum and restore a LOOP backup JSON archive into the DB."""
    p = Path(backup_path).resolve()
    if data_dir is not None:
        base = _backups_dir(data_dir).resolve()
        try:
            p.relative_to(base)
        except ValueError as exc:
            raise ValueError("Backup path must be inside the LOOP backups directory.") from exc
    if not p.is_file():
        raise FileNotFoundError(f"Backup file not found: {p.name}")

    archive = json.loads(p.read_text(encoding="utf-8"))
    if archive.get("schema_version") != BACKUP_SCHEMA_VERSION:
        raise ValueError(f"Unsupported backup schema version: {archive.get('schema_version')}")
    payload = archive.get("data")
    if not isinstance(payload, dict):
        raise ValueError("Backup archive is missing 'data' payload")
    expected = archive.get("checksum_sha256", "")
    actual = _compute_checksum(payload)
    if not expected or expected != actual:
        raise ValueError("Backup checksum verification failed (archive may be corrupted or modified)")

    restored: dict[str, int] = {}
    with db.session() as s:
        # Settings
        cnt = 0
        for key, val in (payload.get("settings") or {}).items():
            if any(bad in str(key).lower() for bad in _BLOCKED_SETTING_SUBSTRINGS):
                continue
            existing = s.get(Setting, key)
            if existing is None:
                s.add(Setting(key=key, value=redact_data(val)))
                cnt += 1
            elif overwrite:
                existing.value = redact_data(val)
                cnt += 1
        restored["settings"] = cnt

        # Conversations
        cnt = 0
        for row in payload.get("conversations") or []:
            if s.get(Conversation, row["id"]) is None:
                s.add(Conversation(
                    id=row["id"],
                    title=row.get("title", "New chat"),
                    agent=row.get("agent", "assistant"),
                    provider_id=row.get("provider_id"),
                    model=row.get("model", ""),
                    archived=bool(row.get("archived", False)),
                    created_at=_parse_dt(row.get("created_at")) or datetime.now(timezone.utc),
                    updated_at=_parse_dt(row.get("updated_at")) or datetime.now(timezone.utc),
                ))
                cnt += 1
        restored["conversations"] = cnt

        # Messages
        cnt = 0
        for row in payload.get("messages") or []:
            if s.get(Message, row["id"]) is None and s.get(Conversation, row["conversation_id"]) is not None:
                s.add(Message(
                    id=row["id"],
                    conversation_id=row["conversation_id"],
                    role=row.get("role", "user"),
                    content=redact_text(row.get("content", "")),
                    model=row.get("model", ""),
                    agent=row.get("agent", ""),
                    tool_calls=redact_data(row.get("tool_calls") or []),
                    attachments=redact_data(row.get("attachments") or []),
                    created_at=_parse_dt(row.get("created_at")) or datetime.now(timezone.utc),
                ))
                cnt += 1
        restored["messages"] = cnt

        # Memories
        cnt = 0
        for row in payload.get("memories") or []:
            if s.get(MemoryItem, row["id"]) is None:
                s.add(MemoryItem(
                    id=row["id"],
                    key=row["key"],
                    content=redact_text(row.get("content", "")),
                    source=row.get("source", "user"),
                    tags=row.get("tags") or [],
                    source_thread=row.get("source_thread"),
                    enabled=bool(row.get("enabled", True)),
                    created_at=_parse_dt(row.get("created_at")) or datetime.now(timezone.utc),
                ))
                cnt += 1
        restored["memories"] = cnt

        # Workflows
        cnt = 0
        for row in payload.get("workflows") or []:
            if s.get(Workflow, row["id"]) is None:
                s.add(Workflow(
                    id=row["id"],
                    name=row.get("name", "Untitled workflow"),
                    description=row.get("description", ""),
                    trigger=redact_data(row.get("trigger") or {}),
                    steps=redact_data(row.get("steps") or []),
                    enabled=bool(row.get("enabled", True)),
                    created_at=_parse_dt(row.get("created_at")) or datetime.now(timezone.utc),
                    updated_at=_parse_dt(row.get("updated_at")) or datetime.now(timezone.utc),
                ))
                cnt += 1
        restored["workflows"] = cnt

        # Schedules (sensitive tasks stay disabled on restore until reviewed)
        cnt = 0
        for row in payload.get("schedules") or []:
            if s.get(ScheduleTask, row["id"]) is None:
                req_app = bool(row.get("requires_approval", False))
                s.add(ScheduleTask(
                    id=row["id"],
                    name=row.get("name", ""),
                    kind=row.get("kind", "reminder"),
                    prompt=redact_text(row.get("prompt", "")),
                    schedule=row.get("schedule") or {},
                    params=redact_data(row.get("params") or {}),
                    timezone=row.get("timezone", "UTC"),
                    enabled=False if req_app else bool(row.get("enabled", False)),
                    paused=bool(row.get("paused", False)),
                    requires_approval=req_app,
                    approved=False if req_app else bool(row.get("approved", True)),
                    retries=int(row.get("retries", 2)),
                    retry_delay_s=int(row.get("retry_delay_s", 60)),
                    created_at=_parse_dt(row.get("created_at")) or datetime.now(timezone.utc),
                ))
                cnt += 1
        restored["schedules"] = cnt

        # Agent profiles
        cnt = 0
        for row in payload.get("agent_profiles") or []:
            if s.get(AgentProfile, row["id"]) is None:
                s.add(AgentProfile(
                    id=row["id"],
                    name=row.get("name", row["id"]),
                    description=row.get("description", ""),
                    instructions=row.get("instructions", ""),
                    tools=row.get("tools") or [],
                    permissions=row.get("permissions") or [],
                    provider_id=row.get("provider_id"),
                    model=row.get("model", ""),
                    enabled=bool(row.get("enabled", True)),
                    builtin=bool(row.get("builtin", False)),
                ))
                cnt += 1
        restored["agent_profiles"] = cnt

    return {
        "ok": True,
        "path": str(p),
        "checksum_verified": True,
        "restored": restored,
    }
