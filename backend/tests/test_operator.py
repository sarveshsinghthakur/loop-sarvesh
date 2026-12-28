"""Tests for the operator services: context, tasks, recorder, macros, planner,
builder, file review, sharing, notifications, team and healing helpers."""
from __future__ import annotations

import asyncio

import pytest

from backend.core.errors import ApprovalRequired
from backend.operator import builder, planner
from backend.operator.healing import locator_strategies


# ------------------------------------------------------------------ context
def test_context_roundtrip_search_and_forget(services):
    ctx = services.operator.context
    ctx.update({"workspace": "C:/work/project", "browser": "chrome", "urls": ["example.com"], "apps": ["code"]})
    saved = ctx.get()
    assert saved["workspace"] == "C:/work/project"
    assert saved["urls"] == ["example.com"]
    assert ctx.search("example")["hits"]
    ctx.forget("urls", "example.com")
    assert ctx.get()["urls"] == []


def test_context_rejects_secret_like_values(services):
    with pytest.raises(ValueError):
        services.operator.context.update({"workspace": "password=hunter2"})
    with pytest.raises(ValueError):
        services.operator.context.create_profile(name="bad", settings={"x": "api_key: abc"})


def test_profiles_create_activate_and_resolve(services):
    ctx = services.operator.context
    profile = ctx.create_profile(name="dev", kind="development", workspace="C:/work/app", apps=["code"])
    activated = ctx.activate_profile(profile["id"])
    assert ctx.get()["workspace"] == "C:/work/app"
    assert activated["restore"]["started"] is False
    resolved = ctx.resolve_project("open my dev project")
    assert resolved["resolved"] is True
    assert resolved["candidate"]["path"] == "C:/work/app"
    assert ctx.delete_profile(profile["id"]) is True


# -------------------------------------------------------------------- tasks
def test_task_timeline_pause_stop_and_report(services):
    tasks = services.operator.tasks
    task = tasks.create(name="Demo", objective="do it", steps=[{"title": "a", "status": "pending"}])
    tasks.set_status(task["id"], "RUNNING", "start")
    tasks.step(task["id"], 0, status="done", message="step a done")
    tasks.pause(task["id"])
    assert tasks.get(task["id"])["status"] == "PAUSED"
    tasks.resume(task["id"])
    tasks.stop(task["id"])
    final = tasks.get(task["id"])
    assert final["status"] == "CANCELLED" and final["cancelled"] is True
    report = tasks.report(task["id"])
    assert report["task"]["id"] == task["id"]
    assert "Timeline" in report["markdown"]
    with pytest.raises(ValueError):
        tasks.set_status(task["id"], "RUNNING")


# ----------------------------------------------------------------- recorder
def test_recorder_redacts_secrets_and_generates_scripts(services):
    rec = services.operator.recorder
    item = rec.start("Login flow")
    rec.add("navigate", target="https://example.com")
    rec.add("type", target="#username", value="me@example.com")
    rec.add("type", target="#password", value="hunter2", description="password")
    stopped = rec.stop(item["id"])
    assert stopped["redacted"] == 1
    secret_event = stopped["events"][2]
    assert secret_event["value"] == "[redacted]"
    script = rec.to_playwright(stopped)
    assert "hunter2" not in script
    assert "REDACTED" in script
    instruction = rec.to_instruction(stopped)
    assert "Open https://example.com" in instruction
    assert "hunter2" not in instruction


def test_recorder_saves_workflow_with_approval(services):
    rec = services.operator.recorder
    item = rec.start("Save me")
    rec.add("navigate", target="https://example.com")
    rec.add("click", target="#go")
    flow = rec.save(item["id"], name="Saved flow", tags=["demo"])
    assert flow["trigger"]["type"] == "manual"
    assert flow["trigger"]["tags"] == ["demo"]
    assert [s["type"] for s in flow["steps"]] == ["approval", "browser"]


