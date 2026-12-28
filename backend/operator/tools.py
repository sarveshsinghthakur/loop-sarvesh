"""Agent tools for the operator features (registered in the shared registry)."""
from __future__ import annotations


def register_operator_tools(tools, svc) -> None:
    @tools.tool(
        "operator_plan",
        "Build an editable execution plan (steps, risks, approvals) for a complex computer task. Does not execute it.",
        input_schema={"type": "object", "properties": {"goal": {"type": "string"}}, "required": ["goal"]},
        permissions=["connector.read"], timeout_s=30,
    )
    def operator_plan(goal: str):
        return svc.operator.plan_task(goal)

    @tools.tool(
        "operator_task_status",
        "Get the timeline, status and steps of an operator task.",
        input_schema={"type": "object", "properties": {"task_id": {"type": "string"}}, "required": ["task_id"]},
        permissions=["connector.read"], timeout_s=20,
    )
    def operator_task_status(task_id: str):
        task = svc.operator.tasks.get(task_id)
        if not task:
            return {"error": "Task not found"}
        return task

    @tools.tool(
        "operator_browser_run",
        "Run browser actions with self-healing recovery. Requires approval and an enabled allowlist.",
        input_schema={
            "type": "object",
            "properties": {
                "actions": {"type": "array", "items": {"type": "object"}},
                "approved": {"type": "boolean"},
            },
            "required": ["actions"],
        },
        permissions=["filesystem.write"], requires_approval=True, modifies_external=True, timeout_s=300,
    )
    def operator_browser_run(actions: list, approved: bool = True):
        import asyncio as _asyncio

        return _asyncio.run(svc.operator.run_browser_actions(actions, approved=approved))

    @tools.tool(
        "operator_context_search",
        "Search the saved computer context (apps, workspaces, websites, profiles).",
        input_schema={"type": "object", "properties": {"query": {"type": "string"}}, "required": []},
        permissions=["memory.read"], timeout_s=20,
    )
    def operator_context_search(query: str = ""):
        return svc.operator.context.search(query)

    @tools.tool(
        "operator_context_remember",
        "Save an approved computer preference (workspace, app, website). Never store credentials.",
        input_schema={
            "type": "object",
            "properties": {
                "workspace": {"type": "string"}, "browser": {"type": "string"},
                "apps": {"type": "array", "items": {"type": "string"}},
                "urls": {"type": "array", "items": {"type": "string"}},
            },
            "required": [],
        },
        permissions=["memory.write"], requires_approval=True, timeout_s=20,
    )
    def operator_context_remember(workspace: str | None = None, browser: str | None = None, apps: list | None = None, urls: list | None = None):
        return svc.operator.context.remember(workspace=workspace, browser=browser, apps=apps, urls=urls)

    @tools.tool(
        "operator_file_review",
        "Read-only review of a project folder: duplicates, large files, categories, config issues. Never deletes.",
        input_schema={"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        permissions=["filesystem.read"], timeout_s=120,
    )
    def operator_file_review(path: str):
        return svc.operator.files.review(path)

    @tools.tool(
        "operator_browser_audit",
        "Audit an allowlisted web page: console errors, broken images/links, forms, accessibility facts and a screenshot.",
        input_schema={"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
        permissions=["connector.read"], requires_approval=True, modifies_external=True, timeout_s=180,
    )
    def operator_browser_audit(url: str):
        import asyncio as _asyncio

        return _asyncio.run(svc.operator.browser.audit(url))

    @tools.tool(
        "operator_notify",
        "Create an in-app notification for a finished or failed task.",
        input_schema={"type": "object", "properties": {"title": {"type": "string"}, "body": {"type": "string"}, "level": {"type": "string"}}, "required": ["title"]},
        permissions=["connector.read"], timeout_s=20,
    )
    def operator_notify(title: str, body: str = "", level: str = "info"):
        return svc.notifications.create(title, body=body, kind="agent", level=level, source="agent")
