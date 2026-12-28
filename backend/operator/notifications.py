"""In-app notification centre shared by CLI and GUI.

External delivery is not attempted here. Connector-based delivery would need a
separate, user-authorized action.
"""
from __future__ import annotations

from sqlalchemy import select

from backend.database.db import Database
from backend.database.models import OperatorNotification

LEVELS = ("info", "success", "warning", "error")


class NotificationService:
    def __init__(self, db: Database, bus=None):
        self.db = db
        self.bus = bus

    @staticmethod
    def _one(row: OperatorNotification) -> dict:
        return {
            "id": row.id,
            "kind": row.kind,
            "title": row.title,
            "body": row.body,
            "level": row.level,
            "source": row.source,
            "read": row.read,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }

    def create(self, title: str, *, body: str = "", kind: str = "task", level: str = "info", source: str = "system") -> dict:
        level = level if level in LEVELS else "info"
        with self.db.session() as s:
            row = OperatorNotification(kind=kind, title=title[:300], body=body[:8000], level=level, source=source)
            s.add(row)
            s.flush()
            result = self._one(row)
        if self.bus is not None:
            try:
                self.bus.publish("operator.notification", result)
            except Exception:  # noqa: BLE001
                pass
        return result

    def list(self, *, unread_only: bool = False, limit: int = 100) -> list[dict]:
        with self.db.session() as s:
            stmt = select(OperatorNotification).order_by(OperatorNotification.created_at.desc()).limit(limit)
            if unread_only:
                stmt = select(OperatorNotification).where(OperatorNotification.read.is_(False)).order_by(OperatorNotification.created_at.desc()).limit(limit)
            return [self._one(r) for r in s.execute(stmt).scalars().all()]

    def unread_count(self) -> int:
        with self.db.session() as s:
            return len(s.execute(select(OperatorNotification).where(OperatorNotification.read.is_(False))).scalars().all())

    def mark_read(self, notification_id: str | None = None) -> int:
        with self.db.session() as s:
            stmt = select(OperatorNotification) if notification_id is None else select(OperatorNotification).where(OperatorNotification.id == notification_id)
            rows = s.execute(stmt).scalars().all()
            for row in rows:
                row.read = True
            return len(rows)

    def clear(self) -> int:
        with self.db.session() as s:
            rows = s.execute(select(OperatorNotification)).scalars().all()
            for row in rows:
                s.delete(row)
            return len(rows)
