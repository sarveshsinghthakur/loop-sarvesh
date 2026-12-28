"""CLI slash-command tests for the operator features."""
from __future__ import annotations

import asyncio

from backend.commands import execute_command


def run(svc, text: str) -> dict:
    return asyncio.run(execute_command(svc, text, surface="cli"))


def test_record_and_save_from_cli(services):
    started = run(services, "/record start cli-flow")
    assert started["ok"] is True
    added = run(services, '/record add navigate https://example.com')
    assert added["ok"] is True
    stopped = run(services, "/record stop")
    assert stopped["data"]["status"] == "stopped"
    saved = run(services, "/record save cli flow")
    assert saved["ok"] is True
    listed = run(services, "/workflows")
    assert "cli flow" in listed["output"]


def test_tasks_and_reports_show_operator_tasks(services):
    task = services.operator.tasks.create(name="CLI task", steps=[{"title": "one"}])
    services.operator.tasks.set_status(task["id"], "RUNNING", "started")
    listed = run(services, "/tasks")
    assert task["id"][:8] in listed["output"]
    report = run(services, f"/reports show {task['id']}")
    assert "Task report" in report["output"]
    stopped = run(services, f"/tasks stop {task['id']}")
    assert stopped["ok"] is True
    assert services.operator.tasks.get(task["id"])["status"] == "CANCELLED"


def test_macro_plan_and_permissions_cli(services):
    created = run(services, '/macro create {"name":"climacro","steps":[{"type":"notify","title":"cli"}]}')
    assert created["ok"] is True
    ran = run(services, "/macro run climacro --approve")
    assert ran["ok"] is True
    assert ran["data"]["task"]["status"] == "COMPLETED"

    plan = run(services, "/plan open https://example.com and take a screenshot")
    assert plan["ok"] is True
    task_id = plan["data"]["task"]["id"]
    approved = run(services, f"/plan approve {task_id}")
    assert approved["ok"] is True

    perms = run(services, "/permissions")
    assert "Browser automation" in perms["output"]


def test_agents_team_and_notifications_cli(services):
    roles = run(services, "/agents team")
    assert roles["ok"] is True
    assert "verification" in roles["output"]

    services.operator.notifications.create("CLI note")
    notes = run(services, "/notifications")
    assert "CLI note" in notes["output"]
    marked = run(services, "/notifications read")
    assert marked["ok"] is True
