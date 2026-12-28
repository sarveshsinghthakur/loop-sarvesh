"""The LOOP chat application: OpenCode-inspired terminal agent UI."""
from __future__ import annotations

import asyncio
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from rich.markup import escape
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from backend.agents.engine import AGENT_PERSONAS
from backend.core.logging import get_logger
from backend.core.media import prepare_attachments, describe_attachments, sniff_image_mime

from . import commands, dialogs, modals, theme
from .session import ChatSession, relative_time
from .sidebar import RightSidebar, Sidebar, system_stats
from .widgets import Composer, Conversation, Notice, ToolLine, Turn

log = get_logger("cli.ui")

COMPOSER_PLACEHOLDER = "Message LOOP…  / commands    Shift+Enter to newline • Enter to send"
QUIT_TAP_WINDOW_S = 2.0
# Slash commands that run through the shared backend command service. The list
# comes from backend/commands.py so the TUI never drifts behind it.
try:
    from backend.commands import COMMAND_NAMES as _SHARED_COMMAND_NAMES
except Exception:  # noqa: BLE001 - the TUI must start even if the backend import fails
    _SHARED_COMMAND_NAMES = []
_BACKEND_COMMANDS = set(_SHARED_COMMAND_NAMES) | {
    "schedule", "tasks", "voice", "image", "code", "workflow", "theme",
}


