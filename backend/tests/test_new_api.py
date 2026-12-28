"""API tests for the new routers (schedules, themes, agents, workflows, voice, images, coding)."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app


@pytest.fixture
def client(services):
    return TestClient(create_app())


def _h(services):
    return {"X-LOOP-Token": services.settings.api_token}


def test_new_routes_require_token(client):
    for path in ("/api/schedules", "/api/themes", "/api/agent-manager", "/api/workflows", "/api/voice/config", "/api/images/config"):
        assert client.get(path).status_code == 401


def test_schedule_flow(client, services):
    r = client.post("/api/schedules/parse", headers=_h(services), json={"text": "remind me every morning at 9"})
    assert r.status_code == 200
    assert r.json()["schedule"] == {"type": "daily", "hour": 9, "minute": 0}

    ambiguous = client.post("/api/schedules", headers=_h(services), json={"text": "remind me to stretch"})
    assert ambiguous.status_code == 200
    assert ambiguous.json()["needs_confirmation"] is True

    created = client.post("/api/schedules", headers=_h(services), json={"text": "remind me every morning at 9", "confirm": True})
    assert created.status_code == 200
    task = created.json()["task"]

    listed = client.get("/api/schedules", headers=_h(services)).json()
    assert any(t["id"] == task["id"] for t in listed)

    paused = client.post(f"/api/schedules/{task['id']}/pause", headers=_h(services))
    assert paused.json()["paused"] is True
    resumed = client.post(f"/api/schedules/{task['id']}/resume", headers=_h(services))
    assert resumed.json()["enabled"] is True
    assert client.delete(f"/api/schedules/{task['id']}", headers=_h(services)).json()["ok"] is True


def test_themes_flow(client, services):
    data = client.get("/api/themes", headers=_h(services)).json()
    assert len(data["themes"]) == 10
    assert client.post("/api/themes/nord/activate", headers=_h(services)).json()["id"] == "nord"
    active = client.get("/api/themes/active", headers=_h(services)).json()
    assert active["id"] == "nord"
    saved = client.post("/api/themes", headers=_h(services), json={"name": "API Theme", "tokens": {"bg": "#010203"}})
    assert saved.status_code == 200
    assert saved.json()["id"] == "api-theme"


def test_agent_manager_flow(client, services):
    listed = client.get("/api/agent-manager", headers=_h(services)).json()
    assert any(a["id"] == "coding" for a in listed)
    created = client.post("/api/agent-manager", headers=_h(services), json={"name": "Review Bot", "instructions": "Review code."})
    assert created.status_code == 200
    agent_id = created.json()["id"]
    updated = client.patch(f"/api/agent-manager/{agent_id}", headers=_h(services), json={"enabled": False})
    assert updated.json()["enabled"] is False
    assert client.delete(f"/api/agent-manager/{agent_id}", headers=_h(services)).json()["ok"] is True


def test_workflow_flow(client, services, monkeypatch):
    async def fake_run(**kwargs):
        return {"content": "report ready", "status": "done"}

    monkeypatch.setattr(services.agent, "run", fake_run)
    created = client.post("/api/workflows", headers=_h(services), json={
        "name": "API workflow",
        "steps": [{"type": "agent", "prompt": "write a report"}, {"type": "output", "label": "report"}],
    })
    assert created.status_code == 200
    wid = created.json()["id"]
    run = client.post(f"/api/workflows/{wid}/run?approved=true", headers=_h(services))
    assert run.status_code == 200
    assert run.json()["status"] == "done"
    runs = client.get("/api/workflows/runs", headers=_h(services)).json()
    assert any(r["workflow_id"] == wid for r in runs)


def test_voice_and_image_config(client, services):
    cfg = client.get("/api/voice/config", headers=_h(services)).json()
    assert cfg["provider"] == "gemini"
    updated = client.put("/api/voice/config", headers=_h(services), json={"enabled": True})
    assert updated.json()["enabled"] is True

    img = client.get("/api/images/config", headers=_h(services)).json()
    assert "providers" in img
    put = client.put("/api/images/config", headers=_h(services), json={"default_ratio": "16:9"})
    assert put.json()["default_ratio"] == "16:9"


def test_coding_analyze(client, services, fixtures_dir):
    services.authorize_dir(str(fixtures_dir))
    (fixtures_dir / "main.py").write_text("print('x')\n")
    r = client.post("/api/coding/analyze", headers=_h(services), json={"root": str(fixtures_dir)})
    assert r.status_code == 200
    assert r.json()["file_count"] == 1
