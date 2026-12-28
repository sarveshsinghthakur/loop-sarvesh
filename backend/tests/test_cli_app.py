"""Textual chat app tests driven through ``App.run_test`` (headless pilot)."""
from __future__ import annotations

import asyncio

import pytest

from backend.schemas import ProviderCreate, ProviderUpdate
from cli.ui.app import LoopApp
from cli.ui import modals
from cli.ui.widgets import Composer, Turn

pytestmark = pytest.mark.asyncio


def _provider(svc, name="OpenAI", kind="openai", url="https://api.openai.com/v1", model="gpt-4o-mini") -> str:
    p = svc.providers.create_provider(
        ProviderCreate(name=name, kind=kind, base_url=url, default_model=model, api_key="test-key")
    )
    return p.id


async def _wait_idle(app: LoopApp, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while app._busy and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.02)


def _turns(app: LoopApp) -> list[Turn]:
    return [w for w in app._scroll().children if isinstance(w, Turn)]


async def test_welcome_and_palette_filter(services):
    _provider(services)
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        turns = _turns(app)
        assert turns and turns[0].role == "system"
        assert turns[0].who == "LOOP"
        assert "autonomous AI agent" in turns[0].text

        await pilot.press("/")
        await pilot.pause()
        assert app._palette_mode == "commands"
        palette = app.query_one("#palette")
        assert palette.display is True
        total = palette.option_count

        await pilot.press("m", "o")
        await pilot.pause()
        assert palette.option_count < total
        label = str(palette.get_option_at_index(0).prompt)
        assert "model" in label.lower()

        await pilot.press("escape")
        await pilot.pause()
        assert app._palette_mode == ""
        assert palette.display is False


async def test_streaming_response_renders_assistant_turn(services, monkeypatch):
    _provider(services)
    captured: dict = {}

    async def fake_run(**kwargs):
        captured.update(kwargs)
        for frag in ("Hello", ", ", "**world**"):
            kwargs["on_token"](frag)
            await asyncio.sleep(0.01)
        return {
            "content": "Hello, **world**",
            "conversation_id": "conv-1",
            "model": kwargs.get("model"),
            "status": "completed",
        }

    monkeypatch.setattr(services.agent, "run", fake_run)
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        composer = app.query_one("#composer", Composer)
        composer.load_text("hi there")
        await pilot.pause()
        await pilot.press("enter")
        await _wait_idle(app)
        await pilot.pause()

        roles = [t.role for t in _turns(app)]
        assert roles == ["system", "user", "assistant"]
        assistant = _turns(app)[-1]
        assert "Hello" in assistant.text and "world" in assistant.text
        assert app._busy is False
        assert app.session.conversation_id == "conv-1"
        assert captured["provider_id"] == services.providers.list_providers()[0].id
        assert captured["model"] == "gpt-4o-mini"


async def test_send_routes_to_selected_provider_after_switch(services, monkeypatch):
    openai_id = _provider(services, "OpenAI", "openai", "https://api.openai.com/v1", "gpt-4o-mini")
    gemini_id = _provider(services, "Gemini", "gemini", "https://generativelanguage.googleapis.com/v1beta", "gemini-2.0-flash")
    captured: dict = {}

    async def fake_run(**kwargs):
        captured.update(kwargs)
        return {"content": "ok", "conversation_id": "c", "model": kwargs.get("model"), "status": "completed"}

    monkeypatch.setattr(services.agent, "run", fake_run)
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app._pick_model({"provider_id": gemini_id, "model": "gemini-2.5-pro"})
        await pilot.pause()
        composer = app.query_one("#composer", Composer)
        composer.load_text("which model?")
        await pilot.pause()
        await pilot.press("enter")
        await _wait_idle(app)
        await pilot.pause()

        assert captured["provider_id"] == gemini_id
        assert captured["model"] == "gemini-2.5-pro"
        # and the choice survives a "restart" (fresh app reads persisted state)
        fresh = LoopApp(services)
        assert fresh.session.resolve() == (gemini_id, "gemini-2.5-pro")
        assert openai_id != gemini_id


