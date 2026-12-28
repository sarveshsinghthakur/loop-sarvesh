"""CLI chat UI tests: provider-aware model routing, slash commands, MCP registry."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from backend.providers.adapters import AnthropicAdapter, GeminiAdapter, OpenAIAdapter
from backend.schemas import ProviderCreate, ProviderUpdate
from backend.services.selection import resolve_selection
from cli.ui import commands as ui_commands
from cli.ui.session import ChatSession


# ── helpers ──────────────────────────────────────────────────────────────────

def _add(svc, name: str, kind: str, base_url: str, model: str = "", key: str = "k") -> str:
    p = svc.providers.create_provider(
        ProviderCreate(name=name, kind=kind, base_url=base_url, default_model=model, api_key=key)
    )
    return p.id


def _echo_server() -> str:
    return str(Path(__file__).parent / "mcp_echo_server.py")


# ── session / routing ────────────────────────────────────────────────────────

def test_switching_provider_updates_adapter_and_selection(services):
    openai_id = _add(services, "OpenAI", "openai", "https://api.openai.com/v1", "gpt-4o-mini")
    gemini_id = _add(services, "Gemini", "gemini", "https://generativelanguage.googleapis.com/v1beta", "gemini-2.0-flash")

    session = ChatSession(services)
    session.set_selection(openai_id, "gpt-4o-mini")
    assert isinstance(session.adapter_for(session.active_provider()), OpenAIAdapter)

    # The Gemini routing bug: after picking a Gemini model the adapter, provider id
    # and model must all switch — never keep talking to the OpenAI endpoint.
    session.set_selection(gemini_id, "gemini-2.5-pro")
    pid, model = session.resolve()
    assert pid == gemini_id and model == "gemini-2.5-pro"
    provider = session.active_provider()
    assert provider.kind == "gemini"
    assert isinstance(session.adapter_for(provider), GeminiAdapter)

    # Shared selection (read by the GUI + engine) agrees.
    sel = resolve_selection(services.db, services.providers)
    assert sel["provider_id"] == gemini_id
    assert sel["model"] == "gemini-2.5-pro"
    assert sel["provider_kind"] == "gemini"

    # Provider's own default model is kept in sync.
    assert services.providers.get_provider(gemini_id).default_model == "gemini-2.5-pro"


def test_anthropic_selection_uses_anthropic_adapter(services):
    anth_id = _add(services, "Claude", "anthropic", "https://api.anthropic.com/v1", "claude-sonnet-4-5")
    session = ChatSession(services)
    session.set_selection(anth_id, "claude-opus-4-1")
    provider = session.active_provider()
    assert isinstance(session.adapter_for(provider), AnthropicAdapter)
    assert session.resolve() == (anth_id, "claude-opus-4-1")


def test_session_round_trips_across_instances(services):
    gemini_id = _add(services, "Gemini", "gemini", "https://x/v1beta", "gemini-2.0-flash")
    first = ChatSession(services)
    first.set_selection(gemini_id, "gemini-2.0-flash")
    first.set_theme("light")
    first.set_agent("analyst")
    first.remember_discovered(gemini_id, ["gemini-2.5-pro", "gemini-2.5-flash"])

    second = ChatSession(services)
    assert second.resolve() == (gemini_id, "gemini-2.0-flash")
    assert second.theme == "light"
    assert second.agent == "analyst"
    assert "gemini-2.5-pro" in second.state["discovered"][gemini_id]


def test_selection_with_removed_provider_falls_back_to_default(services):
    a = _add(services, "A", "openai", "https://a/v1", "gpt-4o-mini")
    b = _add(services, "B", "ollama", "http://localhost:11434/v1", "llama3.1")
    session = ChatSession(services)
    session.set_selection(a, "gpt-4o-mini")
    services.providers.delete_provider(a)
    session = ChatSession(services)
    pid, model = session.resolve()
    assert pid == b
    assert model == "llama3.1"


def test_model_choices_include_default_catalog_discovered_and_active(services):
    pid = _add(services, "Gemini", "gemini", "https://x/v1beta", "custom-gemini")
    session = ChatSession(services)
    # Before any switch the provider's configured default is offered.
    assert "custom-gemini" in [c["model"] for c in session.model_choices()]

    session.set_selection(pid, "gemini-2.5-pro")
    session.remember_discovered(pid, ["gemini-live-discovered"])
    models = [c["model"] for c in session.model_choices()]
    assert "gemini-live-discovered" in models
    assert "gemini-2.5-pro" in models
    # switching also updates the provider's default model, so the old default is gone
    assert services.providers.get_provider(pid).default_model == "gemini-2.5-pro"
    # catalog entries for the kind are offered too
    assert any(c["source"] == "catalog" for c in session.model_choices())
    # filtering narrows the list
    filtered = session.model_choices("discovered")
    assert [c["model"] for c in filtered] == ["gemini-live-discovered"]


def test_set_selection_rejects_unknown_provider(services):
    from backend.core.errors import NotConfigured

    session = ChatSession(services)
    with pytest.raises(NotConfigured):
        session.set_selection("nope", "x")


def test_active_ignores_disabled_provider(services):
    a = _add(services, "A", "openai", "https://a/v1", "gpt-4o-mini")
    b = _add(services, "B", "openai", "https://b/v1", "gpt-4o")
    session = ChatSession(services)
    session.set_selection(a, "gpt-4o-mini")
    services.providers.update_provider(a, ProviderUpdate(enabled=False))
    session = ChatSession(services)
    assert session.resolve() == (b, "gpt-4o")


# ── slash commands registry ──────────────────────────────────────────────────

def test_parse_and_lookup_commands():
    cmd, args = ui_commands.parse("/model gemini/gemini-2.5-pro")
    assert cmd is not None and cmd.name == "model"
    assert args == "gemini/gemini-2.5-pro"

    assert ui_commands.lookup("m").name == "model"
    assert ui_commands.lookup("/providers").name == "provider"
    assert ui_commands.lookup("?").name == "help"
    assert ui_commands.lookup("quit").name == "exit"
    assert ui_commands.lookup("does-not-exist") is None


def test_parse_without_slash_and_empty():
    cmd, args = ui_commands.parse("theme light")
    assert cmd.name == "theme" and args == "light"
    assert ui_commands.parse("   ")[0] is None


def test_filter_commands_prefers_prefix_then_substring():
    results = ui_commands.filter_commands("mo")
    assert results[0].name == "model"
    names = [c.name for c in ui_commands.filter_commands("session")]
    assert names, "substring matches on description/aliases still yield results"
    assert len(ui_commands.filter_commands("")) == len(ui_commands.COMMANDS)


def test_every_documented_command_is_registered():
    expected = {
        "model", "provider", "connectors", "mcp", "agent", "attach", "scan",
        "history", "new", "clear", "settings", "help", "exit",
        "theme", "compact", "status", "retry", "stop",
    }
    assert expected <= {c.name for c in ui_commands.COMMANDS}


def test_dispatch_calls_handler_with_args():
    calls = []

    class FakeApp:
        def open_model_picker(self, q): calls.append(("model", q))
        def set_agent(self, name): calls.append(("agent", name))

    assert ui_commands.dispatch(FakeApp(), "/model mistral") is True
    assert ui_commands.dispatch(FakeApp(), "/agent malware") is True
    assert calls == [("model", "mistral"), ("agent", "malware")]
    assert ui_commands.dispatch(FakeApp(), "/unknown") is False


# ── MCP registry ─────────────────────────────────────────────────────────────

def test_mcp_crud_persists(services):
    srv = services.mcp.add_server("echo", "stdio", command=sys.executable, args=[_echo_server()])
    assert srv["transport"] == "stdio"
    assert [s["name"] for s in services.mcp.list_servers()] == ["echo"]

    with pytest.raises(ValueError):
        services.mcp.add_server("echo", "stdio", command="x")
    with pytest.raises(ValueError):
        services.mcp.add_server("bad", "grpc", url="http://x")
    with pytest.raises(ValueError):
        services.mcp.add_server("nourl", "http", url="")
    with pytest.raises(ValueError):
        services.mcp.add_server("nocmd", "stdio", command="")

    # A fresh registry reads the persisted list (restart-safe).
    from backend.mcp import McpRegistry

    again = McpRegistry(services.db)
    assert again.get_server("echo")["id"] == srv["id"]
    assert again.remove_server("echo") is True
    assert again.list_servers() == []


@pytest.mark.asyncio
async def test_mcp_stdio_lists_and_calls_tools(services):
    services.mcp.add_server("echo", "stdio", command=sys.executable, args=[_echo_server()])

    tools = await services.mcp.list_tools("echo")
    names = {t["name"] for t in tools}
    assert {"echo", "add"} <= names
    stored = services.mcp.get_server("echo")
    assert stored["last_status"] == "ok"
    assert stored["tool_count"] == len(tools)

    echoed = await services.mcp.call_tool("echo", "echo", {"text": "hello"})
    assert echoed["is_error"] is False
    assert "echo:hello" in str(echoed["content"])

    added = await services.mcp.call_tool("echo", "add", {"a": 2, "b": 3})
    assert "5" in str(added["content"])


@pytest.mark.asyncio
async def test_mcp_test_server_reports_failure_for_unreachable(services):
    services.mcp.add_server("dead", "http", url="http://127.0.0.1:9/mcp")
    result = await services.mcp.test_server("dead", timeout=2.0)
    assert result["ok"] is False
    assert result["error"]
    assert services.mcp.get_server("dead")["last_status"] == "error"

    missing = await services.mcp.test_server("does-not-exist")
    assert missing["ok"] is False


@pytest.mark.asyncio
async def test_mcp_bridge_tools_registered_and_approval_gated(services):
    from backend.core.errors import ApprovalRequired

    list_tool = services.tools.get("mcp_list_tools")
    call_tool = services.tools.get("mcp_call_tool")
    assert list_tool is not None and call_tool is not None
    assert call_tool.requires_approval is True
    assert call_tool.modifies_external is True

    services.mcp.add_server("echo", "stdio", command=sys.executable, args=[_echo_server()])

    listed = await services.tools.execute(
        "mcp_list_tools", {}, granted_permissions={"connector.read"}, approved=True
    )
    assert any(entry["server"] == "echo" and entry["ok"] for entry in listed["servers"])

    # Without approval the call never executes, even with permissions granted.
    with pytest.raises(ApprovalRequired):
        await services.tools.execute(
            "mcp_call_tool",
            {"server": "echo", "tool": "echo", "arguments": {"text": "x"}},
            granted_permissions={"connector.read"},
            approved=False,
        )

    result = await services.tools.execute(
        "mcp_call_tool",
        {"server": "echo", "tool": "echo", "arguments": {"text": "approved"}},
        granted_permissions={"connector.read"},
        approved=True,
    )
    assert "echo:approved" in str(result)


# ── CLI entrypoint ───────────────────────────────────────────────────────────

def test_cli_command_groups_are_registered():
    from cli.main import app as typer_app

    top = {c.name or c.callback.__name__ for c in typer_app.registered_commands}
    assert {"tui", "serve", "scan", "status", "remediate"} <= top
    groups = {g.name: g.typer_instance for g in typer_app.registered_groups}
    assert {"models", "connectors", "chat", "files"} <= set(groups)
    names = lambda grp: {c.name or c.callback.__name__ for c in grp.registered_commands}
    assert {"providers", "add", "list", "test"} <= names(groups["models"])
    assert {"list", "configure", "add-custom", "accounts", "run"} <= names(groups["connectors"])
    assert {"allow", "list"} <= names(groups["files"])
    assert {"history", "list"} <= names(groups["chat"])


def test_launch_tui_falls_back_when_not_a_tty(services, monkeypatch):
    import cli.main as cli_main

    called = {"plain": 0}

    class NotATty:
        def isatty(self):
            return False

    monkeypatch.setattr(cli_main.sys, "stdin", NotATty())
    monkeypatch.setattr(cli_main.sys, "stdout", NotATty())
    monkeypatch.setattr(cli_main, "get_services", lambda: services)
    monkeypatch.setattr(
        cli_main,
        "_plain_loop",
        lambda svc, compact=False: called.__setitem__("plain", called["plain"] + 1),
    )

    cli_main._launch_tui(theme="dark", compact=True)
    assert called["plain"] == 1
