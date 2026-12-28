"""Background job manager.

Runs long tasks (scans, remediation batches, scheduled jobs) in a thread pool,
publishes progress to the EventBus, and persists Task rows. Async tasks run in
the event loop; sync tasks offload to a thread executor.
"""
from __future__ import annotations

import asyncio
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from sqlalchemy import select

from backend.core.events import get_bus
from backend.core.logging import get_logger
from backend.database.db import Database
from backend.database.models import Task

log = get_logger("jobs")


class JobManager:
    def __init__(self, db: Database, max_workers: int = 4):
        self.db = db
        self.bus = get_bus()
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="loop-job")
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()
        self._running: dict[str, threading.Event] = {}

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def _create_task(self, kind: str, name: str, params: dict) -> str:
        with self.db.session() as s:
            t = Task(id=uuid.uuid4().hex, kind=kind, name=name, status="queued", params=params)
            s.add(t)
            s.flush()
            return t.id

    def _update(self, task_id: str, **fields) -> None:
        with self.db.session() as s:
            t = s.get(Task, task_id)
            if t:
                for k, v in fields.items():
                    setattr(t, k, v)
                t.updated_at = datetime.now(timezone.utc)

    def submit_sync(self, kind: str, name: str, fn, *args, **kwargs) -> str:
        """Submit a blocking function. Returns task id."""
        task_id = self._create_task(kind, name, kwargs.get("params", {}))
        cancel_event = threading.Event()
        with self._lock:
            self._running[task_id] = cancel_event

        def runner():
            if cancel_event.is_set():
                with self._lock:
                    self._running.pop(task_id, None)
                self._update(task_id, status="cancelled", error="cancelled before start")
                self.bus.publish("task.cancelled", {"task_id": task_id})
                return
            self._update(task_id, status="running", progress=0.0)
            self.bus.publish("task.started", {"task_id": task_id, "kind": kind, "name": name})
            try:
                result = fn(*args, **kwargs)
                if cancel_event.is_set():
                    self._update(task_id, status="cancelled", result=result or {})
                    self.bus.publish("task.cancelled", {"task_id": task_id})
                else:
                    self._update(task_id, status="done", progress=1.0, result=result or {})
                    self.bus.publish("task.done", {"task_id": task_id, "result": result})
            except Exception as exc:
                log.exception("task %s failed", task_id)
                self._update(task_id, status="error", error=str(exc))
                self.bus.publish("task.error", {"task_id": task_id, "error": str(exc)})
            finally:
                with self._lock:
                    self._running.pop(task_id, None)

        self._executor.submit(runner)
        return task_id

    def cancel_task(self, task_id: str) -> bool:
        """Request cooperative cancellation of a queued or running task."""
        with self._lock:
            ev = self._running.get(task_id)
        if ev is not None:
            ev.set()
            self._update(task_id, status="cancelled", error="cancelled by user")
            self.bus.publish("task.cancelled", {"task_id": task_id})
            return True
        task = self.get_task(task_id)
        if task and task.get("status") == "queued":
            self._update(task_id, status="cancelled", error="cancelled by user")
            self.bus.publish("task.cancelled", {"task_id": task_id})
            return True
        return False

    async def submit_async(self, kind: str, name: str, coro) -> str:
        task_id = self._create_task(kind, name, {})
        self._update(task_id, status="running", progress=0.0)
        self.bus.publish("task.started", {"task_id": task_id, "kind": kind, "name": name})
        try:
            result = await coro
            self._update(task_id, status="done", progress=1.0, result=result or {})
            self.bus.publish("task.done", {"task_id": task_id, "result": result})
            return task_id
        except asyncio.CancelledError:
            self._update(task_id, status="cancelled", error="cancelled")
            self.bus.publish("task.cancelled", {"task_id": task_id})
            raise
        except Exception as exc:
            log.exception("async task %s failed", task_id)
            self._update(task_id, status="error", error=str(exc))
            self.bus.publish("task.error", {"task_id": task_id, "error": str(exc)})
            raise

    def list_tasks(self, limit: int = 50) -> list[dict]:
        with self.db.session() as s:
            rows = s.execute(select(Task).order_by(Task.created_at.desc()).limit(limit)).scalars().all()
            return [
                {"id": r.id, "kind": r.kind, "name": r.name, "status": r.status, "progress": r.progress,
                 "params": r.params, "result": r.result, "error": r.error,
                 "created_at": r.created_at.isoformat() if r.created_at else "",
                 "updated_at": r.updated_at.isoformat() if r.updated_at else ""}
                for r in rows
            ]

    def get_task(self, task_id: str) -> dict | None:
        with self.db.session() as s:
            t = s.get(Task, task_id)
            if not t:
                return None
            return {"id": t.id, "kind": t.kind, "name": t.name, "status": t.status, "progress": t.progress,
                    "params": t.params, "result": t.result, "error": t.error,
                    "created_at": t.created_at.isoformat() if t.created_at else "",
                    "updated_at": t.updated_at.isoformat() if t.updated_at else ""}

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)