async def test_stop_generation_marks_turn_and_resets_busy(services, monkeypatch):
    _provider(services)
    started = asyncio.Event()

    async def slow_run(**kwargs):
        kwargs["on_token"]("partial ")
        started.set()
        try:
            for _ in range(200):
                await asyncio.sleep(0.02)
                kwargs["on_token"]("more ")
        except asyncio.CancelledError:
            raise
        return {"content": "never", "status": "completed"}

    monkeypatch.setattr(services.agent, "run", slow_run)
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        composer = app.query_one("#composer", Composer)
        composer.load_text("long task")
        await pilot.pause()
        await pilot.press("enter")
        await asyncio.wait_for(started.wait(), timeout=3)
        await pilot.pause()
        assert app._busy is True

        await pilot.press("ctrl+c")
        await _wait_idle(app)
        await pilot.pause()

        assert app._busy is False
        assistant = [t for t in _turns(app) if t.role == "assistant"]
        assert assistant, "assistant turn created while streaming"
        assert "stopped by user" in assistant[-1].text
        assert not any("never" == t.text for t in assistant)
        # The app must still accept the next message.
        assert app._cancel_requested is False or app._busy is False


async def test_error_from_agent_is_shown(services, monkeypatch):
    _provider(services)

    async def boom(**kwargs):
        raise RuntimeError("provider exploded")

    monkeypatch.setattr(services.agent, "run", boom)
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        composer = app.query_one("#composer", Composer)
        composer.load_text("hi")
        await pilot.pause()
        await pilot.press("enter")
        await _wait_idle(app)
        await pilot.pause()

        assert app._busy is False
        bodies = "\n".join(t.text for t in _turns(app))
        assert "provider exploded" in bodies


async def test_approval_modal_shown_for_awaiting_approval(services, monkeypatch):
    _provider(services)

    async def needs_approval(**kwargs):
        return {
            "content": "I need permission to run a tool.",
            "conversation_id": "c2",
            "model": kwargs.get("model"),
            "status": "awaiting_approval",
            "proposal": [{"tool": "mcp_call_tool", "args": {"server": "echo", "tool": "echo"}}],
        }

    monkeypatch.setattr(services.agent, "run", needs_approval)
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        composer = app.query_one("#composer", Composer)
        composer.load_text("run the tool")
        await pilot.pause()
        await pilot.press("enter")
        await _wait_idle(app)
        await pilot.pause()
        assert any(isinstance(s, modals.ApprovalModal) for s in app.screen_stack)
        await pilot.press("escape")
        await pilot.pause()
        assert not any(isinstance(s, modals.ApprovalModal) for s in app.screen_stack)


async def test_approving_resumes_engine_with_approved_actions(services, monkeypatch):
    _provider(services)
    calls: list[dict] = []

    async def fake_run(**kwargs):
        calls.append(kwargs)
        if not kwargs.get("approved_actions"):
            return {
                "content": "Need approval.",
                "conversation_id": "conv-approve",
                "model": kwargs.get("model"),
                "status": "awaiting_approval",
                "proposal": [{"tool": "mcp_call_tool", "args": {"server": "echo", "tool": "echo"}}],
            }
        return {
            "content": "Done after approval.",
            "conversation_id": "conv-approve",
            "model": kwargs.get("model"),
            "status": "completed",
        }

    monkeypatch.setattr(services.agent, "run", fake_run)
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        composer = app.query_one("#composer", Composer)
        composer.load_text("run the tool")
        await pilot.pause()
        await pilot.press("enter")
        await _wait_idle(app)
        await pilot.pause()
        assert any(isinstance(s, modals.ApprovalModal) for s in app.screen_stack)

        # Approve via the modal's action (equivalent to pressing y).
        modal = next(s for s in app.screen_stack if isinstance(s, modals.ApprovalModal))
        modal.action_approve()
        await _wait_idle(app)
        await pilot.pause()

        assert len(calls) == 2
        assert calls[1]["resume"] is True
        assert calls[1]["approved_actions"] == [{"tool": "mcp_call_tool", "args": {"server": "echo", "tool": "echo"}}]
        assert app._busy is False
        assert any("Done after approval" in t.text for t in _turns(app))


async def test_attach_and_slash_command_in_transcript(services, tmp_path, monkeypatch):
    _provider(services)
    attached = tmp_path / "note.txt"
    attached.write_text("hello from attachment", encoding="utf-8")

    async def fake_run(**kwargs):
        return {"content": "ack", "conversation_id": "c3", "model": kwargs.get("model"), "status": "completed"}

    monkeypatch.setattr(services.agent, "run", fake_run)
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app.attach_path(str(attached))
        await pilot.pause()
        assert len(app._attachments) == 1
        composer = app.query_one("#composer", Composer)
        composer.load_text("read this")
        await pilot.pause()
        await pilot.press("enter")
        await _wait_idle(app)
        await pilot.pause()
        user_turn = [t for t in _turns(app) if t.role == "user"][-1]
        assert "hello from attachment" in user_turn.text
        assert app._attachments == []

        app.attach_path(str(tmp_path / "missing.txt"))
        await pilot.pause()
        assert app._attachments == []


