"""Predefined connector catalog, Google OAuth wiring and connector regressions."""
from __future__ import annotations

import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.connectors import manager as manager_mod
from backend.connectors.base import BaseConnector


@pytest.fixture
def client(services):
    return TestClient(create_app())


def _h(services):
    return {"X-LOOP-Token": services.settings.api_token}


def test_catalog_includes_new_connectors(services):
    specs = {s["id"]: s for s in services.connectors.list_specs()}
    for cid in ("google-drive", "gmail", "google-calendar", "google-sheets",
                "slack", "discord", "notion", "github", "linear", "jira",
                "telegram", "local-fs", "custom-api"):
        assert cid in specs, cid
        assert specs[cid]["actions"], cid
        assert specs[cid]["auth_type"] in ("oauth2", "api_key", "none")
    assert "google-calendar" in specs["google-calendar"]["setup_help"].lower() or specs["google-calendar"]["setup_help"]
    assert any("spreadsheets" in sc for sc in specs["google-sheets"]["scopes"])


def test_all_registered_connectors_share_base_class():
    for cid, cls in manager_mod._REGISTRY.items():
        assert issubclass(cls, BaseConnector), cid


def test_create_account_persists_spec_scopes(services):
    acc = services.connectors.create_account("google-calendar", "cal", {"client_id": "cid"}, client_secret="sec")
    row = next(a for a in services.connectors.list_accounts() if a["id"] == acc["id"])
    assert any("calendar" in sc for sc in row["scopes"])
    assert row["has_secret"] is True


def test_google_auth_url_uses_spec_scopes_and_correct_connector(client, services):
    acc = client.post("/api/connectors/accounts", headers=_h(services), json={
        "connector_id": "google-calendar", "name": "Calendar",
        "config": {"client_id": "cid.apps.googleusercontent.com"}, "client_secret": "sec",
    }).json()
    r = client.post(f"/api/connectors/accounts/{acc['id']}/auth-url", headers=_h(services), json={"return_to": "http://localhost:3000"})
    assert r.status_code == 200, r.text
    url = r.json()["url"]
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth")
    assert "calendar.readonly" in url and "calendar.events" in url
    assert "gmail" not in url
    # Legacy Google endpoint still works for Google connectors ...
    r2 = client.post("/api/connectors/google/auth-url", headers=_h(services), json={"account_id": acc["id"]})
    assert r2.status_code == 200
    # ... and rejects non-Google ones.
    gh = client.post("/api/connectors/accounts", headers=_h(services), json={"connector_id": "slack", "name": "Slack", "config": {"client_id": "x"}, "client_secret": "y"}).json()
    r3 = client.post("/api/connectors/google/auth-url", headers=_h(services), json={"account_id": gh["id"]})
    assert r3.status_code == 400


def test_slack_and_discord_oauth_urls_use_own_callbacks(client, services):
    slack = client.post("/api/connectors/accounts", headers=_h(services), json={
        "connector_id": "slack", "name": "Slack", "config": {"client_id": "cid"}, "client_secret": "sec",
    }).json()
    r = client.post(f"/api/connectors/accounts/{slack['id']}/auth-url", headers=_h(services), json={})
    assert r.status_code == 200, r.text
    url = r.json()["url"]
    assert url.startswith("https://slack.com/oauth/v2/authorize")
    assert "scope=channels%3Aread%2Cchat%3Awrite%2Cfiles%3Awrite" in url
    assert "slack%2Fcallback" in url

    disc = client.post("/api/connectors/accounts", headers=_h(services), json={
        "connector_id": "discord", "name": "Discord", "config": {"client_id": "cid"}, "client_secret": "sec",
    }).json()
    r2 = client.post(f"/api/connectors/accounts/{disc['id']}/auth-url", headers=_h(services), json={})
    assert r2.status_code == 200, r2.text
    url2 = r2.json()["url"]
    assert url2.startswith("https://discord.com/api/oauth2/authorize")
    assert "discord%2Fcallback" in url2
    assert "scope=identify+guilds" in url2 or "scope=identify%20guilds" in url2


def test_oauth_callback_stores_tokens_with_expiry(client, services, monkeypatch):
    from backend.api.routers import connectors as conn_router
    from backend.connectors.google import GoogleOAuth

    acc = client.post("/api/connectors/accounts", headers=_h(services), json={
        "connector_id": "google-drive", "name": "Drive",
        "config": {"client_id": "cid.apps.googleusercontent.com"}, "client_secret": "sec",
    }).json()
    r = client.post(f"/api/connectors/accounts/{acc['id']}/auth-url", headers=_h(services), json={})
    state = r.json()["url"].split("state=")[1].split("&")[0]

    async def fake_exchange(self, code):
        return {"access_token": "at", "refresh_token": "rt", "expires_in": 3600, "token_type": "Bearer"}

    monkeypatch.setattr(GoogleOAuth, "exchange_code", fake_exchange)
    cb = client.get(f"/api/connectors/google/callback?code=abc&state={state}&format=json", follow_redirects=False)
    assert cb.status_code == 200, cb.text
    assert cb.json()["ok"] is True
    assert client.get("/api/connectors/accounts", headers=_h(services)).json()[0]["status"] == "connected"
    stored = services.vault.get(f"google-drive:{acc['id']}:tokens")
    assert stored and "expires_at" in stored

    # State is single-use.
    again = client.get(f"/api/connectors/google/callback?code=abc&state={state}&format=json", follow_redirects=False)
    assert again.status_code == 400