class LoopApp(App):
    """LOOP — interactive terminal agent."""

    ENABLE_COMMAND_PALETTE = False
    CSS = theme.CSS

    BINDINGS = [
        Binding("ctrl+n", "new_session", "New session", show=False, priority=True),
        Binding("ctrl+c", "stop_or_clear", "Stop / clear", show=False, priority=True),
        Binding("ctrl+l", "clear_transcript", "Clear", show=False, priority=True),
        Binding("ctrl+p", "command_search", "Search", show=False, priority=True),
        Binding("ctrl+q", "quit_loop", "Quit", show=False, priority=True),
        Binding("ctrl+t", "toggle_theme", "Theme", show=False, priority=True),
        Binding("ctrl+s", "toggle_sidebar", "Sidebar", show=False, priority=True),
        Binding("ctrl+r", "run_agent", "Run agent", show=False, priority=True),
        Binding("ctrl+y", "copy_text", "Copy", show=False, priority=True),
        Binding("pageup", "scroll_up", "Scroll up", show=False),
        Binding("pagedown", "scroll_down", "Scroll down", show=False),
        Binding("ctrl+end", "jump_to_latest", "Jump to latest", show=False),
    ]

    def __init__(self, svc, *, initial_theme: str = "dark", compact: bool = False) -> None:
        super().__init__()
        self.svc = svc
        self.session = ChatSession(svc)
        if initial_theme in ("dark", "light"):
            self.session.state["theme"] = initial_theme
        self.session.state["compact"] = bool(compact)
        self.title = "LOOP"
        self.sub_title = f"v{theme.VERSION}"
        self._busy = False
        self._cancel_requested = False
        self._worker = None
        self._pending_approval: list[dict] | None = None
        self._approval_message = ""
        self._attachments: list[str] = []
        self._history_index: int | None = None
        self._palette_items: list[Any] = []
        self._palette_mode = ""
        self._active_turn: Turn | None = None
        self._live_tools: list[ToolLine] = []
        self._last_user_message = ""
        self._last_result: dict | None = None
        self._attach_prompt_active = False
        self._scan_prompt_active = False
        self._startup_banner = True
        self._last_ctrl_c = 0.0
        self._ctrl_c_armed = False
        self._workspace_authed = False
        self._shell_active = 0
        self._recent_tools: list[str] = []
        self._jump_visible = False
        self._auto_scroll = True
        self._last_scroll_y: float | None = None
        self._hero_visible = True

    def get_theme_variable_defaults(self) -> dict[str, str]:
        """Fallback values so CSS resolves before the app registers its themes."""
        return dict(theme.DARK.variables)

    # ── layout ──────────────────────────────────────────────────────────────
    def compose(self) -> ComposeResult:
        with Horizontal(id="root"):
            yield Sidebar(id="sidebar")
            with Vertical(id="main"):
                yield Static("", id="topbar", markup=True)
                with Vertical(id="hero-wrap"):
                    yield Static("", id="hero", markup=True)
                    with Horizontal(id="hero-actions"):
                        for label in ("Code", "Search", "Analyze", "Plan", "Automate"):
                            yield Static(label, id=f"chip-{label.lower()}", classes="chip", markup=False)
                with Conversation(id="conversation"):
                    pass
                yield Static("↓ jump to latest", id="jump-latest", markup=True)
                with Vertical(id="composer-area"):
                    yield OptionList(id="palette")
                    with Vertical(id="composer-box"):
                        yield Composer(
                            key_handler=self._handle_composer_key,
                            id="composer",
                            placeholder=COMPOSER_PLACEHOLDER,
                            show_line_numbers=False,
                            soft_wrap=True,
                        )
                    yield Static("", id="composer-hint", markup=True)
                yield Static("", id="statusbar", markup=True)
            yield RightSidebar(id="right-sidebar")

    def on_mount(self) -> None:
        theme.register(self)
        self.theme = f"loop-{self.session.theme}"
        palette = self.query_one("#palette", OptionList)
        palette.display = False
        palette.can_focus = False
        try:
            self.query_one("#jump-latest", Static).display = False
        except Exception:  # noqa: BLE001
            pass
        self._ensure_workspace_authorized()
        self._refresh_chrome()
        self._restore_session()
        # Late markdown/layout growth can add rows after the last token; this
        # tick keeps the view at the bottom while auto-follow is armed and does
        # nothing once the user has scrolled up.
        self._follow_timer = self.set_interval(0.1, self._auto_follow_tick)
        self.call_after_refresh(self._focus_composer)

    def _auto_follow_tick(self) -> None:
        if not self.is_mounted or not self._auto_scroll:
            return
        if not self._at_bottom():
            self._scroll_to_end()

    def _ensure_workspace_authorized(self) -> None:
        """Authorize the folder LOOP was launched from so the agent can work in it."""
        if self._workspace_authed:
            return
        try:
            ws = str(Path.cwd().resolve())
            existing = {os.path.normcase(str(Path(d).resolve())) for d in self.svc.settings.allowed_dirs}
            if os.path.normcase(ws) not in existing:
                self.svc.authorize_dir(ws)
            self._workspace_authed = True
        except Exception as exc:  # noqa: BLE001 - workspace scoping is best-effort
            log.debug("workspace authorize failed: %s", exc)

    def _focus_composer(self) -> None:
        try:
            self.query_one("#composer", Composer).focus()
        except Exception:  # noqa: BLE001
            pass

    # ── chrome ──────────────────────────────────────────────────────────────
    def _topbar_text(self) -> str:
        provider = self.session.active_provider()
        model = self.session.active_model() or "no model"
        provider_name = provider.name if provider else "no provider"
        loop_on = bool(getattr(self.svc.settings, "work_loop", True))
        loop_badge = " [$success]↻ loop[/]" if loop_on else ""
        if self.session.compact:
            return (
                "[$primary][b]∞✦ LOOP[/b][/] [$loop-dim]│[/] "
                + escape(provider_name)
                + " [$loop-faint]/[/] "
                + escape(model)
                + loop_badge
            )
        parts = [
            "[$primary][b]∞✦ LOOP[/b][/] [$loop-dim]v" + theme.VERSION + "[/]",
            "[$loop-faint]provider[/] " + escape(provider_name),
            "[$loop-faint]model[/] " + escape(model),
            "[$loop-faint]agent[/] " + escape(self.session.agent),
        ]
        text = "  [$loop-faint]│[/]  ".join(parts)
        return text + loop_badge

    def _hero_text(self) -> str:
        """Welcome hero shown on an empty session."""
        provider = self.session.active_provider()
        model = self.session.active_model() or "no model"
        provider_name = provider.name if provider else "no provider"
        lines = [
            f"[$primary][b]∞✦  Welcome to Loop![/b][/]    [$loop-dim]✦ {escape(model)}[/]",
            "[$loop-dim]Your powerful AI agent, ready to help.[/]",
            f"[$loop-faint]{escape(provider_name)} · agent {escape(self.session.agent)} · workflow loop {'on' if getattr(self.svc.settings, 'work_loop', True) else 'off'}[/]",
        ]
        return "\n".join(lines)

    def _refresh_hero(self) -> None:
        try:
            self.query_one("#hero", Static).update(self._hero_text())
            self.query_one("#hero-wrap", Vertical).display = bool(
                self._hero_visible and not self.session.compact
            )
        except Exception:  # noqa: BLE001
            pass

    def _sidebar_data(self) -> dict[str, Any]:
        """Plain-data payload for the sidebar (kept defensive: chrome is best-effort)."""
        try:
            provider = self.session.active_provider()
        except Exception:  # noqa: BLE001
            provider = None
        try:
            ctx = self.session.context_usage()
        except Exception:  # noqa: BLE001
            ctx = {}
        try:
            accounts = self.svc.connectors.list_accounts()
        except Exception:  # noqa: BLE001
            accounts = []
        try:
            mcp_servers = self.svc.mcp.list_servers()
        except Exception:  # noqa: BLE001
            mcp_servers = []
        try:
            dash = self.svc.scanner.dashboard()
        except Exception:  # noqa: BLE001
            dash = {}
        try:
            tools = self.svc.tools.list()
        except Exception:  # noqa: BLE001
            tools = []
        try:
            chats = self.session.history(limit=40)
        except Exception:  # noqa: BLE001
            chats = []
        settings = self.svc.settings
        history = self.session.state.get("history", []) or []
        try:
            title = self.session.conversation_title()
        except Exception:  # noqa: BLE001
            title = "new session"
        status = "busy" if self._busy else ("running" if self._shell_active else "idle")
        tool_names = [getattr(t, "name", "") or (t.get("name", "") if isinstance(t, dict) else "") for t in tools]
        recent_tools = list(reversed(self._recent_tools))
        active_tools: list[str] = []
        for name in recent_tools + tool_names:
            if name and name not in active_tools:
                active_tools.append(name)
        recent_chats = [
            {
                "id": c.get("id"),
                "title": c.get("title") or "Untitled",
                "when": relative_time(c.get("updated_at")),
                "active": bool(c.get("id") and c.get("id") == self.session.conversation_id),
            }
            for c in chats[:6]
        ]
        try:
            sysinfo = system_stats()
        except Exception:  # noqa: BLE001
            sysinfo = {}
        return {
            "status": status,
            "version": theme.VERSION,
            "provider": provider.name if provider else "none",
            "model": self.session.active_model() or "no model",
            "agent": self.session.agent,
            "recent_chats": recent_chats,
            "chats_count": len(chats),
            "active_tools": active_tools,
            "system": sysinfo,
            "base_url": getattr(provider, "base_url", "") if provider else "",
            "context": ctx,
            "loop": {
                "on": bool(getattr(settings, "work_loop", True)),
                "iterations": getattr(settings, "max_agent_iterations", 12),
                "rechecks": getattr(settings, "max_agent_rechecks", 3),
            },
            "mcp": {
                "total": len(mcp_servers),
                "enabled": sum(1 for s in mcp_servers if s.get("enabled", True)),
                "servers": mcp_servers,
            },
            "connectors": {
                "count": len(accounts),
                "names": [a.get("name", "") for a in accounts],
            },
            "prompts": {
                "count": len(history),
                "given": bool(history or self._last_user_message),
                "last": history[-1] if history else "",
            },
            "workspace": {
                "path": str(Path.cwd()),
                "tools": len(tools),
                "recent_tools": list(self._recent_tools[-8:]),
            },
            "scans": {
                "total": dash.get("total_scans", 0),
                "confirmed": dash.get("confirmed_detections", 0),
                "suspicious": dash.get("suspicious_files", 0),
            },
            "session": {
                "turns": len(self._scroll().children) if self.is_mounted else 0,
                "title": title,
            },
        }

    def _refresh_sidebar(self) -> None:
        try:
            sidebar = self.query_one("#sidebar", Sidebar)
        except Exception:  # noqa: BLE001
            return
        try:
            show = bool(self.session.sidebar)
            sidebar.display = show
            sidebar.set_class(not show, "hidden")
            data = self._sidebar_data() if show else None
            if show and data is not None:
                sidebar.update_data(data, compact=bool(self.session.compact))
            try:
                right = self.query_one("#right-sidebar", RightSidebar)
                right_show = show and not self.session.compact
                right.display = right_show
                right.set_class(not right_show, "hidden")
                if right_show and data is not None:
                    right.update_data(data)
            except Exception:  # noqa: BLE001
                pass
        except Exception as exc:  # noqa: BLE001
            log.debug("sidebar refresh failed: %s", exc)

    def _refresh_chrome(self) -> None:
        """Refresh top bar, sidebar, status bar and hint line together."""
        try:
            if self.session.compact:
                self.screen.add_class("compact")
            else:
                self.screen.remove_class("compact")
        except Exception:  # noqa: BLE001
            pass
        try:
            self.query_one("#topbar", Static).update(self._topbar_text())
        except Exception:  # noqa: BLE001
            pass
        self._refresh_hero()
        self._refresh_sidebar()
        try:
            provider = self.session.active_provider()
            accounts = self.svc.connectors.list_accounts()
            mcp_servers = self.svc.mcp.list_servers()
            mcp_enabled = [s for s in mcp_servers if s.get("enabled", True)]
            if provider is None:
                p_dot = "[$error]○[/]"
            elif provider.has_key or provider.is_local:
                p_dot = "[$success]●[/]"
            else:
                p_dot = "[$warning]◐[/]"
            loop_on = bool(getattr(self.svc.settings, "work_loop", True))
            theme_name = self.session.theme
            try:
                tokens = int((self.session.context_usage() or {}).get("tokens", 0))
            except Exception:  # noqa: BLE001
                tokens = 0
            left = [
                f"[$loop-dim]loop[/] [$success]● on[/]" if loop_on else "[$loop-dim]loop ○ off[/]",
                f"[$loop-dim]theme[/] {escape(theme_name)}",
                f"[$loop-dim]layout[/] {'compact' if self.session.compact else 'full'}",
            ]
            right = [
                f"{p_dot} [dim]{escape(provider.name if provider else 'none')}[/]",
                f"[$loop-dim]model[/] {escape(self.session.active_model() or 'none')}",
                f"[$loop-dim]tokens[/] {tokens:,}",
                f"[$loop-dim]mcp[/] {len(mcp_enabled)}/{len(mcp_servers)}",
            ]
            sep = "  [$loop-faint]│[/]  "
            text = sep.join(left) + sep + sep.join(right)
            self.query_one("#statusbar", Static).update(text)
        except Exception as exc:  # noqa: BLE001
            log.debug("status refresh failed: %s", exc)
        try:
            if self._busy:
                text = "[$warning]◐ generating…[/]  [$loop-dim]ctrl+c to stop[/]"
            elif self._shell_active:
                text = f"[$warning]◐ running shell command…[/]  [$loop-dim]({self._shell_active})[/]"
            elif self._attach_prompt_active:
                text = "[$primary]attach[/] [$loop-dim]type a file path and press enter · esc cancels[/]"
            elif self._scan_prompt_active:
                text = "[$primary]scan[/] [$loop-dim]type a file or folder and press enter · esc cancels[/]"
            elif self._attachments:
                names = ", ".join(Path(p).name for p in self._attachments)
                text = f"[$loop-dim]attached:[/] {escape(names)}  [$loop-dim]· /attach to add more[/]"
            elif self._ctrl_c_armed:
                text = "[$warning]press ctrl+c again to exit[/]  [$loop-dim]· anything else cancels · /exit also quits[/]"
            else:
                text = "[$loop-dim]Enter to send · Shift+Enter to newline · / commands · ! shell command · ctrl+p search · ctrl+c twice quits[/]"
            self.query_one("#composer-hint", Static).update(text)
        except Exception:  # noqa: BLE001
            pass

    # ── transcript helpers ──────────────────────────────────────────────────
    def _scroll(self) -> VerticalScroll:
        return self.query_one("#conversation", VerticalScroll)

    def _at_bottom(self) -> bool:
        try:
            return self._scroll().is_vertical_scroll_end
        except Exception:  # noqa: BLE001
            return True

    def _add(self, widget) -> None:
        stick = self._auto_scroll
        self._scroll().mount(widget)
        if stick:
            self.call_after_refresh(self._follow_if_auto)

    def _scroll_to_end(self) -> None:
        self._auto_scroll = True
        try:
            # anchor() both scrolls to the end now and pins the viewport to the
            # bottom as the compositor grows the transcript on later refreshes.
            self._scroll().anchor(True)
        except Exception:  # noqa: BLE001
            try:
                self._scroll().scroll_end(animate=False, immediate=True)
            except Exception:  # noqa: BLE001
                pass
        self._show_jump(False)

    def _follow_if_auto(self) -> None:
        """Scroll to the end only while auto-follow has not been released."""
        if self._auto_scroll:
            self._scroll_to_end()

    # ── auto-scroll / jump to latest ───────────────────────────────────────
    def _show_jump(self, show: bool) -> None:
        if show == self._jump_visible:
            return
        self._jump_visible = show
        try:
            self.query_one("#jump-latest", Static).display = show
        except Exception:  # noqa: BLE001
            pass

    def _on_conversation_scrolled(self, old_value: float | None = None, new_value: float | None = None) -> None:
        """Track user scroll: at the end = follow again, above = release follow."""
        try:
            scroll = self._scroll()
            y = float(scroll.scroll_y)
            if scroll.is_vertical_scroll_end:
                if not self._auto_scroll or not getattr(scroll, "_anchored", False) or getattr(scroll, "_anchor_released", False):
                    scroll.anchor(True)
                self._auto_scroll = True
                self._show_jump(False)
            elif getattr(scroll, "max_scroll_y", 0) > 0:
                if self._auto_scroll:
                    self._auto_scroll = False
                    scroll.release_anchor()
                self._show_jump(True)
            self._last_scroll_y = y
        except Exception:  # noqa: BLE001
            pass

    def action_jump_to_latest(self) -> None:
        self._scroll_to_end()

    def on_click(self, event: events.Click) -> None:
        try:
            if event.widget is None:
                return
            widget_id = event.widget.id or ""
            if widget_id == "jump-latest":
                self.action_jump_to_latest()
            elif widget_id == "statusbar":
                # The status bar shows the work-loop state; clicking it toggles the loop.
                self.toggle_work_loop()
            elif widget_id.startswith("chip-"):
                self._apply_chip(widget_id.removeprefix("chip-"))
        except Exception:  # noqa: BLE001
            pass

    _CHIP_PROMPTS = {
        "code": "Write code for ",
        "search": "Search the web for ",
        "analyze": "Analyze this data: ",
        "plan": "Make a step-by-step plan for ",
        "automate": "Automate this task: ",
    }

    def _apply_chip(self, name: str) -> None:
        prefix = self._CHIP_PROMPTS.get((name or "").lower())
        if not prefix:
            return
        try:
            composer = self.query_one("#composer", Composer)
            composer.load_text(prefix)
            composer.focus()
        except Exception:  # noqa: BLE001
            pass

    def action_toggle_sidebar(self) -> None:
        self.set_sidebar("")

    def set_sidebar(self, value: str = "") -> None:
        """Show/hide/toggle the sidebar: ``/sidebar [on|off]`` or Ctrl+S."""
        value = (value or "").strip().lower()
        current = bool(self.session.sidebar)
        if value in ("on", "show", "1", "true", "yes"):
            desired = True
        elif value in ("off", "hide", "0", "false", "no"):
            desired = False
        elif value in ("", "toggle"):
            desired = not current
        else:
            self._notice("usage: /sidebar [on|off]", "warn")
            return
        if desired != current:
            self.session.toggle_sidebar()
        self._refresh_chrome()
        if not self.session.compact:
            self._notice(f"sidebar {'shown' if desired else 'hidden'}", "ok")

    def _turns(self) -> list[Turn]:
        """All Turn widgets currently in the transcript, in display order."""
        try:
            return [w for w in self._scroll().children if isinstance(w, Turn)]
        except Exception:  # noqa: BLE001
            return []

    def selection_text(self) -> str:
        """Text the user dragged a selection over in the transcript, if any."""
        try:
            return (self.screen.get_selected_text() or "").strip("\n")
        except Exception:  # noqa: BLE001 - older Textual without selection support
            return ""

    def _copy_text(self, text: str, label: str) -> bool:
        if not (text or "").strip():
            self._notice(f"nothing to copy — {label} is empty", "warn")
            return False
        try:
            self.copy_to_clipboard(text)
        except Exception as exc:  # noqa: BLE001
            self._notice(f"clipboard unavailable: {exc}", "warn")
            return False
        self._notice(f"copied {label} ({len(text):,} chars) to the clipboard", "ok")
        return True

    def copy_last_response(self) -> None:
        turns = [t for t in self._turns() if t.role == "assistant" and t.text.strip()]
        if not turns:
            self._notice("no assistant response to copy yet", "warn")
            return
        self._copy_text(turns[-1].text, "the last response")

    def copy_selection(self) -> None:
        """Copy the text the user selected with the mouse."""
        text = self.selection_text()
        if not text:
            self._notice("no text selected — drag over the text first, then press ctrl+y or run /copy selection", "warn")
            return
        self._copy_text(text, "the selection")

    def copy_transcript(self) -> None:
        """Copy every visible turn as plain text."""
        turns = self._turns()
        if not turns:
            self._notice("nothing to copy yet", "warn")
            return
        labels = {"user": "You", "assistant": "LOOP", "system": "LOOP", "error": "Error"}
        parts: list[str] = []
        for t in turns:
            who = labels.get(t.role, t.who.title())
            parts.append(f"{who}" + (f" · {t.when}" if t.when else ""))
            parts.append(t.text)
            parts.append("")
        self._copy_text("\n".join(parts).rstrip() + "\n", "the transcript")

    def copy_text(self, text: str) -> None:
        self._copy_text(text, "the text")

    def action_copy_text(self) -> None:
        """Ctrl+Y: copy the selection, or the last response when nothing is selected."""
        selected = self.selection_text()
        if selected:
            self._copy_text(selected, "the selection")
        else:
            self.copy_last_response()

    def export_transcript(self, path: str = "") -> None:
        """Write the visible transcript to a Markdown file (workspace by default)."""
        turns = self._turns()
        if not turns:
            self._notice("nothing to export yet", "warn")
            return
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = Path(path.strip().strip('"').strip("'")) if path else Path(f"loop-transcript-{stamp}.md")
        if not target.is_absolute():
            target = Path.cwd() / target
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            parts = [f"# LOOP transcript · {datetime.now().isoformat(timespec='seconds')}", ""]
            labels = {"user": "You", "assistant": "LOOP", "system": "System", "error": "Error"}
            for t in turns:
                who = labels.get(t.role, t.who.title())
                parts.append(f"## {who}" + (f" · {t.when}" if t.when else ""))
                parts.append("")
                parts.append(t.text)
                parts.append("")
            target.write_text("\n".join(parts).rstrip() + "\n", encoding="utf-8")
        except OSError as exc:
            self._notice(f"export failed: {exc}", "error")
            return
        self._notice(f"transcript exported → {target}", "ok")

    def _notice(self, text: str, tone: str = "info") -> None:
        self._add(Notice(text, tone))

    def run_backend_command(self, text: str) -> None:
        """Run a shared backend slash command (/schedule, /voice, /image, ...) without blocking the UI."""
        if not (text or "").strip():
            return
        self._add_turn("system", "command", text, datetime.now().strftime("%H:%M"))
        self.run_worker(self._execute_backend_command(text), exclusive=False, group="command")

    async def _execute_backend_command(self, text: str) -> None:
        from backend.commands import execute_command

        try:
            result = await execute_command(
                self.svc, text, surface="cli", conversation_id=self.session.conversation_id
            )
        except Exception as exc:  # noqa: BLE001 - never crash the UI on a command error
            self._notice(f"command failed: {exc}", "error")
            return
        role = "assistant" if result.get("ok") else "error"
        self._add_turn(role, "LOOP", result.get("output", ""), datetime.now().strftime("%H:%M"))
        if result.get("clear"):
            self.session.conversation_id = None
        self._refresh_chrome()

    def _add_turn(self, role: str, who: str, text: str = "", when: str = "") -> Turn:
        turn = Turn(role, who, when, text)
        self._add(turn)
        return turn

    @staticmethod
    def _stamp(value) -> str:
        if isinstance(value, datetime):
            return value.strftime("%H:%M")
        return ""

    def _restore_session(self) -> None:
        conv_id = self.session.conversation_id
        if conv_id:
            messages = self.session.messages(conv_id)
            if messages:
                self._hero_visible = False
                self._refresh_hero()
                self._notice(f"resumed session: {self.session.conversation_title()}", "info")
                for m in messages:
                    if m["role"] == "user":
                        self._add_turn("user", "you", m["content"], self._stamp(m.get("created_at")))
                    elif m["role"] == "assistant" and m["content"].strip():
                        self._add_turn("assistant", "LOOP", m["content"], self._stamp(m.get("created_at")))
                self.call_after_refresh(self._scroll_to_end)
                return
            self.session.set_conversation(None)
        if self._startup_banner:
            self._welcome()
            self._startup_banner = False

    def _welcome(self) -> None:
        """Startup banner — rendered as Markdown because Turn bodies are Markdown."""
        provider = self.session.active_provider()
        model = self.session.active_model()
        lines = [f"v{theme.VERSION} · autonomous AI agent", ""]
        if provider:
            lines.append(
                f"ready · **{provider.name}** / `{model or 'no model'}` · agent **{self.session.agent}**"
            )
        else:
            lines.append(
                "**No provider configured yet.** Type `/provider add` to connect OpenAI, "
                "Gemini, Anthropic, OpenRouter, Ollama or any OpenAI-compatible API."
            )
        lines.append("")
        lines.append("Type a message to start. Use `/` for commands, or `/help` for everything.")
        turn = Turn("system", "LOOP", "", "")
        self._add(turn)
        turn.set_text("\n".join(lines))

    # ── theme ───────────────────────────────────────────────────────────────
    def apply_theme(self) -> None:
        self.theme = f"loop-{self.session.theme}"
        self._refresh_chrome()
        if self._at_bottom():
            self.call_after_refresh(self._scroll_to_end)

    def set_theme_name(self, name: str) -> None:
        name = (name or "").strip().lower()
        if name in ("dark", "light"):
            self.session.set_theme(name)
        elif not name:
            self.session.set_theme("light" if self.session.theme == "dark" else "dark")
        else:
            self._notice(f"unknown theme '{name}' — use dark or light", "warn")
            return
        self.apply_theme()
        self._notice(f"theme → {self.session.theme}", "ok")

    def toggle_compact(self) -> None:
        compact = self.session.toggle_compact()
        self._refresh_chrome()
        self._notice(f"compact layout {'on' if compact else 'off'}", "ok")

    def action_toggle_theme(self) -> None:
        self.set_theme_name("")

    # ── composer keys ───────────────────────────────────────────────────────
    def _handle_composer_key(self, event: events.Key) -> bool:
        key = event.key
        composer = self.query_one("#composer", Composer)
        if key == "escape":
            if self._attach_prompt_active or self._scan_prompt_active:
                self._cancel_prompt_mode()
                return True
            if self._palette_mode:
                self._close_palette()
                return True
            return False
        if key in ("up", "down"):
            if self._palette_mode:
                self._move_palette(1 if key == "down" else -1)
                return True
            text = composer.text
            if "\n" not in text:
                self._history_navigate(1 if key == "down" else -1)
                return True
            return False
        if key == "tab":
            if self._palette_mode:
                self._complete_palette()
                return True
            return False
        return False

    def _history_navigate(self, direction: int) -> None:
        items = self.session.state.get("history", [])
        if not items:
            return
        composer = self.query_one("#composer", Composer)
        if self._history_index is None:
            self._history_index = len(items) if direction > 0 else len(items) - 1
        self._history_index = max(0, min(len(items), self._history_index + direction))
        if self._history_index >= len(items):
            self._history_index = None
            composer.load_text("")
        else:
            value = items[self._history_index]
            composer.load_text(value)

    # ── palette ─────────────────────────────────────────────────────────────
    def _palette(self) -> OptionList:
        return self.query_one("#palette", OptionList)

    def _open_palette(self, mode: str, items: list[Any]) -> None:
        palette = self._palette()
        self._palette_mode = mode
        self._palette_items = items
        palette.clear_options()
        if not items:
            palette.add_option(Option("[dim]no matches[/dim]", id="none", disabled=True))
        else:
            for i, item in enumerate(items):
                palette.add_option(Option(self._palette_label(mode, item), id=str(i)))
            palette.highlighted = 0
        palette.display = True
        rows = max(1, min(len(items) if items else 1, 8))
        try:
            palette.styles.max_height = rows + 2
        except Exception:  # noqa: BLE001
            pass

    def _palette_label(self, mode: str, item: Any) -> str:
        if mode == "commands" and isinstance(item, commands.Command):
            return f"[$primary][b]{escape(item.signature):<20}[/b][/] [$loop-dim]{escape(item.description)}[/]"
        if mode == "commands" and isinstance(item, dict):
            mark = "[$primary]●[/]" if item.get("active") else "[$loop-dim]○[/]"
            return f"{mark} [b]{escape(item['provider'])}[/b] [dim]{escape(item['kind'])}[/dim] · {escape(item['model'])}"
        if mode == "history":
            return f"[dim]{escape(str(item).replace(chr(10), ' ')[:90])}[/dim]"
        return escape(str(item))

    def _move_palette(self, delta: int) -> None:
        palette = self._palette()
        count = len(self._palette_items)
        if count == 0:
            return
        current = palette.highlighted if palette.highlighted is not None else 0
        palette.highlighted = max(0, min(count - 1, current + delta))

    def _close_palette(self) -> None:
        palette = self._palette()
        palette.display = False
        palette.clear_options()
        self._palette_mode = ""
        self._palette_items = []

    def _update_palette_for_text(self, text: str) -> None:
        if text.startswith("/") and "\n" not in text:
            body = text[1:]
            if " " in body:
                head, _, rest = body.partition(" ")
                cmd = commands.lookup(head)
                if cmd and cmd.name == "model":
                    self._open_palette("commands", self.session.model_choices(rest)[:8])
                else:
                    self._close_palette()
                return
            matches = commands.filter_commands(body)
            if matches:
                self._open_palette("commands", matches)
            else:
                self._close_palette()
            return
        self._close_palette()

    def on_text_area_changed(self, event) -> None:
        try:
            if event.text_area.id == "composer":
                self._history_index = None
                if self._ctrl_c_armed:
                    # Typing after a First Ctrl+C disarms the pending quit.
                    self._ctrl_c_armed = False
                    self._last_ctrl_c = 0.0
                    self._refresh_chrome()
                if not (self._attach_prompt_active or self._scan_prompt_active):
                    self._update_palette_for_text(event.text_area.text)
        except Exception:  # noqa: BLE001
            pass

    def _palette_highlight(self) -> int:
        palette = self._palette()
        idx = palette.highlighted if palette.highlighted is not None else 0
        return max(0, min(len(self._palette_items) - 1, idx)) if self._palette_items else 0

    def _complete_palette(self) -> None:
        if not self._palette_mode or not self._palette_items:
            return
        composer = self.query_one("#composer", Composer)
        item = self._palette_items[self._palette_highlight()]
        if self._palette_mode == "commands" and isinstance(item, commands.Command):
            self._load_into_composer(f"/{item.name} ")
            self._close_palette()
        elif self._palette_mode == "commands" and isinstance(item, dict):
            self._pick_model(item)
        elif self._palette_mode == "history":
            composer.load_text(str(item))
            self._close_palette()

    def _complete_partial_command(self, text: str) -> bool:
        """Turn `/sche` (or `/s`) into `/schedule ` so the user can keep typing."""
        body = (text or "").strip().lstrip("/").strip()
        if not body or " " in body or commands.lookup(body):
            return False
        low = body.lower()
        matches = [
            cmd for cmd in commands.COMMANDS
            if cmd.name.startswith(low) or any(alias.startswith(low) for alias in cmd.aliases)
        ]
        if not matches:
            return False
        chosen = None
        if self._palette_mode == "commands" and self._palette_items:
            item = self._palette_items[self._palette_highlight()]
            if isinstance(item, commands.Command) and item in matches:
                chosen = item
        chosen = chosen or matches[0]
        composer = self.query_one("#composer", Composer)
        self._load_into_composer(f"/{chosen.name} ")
        composer.focus()
        self._close_palette()
        return True

    def _load_into_composer(self, text: str) -> None:
        """Replace the composer text and put the cursor at the end so typing continues."""
        composer = self.query_one("#composer", Composer)
        composer.load_text(text)
        try:
            composer.move_cursor(composer.document.end)
        except Exception:  # noqa: BLE001 - older Textual builds keep the default cursor
            pass

    def _execute_palette_selection(self) -> None:
        if not self._palette_mode or not self._palette_items:
            self._close_palette()
            return
        item = self._palette_items[self._palette_highlight()]
        composer = self.query_one("#composer", Composer)
        if isinstance(item, commands.Command):
            composer.load_text("")
            self._close_palette()
            composer.focus()
            commands.dispatch(self, f"/{item.name}")
        elif isinstance(item, dict):
            self._pick_model(item)
        else:
            composer.load_text(str(item))
            self._close_palette()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.id == "palette":
            event.stop()
            self._execute_palette_selection()

    # ── prompt modes (attach / scan) ────────────────────────────────────────
    def _cancel_prompt_mode(self) -> None:
        if self._attach_prompt_active:
            self._attach_prompt_active = False
            self._notice("attach cancelled", "info")
        if self._scan_prompt_active:
            self._scan_prompt_active = False
            self._notice("scan cancelled", "info")
        self.query_one("#composer", Composer).placeholder = COMPOSER_PLACEHOLDER
        self.query_one("#composer", Composer).load_text("")
        self._refresh_chrome()

    def _consume_prompt_input(self, text: str) -> bool:
        composer = self.query_one("#composer", Composer)
        if self._attach_prompt_active:
            self._attach_prompt_active = False
            composer.load_text("")
            composer.placeholder = COMPOSER_PLACEHOLDER
            self.attach_path(text)
            self._refresh_chrome()
            return True
        if self._scan_prompt_active:
            self._scan_prompt_active = False
            composer.load_text("")
            composer.placeholder = COMPOSER_PLACEHOLDER
            self.run_scan(text)
            return True
        return False

    # ── composer submit ─────────────────────────────────────────────────────
    def on_composer_submitted(self, event: Composer.Submitted) -> None:
        text = event.text.strip()
        if not text:
            return
        # Any non-ctrl+c activity disarms a pending double-tap quit.
        self._ctrl_c_armed = False
        self._last_ctrl_c = 0.0
        if self._attach_prompt_active or self._scan_prompt_active:
            self._consume_prompt_input(text)
            self._focus_composer()
            return
        if text.startswith("/") and " " not in text:
            head = text[1:].lower()
            # Enter on a full command runs it; Enter on a prefix (`/sche`)
            # completes it so the user can keep typing the arguments.
            if commands.lookup(head):
                if self._palette_mode and self._palette_items:
                    if isinstance(self._palette_items[self._palette_highlight()], commands.Command):
                        self._execute_palette_selection()
                        return
            elif self._complete_partial_command(text):
                return
        composer = self.query_one("#composer", Composer)
        if text.startswith("!"):
            composer.load_text("")
            self._close_palette()
            self.run_shell(text[1:].strip())
            return
        if text.startswith("/"):
            composer.load_text("")
            self._close_palette()
            if commands.dispatch(self, text):
                self._refresh_chrome()
                return
            head = text.split()[0].lstrip("/").lower()
            if head in _BACKEND_COMMANDS:
                self.run_backend_command(text)
                return
            self._notice(f"unknown command: {text.split()[0]} — type /help for commands", "warn")
            return
        if self._busy:
            self._notice("still generating — press ctrl+c to stop first", "warn")
            return
        composer.load_text("")
        self._close_palette()
        self.session.push_history(text)
        self._last_user_message = text
        self._history_index = None
        self._send_message(text)

    # ── sending ─────────────────────────────────────────────────────────────
    def _with_attachments(self, text: str) -> str:
        """Render a transcript line describing the attached files."""
        if not self._attachments:
            return text
        blocks = prepare_attachments(self._attachments, max_text=20000)
        described = describe_attachments(blocks, max_text=20000)
        return (text + "\n\n" + described).strip() if text else described

    def _send_message(self, text: str) -> None:
        # A new prompt re-anchors the transcript to the bottom.
        self._hero_visible = False
        self._refresh_hero()
        self._show_jump(False)
        self._scroll_to_end()
        try:
            provider_id, model = self.session.resolve()
        except Exception as exc:  # noqa: BLE001
            self._add_turn("error", "LOOP", f"**Cannot send** — {exc}")
            return
        paths = list(self._attachments)
        attachments = prepare_attachments(paths) if paths else []
        shown = text
        if attachments:
            described = describe_attachments(attachments)
            shown = (text + "\n\n" + described).strip() if text else described
            self._add_turn("user", "you", shown, datetime.now().strftime("%H:%M"))
        else:
            self._add_turn("user", "you", shown, datetime.now().strftime("%H:%M"))
        self._attachments = []
        self._start_generation(
            text, provider_id, model, self.session.agent,
            resume=False, approved=None, attachments=attachments,
        )

    def _start_generation(self, text: str, provider_id: str, model: str, agent: str, *, resume: bool, approved: list[dict] | None, attachments: list[dict] | None = None) -> None:
        self._busy = True
        self._cancel_requested = False
        self._pending_approval = None
        self._active_turn = None
        self._live_tools = []
        self.query_one("#composer-box", Vertical).add_class("busy")
        self._refresh_chrome()
        self._worker = self.run_worker(
            self._generate(text, provider_id, model, agent, resume=resume, approved=approved, attachments=attachments or []),
            exclusive=True,
            group="generation",
        )

    async def _generate(self, text: str, provider_id: str, model: str, agent: str, *, resume: bool, approved: list[dict] | None, attachments: list[dict] | None = None) -> None:
        turn: Turn | None = None
        queue: asyncio.Queue = asyncio.Queue()
        loop = asyncio.get_running_loop()

        def on_token(fragment: str) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, ("token", fragment))

        def on_tool_event(event: dict) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, ("tool", event))

        result_box: dict[str, Any] = {}

        async def runner() -> None:
            try:
                result_box["result"] = await self.svc.agent.run(
                    conversation_id=self.session.conversation_id,
                    message=text,
                    agent=agent,
                    provider_id=provider_id,
                    model=model,
                    approved_actions=approved,
                    resume=resume,
                    attachments=attachments or None,
                    on_token=on_token,
                    on_tool_event=on_tool_event,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                result_box["error"] = exc
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, ("done", None))

        task = asyncio.create_task(runner())
        stopped = False
        pending_approval: list[dict] | None = None
        try:
            while True:
                kind, payload = await queue.get()
                if kind == "done":
                    break
                if kind == "token":
                    if self._cancel_requested:
                        stopped = True
                        continue
                    stick = self._auto_scroll
                    if turn is None:
                        turn = self._add_turn("assistant", "LOOP", "", datetime.now().strftime("%H:%M"))
                        self._active_turn = turn
                    await turn.append(payload)
                    if stick:
                        self.call_after_refresh(self._follow_if_auto)
                elif kind == "tool":
                    phase = payload.get("phase")
                    if phase == "start":
                        tool_name = payload.get("tool", "tool")
                        self._recent_tools.append(tool_name)
                        line = ToolLine(tool_name, payload.get("args") or {})
                        self._live_tools.append(line)
                        self._add(line)
                        self._refresh_sidebar()
                    elif phase == "done" and self._live_tools:
                        line = self._live_tools.pop(0)
                        ok = bool(payload.get("result_ok", True))
                        line.done(ok, "" if ok else "failed")

            if self._cancel_requested:
                stopped = True
            elif "error" in result_box:
                exc = result_box["error"]
                if turn is not None:
                    await turn.finish(turn.text + f"\n\n**Error** — {exc}")
                else:
                    self._add_turn("error", "LOOP", f"**Error** — {exc}")
            else:
                result = result_box.get("result") or {}
                if result.get("conversation_id"):
                    self.session.set_conversation(result["conversation_id"])
                if result.get("model") and result["model"] != self.session.state.get("model"):
                    self.session.state["model"] = result["model"]
                    self.session.save()
                self._last_result = result
                content = result.get("content") or ""
                if turn is None:
                    if content.strip():
                        turn = self._add_turn("assistant", "LOOP", content, datetime.now().strftime("%H:%M"))
                elif content.strip() and content != turn.text:
                    await turn.finish(content)
                else:
                    await turn.finish()
                if result.get("status") == "awaiting_approval":
                    pending_approval = result.get("proposal") or []
        except asyncio.CancelledError:
            stopped = True
            self._cancel_requested = True
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except BaseException:  # noqa: BLE001
                    pass
            while self._live_tools:
                line = self._live_tools.pop(0)
                try:
                    line.done(ok=not stopped, detail="stopped" if stopped else "")
                except Exception:  # noqa: BLE001
                    pass

        if stopped:
            if turn is not None:
                try:
                    await turn.finish(turn.text + "\n\n*stopped by user*")
                except Exception:  # noqa: BLE001
                    pass
            else:
                self._notice("generation stopped", "warn")
            self._finish_generation()
            return

        if pending_approval is not None:
            self._pending_approval = pending_approval
            self._approval_message = text
            self._finish_generation()
            self._ask_approval(pending_approval)
            return

        self._finish_generation()

    def _finish_generation(self) -> None:
        self._busy = False
        self._active_turn = None
        try:
            self.query_one("#composer-box", Vertical).remove_class("busy")
            self._refresh_chrome()
            self._focus_composer()
            if self._auto_scroll:
                # The final markdown render can grow the transcript after the
                # last streaming follow; catch up once layout settles.
                self.call_after_refresh(self._follow_if_auto)
                self.set_timer(0.08, self._follow_if_auto)
        except Exception:  # noqa: BLE001
            pass

    # ── approval ────────────────────────────────────────────────────────────
    def _ask_approval(self, proposal: list[dict]) -> None:
        def done(approved: bool | None) -> None:
            if not approved:
                self._notice("declined — nothing was executed", "warn")
                self._pending_approval = None
                self._focus_composer()
                return
            provider = self.session.active_provider()
            if not provider:
                self._notice("no provider available to resume", "error")
                return
            actions = [{"tool": p["tool"], "args": p.get("args", {})} for p in proposal]
            self._add_turn("system", "approved", "\n".join(f"- {p['tool']}" for p in proposal), datetime.now().strftime("%H:%M"))
            self._start_generation(
                self._approval_message,
                provider.id,
                self.session.active_model(),
                self.session.agent,
                resume=True,
                approved=actions,
            )

        self.push_screen(modals.ApprovalModal(proposal), callback=done)

    # ── stop / regenerate ───────────────────────────────────────────────────
    def stop_generation(self) -> None:
        if not self._busy:
            self._notice("nothing is generating", "warn")
            return
        self._cancel_requested = True
        if self._worker is not None:
            try:
                self._worker.cancel()
            except Exception:  # noqa: BLE001
                pass

    def action_stop_or_clear(self) -> None:
        # Ctrl+C is a three-state key:
        #   1. while generating  → stop the generation
        #   2. composer has text → clear the composer
        #   3. otherwise         → arm quit; a second tap within 2s exits
        # This makes a single accidental tap harmless while a deliberate
        # double-tap (the OpenCode muscle memory) quits immediately.
        now = time.monotonic()
        # With text selected, Ctrl+C copies it (the usual terminal behaviour)
        # instead of stopping or clearing. While generating, stop still wins.
        if not self._busy:
            selected = self.selection_text()
            if selected:
                self._copy_text(selected, "the selection")
                self._ctrl_c_armed = False
                return
        if self._busy:
            self.stop_generation()
            self._ctrl_c_armed = False
            return
        composer = self.query_one("#composer", Composer)
        if composer.text.strip():
            composer.load_text("")
            self._close_palette()
            self._refresh_chrome()
            self._ctrl_c_armed = False
            return
        if self._ctrl_c_armed and (now - self._last_ctrl_c) <= QUIT_TAP_WINDOW_S:
            self.exit_loop()
            return
        self._ctrl_c_armed = True
        self._last_ctrl_c = now
        self._notice("press ctrl+c again to exit · /exit also quits", "warn")
        self._refresh_chrome()

    def regenerate(self) -> None:
        if self._busy:
            self._notice("still generating", "warn")
            return
        if not self._last_user_message:
            self._notice("nothing to regenerate yet", "warn")
            return
        try:
            provider_id, model = self.session.resolve()
        except Exception as exc:  # noqa: BLE001
            self._notice(str(exc), "error")
            return
        self._notice("regenerating last prompt", "info")
        self._start_generation(self._last_user_message, provider_id, model, self.session.agent, resume=False, approved=None)

    # ── session actions ─────────────────────────────────────────────────────
    def new_session(self) -> None:
        if self._busy:
            self.stop_generation()
        self.session.new_conversation()
        self._last_user_message = ""
        self._last_result = None
        self._attachments = []
        self._hero_visible = True
        self._clear_transcript_widgets()
        self._welcome()
        self._scroll_to_end()
        self._refresh_chrome()
        self._focus_composer()

    def action_new_session(self) -> None:
        self.new_session()

    def _clear_transcript_widgets(self) -> None:
        for child in list(self._scroll().children):
            try:
                child.remove()
            except Exception:  # noqa: BLE001
                pass

    def clear_transcript(self) -> None:
        self._clear_transcript_widgets()
        self._notice("transcript cleared — session kept · /new starts a fresh session", "info")

    def action_clear_transcript(self) -> None:
        self.clear_transcript()

    def action_command_search(self) -> None:
        composer = self.query_one("#composer", Composer)
        if composer.text and not composer.text.startswith("/"):
            self._open_palette("history", list(reversed(self.session.state.get("history", [])[-12:])))
        else:
            self._open_palette("commands", list(commands.COMMANDS))

    def action_quit_loop(self) -> None:
        self.exit_loop()

    def action_run_agent(self) -> None:
        """Ctrl+R: run the last prompt again (or focus the composer)."""
        if self._last_user_message:
            self.regenerate()
        else:
            self._focus_composer()

    def exit_loop(self) -> None:
        if self._busy:
            self.stop_generation()
        self.exit()

    def action_scroll_up(self) -> None:
        self._scroll().scroll_page_up(animate=False)

    def action_scroll_down(self) -> None:
        self._scroll().scroll_page_down(animate=False)
        if self._at_bottom():
            self._show_jump(False)

    # ── pickers & dialogs ───────────────────────────────────────────────────
    def open_model_picker(self, query: str = "") -> None:
        """Open the model picker, or switch directly for ``/model <id>``.

        ``/model gpt-4o``            → switch to gpt-4o on the provider that offers it
        ``/model openai gpt-4o``     → switch to that provider + model
        ``/model <anything else>``   → open the picker filtered by the text
        """
        query = (query or "").strip()
        if query:
            direct = self._resolve_direct_model(query)
            if direct is not None:
                self._pick_model(direct)
                return

        def done(choice: Any) -> None:
            if isinstance(choice, dict) and choice.get("action") == "add-model":
                self.call_after_refresh(lambda: self.open_add_model(choice.get("provider_id", "")))
                return
            if isinstance(choice, dict) and choice.get("provider_id"):
                self._pick_model(choice)
            self._focus_composer()

        self.push_screen(modals.ModelPicker(self.session, query), callback=done)

    def _resolve_direct_model(self, query: str) -> dict | None:
        """Resolve ``/model`` arguments to a {provider_id, model} switch, or None."""
        parts = query.split()
        choices = self.session.model_choices()
        if len(parts) == 2:
            provider_ref, model = parts[0].lower(), parts[1]
            for c in choices:
                if c["model"].lower() == model.lower() and (
                    c["provider"].lower() == provider_ref
                    or c["kind"].lower() == provider_ref
                    or c["provider_id"].lower().startswith(provider_ref)
                ):
                    return {"provider_id": c["provider_id"], "model": c["model"]}
            # Provider exists but the model is not listed yet → add it to that provider.
            provider = next(
                (
                    p
                    for p in self.session.providers()
                    if p.name.lower() == provider_ref
                    or p.kind.lower() == provider_ref
                    or p.id.lower().startswith(provider_ref)
                ),
                None,
            )
            if provider is not None:
                return {"provider_id": provider.id, "model": model}
            return None
        if len(parts) == 1:
            needle = parts[0].lower()
            for c in choices:
                if c["model"].lower() == needle:
                    return {"provider_id": c["provider_id"], "model": c["model"]}
            return None
        return None

    def _pick_model(self, choice: dict) -> None:
        provider_id = choice.get("provider_id")
        model = choice.get("model")
        provider = next((p for p in self.session.providers() if p.id == provider_id), None)
        if not provider:
            self._notice("provider no longer exists", "error")
            return
        try:
            self.session.set_selection(provider_id, model)
        except Exception as exc:  # noqa: BLE001
            self._notice(str(exc), "error")
            return
        self._refresh_chrome()
        self._notice(f"model → {provider.name} / {model}", "ok")

    def open_provider_manager(self, delete: bool = False) -> None:
        def done(result: Any) -> None:
            if isinstance(result, dict) and result.get("action") == "add":
                self.call_after_refresh(self.open_add_provider)
                return
            if isinstance(result, dict) and result.get("action") == "add-model":
                pid = result.get("provider_id", "")
                self.call_after_refresh(lambda: self.open_add_model(pid))
                return
            self._refresh_chrome()
            self._focus_composer()

        self.push_screen(modals.ProviderManager(self.session), callback=done)

    def open_add_model(self, provider_id: str = "") -> None:
        def done(result: Any) -> None:
            if isinstance(result, dict) and result.get("action") == "add-provider":
                self.call_after_refresh(self.open_add_provider)
                return
            if isinstance(result, dict) and result.get("model"):
                self._notice(f"model added → {result.get('provider', 'provider')} / {result['model']}", "ok")
                provider = next((p for p in self.session.providers() if p.id == result.get("provider_id")), None)
                if provider is not None:
                    self.run_worker(self._verify_provider(provider), exclusive=False, group="model-add")
            self._refresh_chrome()
            self._focus_composer()

        self.push_screen(modals.AddModel(self.session, provider_id), callback=done)

    def open_add_provider(self) -> None:
        def done(result: dict | None) -> None:
            if result and result.get("provider"):
                provider = result["provider"]
                model = result.get("model") or provider.default_model or ""
                if model:
                    try:
                        self.session.set_selection(provider.id, model)
                    except Exception:  # noqa: BLE001
                        pass
                self._notice(f"provider added → {provider.name}" + (f" / {model}" if model else ""), "ok")
                self.run_worker(self._verify_provider(provider), exclusive=False, group="provider-add")
            self._refresh_chrome()
            self._focus_composer()

        self.push_screen(modals.AddProvider(self.session), callback=done)

    async def _verify_provider(self, provider) -> None:
        from backend.schemas import ProviderUpdate
        from backend.services.quick import pick_model

        result = await self.svc.providers.test_connection(provider.id)
        if result.get("ok"):
            models = result.get("models") or []
            if models:
                self.session.remember_discovered(provider.id, models)
            fresh = self.svc.providers.get_provider(provider.id)
            current_model = (fresh.default_model if fresh else "") or ""
            if not current_model and models:
                chosen = pick_model(provider.kind, [str(m) for m in models])
                if chosen:
                    try:
                        self.svc.providers.update_provider(provider.id, ProviderUpdate(default_model=chosen))
                        self.session.set_selection(provider.id, chosen)
                        current_model = chosen
                    except Exception:  # noqa: BLE001
                        pass
            extra = f" · model {current_model}" if current_model else ""
            self._notice(f"{provider.name} connected — {len(models)} models available{extra}", "ok")
        else:
            self._notice(f"{provider.name} added, but the connection test failed: {result.get('error')}", "warn")
        self._refresh_chrome()

    def open_mcp_manager(self) -> None:
        def done(result: Any) -> None:
            if isinstance(result, dict) and result.get("action") == "add":
                self.call_after_refresh(self.open_add_mcp)
                return
            self._refresh_chrome()
            self._focus_composer()

        self.push_screen(dialogs.MCPManager(self.session), callback=done)

    def open_add_mcp(self) -> None:
        def done(result: dict | None) -> None:
            server = (result or {}).get("server") if result else None
            if server:
                self._notice(f"MCP server '{server['name']}' saved — testing…", "info")
                self.run_worker(self._verify_mcp(server), exclusive=False, group="mcp-add")
            self._refresh_chrome()
            self._focus_composer()

        self.push_screen(dialogs.AddMcp(self.session), callback=done)

    async def _verify_mcp(self, server: dict) -> None:
        result = await self.svc.mcp.test_server(server["id"])
        if result.get("ok"):
            tools = result.get("tools") or []
            names = ", ".join(t["name"] for t in tools) or "no tools"
            self._notice(f"MCP '{server['name']}' connected — {len(tools)} tool(s): {names}", "ok")
        else:
            self._notice(f"MCP '{server['name']}' unreachable — {result.get('error')}", "error")
        self._refresh_chrome()

    def open_history(self) -> None:
        def done(result: dict | None) -> None:
            if result and result.get("conversation_id"):
                self._resume_conversation(result["conversation_id"])
            self._focus_composer()

        self.push_screen(dialogs.HistoryModal(self.session), callback=done)

    def _resume_conversation(self, conversation_id: str) -> None:
        self.session.set_conversation(conversation_id)
        self._clear_transcript_widgets()
        self._last_user_message = ""
        self._restore_session()
        self._refresh_chrome()

    def open_agent_picker(self) -> None:
        def done(name: str | None) -> None:
            if name:
                self.set_agent(name)
            self._focus_composer()

        try:
            agents = [a for a in self.svc.agent_manager.list() if a.get("enabled")]
        except Exception:  # noqa: BLE001 - picker must still open
            agents = []
        self.push_screen(dialogs.AgentPicker(self.session, agents), callback=done)

    def set_agent(self, name: str) -> None:
        name = (name or "").strip().lower()
        known = set(AGENT_PERSONAS)
        try:
            known |= {a["id"] for a in self.svc.agent_manager.list() if a.get("enabled")}
        except Exception:  # noqa: BLE001
            pass
        if name not in known:
            self._notice(f"unknown agent '{name}' — choose: {', '.join(sorted(known))}", "warn")
            return
        self.session.set_agent(name)
        self._refresh_chrome()
        self._notice(f"agent → {name}", "ok")

    def toggle_work_loop(self) -> None:
        s = self.svc.settings
        s.work_loop = not bool(getattr(s, "work_loop", True))
        try:
            self.svc.save_flags()
        except Exception:  # noqa: BLE001
            pass
        self._refresh_chrome()
        state = "on — the agent now re-checks its work and keeps going until done" if s.work_loop else "off — one pass per request"
        self._notice(f"work loop {state}", "ok" if s.work_loop else "info")

    def open_connectors(self) -> None:
        def done(result: Any) -> None:
            if isinstance(result, dict) and result.get("action") == "add":
                self.call_after_refresh(self.open_add_connector)
                return
            self._refresh_chrome()
            self._focus_composer()

        self.push_screen(dialogs.ConnectorsModal(self.session), callback=done)

    def open_add_connector(self) -> None:
        def done(result: Any) -> None:
            if isinstance(result, dict) and result.get("kind") == "mcp":
                server = result.get("server") or {}
                tools = result.get("tools") or []
                label = server.get("name") or "MCP"
                if result.get("ok"):
                    names = ", ".join(str(t.get("name", "")) for t in tools[:6])
                    suffix = f": {names}" if names else ""
                    self._notice(f"MCP '{label}' connected — {len(tools)} tool(s){suffix}", "ok")
                else:
                    self._notice(f"MCP '{label}' added, but connection failed: {result.get('error')}", "warn")
            elif isinstance(result, dict) and result.get("kind") == "connector":
                account = result.get("account") or {}
                label = account.get("name") or account.get("id") or "connector"
                if result.get("ok"):
                    self._notice(f"{label} connected ✓", "ok")
                else:
                    self._notice(f"{label} added, but the connection test failed: {result.get('error')}", "warn")
            elif isinstance(result, dict) and result.get("account"):
                self._notice(f"connector account added — {result.get('name', 'account')}", "ok")
                self.run_worker(self._verify_connector(result["account"]["id"], result.get("name", "connector")), exclusive=False, group="connector-add")
            self._refresh_chrome()
            self._focus_composer()

        self.push_screen(dialogs.AddConnector(self.session), callback=done)

    async def _verify_connector(self, account_id: str, label: str) -> None:
        try:
            result = await self.svc.connectors.test(account_id)
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "error": str(exc)}
        if result.get("ok"):
            self._notice(f"{label} connected ✓", "ok")
        else:
            self._notice(f"{label} added, but the connection test failed: {result.get('error', 'no response')}", "warn")
        self._refresh_chrome()

    def open_settings(self) -> None:
        def done(result: Any) -> None:
            if isinstance(result, dict) and result.get("refresh"):
                self.apply_theme()
            self._refresh_chrome()
            self._focus_composer()

        self.push_screen(dialogs.SettingsModal(self.session, self), callback=done)

    def show_help(self) -> None:
        self.push_screen(dialogs.HelpModal(), callback=lambda _r: self._focus_composer())

    def show_status(self) -> None:
        provider = self.session.active_provider()
        model = self.session.active_model()
        try:
            dash = self.svc.scanner.dashboard()
            accounts = self.svc.connectors.list_accounts()
            mcp_servers = self.svc.mcp.list_servers()
        except Exception:  # noqa: BLE001
            dash, accounts, mcp_servers = {}, [], []
        lines = [
            "**Status**",
            "",
            f"- Provider: **{provider.name if provider else 'none'}**" + (f" ({provider.kind})" if provider else ""),
            f"- Model: **{model or 'none'}**",
            f"- Agent: **{self.session.agent}**",
            f"- Connectors: {len(accounts)} account(s)",
            f"- MCP servers: {len(mcp_servers)} configured",
            f"- Work loop: **{'on' if getattr(self.svc.settings, 'work_loop', True) else 'off'}** · max {getattr(self.svc.settings, 'max_agent_iterations', 12)} turns / {getattr(self.svc.settings, 'max_agent_rechecks', 3)} re-checks",
            f"- Scans: {dash.get('total_scans', 0)} · findings: {dash.get('confirmed_detections', 0)} confirmed, {dash.get('suspicious_files', 0)} suspicious",
        ]
        if provider:
            lines.append(
                f"- Base URL: `{provider.base_url}` · format `{provider.api_format}` · auth `{provider.auth_method}`"
            )
        self._add_turn("system", "status", "\n".join(lines))

    # ── shell shortcut (!cmd / /run) ────────────────────────────────────────
    def run_shell(self, command: str) -> None:
        """Run a terminal command the user typed directly (``!dir`` or ``/run dir``)."""
        command = (command or "").strip()
        if not command:
            self._notice("usage: !<command>  or  /run <command>", "warn")
            return
        self._ctrl_c_armed = False
        self.session.push_history(f"!{command}")
        self._add_turn("user", "you", f"`$ {command}`", datetime.now().strftime("%H:%M"))
        turn = self._add_turn("assistant", "shell", "_running…_", datetime.now().strftime("%H:%M"))
        self._shell_active = getattr(self, "_shell_active", 0) + 1
        self.run_worker(self._shell_worker(command, turn), exclusive=False, group="shell")
        self._refresh_chrome()

    async def _shell_worker(self, command: str, turn: Turn) -> None:
        started = time.time()
        try:
            result = await self.svc.tools.execute(
                "run_command",
                {"command": command, "timeout_s": 120},
                granted_permissions={"shell.exec"},
                approved=True,
            )
        except Exception as exc:  # noqa: BLE001
            await turn.finish(f"**Command failed to start** — {exc}")
            self._shell_active = max(0, getattr(self, "_shell_active", 1) - 1)
            self._refresh_chrome()
            return
        if not isinstance(result, dict):
            await turn.finish(f"**Unexpected result** — {result!r}")
            self._shell_active = max(0, getattr(self, "_shell_active", 1) - 1)
            self._refresh_chrome()
            return
        if result.get("error"):
            await turn.finish(f"**Command error** — {result['error']}")
            self._shell_active = max(0, getattr(self, "_shell_active", 1) - 1)
            self._refresh_chrome()
            return
        code = result.get("exit_code")
        took = round(time.time() - started, 2)
        stdout = (result.get("stdout") or "").rstrip()
        stderr = (result.get("stderr") or "").rstrip()

        def fence(body: str) -> str:
            longest = 0
            run = 0
            for ch in body:
                run = run + 1 if ch == "`" else 0
                longest = max(longest, run)
            marker = "`" * max(3, longest + 1)
            return f"{marker}\n{body}\n{marker}"

        lines = [f"**`$ {command}`**", ""]
        status = "timed out" if result.get("timed_out") else ("ok" if result.get("ok") else "failed")
        lines.append(f"- exit code: **{code}** · status: **{status}** · {took}s · `{result.get('cwd', '')}`")
        if stdout:
            lines += ["", "**stdout**", "", fence(stdout)]
        if stderr:
            lines += ["", "**stderr**", "", fence(stderr)]
        if not stdout and not stderr:
            lines += ["", "_no output_"]
        await turn.finish("\n".join(lines))
        self._shell_active = max(0, getattr(self, "_shell_active", 1) - 1)
        self._refresh_chrome()

    # ── attach / scan ───────────────────────────────────────────────────────
    def prompt_attach(self) -> None:
        self._attach_prompt_active = True
        self.query_one("#composer", Composer).placeholder = "Path to attach — type a file path and press enter (esc cancels)"
        self._refresh_chrome()
        self._focus_composer()

    def attach_path(self, path: str) -> None:
        path = (path or "").strip().strip('"').strip("'")
        if not path:
            return
        p = Path(os.path.expanduser(path))
        if not p.exists():
            self._notice(f"file not found: {path}", "error")
            return
        if not p.is_file():
            self._notice(f"not a file: {path}", "error")
            return
        try:
            size = p.stat().st_size
        except OSError:
            size = 0
        image_mime = sniff_image_mime(p)
        self._attachments.append(str(p))
        if image_mime:
            self._notice(f"attached image {p.name} ({image_mime}, {size:,} bytes) — sent to the model as vision input", "ok")
        else:
            self._notice(f"attached {p.name} ({size:,} bytes) — it will be sent with your next message", "ok")
        self._refresh_chrome()

    def prompt_scan(self) -> None:
        self._scan_prompt_active = True
        self.query_one("#composer", Composer).placeholder = "Path to scan — type a file or folder and press enter (esc cancels)"
        self._refresh_chrome()
        self._focus_composer()

    def run_scan(self, path: str) -> None:
        path = (path or "").strip().strip('"').strip("'")
        if not path:
            return
        self._busy = True
        self._cancel_requested = False
        self.query_one("#composer-box", Vertical).add_class("busy")
        self._refresh_chrome()
        self.run_worker(self._scan_worker(path), exclusive=False, group="scan")

    async def _scan_worker(self, path: str) -> None:
        import time

        turn = self._add_turn("assistant", "LOOP", f"Scanning `{path}`…", datetime.now().strftime("%H:%M"))
        started = time.time()
        try:
            scan_id = await asyncio.to_thread(self.svc.scanner.create_scan, path, True)
            stats = await asyncio.to_thread(self.svc.scanner.scan_path, path, True, "local", scan_id)
            scan = await asyncio.to_thread(self.svc.scanner.get_scan, scan_id)
            findings = (scan or {}).get("findings", []) or []
            lines = [
                f"**Scan complete** — `{path}`",
                "",
                f"- Files scanned: **{stats.get('scanned', 0)}**",
                f"- Findings: **{stats.get('findings', 0)}**",
                f"- Duration: **{round(time.time() - started, 2)}s**",
            ]
            by_sev = stats.get("by_severity") or {}
            for sev, n in by_sev.items():
                if n:
                    lines.append(f"  - {sev}: {n}")
            if findings:
                lines.append("")
                lines.append("**Findings**")
                lines.append("")
                lines.append("| Severity | Scanner | File | Category | Evidence |")
                lines.append("|---|---|---|---|---|")
                for f in findings[:20]:
                    ev = str(f.get("evidence", ""))[:60].replace("|", "/").replace("\n", " ")
                    lines.append(
                        f"| {f.get('severity', '')} | {f.get('scanner', '')} | {Path(f.get('file_name', '')).name} | {f.get('threat_category', '')} | {ev} |"
                    )
                if len(findings) > 20:
                    lines.append(f"\n_…and {len(findings) - 20} more findings._")
            else:
                lines.append("")
                lines.append("No findings.")
            await turn.finish("\n".join(lines))
        except Exception as exc:  # noqa: BLE001
            await turn.finish(f"**Scan failed** — {exc}")
        finally:
            self._busy = False
            try:
                self.query_one("#composer-box", Vertical).remove_class("busy")
            except Exception:  # noqa: BLE001
                pass
            self._refresh_chrome()

    # ── layout events ───────────────────────────────────────────────────────
    def on_resize(self, event: events.Resize) -> None:
        self._refresh_chrome()
