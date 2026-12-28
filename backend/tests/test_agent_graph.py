"""LangGraph work-loop tests: failed tools are retried, a completion judge
re-checks whether the work is really done, and every loop is bounded."""
from __future__ import annotations

from unittest.mock import patch

import pytest

from backend.providers.adapters import ChatResult
from backend.schemas import ProviderCreate


def _provider(svc, name="OpenAI", kind="openai", url="https://api.openai.com/v1", model="gpt-4o-mini") -> str:
    p = svc.providers.create_provider(
        ProviderCreate(name=name, kind=kind, base_url=url, default_model=model, api_key="test-key")
    )
    return p.id


def _is_judge(messages: list[dict]) -> bool:
    return any(
        m.get("role") == "system" and "completion checker" in (m.get("content") or "")
        for m in messages
    )


def _call(name: str, args: str = "{}", call_id: str = "call_1") -> dict:
    return {"id": call_id, "function": {"name": name, "arguments": args}}


@pytest.mark.asyncio
async def test_failed_tool_is_retried_until_it_succeeds(services):
    """A tool that returns an error routes the agent back to fix and retry."""
    _provider(services)
    attempts = {"n": 0}

    @services.tools.tool("flaky_write", "write a file", permissions=["filesystem.write"])
    def flaky_write(path: str = "x.txt"):
        attempts["n"] += 1
        if attempts["n"] == 1:
            return {"error": "disk busy"}
        return {"ok": True, "path": path}

    snippets: list[tuple[str, str]] = []
    rounds = {"n": 0}

    async def fake_chat(provider_id, model, messages, **kw):
        if _is_judge(messages):
            return ChatResult(text="DONE", tool_calls=[])
        snippets.append((messages[-1].get("role", ""), str(messages[-1].get("content", ""))[:120]))
        rounds["n"] += 1
        if rounds["n"] <= 2:
            return ChatResult(text="", tool_calls=[_call("flaky_write", '{"path": "x.txt"}')])
        return ChatResult(text="Created x.txt.", tool_calls=[])

    with patch.object(services.providers, "chat", side_effect=fake_chat):
        result = await services.agent.run(message="create x.txt")

    assert attempts["n"] == 2, "the failed write must be retried"
    assert any(role == "user" and "Re-check" in content for role, content in snippets)
    assert result["status"] == "done"
    assert "Created x.txt." in result["content"]


@pytest.mark.asyncio
async def test_completion_judge_keeps_agent_working_until_done(services):
    """CONTINUE from the judge nudges the agent to keep working; DONE ends it."""
    _provider(services)
    made = {"n": 0}

    @services.tools.tool("make_artifact", "make the artifact", permissions=["filesystem.write"])
    def make_artifact():
        made["n"] += 1
        return {"ok": True, "path": "artifact.txt"}

    plan_calls = {"n": 0}
    judge_calls = {"n": 0}
    verdicts = ["CONTINUE: the artifact was never verified", "DONE"]

    async def fake_chat(provider_id, model, messages, **kw):
        if _is_judge(messages):
            judge_calls["n"] += 1
            return ChatResult(text=verdicts.pop(0) if verdicts else "DONE", tool_calls=[])
        plan_calls["n"] += 1
        if plan_calls["n"] == 1:
            return ChatResult(text="", tool_calls=[_call("make_artifact")])
        return ChatResult(text="I made the artifact.", tool_calls=[])

    with patch.object(services.providers, "chat", side_effect=fake_chat):
        result = await services.agent.run(message="make the artifact")

    assert made["n"] == 1
    assert judge_calls["n"] == 2, "the judge runs again after the agent is nudged"
    assert plan_calls["n"] >= 3, "the agent must take another step after CONTINUE"
    assert result["status"] == "done"
    assert "I made the artifact." in result["content"]


@pytest.mark.asyncio
async def test_loop_off_skips_the_completion_judge(services):
    """loop=False keeps the classic one-pass behavior (no judge model call)."""
    _provider(services)

    @services.tools.tool("touch_note", "note", permissions=["filesystem.write"])
    def touch_note():
        return {"ok": True}

    judge_calls = {"n": 0}
    rounds = {"n": 0}

    async def fake_chat(provider_id, model, messages, **kw):
        if _is_judge(messages):
            judge_calls["n"] += 1
            return ChatResult(text="DONE", tool_calls=[])
        rounds["n"] += 1
        if rounds["n"] == 1:
            return ChatResult(text="", tool_calls=[_call("touch_note")])
        return ChatResult(text="Noted.", tool_calls=[])

    with patch.object(services.providers, "chat", side_effect=fake_chat):
        result = await services.agent.run(message="note it", loop=False)

    assert judge_calls["n"] == 0
    assert result["status"] == "done"
    assert result["content"] == "Noted."