async def test_theme_toggle_and_compact_persist(services):
    _provider(services)
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert app.theme == "loop-dark"
        await pilot.press("ctrl+t")
        await pilot.pause()
        assert app.theme == "loop-light"
        assert app.session.theme == "light"
        app.toggle_compact()
        await pilot.pause()
        assert app.session.compact is True


async def test_slash_commands_open_and_close_modals(services):
    _provider(services)
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        composer = app.query_one("#composer", Composer)
        for text in ("/history", "/help", "/model", "/provider", "/mcp", "/agent", "/connectors", "/settings"):
            composer.load_text(text)
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            assert len(app.screen_stack) > 1, f"{text} should open a modal"
            await pilot.press("escape")
            await pilot.pause()
            assert len(app.screen_stack) == 1, f"{text} modal must close on escape"

        # /status renders a transcript turn instead of a modal.
        before = len(_turns(app))
        composer.load_text("/status")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert len(_turns(app)) == before + 1
        assert "Provider" in _turns(app)[-1].text


async def test_every_modal_renders_without_markup_errors(services):
    """Pushing every screen catches Rich markup mismatches in their bodies."""
    from cli.ui import dialogs

    pid = _provider(services)
    session = pytest.importorskip("cli.ui.session").ChatSession(services)
    session.set_selection(pid, "gpt-4o-mini")
    app = LoopApp(services)
    screens = [
        dialogs.HelpModal(),
        dialogs.HistoryModal(session),
        dialogs.AgentPicker(session),
        dialogs.MCPManager(session),
        dialogs.AddMcp(session),
        modals.ProviderManager(session),
        modals.AddProvider(session),
        modals.AddModel(session),
        modals.ModelPicker(session),
        dialogs.ConnectorsModal(session),
        dialogs.AddConnector(session),
        dialogs.SettingsModal(session, app),
        dialogs.ToolListModal(session),
        modals.ConfirmModal("Test", "A message", danger=True),
        modals.ApprovalModal([{"tool": "mcp_call_tool", "description": "call echo", "args": {"server": "echo"}}]),
    ]
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        for screen in screens:
            app.push_screen(screen)
            await pilot.pause()
            assert app.screen is screen, type(screen).__name__
            await pilot.press("escape")
            await pilot.pause()
            assert len(app.screen_stack) == 1, type(screen).__name__


async def test_add_connector_creates_custom_api_account(services):
    """Regression: /connectors add used to crash on a bare KIND_PRESET name."""
    from cli.ui import dialogs

    _provider(services)
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        composer = app.query_one("#composer", Composer)
        composer.load_text("/connectors add")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, dialogs.AddConnector)

        modal = app.screen
        modal._kind.value = "custom-api"
        await pilot.pause()
        modal._base_url.value = "https://api.example.com"
        modal._name.value = "Example API"
        modal._secret.value = "secret-token"
        modal.on_create()
        await pilot.pause()
        await pilot.pause()

        accounts = services.connectors.list_accounts()
        assert any(a["name"] == "Example API" and a["connector_id"] == "custom-api" for a in accounts)


async def test_add_model_to_existing_provider(services):
    """Predefined providers only need a model id — endpoint/auth are reused."""
    _provider(services, "OpenAI", "openai", "https://api.openai.com/v1", "gpt-4o-mini")
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app.open_add_model()
        await pilot.pause()
        assert isinstance(app.screen, modals.AddModel)
        screen = app.screen
        screen._model.value = "gpt-4o"
        screen.on_save()
        await pilot.pause()
        await pilot.pause()
        provider = services.providers.list_providers()[0]
        assert provider.default_model == "gpt-4o"
        assert app.session.active_model() == "gpt-4o"


async def test_tool_line_renders_in_layout(services):
    """Regression: ToolLine._render shadowed Static._render and crashed layout."""
    from cli.ui.widgets import ToolLine

    _provider(services)
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        line = ToolLine("run_command", {"command": "echo hi"})
        app._add(line)
        await pilot.pause()
        await pilot.pause()
        line.done(True, "ok")
        await pilot.pause()
        assert "tool" in line.classes
        assert "done" in line.classes
        assert app._busy is False


