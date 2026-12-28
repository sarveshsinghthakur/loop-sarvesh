"""Reusable Textual widgets for the LOOP chat interface."""
from __future__ import annotations

import json
from typing import Any, Callable

from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Markdown, Static, TextArea
from textual.widgets._markdown import MarkdownStream


def _short(value: Any, limit: int = 56) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Composer(TextArea):
    """Multiline chat composer.

    Enter sends, Shift+Enter inserts a newline, and every other key is offered
    to the app first so it can drive the slash palette, history and shortcuts
    without stealing normal editing.
    """

    class Submitted(Message):
        """The user pressed Enter."""

        def __init__(self, text: str) -> None:
            self.text = text
            super().__init__()

    def __init__(self, *args, key_handler: Callable[[events.Key], bool] | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.key_handler = key_handler

    async def _on_key(self, event: events.Key) -> None:
        if event.key == "shift+enter":
            event.stop()
            event.prevent_default()
            self.insert("\n")
            return
        if event.key == "enter":
            event.stop()
            event.prevent_default()
            self.post_message(self.Submitted(self.text))
            return
        if event.key == "tab":
            event.stop()
            event.prevent_default()
            if self.key_handler and self.key_handler(event):
                return
            return
        if self.key_handler and self.key_handler(event):
            event.stop()
            event.prevent_default()
            return
        await super()._on_key(event)

    def submit_value(self) -> str:
        return self.text


class Turn(Vertical):
    """One conversation turn: a role header plus streamed markdown body."""

    def __init__(self, role: str, who: str, when: str = "", body: str = "") -> None:
        super().__init__(classes=f"turn {role}")
        self.role = role
        self.who = who
        self.when = when
        self._initial = body
        self._stream: MarkdownStream | None = None
        self._text = body
        self._mounted = False
        self._pending: str | None = None

    def compose(self) -> ComposeResult:
        with Horizontal(classes="turn-head"):
            yield Static(self.who, classes="who", markup=False)
            if self.when:
                yield Static(self.when, classes="when", markup=False)
        yield Markdown(self._initial, classes="turn-body")

    def _markdown(self) -> Markdown | None:
        try:
            return self.query_one(Markdown)
        except Exception:  # noqa: BLE001 - not composed yet
            return None

    def on_mount(self) -> None:
        self._mounted = True
        md = self._markdown()
        if md is not None:
            self._stream = Markdown.get_stream(md)
            if self._text != self._initial:
                md.update(self._text)

    def set_text(self, text: str) -> None:
        self._text = text
        md = self._markdown()
        if md is not None:
            md.update(text)

    async def append(self, fragment: str) -> None:
        self._text += fragment
        if self._stream is not None:
            await self._stream.write(fragment)
        else:
            md = self._markdown()
            if md is not None:
                md.update(self._text)

    @property
    def text(self) -> str:
        return self._text

    async def finish(self, text: str | None = None) -> None:
        """Stop the markdown stream and settle on the final text."""
        if text is not None:
            self._text = text
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                await stream.stop()
            except Exception:  # noqa: BLE001
                pass
        md = self._markdown()
        if md is not None:
            md.update(self._text)

    def fail(self, message: str) -> None:
        self.add_class("error")
        self.query_one(Markdown).update(f"**Error** — {message}")


class ToolLine(Static):
    """One tool invocation rendered as a quiet activity line."""

    def __init__(self, tool: str, args: dict | None = None) -> None:
        super().__init__("", classes="tool running", markup=True)
        self.tool = tool
        self.args = args or {}
        self._started = False

    def on_mount(self) -> None:
        self._paint("running")

    def _paint(self, phase: str, detail: str = "") -> None:
        """Update the activity line. Named ``_paint`` so it does not shadow
        Textual's internal ``Static._render()`` (which layout calls with no
        arguments)."""
        arg_text = ""
        if self.args:
            preview = ", ".join(f"{k}={_short(v, 40)}" for k, v in list(self.args.items())[:3])
            arg_text = f" [dim]({preview})[/dim]"
        if phase == "running":
            icon, tail = "◐", " [dim]running…[/dim]"
        elif phase == "ok":
            icon, tail = "✓", ""
        else:
            icon, tail = "✗", ""
        line = f"{icon} [b]{self.tool}[/b]{arg_text}{tail}{(' [dim]' + detail + '[/dim]') if detail else ''}"
        self.update(line)

    def done(self, ok: bool = True, detail: str = "") -> None:
        self.remove_class("running")
        self.add_class("done" if ok else "failed")
        self._paint("ok" if ok else "failed", detail)


class Conversation(VerticalScroll):
    """Scrollable transcript that tells the app whenever its scroll offset moves.

    The app uses this to show/hide the "jump to latest" affordance and to know
    whether it should follow streaming output.
    """

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        callback = getattr(self.app, "_on_conversation_scrolled", None)
        if callback is not None:
            try:
                callback(old_value, new_value)
            except Exception:  # noqa: BLE001 - best effort
                pass


class Notice(Static):
    """A dim, single-purpose status line in the transcript."""

    def __init__(self, text: str, tone: str = "info") -> None:
        color = {
            "info": "$loop-dim",
            "ok": "$success",
            "warn": "$warning",
            "error": "$error",
        }.get(tone, "$loop-dim")
        super().__init__(f"[{color}]{text}[/]", classes="notice", markup=True)


class HintBar(Static):
    """Keyboard hint line under the composer."""

    def set_hint(self, text: str) -> None:
        self.update(text)
