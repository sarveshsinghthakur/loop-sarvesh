"""Persistent scheduling agent.

Stores natural-language tasks, keeps execution history, retries failures, and
runs due tasks in the background. Sensitive tasks (sending messages, changing
files) stay disabled until the user approves them explicitly.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from sqlalchemy import select

from backend.core.events import get_bus
from backend.core.logging import get_logger
from backend.database.db import Database
from backend.database.models import ScheduleRun, ScheduleTask
from backend.scheduling.nl import describe, parse_schedule

log = get_logger("scheduling")


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


class ScheduleService:
    def __init__(self, db: Database, services=None):
        self.db = db
        self._services = services
        self.bus = get_bus()
        self._running: set[str] = set()
        self._loop_task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    @property
    def services(self):
        if self._services is None:
            from backend.services.container import get_services

            self._services = get_services()
        return self._services

    # ------------------------------------------------------------------ parse
    def parse(self, text: str, timezone_name: str = "UTC") -> dict:
        return parse_schedule(text, timezone_name=timezone_name).to_dict()

    # ------------------------------------------------------------------- crud
    def _serialize(self, row: ScheduleTask) -> dict:
        return {
            "id": row.id,
            "name": row.name,
            "kind": row.kind,
            "prompt": row.prompt,
            "schedule": row.schedule or {},
            "params": row.params or {},
            "timezone": row.timezone,
            "enabled": row.enabled,
            "paused": row.paused,
            "requires_approval": row.requires_approval,
            "approved": row.approved,
            "retries": row.retries,
            "retry_count": row.retry_count,
            "next_run": _iso(row.next_run),
            "last_run": _iso(row.last_run),
            "last_status": row.last_status,
            "last_error": row.last_error,
            "when": describe(row.schedule),
            "created_at": _iso(row.created_at),
        }

    def list(self) -> list[dict]:
        with self.db.session() as s:
            rows = s.execute(select(ScheduleTask).order_by(ScheduleTask.created_at.desc())).scalars().all()
            return [self._serialize(r) for r in rows]

    def get(self, task_id: str) -> dict | None:
        with self.db.session() as s:
            row = s.get(ScheduleTask, task_id)
            return self._serialize(row) if row else None

    def create(
        self,
        text: str,
        *,
        timezone_name: str = "UTC",
        confirm: bool = False,
        kind: str | None = None,
        name: str | None = None,
        params: dict | None = None,
        enabled: bool = True,
        retries: int = 2,
        retry_delay_s: int = 60,
    ) -> dict:
        parsed = parse_schedule(text, timezone_name=timezone_name)
        if parsed.schedule is None or (parsed.needs_confirmation and not confirm):
            return {
                "created": False,
                "needs_confirmation": True,
                "reason": parsed.reason or "The schedule is ambiguous. Confirm or add a time.",
                "preview": parsed.to_dict(),
            }
        from backend.scheduling.nl import compute_next

        now = datetime.now(timezone.utc)
        next_run = compute_next(parsed.schedule, now, parsed.timezone)
        needs_approval = parsed.sensitive
        with self.db.session() as s:
            row = ScheduleTask(
                name=(name or parsed.name or text[:80]),
                kind=kind or parsed.kind,
                prompt=text,
                schedule=parsed.schedule,
                params=params or {},
                timezone=parsed.timezone,
                enabled=enabled and not needs_approval,
                paused=False,
                requires_approval=needs_approval,
                approved=not needs_approval,
                retries=max(0, retries),
                retry_delay_s=max(5, retry_delay_s),
                next_run=next_run if enabled and not needs_approval else None,
                last_status="pending_approval" if needs_approval else "scheduled",
            )
            s.add(row)
            s.flush()
            result = self._serialize(row)
        self._audit("schedule.create", {"id": result["id"], "name": result["name"], "when": result["when"]})
        self.bus.publish("schedule.created", result)
        return {"created": True, "needs_confirmation": False, "task": result}

    def update(self, task_id: str, **fields) -> dict:
        allowed = {"name", "kind", "prompt", "schedule", "params", "timezone", "retries", "retry_delay_s"}
        with self.db.session() as s:
            row = s.get(ScheduleTask, task_id)
            if not row:
                raise ValueError("Scheduled task not found")
            from backend.scheduling.nl import compute_next

            for key, value in fields.items():
                if key in allowed and value is not None:
                    setattr(row, key, value)
            if row.enabled and not row.paused:
                row.next_run = compute_next(row.schedule, datetime.now(timezone.utc), row.timezone)
            result = self._serialize(row)
        self._audit("schedule.update", {"id": task_id, "fields": sorted(fields)})
        return result

    def delete(self, task_id: str) -> bool:
        with self.db.session() as s:
            row = s.get(ScheduleTask, task_id)
            if not row:
                return False
            s.query(ScheduleRun).filter(ScheduleRun.task_id == task_id).delete()
            s.delete(row)
        self._audit("schedule.delete", {"id": task_id})
        return True

    def pause(self, task_id: str) -> dict:
        with self.db.session() as s:
            row = s.get(ScheduleTask, task_id)
            if not row:
                raise ValueError("Scheduled task not found")
            row.paused = True
            row.enabled = False
            row.next_run = None
            row.last_status = "paused"
            result = self._serialize(row)
        self._audit("schedule.pause", {"id": task_id})
        return result

    def resume(self, task_id: str) -> dict:
        from backend.scheduling.nl import compute_next

        with self.db.session() as s:
            row = s.get(ScheduleTask, task_id)
            if not row:
                raise ValueError("Scheduled task not found")
            if row.requires_approval and not row.approved:
                raise PermissionError("This task needs approval before it can run.")
            row.paused = False
            row.enabled = True
            row.next_run = compute_next(row.schedule, datetime.now(timezone.utc), row.timezone)
            row.last_status = "scheduled"
            result = self._serialize(row)
        self._audit("schedule.resume", {"id": task_id})
        return result

    def approve(self, task_id: str, approved: bool = True) -> dict:
        from backend.scheduling.nl import compute_next

        with self.db.session() as s:
            row = s.get(ScheduleTask, task_id)
            if not row:
                raise ValueError("Scheduled task not found")
            row.approved = approved
            row.requires_approval = True
            if approved:
                row.enabled = True
                row.paused = False
                row.last_status = "scheduled"
                row.next_run = compute_next(row.schedule, datetime.now(timezone.utc), row.timezone)
            else:
                row.enabled = False
                row.paused = True
                row.next_run = None
                row.last_status = "denied"
            result = self._serialize(row)
        self._audit("schedule.approve", {"id": task_id, "approved": approved})
        return result

    def history(self, task_id: str | None = None, limit: int = 50) -> list[dict]:
        with self.db.session() as s:
            stmt = select(ScheduleRun).order_by(ScheduleRun.started_at.desc()).limit(limit)
            if task_id:
                stmt = select(ScheduleRun).where(ScheduleRun.task_id == task_id).order_by(ScheduleRun.started_at.desc()).limit(limit)
            rows = s.execute(stmt).scalars().all()
            return [
                {
                    "id": r.id,
                    "task_id": r.task_id,
                    "status": r.status,
                    "attempt": r.attempt,
                    "output": r.output,
                    "error": r.error,
                    "started_at": _iso(r.started_at),
                    "finished_at": _iso(r.finished_at),
                }
                for r in rows
            ]

    # -------------------------------------------------------------- execution
    async def start(self) -> None:
        """Start the background loop (only approved, enabled tasks run)."""
        if self._loop_task and not self._loop_task.done():
            return
        self._stop.clear()
        self._loop_task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop.set()
        if self._loop_task:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._loop_task = None

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self.tick()
            except Exception:  # noqa: BLE001 - keep the loop alive
                log.exception("scheduled-task tick failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=15)
            except asyncio.TimeoutError:
                pass

    async def tick(self, now: datetime | None = None) -> int:
        now = now or datetime.now(timezone.utc)
        due: list[str] = []
        with self.db.session() as s:
            rows = s.execute(select(ScheduleTask).where(ScheduleTask.enabled.is_(True))).scalars().all()
            for row in rows:
                if row.paused or not row.approved:
                    continue
                nxt = row.next_run
                if nxt is None:
                    continue
                if nxt.tzinfo is None:
                    nxt = nxt.replace(tzinfo=timezone.utc)
                if nxt <= now:
                    due.append(row.id)
        for task_id in due:
            if task_id in self._running:
                continue
            self._running.add(task_id)
            asyncio.create_task(self._run(task_id))
        return len(due)

    async def run_now(self, task_id: str) -> dict:
        return await self._run(task_id, manual=True)

    async def _run(self, task_id: str, manual: bool = False) -> dict:
        from backend.scheduling.nl import compute_next

        with self.db.session() as s:
            row = s.get(ScheduleTask, task_id)
            if not row:
                self._running.discard(task_id)
                return {"ok": False, "error": "Scheduled task not found"}
            if row.requires_approval and not row.approved:
                self._running.discard(task_id)
                return {"ok": False, "error": "Task is not approved yet"}
            kind = row.kind
            prompt = row.prompt
            params = dict(row.params or {})
            timezone_name = row.timezone
            attempt = 1
            run = ScheduleRun(task_id=task_id, status="running", attempt=attempt)
            s.add(run)
            s.flush()
            run_id = run.id
            row.last_status = "running"

        self.bus.publish("schedule.started", {"task_id": task_id, "run_id": run_id, "kind": kind})
        error = ""
        output = ""
        try:
            output = await self._execute(kind, prompt, params)
        except Exception as exc:  # noqa: BLE001 - a task failure must not stop the loop
            error = str(exc)
            log.exception("scheduled task %s failed", task_id)

        now = datetime.now(timezone.utc)
        with self.db.session() as s:
            task = s.get(ScheduleTask, task_id)
            run_row = s.get(ScheduleRun, run_id)
            if run_row:
                run_row.status = "error" if error else "done"
                run_row.output = output[:20000]
                run_row.error = error
                run_row.finished_at = now
            if task:
                task.last_run = now
                task.last_error = error
                task.last_status = "error" if error else "done"
                if error and task.retries > task.retry_count:
                    task.retry_count += 1
                    task.last_status = "retrying"
                    task.next_run = now + _seconds(task.retry_delay_s)
                else:
                    task.retry_count = 0
                    if (task.schedule or {}).get("type") == "once" and not error:
                        task.enabled = False
                        task.next_run = None
                    elif not manual:
                        task.next_run = compute_next(task.schedule, now, timezone_name)

        self._running.discard(task_id)
        self._audit("schedule.run", {"task_id": task_id, "ok": not error, "manual": manual})
        payload = {
            "task_id": task_id,
            "run_id": run_id,
            "ok": not error,
            "output": output[:2000],
            "error": error,
        }
        self.bus.publish("schedule.notification", payload)
        return payload

    async def _execute(self, kind: str, prompt: str, params: dict) -> str:
        svc = self.services
        if kind == "reminder":
            return f"Reminder: {prompt}"
        if kind == "report":
            dash = await asyncio.to_thread(svc.scanner.dashboard)
            return "Security dashboard: " + ", ".join(f"{k}={v}" for k, v in dash.items())
        if kind == "scan":
            path = params.get("path")
            if not path:
                raise ValueError("scan task needs params.path")
            scan_id = await asyncio.to_thread(svc.scanner.create_scan, path, bool(params.get("recursive", True)))
            stats = await asyncio.to_thread(svc.scanner.scan_path, path, bool(params.get("recursive", True)), scan_id)
            return f"Scan {scan_id} finished: {stats}"
        if kind == "workflow":
            workflow_id = params.get("workflow_id")
            if not workflow_id:
                raise ValueError("workflow task needs params.workflow_id")
            result = await asyncio.to_thread(svc.workflows.run, workflow_id, "schedule", True)
            return f"Workflow run {result.get('id')}: {result.get('status')}"
        if kind == "agent":
            agent_name = params.get("agent") or "scheduling"
            result = await svc.agent.run(message=prompt, agent=agent_name)
            if result.get("status") == "awaiting_approval":
                return "The scheduled agent needs approval for an action. Open LOOP to review it."
            return result.get("content") or ""
        raise ValueError(f"Unknown scheduled task kind: {kind}")

    # ---------------------------------------------------------------- helpers
    def _audit(self, action: str, detail: dict) -> None:
        try:
            from backend.database.models import AuditLog

            with self.db.session() as s:
                s.add(AuditLog(actor="scheduler", action=action, detail=detail))
        except Exception:  # noqa: BLE001 - audit failure must not break scheduling
            log.warning("audit write failed", exc_info=True)


def _seconds(delay: int):
    from datetime import timedelta

    return timedelta(seconds=max(1, int(delay)))