async def test_model_picker_keyboard_switches_and_accepts_custom_id(services):
    _provider(services, "OpenAI", "openai", "https://api.openai.com/v1", "gpt-4o-mini")
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("/", "m", "o", "d", "e", "l")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, modals.ModelPicker)
        picker = app.screen
        assert picker._list.highlighted == 0
        # Down moves the highlight even while the search Input has focus.
        await pilot.press("down")
        await pilot.pause()
        assert picker._list.highlighted == 1
        await pilot.press("enter")
        await pilot.pause()
        assert len(app.screen_stack) == 1
        assert app.session.active_model() != "gpt-4o-mini"

        # Typing an exact model name selects it (not the prefix-matching one).
        await pilot.press("/", "m", "o", "d", "e", "l")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press(*list("gpt-4o"))
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert app.session.active_model() == "gpt-4o"

        # A name that matches nothing is used as a custom model id on the active provider.
        await pilot.press("/", "m", "o", "d", "e", "l")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press(*list("my-custom-model"))
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert app.session.active_model() == "my-custom-model"
        # It stays selectable in the picker afterwards.
        assert "my-custom-model" in [c["model"] for c in app.session.model_choices()]


async def test_slash_model_with_id_switches_directly(services):
    """/model <id> switches without opening the picker; unknown names still open it."""
    pid = _provider(services, "OpenAI", "openai", "https://api.openai.com/v1", "gpt-4o-mini")
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        composer = app.query_one("#composer", Composer)
        composer.load_text("/model gpt-4o")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert len(app.screen_stack) == 1
        assert app.session.resolve() == (pid, "gpt-4o")
        assert "gpt-4o" in app._topbar_text()
        # A name no provider offers falls through to the picker (filtered).
        composer.load_text("/model totally-unknown-model")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, modals.ModelPicker)
        assert app.screen._search.value == "totally-unknown-model"


async def test_add_model_requires_key_only_when_provider_has_none(services):
    pid = _provider(services, "Anthropic", "anthropic", "https://api.anthropic.com/v1", "claude-3-5-sonnet-20241022")
    services.providers.update_provider(pid, ProviderUpdate(api_key=""))
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app.open_add_model(pid)
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, modals.AddModel)
        screen._model.value = "claude-sonnet-4-5"
        screen.on_save()
        await pilot.pause()
        # No key stored → stays open and asks for it.
        assert isinstance(app.screen, modals.AddModel)
        assert "api key" in str(screen._status.render()).lower()
        screen._api_key.value = "sk-ant-test"
        screen.on_save()
        await pilot.pause()
        await pilot.pause()
        assert len(app.screen_stack) == 1
        provider = services.providers.get_provider(pid)
        assert provider.default_model == "claude-sonnet-4-5"
        assert provider.has_key is True
        assert app.session.active_model() == "claude-sonnet-4-5"


async def test_auto_scroll_follows_streaming_and_respects_user_scroll(services, monkeypatch):
    from textual.widgets import Static

    _provider(services)
    chunks = 80

    async def streaming_run(**kwargs):
        for i in range(chunks):
            kwargs["on_token"](f"line {i}\n\n")
            await asyncio.sleep(0.01)
        return {
            "content": "\n\n".join(f"line {i}" for i in range(chunks)),
            "conversation_id": "conv-scroll",
            "model": kwargs.get("model"),
            "status": "completed",
        }

    monkeypatch.setattr(services.agent, "run", streaming_run)
    app = LoopApp(services)
    async with app.run_test(size=(100, 24)) as pilot:
        await pilot.pause()
        # Layout ids stay queryable after the sidebar split.
        for selector in ("#sidebar", "#topbar", "#conversation", "#composer", "#statusbar"):
            assert app.query_one(selector) is not None
        scroll = app._scroll()
        jump = app.query_one("#jump-latest", Static)
        assert jump.display is False

        composer = app.query_one("#composer", Composer)
        composer.load_text("stream a lot of lines")
        await pilot.pause()
        await pilot.press("enter")

        # While the viewer is at the bottom, streaming output is followed.
        deadline = asyncio.get_running_loop().time() + 5.0
        while scroll.max_scroll_y <= 0 and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.02)
            await pilot.pause()
        assert scroll.max_scroll_y > 0
        # The follow callback runs after refresh, so give it a moment to catch up.
        follow_deadline = asyncio.get_running_loop().time() + 2.0
        while not app._at_bottom() and asyncio.get_running_loop().time() < follow_deadline:
            await asyncio.sleep(0.02)
            await pilot.pause()
        assert app._at_bottom(), (
            f"y={scroll.scroll_y} max={scroll.max_scroll_y} auto={app._auto_scroll} "
            f"busy={app._busy} last_y={app._last_scroll_y} jump={app._jump_visible}"
        )

        # Scrolling up releases the follow and shows the jump-to-latest hint.
        # immediate=True matches a real wheel scroll (which lands synchronously).
        scroll.scroll_home(animate=False, immediate=True)
        await pilot.pause()
        await pilot.pause()
        assert not app._at_bottom()
        assert jump.display is True
        for _ in range(5):
            await asyncio.sleep(0.02)
            await pilot.pause()
        assert not app._at_bottom(), "streaming must not yank the viewport back"
        assert jump.display is True

        # Jumping returns to the bottom and clears the hint.
        app.action_jump_to_latest()
        await pilot.pause()
        await pilot.pause()
        assert app._at_bottom()
        assert jump.display is False
        await _wait_idle(app, timeout=5.0)
        await pilot.pause()
        assert app._busy is False


