"""Cross-thread memory store shared by the engine, API, CLI commands and tools.

Memories are durable facts/notes keyed by a human-readable ``key`` (unique
case-insensitively) and optionally tagged with the ``source_thread`` they came
from. Every conversation injects the enabled memories into the system prompt so
facts learned in one chat are available in every other chat, and the model can
persist new facts through the ``memory_store`` tool.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone

from sqlalchemy import select, or_
from sqlalchemy.orm import Session

from backend.database.models import MemoryItem


def _clean_key(key: str) -> str:
    key = (key or "").strip()
    return key[:200]


def to_dict(r: MemoryItem) -> dict:
    return {
        "id": r.id,
        "key": r.key,
        "content": r.content,
        "source": r.source,
        "source_thread": r.source_thread,
        "tags": r.tags or [],
        "enabled": bool(r.enabled),
        "created_at": r.created_at.isoformat() if r.created_at else "",
    }


def store(
    db,
    key: str,
    content: str,
    *,
    tags: list[str] | None = None,
    source_thread: str | None = None,
    source: str = "user",
) -> dict:
    key = _clean_key(key)
    content = (content or "").strip()
    if not key:
        raise ValueError("Memory key is required.")
    if not content:
        raise ValueError("Memory content is required.")
    with db.session() as s:
        existing = s.execute(select(MemoryItem).where(MemoryItem.key == key)).scalars().first()
        if existing is None:
            existing = s.execute(select(MemoryItem).where(MemoryItem.key.ilike(key))).scalars().first()
        if existing:
            existing.content = content
            if tags:
                existing.tags = list(dict.fromkeys([*(existing.tags or []), *tags]))
            if source_thread:
                existing.source_thread = source_thread
            existing.enabled = True
            s.flush()
            return to_dict(existing)
        item = MemoryItem(
            key=key,
            content=content,
            tags=list(tags or []),
            source_thread=source_thread,
            source=source,
            enabled=True,
        )
        s.add(item)
        s.flush()
        return to_dict(item)


def list_items(db, limit: int = 100) -> list[dict]:
    with db.session() as s:
        rows = (
            s.execute(
                select(MemoryItem)
                .where(MemoryItem.enabled.is_(True))
                .order_by(MemoryItem.created_at.desc())
                .limit(limit)
            )
            .scalars()
            .all()
        )
        return [to_dict(r) for r in rows]


def search(db, query: str = "", limit: int = 20) -> list[dict]:
    q = (query or "").strip()
    with db.session() as s:
        if not q:
            rows = (
                s.execute(
                    select(MemoryItem)
                    .where(MemoryItem.enabled.is_(True))
                    .order_by(MemoryItem.created_at.desc())
                    .limit(limit)
                )
                .scalars()
                .all()
            )
        else:
            like = f"%{q}%"
            rows = (
                s.execute(
                    select(MemoryItem)
                    .where(
                        MemoryItem.enabled.is_(True),
                        or_(
                            MemoryItem.key.ilike(like),
                            MemoryItem.content.ilike(like),
                        ),
                    )
                    .order_by(MemoryItem.created_at.desc())
                    .limit(limit)
                )
                .scalars()
                .all()
            )
        return [to_dict(r) for r in rows]


def delete(db, ref: str) -> bool:
    ref = (ref or "").strip()
    if not ref:
        return False
    with db.session() as s:
        rows = s.execute(select(MemoryItem).where(or_(MemoryItem.id == ref, MemoryItem.key == ref))).scalars().all()
        if not rows:
            rows = s.execute(select(MemoryItem).where(MemoryItem.key.ilike(ref))).scalars().all()
        for r in rows:
            s.delete(r)
        return bool(rows)


def clear_thread(db, source_thread: str) -> int:
    if not source_thread:
        return 0
    with db.session() as s:
        rows = s.execute(select(MemoryItem).where(MemoryItem.source_thread == source_thread)).scalars().all()
        for r in rows:
            s.delete(r)
        return len(rows)


def prompt_block(db, max_items: int = 40, max_chars: int = 6000) -> str:
    """Render stored memories for the system prompt (all conversations)."""
    items = list_items(db, limit=max_items)
    if not items:
        return ""
    lines: list[str] = []
    used = 0
    for item in items:
        line = f"- {item['key']}: {item['content']}"
        if len(line) > 500:
            line = line[:497] + "..."
        if used + len(line) + 1 > max_chars:
            break
        lines.append(line)
        used += len(line) + 1
    if not lines:
        return ""
    return (
        "\n\n## Persistent memory (shared across every conversation)\n"
        "These facts were saved earlier by the user or by you in another chat. "
        "Use them when relevant. When the user shares a durable fact/preference or "
        "asks you to remember something, call `memory_store` with a short stable "
        "`key` and the full `content`.\n"
        + "\n".join(lines)
    )


# ---------------------------------------------------------------------------
# Lightweight deterministic capture so "remember …" works even with models
# that never emit tool calls.
# ---------------------------------------------------------------------------
_NAME_RE = re.compile(r"\b(?:my name is|call me)\s+([A-Za-z][\w .'-]{0,60})", re.IGNORECASE)


def auto_capture(db, message: str, conversation_id: str | None) -> list[dict]:
    """Extract obvious durable facts from a user message. Returns stored items."""
    text = (message or "").strip()
    if not text:
        return []
    stored: list[dict] = []

    m = _NAME_RE.search(text)
    if m:
        name = m.group(1).strip().rstrip(".,!?;:")
        if name and len(name) <= 60:
            try:
                stored.append(
                    store(
                        db,
                        "user.name",
                        f"The user's name is {name}.",
                        tags=["profile"],
                        source_thread=conversation_id,
                        source="user",
                    )
                )
            except ValueError:
                pass

    for match in re.finditer(
        r"(?:^|[.!?]\s+)(?:please\s+)?remember(?:\s+that)?[:\s]+(.+?)(?=(?:[.!?](?:\s|$))|$)",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        content = match.group(1).strip().strip("\"'").strip()
        if not content:
            continue
        digest = hashlib.sha1(content.lower().encode("utf-8")).hexdigest()[:6]
        slug = re.sub(r"[^a-z0-9]+", "-", content.lower()).strip("-")[:28].strip("-")
        key = f"note:{slug or 'memory'}-{digest}"
        try:
            stored.append(
                store(
                    db,
                    key,
                    content,
                    tags=["remembered"],
                    source_thread=conversation_id,
                    source="user",
                )
            )
        except ValueError:
            pass
    return stored
