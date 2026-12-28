"""Task observability: persisted status, timeline events, checkpoints.

Status values are explicit. There is no invented percentage: progress is
reported as the real step index and the real step count.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from sqlalchemy import select

from backend.database.db import Database
from backend.database.models import OperatorTask, OperatorTaskEvent

STATUSES = (
    "PENDING",
    "PLANNING",
    "WAITING_FOR_APPROVAL",
    "RUNNING",
    "VERIFYING",
    "PAUSED",
    "FAILED",
    "COMPLETED",
    "CANCELLED",
)
TERMINAL = {"FAILED", "COMPLETED", "CANCELLED"}


def _iso(value):
    return value.isoformat() if value else None


def _aware(value):
    """SQLite returns naive datetimes; compare in UTC."""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


class TaskService:
    def __init__(self, db: Database, bus=None):
        self.db = db
        self.bus = bus

    # ------------------------------------------------------------------ read
    @staticmethod
    def _serialize(row: OperatorTask, events: list[dict] | None = None) -> dict:
        total = len(row.steps or [])
        out = {
            "id": row.id,
            "name": row.name,
            "objective": row.objective,
            "kind": row.kind,
            "status": row.status,
            "agent": row.agent,
            "environment": row.environment,
            "steps": row.steps or [],
            "current_step": row.current_step,
            "step_total": total,
            "retries": row.retries,
            "paused": row.paused,
            "cancelled": row.cancelled,
            "checkpoint": row.checkpoint or {},
            "result": row.result or {},
            "error": row.error,
            "created_at": _iso(row.created_at),
            "started_at": _iso(row.started_at),
            "finished_at": _iso(row.finished_at),
            "duration_s": (
                ((_aware(row.finished_at) or datetime.now(timezone.utc)) - _aware(row.started_at)).total_seconds()
                if row.started_at else None
            ),
        }
        if events is not None:
            out["events"] = events
        return out

    def list(self, *, status: str | None = None, kind: str | None = None, limit: int = 50) -> list[dict]:
        with self.db.session() as s:
            stmt = select(OperatorTask).order_by(OperatorTask.created_at.desc()).limit(limit)
            if status:
                stmt = select(OperatorTask).where(OperatorTask.status == status).order_by(OperatorTask.created_at.desc()).limit(limit)
            if kind:
                stmt = stmt.where(OperatorTask.kind == kind)
            return [self._serialize(r) for r in s.execute(stmt).scalars().all()]

    def get(self, task_id: str) -> dict | None:
        with self.db.session() as s:
            row = s.get(OperatorTask, task_id)
            if not row:
                return None
            events = s.execute(
                select(OperatorTaskEvent).where(OperatorTaskEvent.task_id == task_id).order_by(OperatorTaskEvent.seq)
            ).scalars().all()
            return self._serialize(row, [
                {
                    "seq": e.seq, "kind": e.kind, "status": e.status,
                    "message": e.message, "detail": e.detail or {},
                    "at": _iso(e.created_at),
                }
                for e in events
            ])

    # ----------------------------------------------------------------- write
    def create(
        self,
        *,
        name: str,
        objective: str = "",
        kind: str = "computer",
        agent: str = "",
        environment: str = "",
        steps: list | None = None,
    ) -> dict:
        with self.db.session() as s:
            row = OperatorTask(
                name=name or "Untitled task", objective=objective, kind=kind,
                agent=agent, environment=environment, steps=steps or [],
                status="PENDING",
            )
            s.add(row)
            s.flush()
            task_id = row.id
        self.event(task_id, "created", f"Task created: {name}", status="PENDING")
        return self.get(task_id)

    def event(self, task_id: str, kind: str, message: str, *, status: str = "", detail: dict | None = None) -> None:
        with self.db.session() as s:
            row = s.get(OperatorTask, task_id)
            if not row:
                raise ValueError("Task not found")
            last = s.execute(
                select(OperatorTaskEvent).where(OperatorTaskEvent.task_id == task_id).order_by(OperatorTaskEvent.seq.desc()).limit(1)
            ).scalars().first()
            seq = (last.seq + 1) if last else 1
            s.add(OperatorTaskEvent(
                task_id=task_id, seq=seq, kind=kind, status=status or row.status,
                message=message[:4000], detail=detail or {},
            ))
        if self.bus is not None:
            try:
                self.bus.publish("operator.task", {"task_id": task_id, "kind": kind, "message": message, "status": status})
            except Exception:  # noqa: BLE001 - observation must not break the task
                pass

    def set_status(self, task_id: str, status: str, message: str = "", detail: dict | None = None) -> dict:
        if status not in STATUSES:
            raise ValueError(f"Unknown task status: {status}")
        with self.db.session() as s:
            row = s.get(OperatorTask, task_id)
            if not row:
                raise ValueError("Task not found")
            if row.status in ("COMPLETED", "CANCELLED") and status not in TERMINAL:
                raise ValueError(f"Task {task_id} already finished as {row.status}")
            row.status = status
            if status in ("RUNNING", "VERIFYING") and not row.started_at:
                row.started_at = datetime.now(timezone.utc)
            if status in TERMINAL:
                row.finished_at = datetime.now(timezone.utc)
            if status == "PAUSED":
                row.paused = True
            elif status in ("RUNNING", "VERIFYING"):
                row.paused = False
            if status == "CANCELLED":
                row.cancelled = True
        self.event(task_id, "status", message or f"Status: {status}", status=status, detail=detail)
        return self.get(task_id)

    def update_steps(self, task_id: str, steps: list) -> dict:
        with self.db.session() as s:
            row = s.get(OperatorTask, task_id)
            if not row:
                raise ValueError("Task not found")
            row.steps = steps
        self.event(task_id, "plan", f"Plan updated ({len(steps)} steps)", detail={"steps": steps})
        return self.get(task_id)

    def step(self, task_id: str, index: int, *, status: str, message: str = "", detail: dict | None = None) -> dict:
        with self.db.session() as s:
            row = s.get(OperatorTask, task_id)
            if not row:
                raise ValueError("Task not found")
            steps = list(row.steps or [])
            if 0 <= index < len(steps) and isinstance(steps[index], dict):
                steps[index] = {**steps[index], "status": status}
                row.steps = steps
            row.current_step = max(0, index)
            if status in ("running", "failed", "done", "skipped"):
                if status == "failed":
                    row.retries += 1
        self.event(task_id, "step", message or f"Step {index + 1}: {status}", status="", detail={"index": index, **(detail or {})})
        return self.get(task_id)

    def set_result(self, task_id: str, result: dict) -> dict:
        with self.db.session() as s:
            row = s.get(OperatorTask, task_id)
            if not row:
                raise ValueError("Task not found")
            row.result = result
        return self.get(task_id)

    def checkpoint(self, task_id: str, name: str, data: dict | None = None) -> dict:
        with self.db.session() as s:
            row = s.get(OperatorTask, task_id)
            if not row:
                raise ValueError("Task not found")
            row.checkpoint = {"name": name, "at": datetime.now(timezone.utc).isoformat(), "data": data or {}}
        self.event(task_id, "checkpoint", f"Checkpoint: {name}", detail=data or {})
        return self.get(task_id)

    # ------------------------------------------------------------------ flow
    def pause(self, task_id: str) -> dict:
        return self.set_status(task_id, "PAUSED", "Paused by user")

    def resume(self, task_id: str) -> dict:
        return self.set_status(task_id, "RUNNING", "Resumed by user")

    def stop(self, task_id: str) -> dict:
        return self.set_status(task_id, "CANCELLED", "Stopped by user")

    def is_cancelled(self, task_id: str) -> bool:
        with self.db.session() as s:
            row = s.get(OperatorTask, task_id)
            return bool(row and (row.cancelled or row.status == "CANCELLED"))

    async def wait_if_paused(self, task_id: str, *, poll_s: float = 0.5) -> None:
        """Block while the task is paused. Stop wins."""
        while True:
            with self.db.session() as s:
                row = s.get(OperatorTask, task_id)
                if not row:
                    raise ValueError("Task not found")
                if row.cancelled or row.status == "CANCELLED":
                    raise asyncio.CancelledError("Task stopped by user")
                if not row.paused and row.status != "PAUSED":
                    return
            await asyncio.sleep(poll_s)

    def report(self, task_id: str) -> dict:
        task = self.get(task_id)
        if not task:
            raise ValueError("Task not found")
        lines = [
            f"# Task report — {task['name']}",
            "",
            f"- Task ID: `{task['id']}`",
            f"- Status: **{task['status']}**",
            f"- Kind: {task['kind']}",
            f"- Agent: {task['agent'] or '—'}",
            f"- Environment: {task['environment'] or '—'}",
            f"- Steps: {task['current_step']}/{task['step_total']}",
            f"- Retries: {task['retries']}",
            f"- Started: {task['started_at'] or '—'}",
            f"- Finished: {task['finished_at'] or '—'}",
            f"- Duration: {round(task['duration_s'], 2) if task['duration_s'] is not None else '—'} s",
        ]
        if task["error"]:
            lines += ["", f"**Error:** {task['error']}"]
        lines += ["", "## Timeline", ""]
        for e in task.get("events") or []:
            lines.append(f"- {e['at']} · {e['kind']} · {e['status'] or '—'} · {e['message']}")
        return {"task": task, "markdown": "\n".join(lines)}