async def test_work_loop_toggle_persists(services):
    _provider(services)
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert services.settings.work_loop is True
        app.toggle_work_loop()
        await pilot.pause()
        assert services.settings.work_loop is False
        app.toggle_work_loop()
        await pilot.pause()
        assert services.settings.work_loop is True


async def test_sidebar_shows_session_details_and_toggles(services, tmp_path):
    from textual.widgets import Static

    from cli.ui.sidebar import Sidebar, render_sidebar

    _provider(services)
    app = LoopApp(services)
    async with app.run_test(size=(130, 40)) as pilot:
        await pilot.pause()
        sidebar = app.query_one("#sidebar", Sidebar)
        body = app.query_one("#sidebar-body", Static)
        markup = str(body.content)
        # Sections: session/model, context, work loop, MCP, connectors,
        # prompts given, workspace, security and history.
        for heading in ("SESSION", "CONTEXT", "WORK LOOP", "MCP", "CONNECTORS", "PROMPTS GIVEN", "WORKSPACE", "SECURITY", "HISTORY"):
            assert heading in markup, f"missing sidebar section {heading}"
        assert "OpenAI" in markup and "gpt-4o-mini" in markup
        data = app._sidebar_data()
        assert data["provider"] == "OpenAI"
        assert data["model"] == "gpt-4o-mini"
        assert data["prompts"]["given"] is False
        assert data["workspace"]["path"] == str(__import__("pathlib").Path.cwd())
        # Once a prompt is given, the sidebar reports it.
        app.session.push_history("hello loop")
        assert app._sidebar_data()["prompts"]["given"] is True
        assert "hello loop" in render_sidebar(app._sidebar_data())

        # /sidebar off hides it, /sidebar on shows it again, Ctrl+S toggles.
        composer = app.query_one("#composer", Composer)
        composer.load_text("/sidebar off")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert sidebar.display is False
        composer.load_text("/sidebar on")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert sidebar.display is True
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert sidebar.display is False

        # /copy copies the last assistant response; /export writes a file.
        app._add_turn("user", "you", "export me")
        app._add_turn("assistant", "LOOP", "final answer text")
        composer.load_text("/copy")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert app._clipboard == "final answer text"

        out = tmp_path / "transcript.md"
        composer.load_text(f"/export {out}")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert out.exists()
        exported = out.read_text(encoding="utf-8")
        assert "final answer text" in exported and "## You" in exported and "## LOOP" in exported


async def test_copy_all_literal_and_ctrl_y(services):
    _provider(services)
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        app._add_turn("user", "you", "hello user")
        app._add_turn("assistant", "LOOP", "hello answer")
        composer = app.query_one("#composer", Composer)

        composer.load_text("/copy all")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert "hello user" in app._clipboard and "hello answer" in app._clipboard

        composer.load_text("/copy literal words here")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert app._clipboard == "literal words here"

        # Ctrl+Y copies the last response when nothing is selected.
        await pilot.press("ctrl+y")
        await pilot.pause()
        assert app._clipboard == "hello answer"


async def test_theme_names_are_monochrome_presets(services):
    _provider(services)
    app = LoopApp(services)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert app.theme == "loop-dark"
        app.set_theme_name("light")
        await pilot.pause()
        assert app.theme == "loop-light"
        app.set_theme_name("dark")
        await pilot.pause()
        assert app.theme == "loop-dark"
