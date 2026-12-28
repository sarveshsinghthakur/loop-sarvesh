"""Composio per-app state: real payload parsing and honest error reporting."""
from __future__ import annotations

import asyncio
import json

from backend.mcp import composio

LIVE_PAYLOAD = {
    "successful": True,
    "data": {
        "message": "Processed 2 toolkits: 1 active, 1 initiated",
        "results": {
            "gmail": {
                "toolkit": "gmail",
                "status": "active",
                "accounts": [
                    {"id": "gmail_slice-walt", "status": "active", "is_default": True,
                     "user_info": {"email": "user@example.com", "name": "User"}},
                ],
            },
            "google_drive": {"toolkit": "google_drive", "status": "initiated", "accounts": []},
        },
        "summary": {"total_toolkits": 2, "active_connections": 1},
    },
    "error": None,
}


def _result(payload: dict) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(payload)}], "is_error": False}


class FakeRegistry:
    def __init__(self, result: dict | None = None, error: Exception | None = None, *, servers: bool = True):
        self.result = result
        self.error = error
        self.servers = servers
        self.calls: list[tuple[str, str, dict]] = []

    def list_servers(self):
        return [{"id": "abc", "name": "composio", "url": "https://connect.composio.dev/mcp"}] if self.servers else []

    async def call_tool(self, server_id, tool, arguments=None, timeout=30):
        self.calls.append((server_id, tool, arguments or {}))
        if self.error:
            raise self.error
        return self.result or {}


def test_payload_of_unwraps_the_data_member():
    payload = composio.payload_of(_result(LIVE_PAYLOAD))
    assert payload["results"]["gmail"]["status"] == "active"


def test_apps_reads_real_status_per_app():
    out = asyncio.run(composio.apps(FakeRegistry(_result(LIVE_PAYLOAD))))
    apps = {a["toolkit"]: a for a in out["apps"]}
    assert out["signed_in"] is True
    assert apps["gmail"]["status"] == "connected"
    assert apps["gmail"]["accounts"][0]["email"] == "user@example.com"
    assert apps["google_drive"]["status"] == "pending"


def test_apps_reports_missing_server_without_faking_connected():
    out = asyncio.run(composio.apps(FakeRegistry(servers=False)))
    assert out["signed_in"] is False
    assert all(a["status"] == "unknown" for a in out["apps"])


def test_apps_reports_mcp_errors_as_text():
    out = asyncio.run(composio.apps(FakeRegistry(error=RuntimeError("Sign in again from Connectors"))))
    assert out["signed_in"] is False
    assert "Sign in again" in out["error"]


def test_connect_app_returns_the_composio_link():
    payload = {
        "successful": True,
        "data": {"results": {"google_drive": {"toolkit": "google_drive", "status": "initiated",
                                              "redirect_url": "https://backend.composio.dev/api/v3/s/link"}}},
    }
    registry = FakeRegistry(_result(payload))
    out = asyncio.run(composio.connect_app(registry, "google_drive"))
    assert out["ok"] is True
    assert out["redirect_url"].startswith("https://backend.composio.dev")
    assert registry.calls[0][2]["toolkits"][0] == {"name": "google_drive", "action": "add"}


def test_connect_app_rejects_an_unknown_toolkit():
    out = asyncio.run(composio.connect_app(FakeRegistry(), "not_a_real_app"))
    assert out["ok"] is False
    assert "Unknown app" in out["error"]
