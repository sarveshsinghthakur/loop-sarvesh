"""Agent tool-loop tests: streaming tool calls, approval gating, resume."""
from __future__ import annotations

from unittest.mock import patch

import pytest

from backend.core.errors import ApprovalRequired
from backend.providers.adapters import ChatChunk, ChatResult


class _OpenAIAdapter:
    api_format = "openai"


@pytest.mark.asyncio
async def test_stream_tool_call_executes_tool(services):
    """Streamed tool-call deltas are reassembled and executed through the registry."""
    calls = {"n": 0}
    seen_tools: list[str] = []

    async def fake_stream(provider_id, model, messages, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            # first turn: model asks for list_scanners via streamed deltas
            yield ChatChunk(text="", tool_calls=[{"index": 0, "id": "call_1", "function": {"name": "list_", "arguments": ""}}])
            yield ChatChunk(text="", tool_calls=[{"index": 0, "function": {"name": "scanners", "arguments": "{}"}}])
        else:
            seen_tools.append(messages[-1].get("role", ""))
            yield ChatChunk(text="All done.")

    with patch.object(services.providers, "stream_chat", side_effect=fake_stream), \
         patch.object(services.providers, "provider_format", return_value="openai"):
        tokens: list[str] = []
        events: list[dict] = []
        result = await services.agent.run(
            message="what scanners exist?",
            on_token=lambda t: tokens.append(t),
            on_tool_event=lambda e: events.append(e),
        )

    assert result["status"] == "done"
    assert "All done." in result["content"]
    assert seen_tools == ["tool"], "second turn should receive the tool result message"
    assert any(e["tool"] == "list_scanners" and e["phase"] == "done" for e in events)


@pytest.mark.asyncio
async def test_approval_required_then_resumed(services, monkeypatch):
    """A modifying tool returns awaiting_approval; replaying approval executes it."""
    reg = services.tools
    executed = {"count": 0}

    @reg.tool("external_action", "test external action", permissions=["connector.write"], requires_approval=True, modifies_external=True)
    def external_action(**kw):
        executed["count"] += 1
        return {"ok": True}

    call = {"id": "call_x", "function": {"name": "external_action", "arguments": "{}"}}
    turns = {"n": 0}

    async def fake_chat(provider_id, model, messages, **kw):
        turns["n"] += 1
        if turns["n"] == 1:
            return ChatResult(text="", tool_calls=[call], finish_reason="tool_calls")
        return ChatResult(text="Finished after approval.", tool_calls=[], finish_reason="stop")

    with patch.object(services.providers, "chat", side_effect=fake_chat):
        first = await services.agent.run(message="do the thing", agent="assistant")
        assert first["status"] == "awaiting_approval"
        assert first["proposal"][0]["tool"] == "external_action"
        assert executed["count"] == 0, "must not execute before approval"

        # Replay with approval — the tool execution is now permitted.
        turns["n"] = 0
        second = await services.agent.run(
            conversation_id=first["conversation_id"],
            message="do the thing",
            approved_actions=[{"tool": "external_action", "args": {}}],
        )
    # second run asked again; now approved so it executes and finishes
    assert executed["count"] >= 1
    assert second["conversation_id"] == first["conversation_id"]


@pytest.mark.asyncio
async def test_stream_falls_back_for_non_openai(services):
    """Non-OpenAI providers use the non-streaming path inside _stream_turn."""
    result = ChatResult(text="hello from anthropic", tool_calls=[], finish_reason="stop")

    with patch.object(services.providers, "provider_format", return_value="anthropic"):
        with patch.object(services.providers, "chat", return_value=result):
            text, calls = await services.agent._stream_turn("p", "m", [{"role": "user", "content": "hi"}], lambda t: None)
    assert text == "hello from anthropic"
    assert calls == []
