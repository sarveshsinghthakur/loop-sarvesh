"""In-process task scheduler.

Loads ScheduledJob rows, computes next_run, and executes enabled jobs via the
JobManager. Jobs are disabled by default — explicit user opt-in required for
any scheduled file modification or external action.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from backend.core.events import get_bus
from backend.core.logging import get_logger
from backend.database.db import Database
from backend.database.models import ScheduledJob

log = get_logger("scheduler")


def compute_next(schedule: dict, now: datetime) -> datetime:
    s = schedule or {}
    kind = s.get("type", "interval")
    if kind == "interval":
        minutes = max(1, int(s.get("minutes", 60)))
        return now + timedelta(minutes=minutes)
    if kind == "daily":
        hh, mm = s.get("hour", 9), s.get("minute", 0)
        nxt = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if nxt <= now:
            nxt += timedelta(days=1)
        return nxt
    if kind == "weekly":
        days_ahead = int(s.get("weekday", 0)) - now.weekday()
        if days_ahead <= 0:
            days_ahead += 7
        return now + timedelta(days=days_ahead)
    return now + timedelta(hours=1)


class Scheduler:
    def __init__(self, db: Database, job_manager, task_service=None):
        self.db = db
        self.jobs = job_manager
        self.bus = get_bus()
        # Optional natural-language scheduling agent (backend.scheduling).
        self.task_service = task_service
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._in_flight: set[str] = set()

    async def start(self) -> None:
        if self._task:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._loop())
        log.info("scheduler started")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self._tick()
            except Exception:
                log.exception("scheduler tick failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=30)
            except asyncio.TimeoutError:
                pass

    async def _tick(self) -> None:
        if self.task_service is not None:
            try:
                await self.task_service.tick()
            except Exception:
                log.exception("scheduled-task tick failed")
        now = datetime.now(timezone.utc)
        with self.db.session() as s:
            jobs = s.execute(select(ScheduledJob).where(ScheduledJob.enabled.is_(True))).scalars().all()
            for job in jobs:
                if not job.next_run or job.id in self._in_flight:
                    continue
                nxt = job.next_run if isinstance(job.next_run, datetime) else datetime.fromisoformat(str(job.next_run))
                nxt_utc = nxt.replace(tzinfo=timezone.utc) if nxt.tzinfo is None else nxt.astimezone(timezone.utc)
                if nxt_utc <= now:
                    self._in_flight.add(job.id)
                    asyncio.create_task(self._run_job(job.id))

    async def _run_job(self, job_id: str) -> None:
        try:
            from backend.services.container import get_services

            svc = get_services()
            with self.db.session() as s:
                job = s.get(ScheduledJob, job_id)
                if not job or not job.enabled:
                    return
                kind = job.kind
                params = job.params or {}
                name = job.name
            log.info("running scheduled job %s (%s)", name, kind)
            result: dict = {}
            error = ""
            try:
                if kind == "scan":
                    def _do_scan():
                        scan_id = svc.scanner.create_scan(params["path"], params.get("recursive", True))
                        return svc.scanner.scan_path(params["path"], params.get("recursive", True), scan_id=scan_id)
                    result = await asyncio.to_thread(_do_scan)
                elif kind == "report":
                    result = {"dashboard": await asyncio.to_thread(svc.scanner.dashboard)}
                else:
                    error = f"Unknown job kind: {kind}"
            except Exception as exc:
                error = str(exc)
                log.exception("scheduled job %s failed", job_id)
            with self.db.session() as s:
                job = s.get(ScheduledJob, job_id)
                if job:
                    now_utc = datetime.now(timezone.utc)
                    job.last_run = now_utc
                    job.last_result = result
                    job.last_error = error
                    job.next_run = compute_next(job.schedule, now_utc)
            self.bus.publish("scheduler.ran", {"job_id": job_id, "name": name, "ok": not error, "error": error})
        finally:
            self._in_flight.discard(job_id)

    def list_jobs(self) -> list[dict]:
        with self.db.session() as s:
            rows = s.execute(select(ScheduledJob).order_by(ScheduledJob.created_at.desc())).scalars().all()
            return [
                {"id": r.id, "name": r.name, "kind": r.kind, "schedule": r.schedule, "params": r.params,
                 "enabled": r.enabled, "last_run": r.last_run.isoformat() if r.last_run else None,
                 "next_run": r.next_run.isoformat() if r.next_run else None,
                 "last_result": r.last_result, "last_error": r.last_error}
                for r in rows
            ]

    def create_job(self, name: str, kind: str, schedule: dict, params: dict, enabled: bool = False) -> dict:
        with self.db.session() as s:
            job = ScheduledJob(name=name, kind=kind, schedule=schedule, params=params, enabled=enabled,
                               next_run=compute_next(schedule, datetime.now(timezone.utc)) if enabled else None)
            s.add(job)
            s.flush()
            return {"id": job.id, "enabled": job.enabled}

    def toggle_job(self, job_id: str, enabled: bool) -> dict:
        with self.db.session() as s:
            job = s.get(ScheduledJob, job_id)
            if not job:
                raise ValueError("Job not found")
            job.enabled = enabled
            job.next_run = compute_next(job.schedule, datetime.now(timezone.utc)) if enabled else None
            return {"id": job_id, "enabled": enabled}

    def delete_job(self, job_id: str) -> bool:
        with self.db.session() as s:
            job = s.get(ScheduledJob, job_id)
            if not job:
                return False
            s.delete(job)
            return True