@pytest.mark.asyncio
async def test_completion_judge_is_bounded(services):
    """A judge that keeps saying CONTINUE cannot loop forever."""
    _provider(services)

    @services.tools.tool("touch_note", "note", permissions=["filesystem.write"])
    def touch_note():
        return {"ok": True}

    plan_calls = {"n": 0}
    judge_calls = {"n": 0}

    async def fake_chat(provider_id, model, messages, **kw):
        if _is_judge(messages):
            judge_calls["n"] += 1
            return ChatResult(text="CONTINUE: still not done", tool_calls=[])
        plan_calls["n"] += 1
        if plan_calls["n"] == 1:
            return ChatResult(text="", tool_calls=[_call("touch_note")])
        return ChatResult(text="Still working.", tool_calls=[])

    with patch.object(services.providers, "chat", side_effect=fake_chat):
        result = await services.agent.run(message="do it forever")

    assert result["status"] == "done"
    assert judge_calls["n"] <= services.agent.max_rechecks
    assert plan_calls["n"] <= services.agent.max_iterations


@pytest.mark.asyncio
async def test_work_loop_defaults_on_from_settings(services):
    _provider(services)
    rounds = {"n": 0}
    judge_calls = {"n": 0}

    async def fake_chat(provider_id, model, messages, **kw):
        if _is_judge(messages):
            judge_calls["n"] += 1
            return ChatResult(text="DONE", tool_calls=[])
        rounds["n"] += 1
        if rounds["n"] == 1:
            return ChatResult(text="", tool_calls=[_call("list_scanners")])
        return ChatResult(text="done", tool_calls=[])

    assert services.settings.work_loop is True
    with patch.object(services.providers, "chat", side_effect=fake_chat):
        result = await services.agent.run(message="list scanners")

    assert judge_calls["n"] == 1
    assert result["status"] == "done"


@pytest.mark.asyncio
async def test_completion_judge_failure_is_fail_open(services):
    """If the judge call raises, the agent still returns its answer."""
    _provider(services)

    @services.tools.tool("touch_note", "note", permissions=["filesystem.write"])
    def touch_note():
        return {"ok": True}

    rounds = {"n": 0}

    async def fake_chat(provider_id, model, messages, **kw):
        if _is_judge(messages):
            raise RuntimeError("judge unavailable")
        rounds["n"] += 1
        if rounds["n"] == 1:
            return ChatResult(text="", tool_calls=[_call("touch_note")])
        return ChatResult(text="Noted it.", tool_calls=[])

    with patch.object(services.providers, "chat", side_effect=fake_chat):
        result = await services.agent.run(message="note it")

    assert result["status"] == "done"
    assert "Noted it." in result["content"]


@pytest.mark.asyncio
async def test_approval_gate_still_blocks_modifying_tools(services):
    """The work loop keeps the approval gate: no execution before approval."""
    _provider(services)
    executed = {"n": 0}

    @services.tools.tool(
        "write_widget",
        "write a widget",
        permissions=["filesystem.write"],
        requires_approval=True,
        modifies_external=True,
    )
    def write_widget(name: str = "w.txt"):
        executed["n"] += 1
        return {"ok": True, "path": name}

    rounds = {"n": 0}

    async def fake_chat(provider_id, model, messages, **kw):
        if _is_judge(messages):
            return ChatResult(text="DONE", tool_calls=[])
        rounds["n"] += 1
        if rounds["n"] == 1:
            return ChatResult(text="", tool_calls=[_call("write_widget", '{"name": "w.txt"}')])
        return ChatResult(text="Wrote w.txt.", tool_calls=[])

    with patch.object(services.providers, "chat", side_effect=fake_chat):
        first = await services.agent.run(message="write w.txt")

    assert first["status"] == "awaiting_approval"
    assert first.get("proposal")
    assert executed["n"] == 0, "nothing runs before the user approves"

    # On resume the model re-issues the tool call; it is now approved.
    rounds["n"] = 0
    with patch.object(services.providers, "chat", side_effect=fake_chat):
        second = await services.agent.run(
            message="write w.txt",
            resume=True,
            approved_actions=[{"tool": "write_widget", "args": {"name": "w.txt"}}],
        )

    assert executed["n"] == 1, "approved action executes on resume"
    assert second["status"] in ("done", "completed")
    assert "Wrote w.txt." in second["content"]
