"""Named macros with an explicit, validated schema.

Macros are data, not generated Python. Supported steps: browser actions,
opening an allowlisted app/URL, waiting, conditions, bounded loops, approval
gates, notifications and outputs. Every run is a real task with a timeline,
and browser actions go through the self-healing executor.
"""
from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone

from sqlalchemy import select

from backend.computer.adapter import coerce_action
from backend.database.db import Database
from backend.database.models import OperatorMacro

MAX_STEPS = 200
MAX_LOOP = 100
STEP_TYPES = ("browser", "open", "wait", "condition", "loop", "approval", "notify", "output")
_CONDITION_OPS = ("equals", "not_equals", "contains", "not_contains", "exists", "missing")


def _iso(value):
    return value.isoformat() if value else None


def interpolate(value, context: dict):
    """Replace ${name} placeholders. Unknown names raise; secrets never live here."""
    if isinstance(value, str):
        def repl(match):
            name = match.group(1)
            if name not in context:
                raise ValueError(f"Macro variable '${{{name}}}' has no value")
            return str(context[name])
        return re.sub(r"\$\{([A-Za-z0-9_.-]+)\}", repl, value)
    if isinstance(value, list):
        return [interpolate(v, context) for v in value]
    if isinstance(value, dict):
        return {k: interpolate(v, context) for k, v in value.items()}
    return value


def _validate_steps(steps: list, depth: int = 0) -> list:
    if depth > 3:
        raise ValueError("Macro nesting is too deep (max 3)")
    if not isinstance(steps, list) or not steps:
        raise ValueError("A macro needs at least one step")
    if len(steps) > MAX_STEPS:
        raise ValueError(f"A macro supports at most {MAX_STEPS} steps")
    clean = []
    for i, step in enumerate(steps):
        if not isinstance(step, dict):
            raise ValueError(f"Step {i + 1} is not an object")
        kind = str(step.get("type", "")).strip().lower()
        if kind not in STEP_TYPES:
            raise ValueError(f"Step {i + 1}: unknown type '{kind}'. Use one of {STEP_TYPES}")
        if kind == "browser":
            actions = step.get("actions") or []
            if not isinstance(actions, list) or not actions:
                raise ValueError(f"Step {i + 1}: browser steps need actions")
            try:
                clean_actions = [coerce_action(a).__dict__ for a in actions]
            except Exception as exc:  # noqa: BLE001
                raise ValueError(f"Step {i + 1}: invalid browser action: {exc}")
            clean.append({**step, "type": kind, "actions": clean_actions})
            continue
        if kind == "open":
            if not step.get("target"):
                raise ValueError(f"Step {i + 1}: open steps need a target")
        if kind == "condition":
            if step.get("op", "contains") not in _CONDITION_OPS:
                raise ValueError(f"Step {i + 1}: unknown condition op '{step.get('op')}'")
            if not step.get("key"):
                raise ValueError(f"Step {i + 1}: conditions need a key (context, last_output or a variable)")
            clean.append({**step, "type": kind, "then": _validate_steps(step.get("then") or [], depth + 1) if step.get("then") else []})
            continue
        if kind == "loop":
            limit = int(step.get("limit", 3))
            if not (1 <= limit <= MAX_LOOP):
                raise ValueError(f"Step {i + 1}: loop limit must be 1..{MAX_LOOP}")
            clean.append({**step, "type": kind, "limit": limit, "steps": _validate_steps(step.get("steps") or [], depth + 1)})
            continue
        if kind == "wait":
            seconds = float(step.get("seconds", 1))
            if not (0 <= seconds <= 300):
                raise ValueError(f"Step {i + 1}: wait must be 0..300 seconds")
        if kind == "notify" and not step.get("title"):
            raise ValueError(f"Step {i + 1}: notifications need a title")
        clean.append({**step, "type": kind})
    return clean


def validate_macro(payload: dict) -> dict:
    name = str(payload.get("name", "")).strip()
    if not name:
        raise ValueError("A macro needs a name")
    steps = _validate_steps(payload.get("steps") or [])
    inputs = payload.get("inputs") or []
    if not isinstance(inputs, list):
        raise ValueError("inputs must be a list")
    variables = payload.get("variables") or {}
    if not isinstance(variables, dict):
        raise ValueError("variables must be an object")
    return {
        "name": name,
        "description": str(payload.get("description", "")),
        "inputs": [str(i) for i in inputs],
        "variables": {str(k): str(v) for k, v in variables.items()},
        "steps": steps,
        "tags": [str(t) for t in (payload.get("tags") or [])],
    }


