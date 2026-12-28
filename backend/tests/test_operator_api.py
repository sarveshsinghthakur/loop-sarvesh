"""API tests for /api/operator."""
from __future__ import annotations

from fastapi.testclient import TestClient

from backend.api.app import create_app


def _client(services) -> tuple[TestClient, dict]:
    return TestClient(create_app()), {"X-LOOP-Token": services.settings.api_token}


def test_operator_api_requires_token(services):
    client = TestClient(create_app())
    assert client.get("/api/operator/tasks").status_code == 401


def test_operator_tasks_context_and_permissions(services):
    client, headers = _client(services)
    created = client.post("/api/operator/tasks", headers=headers, json={"name": "Demo", "steps": [{"title": "one"}]})
    assert created.status_code == 200
    task_id = created.json()["id"]

    listed = client.get("/api/operator/tasks", headers=headers)
    assert listed.status_code == 200 and listed.json()["tasks"]

    paused = client.post(f"/api/operator/tasks/{task_id}/pause", headers=headers)
    assert paused.json()["status"] == "PAUSED"

    report = client.get(f"/api/operator/tasks/{task_id}/report", headers=headers)
    assert report.status_code == 200 and "Timeline" in report.json()["markdown"]

    context = client.put("/api/operator/context", headers=headers, json={"workspace": "C:/work"})
    assert context.status_code == 200 and context.json()["workspace"] == "C:/work"
    assert client.get("/api/operator/context/search", headers=headers, params={"q": "work"}).json()["hits"]

    perms = client.get("/api/operator/permissions", headers=headers)
    assert perms.status_code == 200 and "computer" in perms.json()


def test_operator_api_plans_macros_notifications(services):
    client, headers = _client(services)
    plan = client.post("/api/operator/plans", headers=headers, json={"objective": "Open https://example.com and take a screenshot"})
    assert plan.status_code == 200
    task_id = plan.json()["task"]["id"]
    approved = client.post(f"/api/operator/plans/{task_id}/approve", headers=headers, json={"approve_all": True})
    assert approved.status_code == 200

    macro = client.post("/api/operator/macros", headers=headers, json={
        "name": "api-macro",
        "steps": [{"type": "notify", "title": "API macro"}],
    })
    assert macro.status_code == 200
    run = client.post(f"/api/operator/macros/{macro.json()['id']}/run", headers=headers, json={"approved": False})
    assert run.status_code == 200
    assert run.json()["task"]["status"] == "COMPLETED"

    notes = client.get("/api/operator/notifications", headers=headers)
    assert notes.status_code == 200 and notes.json()["notifications"]


def test_operator_api_builder_and_recording(services):
    client, headers = _client(services)
    built = client.post("/api/operator/builder/from-text", headers=headers, json={
        "text": "Every day open https://example.com and create a report"
    })
    assert built.status_code == 200
    assert built.json()["compiled"]["trigger"]["type"] == "schedule"

    start = client.post("/api/operator/recordings/start", headers=headers, json={"name": "api-rec"})
    assert start.status_code == 200
    recording_id = start.json()["id"]
    event = client.post(f"/api/operator/recordings/{recording_id}/events", headers=headers, json={"type": "navigate", "target": "https://example.com"})
    assert event.status_code == 200
    stopped = client.post(f"/api/operator/recordings/{recording_id}/stop", headers=headers)
    assert stopped.json()["status"] == "stopped"
    script = client.get(f"/api/operator/recordings/{recording_id}/script", headers=headers)
    assert "page.goto" in script.json()["script"]
    saved = client.post(f"/api/operator/recordings/{recording_id}/save", headers=headers, json={"name": "api flow"})
    assert saved.status_code == 200 and saved.json()["steps"][0]["type"] == "approval"


def test_operator_api_bad_input_is_400(services):
    client, headers = _client(services)
    bad = client.post("/api/operator/macros", headers=headers, json={"name": "bad", "steps": [{"type": "loop", "limit": 500, "steps": []}]})
    assert bad.status_code == 400
    bad_graph = client.post("/api/operator/builder/compile", headers=headers, json={"graph": {"nodes": []}})
    assert bad_graph.status_code == 400