def test_recorder_replay_uses_operator_and_refuses_redacted(services, monkeypatch):
    rec = services.operator.recorder
    item = rec.start("Replay me")
    rec.add("navigate", target="https://example.com")
    seen: dict = {}

    def fake_run(actions, **kwargs):
        seen["actions"] = actions
        return {"task": {"id": "t1"}, "result": {"status": "completed", "results": []}}

    monkeypatch.setattr(services.operator, "run_browser", fake_run)
    result = rec.replay(item["id"], approved=True)
    assert result["result"]["status"] == "completed"
    assert seen["actions"][0]["type"] == "navigate"

    rec.stop(item["id"])
    secret = rec.start("Secret")
    rec.add("type", target="#password", value="x")
    with pytest.raises(Exception) as ei:
        rec.replay(secret["id"], approved=True)
    assert "redacted" in str(ei.value).lower()


# ------------------------------------------------------------------ macros
def test_macro_validation_limits_and_run(services):
    macros = services.operator.macros
    with pytest.raises(ValueError):
        macros.create({"name": "empty", "steps": []})
    with pytest.raises(ValueError):
        macros.create({"name": "bad-loop", "steps": [{"type": "loop", "limit": 999, "steps": [{"type": "wait", "seconds": 1}]}]})
    with pytest.raises(ValueError):
        macros.create({"name": "bad-browser", "steps": [{"type": "browser", "actions": [{"nope": 1}]}]})

    macro = macros.create({
        "name": "notify-me",
        "inputs": ["who"],
        "steps": [
            {"type": "notify", "title": "Hello ${who}", "body": "macro ran"},
            {"type": "output", "value": "done ${who}"},
        ],
    })
    result = macros.run(macro["id"], inputs={"who": "team"}, approved=False)
    assert result["task"]["status"] == "COMPLETED"
    notes = services.operator.notifications.list()
    assert any("Hello team" in n["title"] for n in notes)


def test_macro_requires_inputs(services):
    macros = services.operator.macros
    macro = macros.create({"name": "needs-input", "inputs": ["path"], "steps": [{"type": "output", "value": "${path}"}]})
    with pytest.raises(ValueError):
        macros.run(macro["id"], inputs={})


# ----------------------------------------------------------------- planner
def test_planner_extracts_risks_and_edits(services):
    result = services.operator.plan_task("Log in to https://example.com and download the monthly report")
    plan, task = result["plan"], result["task"]
    assert plan["environment"] == "browser"
    assert "https://example.com" in plan["urls"]
    assert any("login" in r.lower() for r in plan["risks"])
    assert task["status"] == "WAITING_FOR_APPROVAL"

    approved = services.operator.approve_plan(task["id"], indexes=[0])
    assert approved["plan"]["steps"][0]["approved"] is True

    edited = services.operator.edit_plan(task["id"], skip_index=1, instruction="Use the test account")
    assert edited["plan"]["steps"][1]["skipped"] is True
    assert edited["plan"]["steps"][-1]["added_by_user"] is True


def test_planner_pending_approval_helper():
    plan = planner.build_plan("summarize notes", context={})
    assert planner.pending_approval(plan) is True
    approved = planner.approve_steps(plan, approve_all=True)
    assert planner.pending_approval(approved) is False


# ----------------------------------------------------------------- builder
def test_builder_from_text_and_compile(services):
    result = services.operator.builder_from_text(
        "Every day, open https://example.com and check whether it is available, and create a report if it fails."
    )
    graph = result["graph"]
    kinds = [n["type"] for n in graph["nodes"]]
    assert "schedule" in kinds and "browser" in kinds and "condition" in kinds
    compiled = result["compiled"]
    assert compiled["trigger"]["type"] == "schedule"
    assert any(s["type"] == "browser" for s in compiled["steps"])


