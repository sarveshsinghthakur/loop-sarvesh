"""Agent manager tests: built-ins, custom agents, engine profile wiring."""
from __future__ import annotations


def test_builtin_agents_seeded(services):
    agents = {a["id"]: a for a in services.agent_manager.list()}
    for expected in ("assistant", "coding", "research", "security", "scheduling", "voice", "image", "email", "files", "browser"):
        assert expected in agents
        assert agents[expected]["builtin"] is True


def test_custom_agent_crud(services):
    agent = services.agent_manager.create(
        name="Docs Writer",
        description="Writes documentation",
        instructions="Write clear docs.",
        tools=["read_file", "write_file"],
        permissions=["filesystem.read", "filesystem.write"],
    )
    assert agent["id"] == "docs-writer"
    assert services.agent_manager.get("docs-writer")["tools"] == ["read_file", "write_file"]

    updated = services.agent_manager.update("docs-writer", {"instructions": "Be brief."})
    assert updated["instructions"] == "Be brief."
    assert services.agent_manager.set_enabled("docs-writer", False)["enabled"] is False
    assert services.agent_manager.delete("docs-writer") is True
    assert services.agent_manager.get("docs-writer") is None


def test_builtin_cannot_be_deleted(services):
    assert services.agent_manager.delete("coding") is False


def test_unknown_permission_rejected(services):
    try:
        services.agent_manager.create(name="Bad", permissions=["root.everything"])
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError")


def test_engine_uses_profile_tools(services):
    profile = services.agent._profile("coding")
    assert profile is not None
    services.agent._current_profile = profile
    names = {t["function"]["name"] for t in (services.agent._tool_list() or [])}
    assert "read_file" in names
    assert "run_command" in names
    assert "scan_file" not in names
    granted = services.agent._granted()
    assert "shell.exec" in granted
