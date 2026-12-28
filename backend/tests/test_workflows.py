"""Workflow tests: validation, agent steps, approval stop/resume, run logs."""
from __future__ import annotations

import pytest


def test_create_and_validate(services):
    flow = services.workflows.create(
        name="Weekly report",
        steps=[{"type": "agent", "prompt": "Summarize the project"}, {"type": "output", "label": "report"}],
        trigger={"type": "manual"},
    )
    assert flow["id"]
    assert len(flow["steps"]) == 2
    with pytest.raises(ValueError):
        services.workflows.create(name="Bad", steps=[])
    with pytest.raises(ValueError):
        services.workflows.create(name="Bad", steps=[{"type": "nope"}])


def test_run_agent_step(services, monkeypatch):
    async def fake_run(**kwargs):
        assert kwargs["agent"] == "research"
        return {"content": "Project is on track", "status": "done"}

    monkeypatch.setattr(services.agent, "run", fake_run)
    flow = services.workflows.create(
        name="Check",
        steps=[{"type": "agent", "agent": "research", "prompt": "how is the project"}, {"type": "output", "label": "summary"}],
    )
    run = services.workflows.run(flow["id"], "test", approved=True)
    assert run["status"] == "done"
    assert run["log"][0]["status"] == "done"
    assert "Project is on track" in run["log"][0]["output"]
    assert run["output"]["context"]["last_output"]


def test_approval_step_stops_and_resumes(services, monkeypatch):
    async def fake_run(**kwargs):
        return {"content": "draft ready", "status": "done"}

    monkeypatch.setattr(services.agent, "run", fake_run)
    flow = services.workflows.create(
        name="Approved report",
        steps=[
            {"type": "agent", "prompt": "write a report"},
            {"type": "approval", "message": "Send the report?"},
            {"type": "agent", "prompt": "finish the report"},
        ],
    )
    run = services.workflows.run(flow["id"], "test", approved=False)
    assert run["status"] == "awaiting_approval"
    assert run["output"]["next_index"] == 1
    assert len(run["log"]) == 2

    resumed = services.workflows.resume(run["id"], approved=True)
    assert resumed["status"] == "done"
    assert len(resumed["log"]) >= 3


def test_condition_skips(services, monkeypatch):
    async def fake_run(**kwargs):
        return {"content": "all clear", "status": "done"}

    monkeypatch.setattr(services.agent, "run", fake_run)
    flow = services.workflows.create(
        name="Conditional",
        steps=[
            {"type": "agent", "prompt": "check status"},
            {"type": "condition", "contains": "error"},
            {"type": "output", "label": "alert"},
        ],
    )
    run = services.workflows.run(flow["id"])
    statuses = [entry["status"] for entry in run["log"]]
    assert "skipped" in statuses
    assert run["status"] == "done"


def test_delete_workflow(services):
    flow = services.workflows.create(name="Temp", steps=[{"type": "output", "label": "x"}])
    assert services.workflows.delete(flow["id"]) is True
    assert services.workflows.get(flow["id"]) is None
