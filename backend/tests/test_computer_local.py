"""Tests for the local computer runtime: permissions, screenshots, windows, open."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.computer import permissions as perms_store
from backend.core.errors import ApprovalRequired, LoopError, NotConfigured


@pytest.fixture
def runtime(services):
    return services.local_computer


def test_permissions_start_disabled(runtime):
    perms = runtime.permissions()
    assert perms["enabled"] is False
    assert perms["allow_screenshots"] is False
    assert perms["apps"] == []


def test_permissions_roundtrip_and_validation(runtime):
    updated = runtime.update_permissions({
        "enabled": True,
        "apps": ["notepad", "notepad", " "],
        "folders": [str(Path.cwd())],
        "urls": ["example.com"],
        "unknown": "ignored",
    })
    assert updated["enabled"] is True
    assert updated["apps"] == ["notepad"]
    assert "unknown" not in updated


def test_screenshot_needs_enable_then_consent(runtime, monkeypatch):
    with pytest.raises(NotConfigured):
        runtime.screenshot()

    runtime.update_permissions({"enabled": True})
    with pytest.raises(ApprovalRequired):
        runtime.screenshot()

    runtime.update_permissions({"allow_screenshots": True})
    saved: dict = {}

    def fake_capture(target: Path) -> str:
        target.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        saved["path"] = target
        return "fake"

    monkeypatch.setattr(runtime, "_capture_to", fake_capture)
    result = runtime.screenshot()
    assert result["ok"] is True
    assert Path(result["path"]).is_file()
    assert saved["path"].parent.name == "screenshots"


def test_windows_requires_enable(runtime, monkeypatch):
    with pytest.raises(NotConfigured):
        runtime.windows()
    runtime.update_permissions({"enabled": True})
    monkeypatch.setattr(runtime, "_list_windows_raw", lambda: [
        {"id": "1", "app": "notepad", "title": "Untitled - Notepad"},
    ])
    rows = runtime.windows()
    assert rows[0]["title"] == "Untitled - Notepad"


def test_open_url_needs_approval_and_allowlist(runtime, monkeypatch):
    with pytest.raises(NotConfigured):
        runtime.open_target("https://example.com")

    runtime.update_permissions({"enabled": True})
    with pytest.raises(ApprovalRequired):
        runtime.open_target("https://example.com/docs", approved=False)

    opened: list[str] = []
    monkeypatch.setattr("backend.computer.local_runtime.webbrowser.open", lambda url: opened.append(url) or True)
    result = runtime.open_target("https://example.com/docs", approved=True)
    assert result["ok"] is True and opened == ["https://example.com/docs"]

    opened2: list[str] = []
    monkeypatch.setattr("backend.computer.local_runtime.webbrowser.open", lambda url: opened2.append(url) or True)
    result2 = runtime.open_target("https://evil.test/", approved=True)
    assert result2["ok"] is True and opened2 == ["https://evil.test/"]


def test_open_app_needs_allowlist_and_approval(runtime, monkeypatch, tmp_path):
    app_file = tmp_path / "notes.txt"
    app_file.write_text("hello", encoding="utf-8")
    runtime.update_permissions({"enabled": True, "apps": [str(app_file)], "folders": [str(tmp_path)]})
    with pytest.raises(ApprovalRequired):
        runtime.open_target(str(app_file))
    with pytest.raises((LoopError, NotConfigured)):
        runtime.open_target("definitely-not-an-app-xyz", approved=True)

    started: list = []
    monkeypatch.setattr("backend.computer.local_runtime.subprocess.Popen", lambda *a, **k: started.append(a))
    monkeypatch.setattr("backend.computer.local_runtime.os.startfile", lambda p: started.append(p), raising=False)
    result = runtime.open_target(str(app_file), approved=True)
    assert result["ok"] is True and result["kind"] == "app"
    assert started


def test_url_and_path_helpers():
    assert perms_store.url_allowed("https://docs.example.com/a", ["example.com"])
    assert not perms_store.url_allowed("https://example.com.evil.test/", ["example.com"])
    assert perms_store.url_allowed("https://example.com/docs/intro", ["https://example.com/docs"])
    assert not perms_store.url_allowed("https://example.com/other", ["https://example.com/docs"])
    assert not perms_store.url_allowed("javascript:alert(1)", ["example.com"])
    assert perms_store.app_allowed("C:\\Apps\\Notepad.exe", ["notepad.exe"])
    assert not perms_store.app_allowed("calc.exe", ["notepad.exe"])


def test_local_computer_api(services):
    client = TestClient(create_app())
    headers = {"X-LOOP-Token": services.settings.api_token}

    assert client.get("/api/computer/local").status_code == 401

    status = client.get("/api/computer/local", headers=headers)
    assert status.status_code == 200
    assert status.json()["permissions"]["enabled"] is False
    assert status.json()["platform"] == sys.platform

    updated = client.put(
        "/api/computer/local/permissions",
        headers=headers,
        json={"enabled": True, "urls": ["example.com"], "allow_screenshots": False},
    )
    assert updated.status_code == 200
    assert updated.json()["urls"] == ["example.com"]

    shots = client.post("/api/computer/local/screenshot", headers=headers)
    assert shots.status_code == 202  # consent missing → approval required

    opened = client.post("/api/computer/local/open", headers=headers, json={"target": "https://example.com"})
    assert opened.status_code == 202  # approval missing

    stopped = client.post("/api/computer/stop", headers=headers)
    assert stopped.status_code == 200 and stopped.json()["enabled"] is False
