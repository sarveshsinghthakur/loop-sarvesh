"""Coding agent tests: analysis, plan parsing, safe apply with backup, commands."""
from __future__ import annotations

import asyncio
import json

import pytest


def test_analyze_and_tree(services, fixtures_dir, monkeypatch):
    services.authorize_dir(str(fixtures_dir))
    (fixtures_dir / "app.py").write_text("print('hi')\n")
    (fixtures_dir / "package.json").write_text("{}")
    info = services.coding.analyze(str(fixtures_dir))
    assert info["file_count"] == 2
    assert info["languages"]["Python"] == 1
    assert "package.json" in info["manifests"]
    tree = services.coding.tree(str(fixtures_dir))
    assert {n["name"] for n in tree} == {"app.py", "package.json"}


def test_plan_requires_provider(services, fixtures_dir):
    services.authorize_dir(str(fixtures_dir))
    with pytest.raises(Exception):
        asyncio.run(services.coding.plan("create a hello world", str(fixtures_dir)))


def test_plan_and_apply(services, fixtures_dir, monkeypatch):
    services.authorize_dir(str(fixtures_dir))
    (fixtures_dir / "app.py").write_text("print('old')\n")
    plan_json = json.dumps({
        "summary": "Update the app",
        "files": [
            {"path": "app.py", "action": "update", "content": "print('new')\n"},
            {"path": "src/new.py", "action": "create", "content": "x = 1\n"},
            {"path": "../escape.py", "action": "create", "content": "bad\n"},
        ],
    })

    from backend.providers.adapters import ChatResult

    async def fake_chat(provider_id, model, messages, **kwargs):
        return ChatResult(text=plan_json, tool_calls=[], finish_reason="stop")

    monkeypatch.setattr(services.providers, "chat", fake_chat)
    from backend.services.selection import set_selection

    provider = services.providers.list_providers()
    if not provider:
        from backend.schemas import ProviderCreate

        p = services.providers.create_provider(ProviderCreate(
            name="Mock", kind="openai", base_url="https://example.com/v1", default_model="mock",
        ))
        set_selection(services.db, services.providers, provider_id=p.id, model="mock")

    plan = asyncio.run(services.coding.plan("update the app", str(fixtures_dir)))
    assert plan["summary"] == "Update the app"
    # the unsafe path is dropped at plan time
    assert all(".." not in f["path"] for f in plan["files"])

    preview = services.coding.preview(plan["id"])
    assert any("-print('old')" in p["diff"] for p in preview)

    with pytest.raises(PermissionError):
        asyncio.run(services.coding.apply(plan["id"], approved=False))

    result = asyncio.run(services.coding.apply(plan["id"], approved=True))
    assert result["ok"] is True
    assert (fixtures_dir / "app.py").read_text().strip() == "print('new')"
    assert (fixtures_dir / "src" / "new.py").is_file()
    # backup keeps the old version
    backups = list((services.settings.data_dir / "backups").rglob("app.py"))
    assert backups and backups[0].read_text().strip() == "print('old')"


def test_run_requires_approval(services, fixtures_dir):
    services.authorize_dir(str(fixtures_dir))
    with pytest.raises(PermissionError):
        services.coding.run(str(fixtures_dir), "echo hi", approved=False)
    result = services.coding.run(str(fixtures_dir), "echo hi", approved=True)
    assert result["ok"] is True
    assert "hi" in result["stdout"]


def test_make_diff():
    from backend.coding.service import CodingService

    diff = CodingService.make_diff("a.py", "one\n", "two\n")
    assert "--- a/a.py" in diff and "+++ b/a.py" in diff