def test_slack_callback_uses_slack_exchange(client, services, monkeypatch):
    from backend.connectors.slack import SlackOAuth

    acc = client.post("/api/connectors/accounts", headers=_h(services), json={
        "connector_id": "slack", "name": "Slack", "config": {"client_id": "cid"}, "client_secret": "sec",
    }).json()
    r = client.post(f"/api/connectors/accounts/{acc['id']}/auth-url", headers=_h(services), json={})
    state = r.json()["url"].split("state=")[1].split("&")[0]

    async def fake_exchange(self, code):
        return {"access_token": "xoxb-test", "token_type": "Bearer"}

    monkeypatch.setattr(SlackOAuth, "exchange_code", fake_exchange)
    cb = client.get(f"/api/connectors/slack/callback?code=abc&state={state}&format=json", follow_redirects=False)
    assert cb.status_code == 200, cb.text
    # Calling the Google callback with a Slack state must fail.
    r2 = client.post(f"/api/connectors/accounts/{acc['id']}/auth-url", headers=_h(services), json={})
    state2 = r2.json()["url"].split("state=")[1].split("&")[0]
    bad = client.get(f"/api/connectors/google/callback?code=abc&state={state2}&format=json", follow_redirects=False)
    assert bad.status_code == 400


def test_discord_execute_no_unbound_loop_and_uses_bot_header(services, monkeypatch):
    from backend.connectors.discord import DiscordClient, DiscordConnector

    acc = services.connectors.create_account("discord", "d", {}, client_secret="bot-token-123")
    conn = services.connectors._instantiate(acc["id"])
    assert isinstance(conn, DiscordConnector)
    captured = {}

    def fake_send(self, channel_id, content):
        captured["auth"] = self.authorization
        captured["channel"] = channel_id
        return {"id": "1"}

    monkeypatch.setattr(DiscordClient, "send_message_sync", fake_send)
    res = asyncio.run(conn.execute("send_message", {"channel_id": "42", "content": "hi"}, approved=True))
    assert res == {"id": "1"}
    assert captured == {"auth": "Bot bot-token-123", "channel": "42"}


def test_slack_execute_uses_stored_oauth_token(services, monkeypatch):
    from backend.connectors.slack import SlackClient

    acc = services.connectors.create_account("slack", "s", {}, client_secret="client-secret")
    services.connectors.store_tokens(acc["id"], {"access_token": "xoxb-abc", "token_type": "Bearer"})
    conn = services.connectors._instantiate(acc["id"])

    def fake_list(self, limit=100):
        return [{"id": "C1", "name": "general"}]

    monkeypatch.setattr(SlackClient, "list_channels_sync", fake_list)
    out = asyncio.run(conn.execute("list_channels", {}))
    assert out == {"channels": [{"id": "C1", "name": "general"}]}


def test_notion_client_builds_absolute_url(services, monkeypatch):
    import requests

    from backend.connectors.notion import NotionClient

    seen = {}

    class FakeResp:
        ok = True
        status_code = 200
        text = ""

        def json(self):
            return {"id": "bot", "results": []}

    def fake_request(method, url, **kwargs):
        seen["method"] = method
        seen["url"] = url
        seen["headers"] = kwargs.get("headers")
        return FakeResp()

    monkeypatch.setattr(requests, "request", fake_request)
    client = NotionClient("secret-token")
    client.me_sync()
    assert seen["url"] == "https://api.notion.com/v1/users/me"
    assert seen["headers"]["Authorization"] == "Bearer secret-token"
    client.query_db_sync("db123")
    assert seen["url"] == "https://api.notion.com/v1/databases/db123/query"


def test_api_key_connector_roundtrip_via_api(client, services, monkeypatch):
    import httpx

    from backend.connectors.extra import GitHubConnector

    async def fake_test(self):
        return bool(self.secret())

    monkeypatch.setattr(GitHubConnector, "test", fake_test)
    r = client.post("/api/connectors/accounts", headers=_h(services), json={
        "connector_id": "github", "name": "GitHub", "client_secret": "ghp_test",
    })
    assert r.status_code == 200
    aid = r.json()["id"]
    t = client.post(f"/api/connectors/accounts/{aid}/test", headers=_h(services))
    assert t.status_code == 200
    assert t.json()["ok"] is True
    # GitHub has a secret now and shows up in the API list without leaking it.
    accounts = client.get("/api/connectors/accounts", headers=_h(services)).json()
    gh = next(a for a in accounts if a["id"] == aid)
    assert gh["has_secret"] is True
    assert "ghp_test" not in str(gh)


def test_expired_google_token_refreshes(services, monkeypatch):
    from backend.connectors.google import GoogleOAuth, GoogleTokenManager

    acc = services.connectors.create_account("google-drive", "g", {"client_id": "cid"}, client_secret="sec")

    class FakeVault:
        def __init__(self):
            self.data = {f"google-drive:{acc['id']}:tokens": '{"access_token":"old","refresh_token":"rt","expires_at":0}'}

        def get(self, k):
            return self.data.get(k)

        def set(self, k, v):
            self.data[k] = v

    vault = FakeVault()
    oauth = GoogleOAuth("cid", "sec")

    async def fake_refresh(self, rt):
        return {"access_token": "new", "expires_in": 3600, "token_type": "Bearer"}

    monkeypatch.setattr(GoogleOAuth, "refresh", fake_refresh)
    tm = GoogleTokenManager(vault, f"google-drive:{acc['id']}:tokens", oauth)
    assert asyncio.run(tm.access_token()) == "new"
    assert "new" in vault.data[f"google-drive:{acc['id']}:tokens"]
