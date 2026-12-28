"""Workflow automation.

A workflow is an ordered list of steps: triggers, conditions, agent actions,
connector actions, approval steps and output steps. Runs are persisted with a
step-by-step log. Sensitive steps never run without approval.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from sqlalchemy import select

from backend.core.logging import get_logger
from backend.database.db import Database
from backend.database.models import Workflow, WorkflowRun

log = get_logger("workflows")

STEP_TYPES = ("agent", "connector", "scan", "condition", "approval", "output", "browser", "desktop", "notify", "wait", "file_review")
SENSITIVE_TYPES = ("connector", "approval", "browser", "desktop")


def _iso(value):
    return value.isoformat() if value else None


class WorkflowService:
    def __init__(self, db: Database, services=None):
        self.db = db
        self._services = services

    @property
    def services(self):
        if self._services is None:
            from backend.services.container import get_services

            self._services = get_services()
        return self._services

    # ------------------------------------------------------------------- crud
    @staticmethod
    def _serialize(row: Workflow) -> dict:
        return {
            "id": row.id,
            "name": row.name,
            "description": row.description,
            "trigger": row.trigger or {"type": "manual"},
            "steps": row.steps or [],
            "enabled": row.enabled,
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
        }

    @staticmethod
    def _validate_steps(steps: list) -> list:
        if not isinstance(steps, list) or not steps:
            raise ValueError("A workflow needs at least one step")
        clean = []
        for i, step in enumerate(steps):
            if not isinstance(step, dict):
                raise ValueError(f"Step {i + 1} is not an object")
            kind = step.get("type")
            if kind not in STEP_TYPES:
                raise ValueError(f"Step {i + 1}: unknown type '{kind}'. Use one of {STEP_TYPES}")
            if kind == "agent" and not step.get("prompt"):
                raise ValueError(f"Step {i + 1}: agent steps need a prompt")
            clean.append(step)
        return clean

    def list(self) -> list[dict]:
        with self.db.session() as s:
            rows = s.execute(select(Workflow).order_by(Workflow.created_at.desc())).scalars().all()
            return [self._serialize(r) for r in rows]

    def get(self, workflow_id: str) -> dict | None:
        with self.db.session() as s:
            row = s.get(Workflow, workflow_id)
            return self._serialize(row) if row else None

    def create(self, *, name: str, description: str = "", trigger: dict | None = None, steps: list, enabled: bool = True) -> dict:
        steps = self._validate_steps(steps)
        trigger = trigger or {"type": "manual"}
        with self.db.session() as s:
            row = Workflow(name=name or "Untitled workflow", description=description, trigger=trigger, steps=steps, enabled=enabled)
            s.add(row)
            s.flush()
            result = self._serialize(row)
        self._sync_trigger(result)
        return result

    def update(self, workflow_id: str, values: dict) -> dict:
        with self.db.session() as s:
            row = s.get(Workflow, workflow_id)
            if not row:
                raise ValueError("Workflow not found")
            if "steps" in values and values["steps"] is not None:
                row.steps = self._validate_steps(values["steps"])
            if "trigger" in values and values["trigger"] is not None:
                row.trigger = values["trigger"]
            for key in ("name", "description", "enabled"):
                if key in values and values[key] is not None:
                    setattr(row, key, values[key])
            result = self._serialize(row)
        self._sync_trigger(result)
        return result

    def delete(self, workflow_id: str) -> bool:
        with self.db.session() as s:
            row = s.get(Workflow, workflow_id)
            if not row:
                return False
            s.query(WorkflowRun).filter(WorkflowRun.workflow_id == workflow_id).delete()
            s.delete(row)
        return True

    def _sync_trigger(self, workflow: dict) -> None:
        """Create or refresh a scheduled task when the trigger is a schedule."""
        trigger = workflow.get("trigger") or {}
        if trigger.get("type") != "schedule" or not trigger.get("schedule"):
            return
        try:
            schedules = self.services.schedules
            text = f"run workflow {workflow['name']} on schedule"
            for task in schedules.list():
                if task["kind"] == "workflow" and (task.get("params") or {}).get("workflow_id") == workflow["id"]:
                    schedules.update(task["id"], schedule=trigger["schedule"], timezone=trigger.get("timezone", "UTC"))
                    if not task["enabled"]:
                        schedules.resume(task["id"])
                    return
            from backend.database.models import ScheduleTask
            from backend.scheduling.nl import compute_next

            with self.db.session() as s:
                row = ScheduleTask(
                    name=f"Workflow: {workflow['name']}",
                    kind="workflow",
                    prompt=text,
                    schedule=trigger["schedule"],
                    params={"workflow_id": workflow["id"]},
                    timezone=trigger.get("timezone", "UTC"),
                    enabled=True,
                    next_run=compute_next(trigger["schedule"], datetime.now(timezone.utc), trigger.get("timezone", "UTC")),
                    last_status="scheduled",
                )
                s.add(row)
        except Exception:  # noqa: BLE001 - a failed trigger sync must not lose the workflow
            log.warning("workflow schedule sync failed", exc_info=True)

    # ------------------------------------------------------------------- runs
    @staticmethod
    def _serialize_run(row: WorkflowRun) -> dict:
        return {
            "id": row.id,
            "workflow_id": row.workflow_id,
            "status": row.status,
            "trigger": row.trigger,
            "log": row.log or [],
            "output": row.output or {},
            "error": row.error,
            "started_at": _iso(row.started_at),
            "finished_at": _iso(row.finished_at),
        }

    def runs(self, workflow_id: str | None = None, limit: int = 30) -> list[dict]:
        with self.db.session() as s:
            stmt = select(WorkflowRun).order_by(WorkflowRun.started_at.desc()).limit(limit)
            if workflow_id:
                stmt = select(WorkflowRun).where(WorkflowRun.workflow_id == workflow_id).order_by(WorkflowRun.started_at.desc()).limit(limit)
            rows = s.execute(stmt).scalars().all()
            return [self._serialize_run(r) for r in rows]

    def run(self, workflow_id: str, trigger: str = "manual", approved: bool = False) -> dict:
        workflow = self.get(workflow_id)
        if not workflow:
            raise ValueError("Workflow not found")
        with self.db.session() as s:
            row = WorkflowRun(workflow_id=workflow_id, trigger=trigger, status="running", log=[], output={"context": {}})
            s.add(row)
            s.flush()
            run_id = row.id
        return self._execute(workflow, run_id, approved=approved, start_index=0)

    def resume(self, run_id: str, approved: bool = True) -> dict:
        with self.db.session() as s:
            row = s.get(WorkflowRun, run_id)
            if not row:
                raise ValueError("Workflow run not found")
            if row.status != "awaiting_approval":
                raise ValueError("This run is not waiting for approval")
            workflow_id = row.workflow_id
            context = dict((row.output or {}).get("context") or {})
            start_index = int((row.output or {}).get("next_index", 0))
        workflow = self.get(workflow_id)
        if not workflow:
            raise ValueError("Workflow not found")
        with self.db.session() as s:
            row = s.get(WorkflowRun, run_id)
            row.status = "running"
            row.output = {"context": context}
            row.finished_at = None
        return self._execute(workflow, run_id, approved=approved, start_index=start_index, context=context)

    def _execute(self, workflow: dict, run_id: str, *, approved: bool, start_index: int, context: dict | None = None) -> dict:
        context = context or {}
        steps = workflow.get("steps") or []
        log: list[dict] = []
        status = "done"
        pending_index = None
        for index in range(start_index, len(steps)):
            step = steps[index]
            kind = step.get("type")
            entry = {"index": index, "type": kind, "status": "running", "ts": datetime.now(timezone.utc).isoformat()}
            try:
                if kind == "approval":
                    if not approved:
                        entry["status"] = "awaiting_approval"
                        entry["message"] = step.get("message", "Approval required")
                        log.append(entry)
                        status = "awaiting_approval"
                        pending_index = index
                        break
                    entry["status"] = "approved"
                    log.append(entry)
                    continue
                if kind == "condition":
                    needle = str(step.get("contains", "")).lower()
                    text = str(context.get("last_output", "")).lower()
                    passed = needle in text if needle else True
                    entry["status"] = "passed" if passed else "skipped"
                    entry["contains"] = needle
                    log.append(entry)
                    if not passed:
                        continue
                else:
                    output = self._run_step(step, workflow, context, approved=approved)
                    context["last_output"] = output
                    context.setdefault("outputs", []).append({"step": index, "type": kind, "output": output})
                    entry["status"] = "done"
                    entry["output"] = output[:4000]
                    log.append(entry)
            except Exception as exc:  # noqa: BLE001 - record the failing step
                entry["status"] = "error"
                entry["error"] = str(exc)
                log.append(entry)
                status = "error"
                context["error"] = str(exc)
                break

        with self.db.session() as s:
            row = s.get(WorkflowRun, run_id)
            if row:
                previous = row.log or []
                row.log = previous + log
                row.status = status
                row.error = context.get("error", "")
                row.output = {"context": context, **({"next_index": pending_index} if pending_index is not None else {})}
                if status != "awaiting_approval":
                    row.finished_at = datetime.now(timezone.utc)
            result = self._serialize_run(s.get(WorkflowRun, run_id))
        return result

    def _run_step(self, step: dict, workflow: dict, context: dict, *, approved: bool) -> str:
        svc = self.services
        kind = step["type"]
        if kind == "agent":
            prompt = str(step.get("prompt", ""))
            previous = context.get("last_output")
            if previous and step.get("include_previous", True):
                prompt = f"{prompt}\n\nPrevious step output:\n{previous[:6000]}"
            result = asyncio.run(svc.agent.run(message=prompt, agent=step.get("agent") or "assistant"))
            if result.get("status") == "awaiting_approval":
                raise RuntimeError("The agent needs approval for an action. Run this step from the chat to approve it.")
            return result.get("content") or ""
        if kind == "scan":
            path = step.get("path")
            if not path:
                raise ValueError("Scan step needs a path")
            scan_id = svc.scanner.create_scan(path, bool(step.get("recursive", True)))
            stats = svc.scanner.scan_path(path, bool(step.get("recursive", True)), scan_id)
            return f"Scan {scan_id}: {stats}"
        if kind == "connector":
            if not approved:
                raise PermissionError("Connector steps need approval")
            account_id = step.get("account_id")
            action = step.get("action")
            if not account_id or not action:
                raise ValueError("Connector step needs account_id and action")
            result = asyncio.run(svc.connectors.execute(account_id, action, step.get("params") or {}, approved=True))
            return str(result)[:8000]
        if kind == "output":
            label = step.get("label", "result")
            return f"{label}: {context.get('last_output', '')}"
        if kind == "browser":
            if not approved:
                raise PermissionError("Browser steps need approval")
            actions = step.get("actions") or []
            if not actions:
                raise ValueError("Browser step needs actions")
            if not svc.computer.enabled:
                svc.computer.sync_permissions()
            result = asyncio.run(svc.operator.run_browser_actions(actions, approved=True))
            if result.get("status") != "completed":
                raise RuntimeError(result.get("error") or "Browser step failed")
            return str(result)[:8000]
        if kind == "desktop":
            if not approved:
                raise PermissionError("Desktop steps need approval")
            target = step.get("target")
            if not target:
                raise ValueError("Desktop step needs a target")
            return str(svc.local_computer.open_target(target, approved=True))
        if kind == "notify":
            return str(svc.notifications.create(
                step.get("title", "Workflow notification"), body=step.get("body", ""),
                kind="workflow", level=step.get("level", "info"), source="workflow",
            ))
        if kind == "wait":
            import time as _time

            _time.sleep(max(0.0, min(float(step.get("seconds", 1)), 300.0)))
            return "waited"
        if kind == "file_review":
            report = svc.operator.files.review(step.get("path") or ".")
            return f"Files: {report['file_count']} · duplicates: {len(report['duplicates'])} · suggestions: {'; '.join(report['suggestions'])}"[:8000]
        raise ValueError(f"Unsupported step type: {kind}")
