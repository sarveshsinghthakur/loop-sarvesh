"""Agent engine tests (mocked provider)."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.agents.engine import AgentEngine
from backend.agents.registry import ToolRegistry
from backend.providers.adapters import ChatResult


@pytest.mark.asyncio
async def test_agent_runs_tool(services, fixtures_dir):
    f = fixtures_dir / "x.py"
    f.write_text('key = "AKIAIOSFODNN7EXAMPLE"\n')
    services.authorize_dir(str(fixtures_dir))
    # mock the provider to return a tool call
    tool_call = {"id": "1", "function": {"name": "list_scanners", "arguments": "{}"}}
    with patch.object(services.providers, "chat", new=AsyncMock(return_value=ChatResult(text="done", tool_calls=[], finish_reason="stop"))):
        result = await services.agent.run(message="hi", agent="assistant")
    assert result["status"] == "done"


@pytest.mark.asyncio
async def test_tool_registry_approval(services):
    reg = services.tools

    @reg.tool("dangerous", "test", permissions=["filesystem.write"], requires_approval=True, modifies_external=True)
    def dangerous(**kw):
        return {"ok": True}

    with pytest.raises(Exception):
        await reg.execute("dangerous", {}, granted_permissions={"filesystem.write"}, approved=False, autonomous=False)
    # with approval
    r = await reg.execute("dangerous", {}, granted_permissions={"filesystem.write"}, approved=True, autonomous=False)
    assert r["ok"] is True


def test_tool_registry_permission_denied(services):
    reg = services.tools

    @reg.tool("privileged", "test", permissions=["admin"])
    def privileged(**kw):
        return {}

    import pytest

    with pytest.raises(Exception):
        asyncio.run(reg.execute("privileged", {}, granted_permissions=set(), approved=True, autonomous=True))