def test_builder_rejects_cycles():
    graph = {
        "nodes": [{"id": "t", "type": "trigger"}, {"id": "a", "type": "browser"}, {"id": "b", "type": "approval"}],
        "edges": [{"from": "t", "to": "a"}, {"from": "a", "to": "b"}, {"from": "b", "to": "a"}],
    }
    with pytest.raises(ValueError):
        builder.validate_graph(graph)


def test_builder_saves_workflow(services):
    result = services.operator.builder_from_text("Check https://example.com and notify me")
    flow = services.operator.builder_save(result["graph"], name="Site check")
    assert flow["name"] == "Site check"
    assert any(s["type"] == "notify" for s in flow["steps"])


# --------------------------------------------------------- files + sharing
def test_file_review_finds_duplicates_read_only(services, tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "package.json").write_text("{}", encoding="utf-8")
    (root / "a.txt").write_text("same content", encoding="utf-8")
    (root / "b.txt").write_text("same content", encoding="utf-8")
    services.authorize_dir(str(root))
    report = services.operator.files.review(str(root))
    assert report["file_count"] == 3
    assert report["duplicates"]
    assert report["read_only"] is True
    assert (root / "a.txt").is_file()  # nothing deleted


def test_rename_needs_approval_and_works(services, tmp_path):
    root = tmp_path / "files"
    root.mkdir()
    target = root / "old.txt"
    target.write_text("x", encoding="utf-8")
    services.authorize_dir(str(root))
    with pytest.raises(ApprovalRequired):
        services.operator.files.apply_rename(str(target), "new.txt")
    result = services.operator.files.apply_rename(str(target), "new.txt", approved=True)
    assert result["ok"] is True and (root / "new.txt").is_file()


def test_sharing_requires_approval_and_copies(services, tmp_path):
    src_dir = tmp_path / "src"
    dst_dir = tmp_path / "dst"
    src_dir.mkdir(), dst_dir.mkdir()
    source = src_dir / "note.txt"
    source.write_text("hello", encoding="utf-8")
    services.authorize_dir(str(src_dir))
    services.authorize_dir(str(dst_dir))
    transfer = services.operator.sharing.propose(source=str(source), destination=str(dst_dir))
    assert transfer["status"] == "proposed"
    with pytest.raises(ApprovalRequired):
        services.operator.sharing.approve(transfer["id"], approved=False)
    done = services.operator.sharing.approve(transfer["id"], approved=True)
    assert done["status"] == "done"
    assert (dst_dir / "note.txt").read_text(encoding="utf-8") == "hello"


def test_sharing_rejects_outside_paths(services, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    with pytest.raises(Exception):
        services.operator.sharing.propose(source=str(outside), destination=str(tmp_path))


# ----------------------------------------------------------- notifications
def test_notifications_read_and_clear(services):
    store = services.operator.notifications
    first = store.create("Task done", body="ok", level="success")
    store.create("Task failed", level="error")
    assert store.unread_count() == 2
    assert store.mark_read(first["id"]) == 1
    assert store.unread_count() == 1
    assert store.clear() == 2
    assert store.list() == []


# -------------------------------------------------------------------- team
def test_team_runs_needed_roles_without_duplicates(services, monkeypatch):
    calls: list[str] = []

    async def fake_run(message: str, agent: str = "assistant", **kwargs) -> dict:
        calls.append(agent)
        return {"content": f"{agent} done", "status": "ok"}

    monkeypatch.setattr(services.agent, "run", fake_run)
    task = asyncio.run(services.operator.team.run("Build a website and verify that it works on https://example.com"))
    assert task["status"] == "COMPLETED"
    assert task["result"]["results"]
    roles = [s["title"] for s in task["steps"]]
    assert any("verification" in r.lower() for r in roles)
    assert calls and len(calls) <= len(task["steps"])


# ------------------------------------------------------------------ healing
def test_locator_strategies_include_alternatives():
    strategies = locator_strategies("#login")
    assert strategies[0] == "#login"
    assert '[name="login"]' in strategies
    assert len(strategies) == len(set(strategies))
