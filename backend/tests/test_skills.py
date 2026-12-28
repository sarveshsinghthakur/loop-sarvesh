"""Agent skill tests: seeding, CRUD, prompt injection, import/export and the API."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app


@pytest.fixture
def client(services):
    return TestClient(create_app())


def _h(services):
    return {"X-LOOP-Token": services.settings.api_token}


def test_builtin_skills_seeded(services):
    skills = {s["id"]: s for s in services.skills.list()}
    assert "code-review" in skills
    assert skills["code-review"]["builtin"] is True
    assert skills["code-review"]["enabled"] is True


def test_create_update_delete(services):
    skill = services.skills.create("Release checklist", "1. Bump the version.\n2. Tag it.", description="Ship steps")
    assert skill["id"] == "release-checklist"
    assert skill["enabled"] is True

    updated = services.skills.update("release-checklist", {"agents": ["coding"]})
    assert updated["agents"] == ["coding"]

    assert services.skills.set_enabled("release-checklist", False)["enabled"] is False
    assert services.skills.delete("release-checklist") is True
    assert services.skills.get("release-checklist") is None


def test_builtin_cannot_be_deleted(services):
    assert services.skills.delete("code-review") is False


def test_create_requires_name_and_instructions(services):
    with pytest.raises(ValueError):
        services.skills.create("", "text")
    with pytest.raises(ValueError):
        services.skills.create("Name", "  ")


def test_duplicate_create_rejected(services):
    services.skills.create("Tone", "Be brief.")
    with pytest.raises(ValueError):
        services.skills.create("Tone", "Be long.")


def test_prompt_block_only_for_matching_agents(services):
    services.skills.create("Coding house style", "Use type hints.", agents=["coding"])
    services.skills.create("Global rule", "Answer in English.")

    coding = services.skills.prompt_block("coding")
    assert "Coding house style" in coding
    assert "Use type hints." in coding
    assert "Global rule" in coding

    research = services.skills.prompt_block("research")
    assert "Coding house style" not in research
    assert "Global rule" in research


def test_disabled_skill_is_not_in_prompt(services):
    services.skills.create("Temporary", "Do the thing.", agents=["assistant"])
    services.skills.set_enabled("temporary", False)
    assert "Temporary" not in services.skills.prompt_block("assistant")


def test_export_and_import_roundtrip(services):
    services.skills.create("Export me", "Body text", agents=["assistant"])
    package = services.skills.export_skill("export-me")
    assert package["schema"] == "loop.skill/1"
    assert package["instructions"] == "Body text"

    services.skills.delete("export-me")
    restored = services.skills.import_skill(package)
    assert restored["id"] == "export-me"
    assert restored["instructions"] == "Body text"
    assert restored["agents"] == ["assistant"]


def test_import_rejects_invalid_package(services):
    with pytest.raises(ValueError):
        services.skills.import_skill({"name": "No instructions"})
    with pytest.raises(ValueError):
        services.skills.import_skill({"name": "Bad agents", "instructions": "x", "agents": "coding"})


def test_skills_api_roundtrip(client, services):
    created = client.post("/api/skills", headers=_h(services), json={
        "name": "API skill",
        "instructions": "Do the API thing.",
        "agents": ["assistant"],
    })
    assert created.status_code == 200
    skill_id = created.json()["id"]

    listing = client.get("/api/skills", headers=_h(services)).json()
    assert any(s["id"] == skill_id for s in listing["skills"])

    patched = client.patch(f"/api/skills/{skill_id}", headers=_h(services), json={"enabled": False})
    assert patched.json()["enabled"] is False

    exported = client.get(f"/api/skills/{skill_id}/export", headers=_h(services))
    assert exported.json()["schema"] == "loop.skill/1"

    deleted = client.delete(f"/api/skills/{skill_id}", headers=_h(services))
    assert deleted.json()["ok"] is True


def test_builtin_delete_via_api_is_rejected(client, services):
    res = client.delete("/api/skills/code-review", headers=_h(services))
    assert res.status_code == 400


def test_skills_command_lists(services):
    import asyncio

    from backend.commands import execute_command

    res = asyncio.run(execute_command(services, "/skills"))
    assert res["ok"] is True
    assert "code-review" in res["output"]