class MacroService:
    def __init__(self, db: Database, services=None):
        self.db = db
        self._services = services

    @property
    def services(self):
        if self._services is None:
            from backend.services.container import get_services

            self._services = get_services()
        return self._services

    @staticmethod
    def _serialize(row: OperatorMacro) -> dict:
        return {
            "id": row.id, "name": row.name, "description": row.description,
            "inputs": row.inputs or [], "variables": row.variables or {},
            "steps": row.steps or [], "tags": row.tags or [],
            "created_at": _iso(row.created_at), "updated_at": _iso(row.updated_at),
        }

    def list(self) -> list[dict]:
        with self.db.session() as s:
            return [self._serialize(r) for r in s.execute(select(OperatorMacro).order_by(OperatorMacro.name)).scalars().all()]

    def get(self, macro_id: str) -> dict | None:
        with self.db.session() as s:
            row = s.get(OperatorMacro, macro_id)
            if not row:
                row = s.execute(select(OperatorMacro).where(OperatorMacro.name == macro_id)).scalars().first()
            return self._serialize(row) if row else None

    def create(self, payload: dict) -> dict:
        clean = validate_macro(payload)
        with self.db.session() as s:
            if s.execute(select(OperatorMacro).where(OperatorMacro.name == clean["name"])).scalars().first():
                raise ValueError("A macro with that name already exists")
            row = OperatorMacro(**clean)
            s.add(row)
            s.flush()
            return self._serialize(row)

    def update(self, macro_id: str, payload: dict) -> dict:
        with self.db.session() as s:
            row = s.get(OperatorMacro, macro_id)
            if not row:
                raise ValueError("Macro not found")
            merged = {
                "name": payload.get("name", row.name),
                "description": payload.get("description", row.description),
                "inputs": payload.get("inputs", row.inputs),
                "variables": payload.get("variables", row.variables),
                "steps": payload.get("steps", row.steps),
                "tags": payload.get("tags", row.tags),
            }
            clean = validate_macro(merged)
            for key, value in clean.items():
                setattr(row, key, value)
            return self._serialize(row)

    def delete(self, macro_id: str) -> bool:
        with self.db.session() as s:
            row = s.get(OperatorMacro, macro_id)
            if not row:
                return False
            s.delete(row)
            return True

    # ------------------------------------------------------------------- run
    def run(self, macro_id: str, *, inputs: dict | None = None, approved: bool = False) -> dict:
        macro = self.get(macro_id)
        if not macro:
            raise ValueError("Macro not found")
        missing = [name for name in macro["inputs"] if name not in (inputs or {})]
        if missing:
            raise ValueError(f"Missing macro inputs: {', '.join(missing)}")
        context = {**macro["variables"], **(inputs or {})}
        task = self.services.operator_tasks.create(
            name=f"Macro: {macro['name']}", objective=macro["description"],
            kind="macro", agent="operator", environment="computer",
            steps=[{"title": f"Step {i + 1}: {s['type']}", "status": "pending"} for i, s in enumerate(macro["steps"])],
        )
        task_id = task["id"]
        self.services.operator_tasks.set_status(task_id, "RUNNING", "Macro started")
        run = asyncio.run(self._run_steps(macro["steps"], context, task_id, approved))
        status = "COMPLETED" if run["ok"] else "FAILED"
        self.services.operator_tasks.set_status(task_id, status, run.get("error", "Macro finished"), detail={"result": run})
        return {"task": self.services.operator_tasks.get(task_id), "result": run}

    async def _run_steps(self, steps: list, context: dict, task_id: str, approved: bool) -> dict:
        outputs: list = []
        for index, step in enumerate(steps):
            if self.services.operator_tasks.is_cancelled(task_id):
                return {"ok": False, "error": "stopped", "outputs": outputs}
            await self.services.operator_tasks.wait_if_paused(task_id)
            kind = step["type"]
            try:
                if kind == "browser":
                    actions = [interpolate(a, context) for a in step["actions"]]
                    result = await self.services.operator.run_browser_actions(actions, approved=approved, task_id=task_id)
                    if result.get("status") != "completed":
                        raise RuntimeError(result.get("error") or "browser run failed")
                    outputs.append(result)
                elif kind == "open":
                    target = interpolate(step["target"], context)
                    outputs.append(self.services.local_computer.open_target(target, approved=approved))
                elif kind == "wait":
                    await asyncio.sleep(float(step.get("seconds", 1)))
                elif kind == "approval":
                    if not approved:
                        raise RuntimeError(f"Approval needed: {step.get('message', 'macro approval step')}")
                elif kind == "notify":
                    outputs.append(self.services.notifications.create(
                        interpolate(step.get("title", "Macro"), context),
                        body=interpolate(step.get("body", ""), context),
                        kind="macro", level=step.get("level", "info"), source="macro",
                    ))
                elif kind == "output":
                    outputs.append({"output": interpolate(step.get("value", ""), context)})
                elif kind == "condition":
                    key = step["key"]
                    left = context.get(key, outputs[-1] if outputs else "")
                    right = interpolate(step.get("value", ""), context)
                    op = step.get("op", "contains")
                    passed = {
                        "equals": str(left) == str(right),
                        "not_equals": str(left) != str(right),
                        "contains": str(right).lower() in str(left).lower(),
                        "not_contains": str(right).lower() not in str(left).lower(),
                        "exists": bool(str(left).strip()),
                        "missing": not str(left).strip(),
                    }[op]
                    self.services.operator_tasks.event(task_id, "condition", f"{key} {op} {right}: {'pass' if passed else 'skip'}")
                    if not passed:
                        break
                    if step.get("then"):
                        nested = await self._run_steps(step["then"], context, task_id, approved)
                        outputs.append(nested)
                        if not nested["ok"]:
                            raise RuntimeError(nested.get("error", "nested step failed"))
                elif kind == "loop":
                    for iteration in range(int(step["limit"])):
                        if self.services.operator_tasks.is_cancelled(task_id):
                            return {"ok": False, "error": "stopped", "outputs": outputs}
                        nested = await self._run_steps(step["steps"], {**context, "iteration": iteration + 1}, task_id, approved)
                        outputs.append(nested)
                        if not nested["ok"]:
                            raise RuntimeError(nested.get("error", "loop step failed"))
                self.services.operator_tasks.step(task_id, index, status="done", message=f"{kind} done")
            except Exception as exc:  # noqa: BLE001
                self.services.operator_tasks.step(task_id, index, status="failed", message=str(exc))
                return {"ok": False, "error": str(exc), "outputs": outputs}
        return {"ok": True, "outputs": outputs}
