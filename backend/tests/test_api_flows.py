"""API tests for routers fixed/extended: remediation propose, email delete, chat approvals."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app


@pytest.fixture
def client(services):
    return TestClient(create_app())


def _h(services):
    return {"X-LOOP-Token": services.settings.api_token}


def test_remediation_propose_and_records(client, services, fixtures_dir, tmp_path):
    f = fixtures_dir / "leak.py"
    f.write_text('key = "AKIAIOSFODNN7EXAMPLE"\nprint(key)\n')
    services.authorize_dir(str(fixtures_dir))
    scan_id = services.scanner.create_scan(str(fixtures_dir), True)
    services.scanner.scan_path(str(fixtures_dir), True, scan_id=scan_id)
    scan = services.scanner.get_scan(scan_id)
    finding = next(f for f in scan["findings"] if f["auto_remediable"])
    out_dir = tmp_path / "cleaned"
    r = client.post("/api/remediation/propose", headers=_h(services), json={"finding": finding, "output_dir": str(out_dir)})
    assert r.status_code == 200, r.text
    prop = r.json()
    assert prop["automatable"] is True
    assert prop["patch"]

    r2 = client.post("/api/remediation/apply", headers=_h(services), json={"proposal": prop, "scan_id": scan_id, "verify": True})
    assert r2.status_code == 200, r2.text
    res = r2.json()
    assert res["status"] in ("applied", "verified")
    # original is untouched
    assert "AKIAIOSFODNN7EXAMPLE" in f.read_text()
    # output is clean
    assert "AKIAIOSFODNN7EXAMPLE" not in open(res["output_path"]).read()

    records = client.get("/api/remediation/records", headers=_h(services))
    assert records.status_code == 200 and len(records.json()) >= 1


def test_email_drafts_crud(client, services):
    # Create a draft directly (no Gmail connected -> email service requires account,
    # so this test only verifies the router's delete/list surface responses).
    r = client.get("/api/email/drafts", headers=_h(services))
    assert r.status_code == 200
    assert r.json() == []
    r2 = client.delete("/api/email/drafts/does-not-exist", headers=_h(services))
    assert r2.status_code == 404


def test_chat_accepts_approvals_field(client, services, monkeypatch):
    from backend.providers.adapters import ChatResult

    async def fake_chat(*a, **kw):
        return ChatResult(text="ok", tool_calls=[])

    monkeypatch.setattr(services.providers, "chat", fake_chat)
    r = client.post("/api/chat/run", headers=_h(services), json={"message": "hi", "approvals": [], "resume": False})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "done"
    assert body["content"] == "ok"


def test_chat_stream_shape(client, services, monkeypatch):
    from backend.providers.adapters import ChatChunk

    async def fake_stream(*a, **kw):
        yield ChatChunk(text="Hello ")
        yield ChatChunk(text="world")

    monkeypatch.setattr(services.providers, "stream_chat", fake_stream)
    with client.stream("POST", "/api/chat/stream", headers=_h(services), json={"message": "hi"}) as res:
        assert res.status_code == 200
        body = "".join(res.iter_text())
    assert '"token": "Hello "' in body or '"token":"Hello "' in body
    assert '"done": true' in body or '"done":true' in body
