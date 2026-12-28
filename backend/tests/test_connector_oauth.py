"""Connector OAuth surface tests: auth-url is token-guarded, the browser
callback is public but only trusts a valid single-use state."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app


@pytest.fixture
def client(services):
    return TestClient(create_app())


def _h(services):
    return {"X-LOOP-Token": services.settings.api_token}


def test_auth_url_requires_token(client, services):
    r = client.post("/api/connectors/google/auth-url", json={"account_id": "nope"})
    assert r.status_code == 401


def test_callback_is_public_and_rejects_bad_state(client, services):
    # No token header: reachable (it is a browser redirect target), but an
    # unknown state is rejected.
    r = client.get("/api/connectors/google/callback?code=x&state=bogus", follow_redirects=False)
    assert r.status_code == 400
    assert r.json()["ok"] is False


def test_auth_url_requires_client_credentials(client, services):
    r = client.post("/api/connectors/accounts", headers=_h(services), json={
        "connector_id": "google-drive", "name": "Drive", "config": {},
    })
    assert r.status_code == 200, r.text
    acc = r.json()
    r2 = client.post("/api/connectors/google/auth-url", headers=_h(services), json={"account_id": acc["id"]})
    assert r2.status_code == 409
    assert "client_id_env" in str(r2.json()["detail"])


def test_auth_url_validates_return_to_origin(client, services):
    from backend.api.routers import connectors as conn_router

    r = client.post("/api/connectors/accounts", headers=_h(services), json={
        "connector_id": "google-drive", "name": "Drive",
        "config": {"client_id": "cid.apps.googleusercontent.com"}, "client_secret": "sec",
    })
    acc = r.json()
    # A malicious origin must be ignored (stored as empty), not echoed back.
    r2 = client.post("/api/connectors/google/auth-url", headers=_h(services),
                     json={"account_id": acc["id"], "return_to": "https://evil.example"})
    assert r2.status_code == 200, r2.text
    state = r2.json()["url"].split("state=")[1].split("&")[0]
    assert conn_router._pending_states[state]["origin"] == ""
    # Loopback dev origin is accepted.
    r3 = client.post("/api/connectors/google/auth-url", headers=_h(services),
                     json={"account_id": acc["id"], "return_to": "http://localhost:3000"})
    assert r3.status_code == 200
    state3 = r3.json()["url"].split("state=")[1].split("&")[0]
    assert conn_router._pending_states[state3]["origin"] == "http://localhost:3000"
