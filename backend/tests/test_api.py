"""API tests with TestClient."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app


@pytest.fixture
def client(services):
    app = create_app()
    return TestClient(app)


def test_health_no_token(client):
    r = client.get("/api/health")
    assert r.status_code == 200


def test_bootstrap_returns_token(client, services):
    r = client.get("/api/bootstrap")
    assert r.status_code == 200
    assert r.json()["token"] == services.settings.api_token


def _headers(services):
    return {"X-LOOP-Token": services.settings.api_token}


def test_auth_required(client):
    r = client.get("/api/providers")
    assert r.status_code == 401


def test_list_providers(client, services):
    r = client.get("/api/providers", headers=_headers(services))
    assert r.status_code == 200
    assert r.json() == []


def test_create_provider(client, services):
    r = client.post("/api/providers", headers=_headers(services), json={
        "name": "Test", "kind": "openai_compatible", "base_url": "https://x/v1", "api_key": "sk-test123456"
    })
    assert r.status_code == 200
    p = r.json()
    assert p["has_key"] is True
    assert p["name"] == "Test"


def test_scan_endpoint(client, services, fixtures_dir):
    (fixtures_dir / "a.py").write_text('key = "AKIAIOSFODNN7EXAMPLE"\n')
    services.authorize_dir(str(fixtures_dir))
    r = client.post("/api/security/scans", headers=_headers(services), json={"path": str(fixtures_dir), "recursive": True})
    assert r.status_code == 200
    data = r.json()
    assert "scan_id" in data
    # wait for background task via direct scan
    stats = services.scanner.scan_path(str(fixtures_dir), True, scan_id=data["scan_id"])
    assert stats["findings"] >= 1


def test_dashboard(client, services):
    r = client.get("/api/security/dashboard", headers=_headers(services))
    assert r.status_code == 200
    assert "total_scans" in r.json()


def test_connectors_specs(client, services):
    r = client.get("/api/connectors/specs", headers=_headers(services))
    assert r.status_code == 200
    ids = [s["id"] for s in r.json()]
    assert "google-drive" in ids
def test_spa_static_serving(client):
    """The catch-all must serve binary assets with the right content type,
    answer HEAD, and never read arbitrary files as HTML."""
    static_root = __import__("pathlib").Path(__file__).resolve().parents[2] / "frontend" / "out"
    if not (static_root / "index.html").is_file():
        pytest.skip("frontend static export not built")
    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    r = client.get("/favicon.ico")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/x-icon"
    assert r.content[:4] not in (b"\x00\x00\x01\x00", b"") or len(r.content) > 100
    assert client.head("/security").status_code == 200
    assert client.get("/missing-asset.png").status_code == 404
    # path traversal out of frontend/out must not leak source files
    r = client.get("/..%2F..%2Fbackend%2Fapi%2Fapp.py")
    assert r.status_code == 404 or "FastAPI" not in r.text[:200]
