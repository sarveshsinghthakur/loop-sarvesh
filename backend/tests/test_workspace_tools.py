"""Workspace filesystem/shell tools, vision attachments and TUI Ctrl+C exit tests."""
from __future__ import annotations

import asyncio
import base64
import os
import time

import pytest

from backend.core.errors import ApprovalRequired
from backend.core.media import collect_images, format_model_content, prepare_attachments
from backend.providers.adapters import ChatResult

# 1x1 transparent PNG
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)

SHELL_PERMS = {
    "filesystem.read", "filesystem.write", "shell.exec", "connector.read",
    "provider.read", "memory.read", "memory.write", "scanner.run", "scanner.read",
}


@pytest.fixture
def workspace(services, tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    services.authorize_dir(str(ws))
    return ws


def _tool(services, name, args, *, approved=False, autonomous=False):
    return services.tools.execute(
        name, args, granted_permissions=SHELL_PERMS, approved=approved, autonomous=autonomous,
    )


# ── filesystem CRUD ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_workspace_info_lists_authorized_dir(services, workspace):
    info = await _tool(services, "workspace_info", {})
    assert os.path.normcase(str(workspace.resolve())) in {
        os.path.normcase(str(d)) for d in info["authorized_dirs"]
    }
    assert info["workspace"] == os.getcwd()


@pytest.mark.asyncio
async def test_write_requires_approval_then_creates_file(services, workspace):
    target = workspace / "notes" / "hello.txt"
    with pytest.raises(ApprovalRequired):
        await _tool(services, "write_file", {"path": str(target), "content": "hello"})
    assert not target.exists()

    result = await _tool(services, "write_file", {"path": str(target), "content": "hello"}, approved=True)
    assert result["created"] is True and result["bytes"] == 5
    assert target.read_text(encoding="utf-8") == "hello"

    updated = await _tool(services, "write_file", {"path": str(target), "content": "bye"}, approved=True)
    assert updated["updated"] is True
    assert target.read_text(encoding="utf-8") == "bye"


@pytest.mark.asyncio
async def test_read_and_edit_file(services, workspace):
    target = workspace / "app.py"
    target.write_text("one\ntwo\ntwo\nthree\n", encoding="utf-8")

    full = await _tool(services, "read_file", {"path": str(target)})
    assert full["total_lines"] == 5 and "three" in full["content"]

    partial = await _tool(services, "read_file", {"path": str(target), "start_line": 2, "end_line": 2})
    assert partial["content"] == "two" and partial["start_line"] == 2

    # Ambiguous replacement is refused without replace_all.
    ambiguous = await _tool(services, "edit_file", {"path": str(target), "old": "two", "new": "2"}, approved=True)
    assert "error" in ambiguous
    assert target.read_text(encoding="utf-8").count("two") == 2

    with pytest.raises(ApprovalRequired):
        await _tool(services, "edit_file", {"path": str(target), "old": "two", "new": "2", "replace_all": True})

    edited = await _tool(
        services, "edit_file", {"path": str(target), "old": "two", "new": "2", "replace_all": True}, approved=True,
    )
    assert edited["replacements"] == 2
    assert target.read_text(encoding="utf-8") == "one\n2\n2\nthree\n"


@pytest.mark.asyncio
async def test_list_glob_grep(services, workspace):
    (workspace / "pkg").mkdir()
    (workspace / "pkg" / "a.py").write_text("def alpha():\n    return 'needle'\n", encoding="utf-8")
    (workspace / "pkg" / "b.txt").write_text("needle here too\n", encoding="utf-8")
    (workspace / "node_modules").mkdir()
    (workspace / "node_modules" / "skip.py").write_text("needle should be skipped\n", encoding="utf-8")

    listed = await _tool(services, "list_directory", {"path": str(workspace), "recursive": True})
    names = {os.path.basename(e["path"]) for e in listed["entries"]}
    assert {"a.py", "b.txt", "pkg"} <= names
    assert "skip.py" not in names

    globbed = await _tool(services, "glob_files", {"pattern": "**/*.py", "path": str(workspace)})
    assert [os.path.basename(m) for m in globbed["matches"]] == ["a.py"]

    grepped = await _tool(services, "grep_files", {"pattern": "needle", "path": str(workspace)})
    found = {os.path.basename(h["path"]) for h in grepped["matches"]}
    assert found == {"a.py", "b.txt"}
    assert all("skip.py" not in h["path"] for h in grepped["matches"])

    only_py = await _tool(services, "grep_files", {"pattern": "needle", "path": str(workspace), "glob": "*.py"})
    assert [os.path.basename(h["path"]) for h in only_py["matches"]] == ["a.py"]


@pytest.mark.asyncio
async def test_delete_file_and_directory(services, workspace):
    f = workspace / "junk.txt"
    f.write_text("x", encoding="utf-8")
    with pytest.raises(ApprovalRequired):
        await _tool(services, "delete_path", {"path": str(f)})
    assert f.exists()
    deleted = await _tool(services, "delete_path", {"path": str(f)}, approved=True)
    assert deleted["type"] == "file" and not f.exists()

    d = workspace / "folder"
    d.mkdir()
    (d / "inside.txt").write_text("y", encoding="utf-8")
    refused = await _tool(services, "delete_path", {"path": str(d)}, approved=True)
    assert "error" in refused and d.exists()
    gone = await _tool(services, "delete_path", {"path": str(d), "recursive": True}, approved=True)
    assert gone["type"] == "dir" and not d.exists()

    # The workspace root itself may never be deleted.
    root_attempt = await _tool(services, "delete_path", {"path": str(workspace), "recursive": True}, approved=True)
    assert "error" in root_attempt and workspace.exists()


@pytest.mark.asyncio
async def test_path_escape_rejected(services, workspace, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    escaped = await _tool(services, "read_file", {"path": str(outside)})
    assert "error" in escaped
    traversal = await _tool(services, "read_file", {"path": str(workspace / ".." / "outside.txt")})
    assert "error" in traversal
    write_escape = await _tool(services, "write_file", {"path": str(tmp_path / "pwned.txt"), "content": "x"}, approved=True)
    assert "error" in write_escape
    assert not (tmp_path / "pwned.txt").exists()
    # Error results are JSON-serializable so the agent loop can hand them back to the model.
    import json

    json.dumps(traversal)


@pytest.mark.asyncio
async def test_read_file_image_returns_vision_block(services, workspace):
    img = workspace / "pixel.png"
    img.write_bytes(PNG_1X1)
    result = await _tool(services, "read_file", {"path": str(img)})
    assert result["__vision__"] is True
    assert result["type"] == "image" and result["mime"] == "image/png"
    assert base64.b64decode(result["image_base64"]) == PNG_1X1


# ── shell ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_run_command_requires_approval_and_executes(services, workspace):
    marker = f"loop-shell-test-{os.getpid()}"
    command = f'echo {marker}'
    with pytest.raises(ApprovalRequired):
        await _tool(services, "run_command", {"command": command, "cwd": str(workspace)})

    result = await _tool(services, "run_command", {"command": command, "cwd": str(workspace)}, approved=True)
    assert result["ok"] is True and result["exit_code"] == 0
    assert marker in result["stdout"]


@pytest.mark.asyncio
async def test_run_command_failure_and_rejects_escape_cwd(services, workspace, tmp_path):
    if os.name == "nt":
        command = "exit 3"
    else:
        command = "exit 3"
    failed = await _tool(services, "run_command", {"command": command, "cwd": str(workspace)}, approved=True)
    assert failed["ok"] is False and failed["exit_code"] == 3

    escaped = await _tool(services, "run_command", {"command": "echo hi", "cwd": str(tmp_path)}, approved=True)
    assert "error" in escaped


@pytest.mark.asyncio
async def test_engine_approval_gate_for_shell(services, workspace):
    """The engine surfaces run_command as a proposal instead of executing it."""
    calls = {"n": 0}

    async def fake_chat(provider_id, model, messages, *, tools=None, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            return ChatResult(text="", tool_calls=[{
                "id": "c1", "type": "function",
                "function": {"name": "run_command", "arguments": '{"command": "echo hi"}'},
            }], finish_reason="tool_calls")
        return ChatResult(text="done", tool_calls=[], finish_reason="stop")

    from backend.schemas import ProviderCreate
    from unittest.mock import patch

    services.providers.create_provider(ProviderCreate(name="Mock", kind="openai", base_url="https://api.example.com/v1", default_model="m", api_key="k"))
    with patch.object(services.providers, "chat", new=fake_chat):
        result = await services.agent.run(message="run echo hi", agent="assistant")
    assert result["status"] == "awaiting_approval"
    assert result["proposal"][0]["tool"] == "run_command"


# ── media helpers + engine vision routing ────────────────────────────────


def test_media_helpers_for_image_text_and_binary(tmp_path):
    png = tmp_path / "p.png"
    png.write_bytes(PNG_1X1)
    txt = tmp_path / "n.txt"
    txt.write_text("hello", encoding="utf-8")
    binf = tmp_path / "blob.bin"
    binf.write_bytes(b"\x00\x01\x02\xff\xfe")

    blocks = prepare_attachments([str(png), str(txt), str(binf)])
    assert [b["type"] for b in blocks] == ["image", "text", "binary"]
    images, extra = collect_images(blocks)
    assert len(images) == 1 and images[0]["mime"] == "image/png"
    assert "hello" in extra and "binary" in extra

    openai = format_model_content("hi", images, "openai")
    assert openai[0] == {"type": "text", "text": "hi"}
    assert openai[1]["type"] == "image_url" and openai[1]["image_url"]["url"].startswith("data:image/png;base64,")
    anthropic = format_model_content("hi", images, "anthropic")
    assert anthropic[0]["type"] == "image" and anthropic[0]["source"]["media_type"] == "image/png"
    gemini = format_model_content("hi", images, "gemini")
    assert gemini[1]["inlineData"]["mimeType"] == "image/png"


def test_adapters_serialize_multimodal_blocks():
    from backend.providers.adapters import AnthropicAdapter, GeminiAdapter, OpenAIAdapter

    content = format_model_content("look", [{"mime": "image/png", "data": "QUJD"}], "openai")
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": content}]
    oa = OpenAIAdapter("https://x").build_body("m", messages, 0.5, 100, False, None)
    assert oa["messages"][-1]["content"][1]["type"] == "image_url"

    an = AnthropicAdapter("https://x").build_body("m", messages, 0.5, 100, False, None)
    image_blocks = [b for b in an["messages"][0]["content"] if b.get("type") == "image"]
    assert image_blocks and image_blocks[0]["source"]["media_type"] == "image/png"
    assert image_blocks[0]["source"]["data"] == "QUJD"
    assert any(b.get("type") == "text" and b.get("text") == "look" for b in an["messages"][0]["content"])

    gm = GeminiAdapter("https://x").build_body("m", messages, 0.5, 100, False, None)
    gem_parts = gm["contents"][0]["parts"]
    assert any(p.get("inlineData", {}).get("data") == "QUJD" for p in gem_parts)


@pytest.mark.asyncio
async def test_engine_sends_attached_image_as_multimodal_and_persists_meta_only(services, tmp_path):
    from unittest.mock import patch
    from backend.schemas import ProviderCreate
    from backend.database.models import Message
    from sqlalchemy import select

    png = tmp_path / "shot.png"
    png.write_bytes(PNG_1X1)
    services.providers.create_provider(ProviderCreate(name="Mock", kind="openai", base_url="https://api.example.com/v1", default_model="m", api_key="k"))
    captured: dict = {}

    async def fake_chat(provider_id, model, messages, **kw):
        captured["messages"] = messages
        return ChatResult(text="it is a pixel", tool_calls=[], finish_reason="stop")

    blocks = prepare_attachments([str(png)])
    with patch.object(services.providers, "chat", new=fake_chat):
        result = await services.agent.run(message="what is this?", agent="assistant", attachments=blocks)
    assert result["status"] == "done" and result["content"] == "it is a pixel"
    user_msg = next(m for m in captured["messages"] if m["role"] == "user")
    assert isinstance(user_msg["content"], list)
    assert any(p.get("type") == "image_url" for p in user_msg["content"])
    data_url = next(p for p in user_msg["content"] if p.get("type") == "image_url")["image_url"]["url"]
    assert base64.b64decode(data_url.split(",", 1)[1]) == PNG_1X1

    with services.db.session() as s:
        rows = s.execute(select(Message).where(Message.role == "user")).scalars().all()
    assert rows and rows[-1].attachments and "data" not in rows[-1].attachments[-1]
    assert rows[-1].attachments[-1]["mime"] == "image/png"


# ── TUI: Ctrl+C double-tap exit and image attach ─────────────────────────


def _provider(svc):
    from backend.schemas import ProviderCreate

    return svc.providers.create_provider(
        ProviderCreate(name="OpenAI", kind="openai", base_url="https://api.openai.com/v1", default_model="gpt-4o-mini", api_key="k")
    )


async def _wait_exited(app, pilot, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if app._exit:
            return True
        await pilot.pause(0.02)
    return app._exit


@pytest.mark.asyncio
async def test_ctrl_c_twice_quits_tui(services):
    from cli.ui.app import LoopApp

    _provider(services)
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("ctrl+c")
        await pilot.pause()
        assert app._exit is False
        assert app._ctrl_c_armed is True
        await pilot.press("ctrl+c")
        await pilot.pause()
        assert await _wait_exited(app, pilot)


@pytest.mark.asyncio
async def test_ctrl_c_single_tap_clears_composer_and_typing_disarms(services):
    from cli.ui.app import LoopApp
    from cli.ui.widgets import Composer

    _provider(services)
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        composer = app.query_one("#composer", Composer)
        composer.load_text("draft")
        await pilot.pause()
        await pilot.press("ctrl+c")
        await pilot.pause()
        assert composer.text == "" and not app._exit and not app._ctrl_c_armed

        await pilot.press("ctrl+c")
        await pilot.pause()
        assert app._ctrl_c_armed is True
        await pilot.press("x")
        await pilot.pause()
        # Typing cancels a pending double-tap quit.
        assert app._ctrl_c_armed is False and not app._exit


@pytest.mark.asyncio
async def test_ctrl_c_while_busy_stops_generation(services, monkeypatch):
    from cli.ui.app import LoopApp
    from cli.ui.widgets import Composer

    _provider(services)
    started = asyncio.Event()

    async def slow_run(**kwargs):
        started.set()
        await asyncio.sleep(30)
        return {"content": "never", "status": "done"}

    monkeypatch.setattr(services.agent, "run", slow_run)
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        composer = app.query_one("#composer", Composer)
        composer.load_text("go")
        await pilot.pause()
        await pilot.press("enter")
        await asyncio.wait_for(started.wait(), timeout=3)
        await pilot.pause()
        assert app._busy is True
        await pilot.press("ctrl+c")
        await pilot.pause()
        assert app._exit is False
        for _ in range(100):
            if not app._busy:
                break
            await pilot.pause(0.02)
        assert app._busy is False


@pytest.mark.asyncio
async def test_slash_run_executes_command_and_renders_output(services, tmp_path):
    from cli.ui.app import LoopApp
    from cli.ui.widgets import Turn

    _provider(services)
    services.authorize_dir(str(tmp_path))
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app.run_shell(f"echo hello-shell")
        for _ in range(150):
            if app._shell_active == 0 and any(
                isinstance(w, Turn) and w.role == "assistant" and "hello-shell" in w.text
                for w in app._scroll().children
            ):
                break
            await pilot.pause(0.02)
        turns = [w for w in app._scroll().children if isinstance(w, Turn)]
        shell_turn = next(t for t in turns if t.role == "assistant" and t.who == "shell")
        assert "hello-shell" in shell_turn.text
        assert "exit code" in shell_turn.text and "**0**" in shell_turn.text


@pytest.mark.asyncio
async def test_attach_image_shows_vision_badge(services, tmp_path):
    from cli.ui.app import LoopApp
    from cli.ui.widgets import Composer, Notice

    _provider(services)
    png = tmp_path / "pixel.png"
    png.write_bytes(PNG_1X1)
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app.attach_path(str(png))
        await pilot.pause()
        assert app._attachments == [str(png)]
        notices = [w for w in app._scroll().children if isinstance(w, Notice)]
        assert any("image/png" in str(w.content) for w in notices), [str(w.content) for w in notices]
