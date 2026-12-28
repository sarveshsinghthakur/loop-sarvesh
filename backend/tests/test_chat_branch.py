"""Branch and trim endpoints for the chat UI."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.database.models import Conversation, Message


@pytest.fixture
def client(services):
    return TestClient(create_app())


def _h(services):
    return {"X-LOOP-Token": services.settings.api_token}


def _seed(services, title="Root chat"):
    with services.db.session() as s:
        c = Conversation(title=title, agent="assistant", model="")
        s.add(c)
        s.flush()
        for role, text in [("user", "first"), ("assistant", "answer one"), ("user", "second"), ("assistant", "answer two")]:
            s.add(Message(conversation_id=c.id, role=role, content=text))
        return c.id


def test_branch_copies_all_messages(client, services):
    cid = _seed(services)
    r = client.post(f"/api/chat/conversations/{cid}/branch", json={}, headers=_h(services))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["id"] != cid
    assert [m["content"] for m in data["messages"]] == ["first", "answer one", "second", "answer two"]
    assert data["title"] == "Root chat"


def test_branch_keeps_first_n_and_leaves_source(client, services):
    cid = _seed(services)
    r = client.post(f"/api/chat/conversations/{cid}/branch", json={"keep": 2}, headers=_h(services))
    assert r.status_code == 200, r.text
    data = r.json()
    assert [m["content"] for m in data["messages"]] == ["first", "answer one"]
    src = client.get(f"/api/chat/conversations/{cid}", headers=_h(services))
    assert len(src.json()["messages"]) == 4


def test_branch_missing_conversation(client, services):
    r = client.post("/api/chat/conversations/nope/branch", json={}, headers=_h(services))
    assert r.status_code == 404


def test_trim_removes_tail(client, services):
    cid = _seed(services)
    r = client.post(f"/api/chat/conversations/{cid}/trim", json={"keep": 2}, headers=_h(services))
    assert r.status_code == 200, r.text
    assert r.json()["removed"] == 2
    left = client.get(f"/api/chat/conversations/{cid}", headers=_h(services)).json()["messages"]
    assert [m["content"] for m in left] == ["first", "answer one"]


def test_trim_clamps_large_keep(client, services):
    cid = _seed(services)
    r = client.post(f"/api/chat/conversations/{cid}/trim", json={"keep": 99}, headers=_h(services))
    assert r.status_code == 200
    assert r.json()["removed"] == 0
