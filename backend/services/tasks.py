"""Unified task tracking, cooperative cancellation, and execution history.

Wraps the persistent ``Task`` table and combines history across ``Task``,
``ScheduleRun``, ``WorkflowRun``, and ``Scan`` into a single sorted timeline.
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from backend.database.db import Database
from backend.database.models import Scan, ScheduleRun, Task, WorkflowRun
from backend.services.redact import redact_data, redact_text


def _iso(val: datetime | None) -> str | None:
    return val.isoformat() if val else None


class TaskTracker:
    """Thread-safe persistent task tracker with cooperative cancellation."""

    def __init__(self, db: Database):
        self.db = db
        self._cancel_events: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    def create(self, kind: str, name: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        safe_params = redact_data(params or {})
        with self.db.session() as s:
            row = Task(kind=kind, name=name[:300], status="queued", progress=0.0, params=safe_params, result={})
            s.add(row)
            s.flush()
            out = self._serialize(row)
        with self._lock:
            self._cancel_events[out["id"]] = threading.Event()
        return out

    def update(
        self,
        task_id: str,
        *,
        status: str | None = None,
        progress: float | None = None,
        result: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> dict[str, Any] | None:
        with self.db.session() as s:
            row = s.get(Task, task_id)
            if not row:
                return None
            if status is not None:
                row.status = status
            if progress is not None:
                row.progress = max(0.0, min(1.0, float(progress)))
            if result is not None:
                row.result = redact_data(result)
            if error is not None:
                row.error = redact_text(str(error))[:4000]
            s.flush()
            out = self._serialize(row)
        if status in ("done", "error", "cancelled"):
            with self._lock:
                self._cancel_events.pop(task_id, None)
        return out

    def cancel(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            ev = self._cancel_events.get(task_id)
            if ev is not None:
                ev.set()
        with self.db.session() as s:
            row = s.get(Task, task_id)
            if not row:
                return None
            if row.status not in ("done", "error", "cancelled"):
                row.status = "cancelled"
                row.error = "Cancelled by user"
                s.flush()
            return self._serialize(row)

    def is_cancelled(self, task_id: str) -> bool:
        with self._lock:
            ev = self._cancel_events.get(task_id)
            if ev is not None and ev.is_set():
                return True
        with self.db.session() as s:
            row = s.get(Task, task_id)
            return bool(row and row.status == "cancelled")

    def get(self, task_id: str) -> dict[str, Any] | None:
        with self.db.session() as s:
            row = s.get(Task, task_id)
            return self._serialize(row) if row else None

    def list_tasks(self, *, status: str | None = None, kind: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(200, int(limit)))
        with self.db.session() as s:
            stmt = select(Task)
            if status:
                stmt = stmt.where(Task.status == status)
            if kind:
                stmt = stmt.where(Task.kind == kind)
            stmt = stmt.order_by(Task.created_at.desc()).limit(limit)
            rows = s.execute(stmt).scalars().all()
            return [self._serialize(r) for r in rows]

    def unified_history(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return a merged, reverse-chronological execution history across subsystems."""
        limit = max(1, min(200, int(limit)))
        items: list[dict[str, Any]] = []
        with self.db.session() as s:
            for r in s.execute(select(Task).order_by(Task.created_at.desc()).limit(limit)).scalars().all():
                items.append({
                    "source": "task",
                    "id": r.id,
                    "kind": r.kind,
                    "name": r.name or r.kind,
                    "status": r.status,
                    "error": redact_text(r.error or ""),
                    "started_at": _iso(r.created_at),
                    "finished_at": _iso(r.updated_at) if r.status in ("done", "error", "cancelled") else None,
                    "_ts": r.created_at,
                })
            for r in s.execute(select(ScheduleRun).order_by(ScheduleRun.started_at.desc()).limit(limit)).scalars().all():
                items.append({
                    "source": "schedule",
                    "id": r.id,
                    "kind": "schedule_run",
                    "name": f"Schedule {r.task_id[:8]} (attempt {r.attempt})",
                    "status": r.status,
                    "error": redact_text(r.error or ""),
                    "started_at": _iso(r.started_at),
                    "finished_at": _iso(r.finished_at),
                    "_ts": r.started_at,
                })
            for r in s.execute(select(WorkflowRun).order_by(WorkflowRun.started_at.desc()).limit(limit)).scalars().all():
                items.append({
                    "source": "workflow",
                    "id": r.id,
                    "kind": "workflow_run",
                    "name": f"Workflow {r.workflow_id[:8]} ({r.trigger})",
                    "status": r.status,
                    "error": redact_text(r.error or ""),
                    "started_at": _iso(r.started_at),
                    "finished_at": _iso(r.finished_at),
                    "_ts": r.started_at,
                })
            for r in s.execute(select(Scan).order_by(Scan.created_at.desc()).limit(limit)).scalars().all():
                items.append({
                    "source": "scan",
                    "id": r.id,
                    "kind": r.source,
                    "name": f"Scan: {r.root}",
                    "status": r.status,
                    "error": "",
                    "started_at": _iso(r.created_at),
                    "finished_at": _iso(r.finished_at),
                    "_ts": r.created_at,
                })

        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)

        def _sort_key(item: dict[str, Any]) -> datetime:
            ts = item.get("_ts")
            if ts is None:
                return epoch
            return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)

        items.sort(key=_sort_key, reverse=True)
        trimmed = items[:limit]
        for item in trimmed:
            item.pop("_ts", None)
        return trimmed

    @staticmethod
    def _serialize(row: Task) -> dict[str, Any]:
        return {
            "id": row.id,
            "kind": row.kind,
            "name": row.name,
            "status": row.status,
            "progress": row.progress,
            "params": row.params or {},
            "result": row.result or {},
            "error": row.error or "",
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
        }
