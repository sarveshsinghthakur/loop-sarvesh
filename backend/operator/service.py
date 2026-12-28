"""Facade that wires the operator services into the existing container."""
from __future__ import annotations

import asyncio

from backend.computer.adapter import coerce_action
from backend.operator import builder as builder_mod
from backend.operator import planner as planner_mod
from backend.operator.browser_intel import BrowserIntelligence
from backend.operator.context import ContextService
from backend.operator.file_review import FileReviewService
from backend.operator.healing import HealingExecutor
from backend.operator.macros import MacroService
from backend.operator.notifications import NotificationService
from backend.operator.recorder import RecorderService
from backend.operator.sharing import SharingService
from backend.operator.tasks import TaskService
from backend.operator.team import TeamService


class OperatorService:
    def __init__(self, services):
        self.services = services
        db = services.db
        bus = getattr(services, "bus", None)
        self.tasks = TaskService(db, bus)
        self.context = ContextService(db)
        self.notifications = NotificationService(db, bus)
        self.recorder = RecorderService(db, services)
        self.macros = MacroService(db, services)
        self.team = TeamService(db, services)
        self.browser = BrowserIntelligence(services.computer)
        self.files = FileReviewService(db, services.settings)
        self.sharing = SharingService(db, services.settings)
        # Convenience aliases used by macros/team/workflows.
        services.operator_tasks = self.tasks
        services.operator_context = self.context
        services.notifications = self.notifications

    # ------------------------------------------------------------- browser
    async def run_browser_actions(self, actions: list, *, approved: bool = False, task_id: str | None = None, start_index: int = 0) -> dict:
        heal = HealingExecutor(self.services.computer, task_service=self.tasks, notifications=self.notifications)
        objs = [coerce_action(a) for a in actions]
        return await heal.run(objs, approved=approved, task_id=task_id, start_index=start_index)

    def run_browser(
        self, actions: list, *, approved: bool = False, name: str = "Browser task",
        task_kind: str = "computer", resume_task_id: str | None = None,
    ) -> dict:
        objs = [coerce_action(a) for a in actions]
        start_index = 0
        if resume_task_id:
            task = self.tasks.get(resume_task_id)
            if not task:
                raise ValueError("Task not found")
            start_index = int(task.get("current_step", 0))
            task_id = resume_task_id
        else:
            task = self.tasks.create(
                name=name, kind=task_kind, agent="computer", environment="browser",
                steps=[{"title": f"{a.type}: {a.target or a.value}"[:200], "status": "pending"} for a in objs],
            )
            task_id = task["id"]
        result = asyncio.run(self.run_browser_actions(objs, approved=approved, task_id=task_id, start_index=start_index))
        return {"task": self.tasks.get(task_id), "result": result}

    # --------------------------------------------------------------- plans
    def plan_task(self, objective: str, *, agent: str = "") -> dict:
        tools = [t.name for t in self.services.tools.list()] if hasattr(self.services.tools, "list") else []
        plan = planner_mod.build_plan(objective, context=self.context.get(), available_tools=tools, agent=agent)
        task = self.tasks.create(
            name=f"Plan: {objective[:80]}", objective=objective, kind="plan",
            agent=agent, environment=plan["environment"], steps=plan["steps"],
        )
        self.tasks.set_status(task["id"], "WAITING_FOR_APPROVAL", "Plan ready for review", detail={"risks": plan["risks"]})
        self.notifications.create("Plan ready for approval", body=objective[:300], kind="approval", level="info", source="planner")
        return {"task": self.tasks.get(task["id"]), "plan": plan}

    def _plan_from_task(self, task_id: str) -> tuple[dict, dict]:
        task = self.tasks.get(task_id)
        if not task or task.get("kind") != "plan":
            raise ValueError("Plan task not found")
        return task, {"objective": task["objective"], "steps": task["steps"], "editable": True}

    def approve_plan(self, task_id: str, *, indexes: list[int] | None = None, approve_all: bool = False) -> dict:
        task, plan = self._plan_from_task(task_id)
        plan = planner_mod.approve_steps(plan, indexes, approve_all=approve_all)
        self.tasks.update_steps(task_id, plan["steps"])
        self.tasks.event(task_id, "approval", "Plan approved" if approve_all or indexes is None else f"Steps approved: {indexes}")
        if task["status"] == "WAITING_FOR_APPROVAL" and not planner_mod.pending_approval(plan):
            self.tasks.set_status(task_id, "PENDING", "All steps approved; ready to execute")
        return {"task": self.tasks.get(task_id), "plan": plan}

    def edit_plan(self, task_id: str, *, steps: list | None = None, skip_index: int | None = None, instruction: str | None = None) -> dict:
        task, plan = self._plan_from_task(task_id)
        if steps is not None:
            plan = planner_mod.update_steps(plan, steps)
        if skip_index is not None:
            plan = planner_mod.skip_step(plan, skip_index)
        if instruction:
            plan = planner_mod.add_instruction(plan, instruction)
        self.tasks.update_steps(task_id, plan["steps"])
        return {"task": self.tasks.get(task_id), "plan": plan}

    # -------------------------------------------------------------- builder
    @staticmethod
    def builder_validate(graph: dict) -> dict:
        return builder_mod.validate_graph(graph)

    @staticmethod
    def builder_compile(graph: dict, *, name: str = "", description: str = "") -> dict:
        return builder_mod.compile_graph(graph, name=name, description=description)

    def builder_save(self, graph: dict, *, name: str = "", description: str = "", enabled: bool = True) -> dict:
        compiled = builder_mod.compile_graph(graph, name=name, description=description)
        return self.services.workflows.create(
            name=compiled["name"], description=compiled["description"],
            trigger=compiled["trigger"], steps=compiled["steps"], enabled=enabled,
        )

    def builder_from_text(self, text: str) -> dict:
        result = builder_mod.from_text(text, context=self.context.get())
        result["compiled"] = builder_mod.compile_graph(result["graph"], name=result["name"])
        return result

    # ----------------------------------------------------- permission view
    def permissions_summary(self) -> dict:
        svc = self.services
        perms = svc.local_computer.permissions()
        adapter = svc.computer
        return {
            "computer": {
                "enabled": bool(adapter.enabled), "allowlist": sorted(adapter.allowlist),
                "emergency_stop": bool(adapter._emergency_stop),
                "available": adapter.available()[0], "reason": adapter.available()[1],
            },
            "local": perms,
            "transfer_limit_mb": int(getattr(svc.settings, "operator_transfer_max_mb", 25) or 25),
            "filesystem_allowlist": list(svc.settings.allowed_dirs),
            "agents": [
                {"id": a["id"], "name": a["name"], "permissions": a["permissions"], "tools": a["tools"], "enabled": a["enabled"]}
                for a in svc.agent_manager.list()
            ],
        }
