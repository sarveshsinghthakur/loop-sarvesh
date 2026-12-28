"""The LOOP sidebars: navigation on the left, live status on the right.

Both render from a plain-data payload built by :meth:`LoopApp._sidebar_data`, so
the widgets have no backend dependencies and are easy to test.
"""
from __future__ import annotations

import os
import sys
import time
from typing import Any

from rich.markup import escape
from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import Static

_STARTED = time.monotonic()
_CPU_PREV: tuple[float, float] | None = None


def _bar(pct: int, width: int = 10) -> str:
    pct = max(0, min(100, int(pct or 0)))
    filled = round(pct * width / 100)
    return "▰" * filled + "▱" * (width - filled)


def _short(text: Any, limit: int) -> str:
    value = str(text or "")
    return value if len(value) <= limit else value[: max(0, limit - 1)] + "…"


def _cpu_percent() -> int:
    """Best-effort CPU usage, using psutil when present and OS counters otherwise."""
    global _CPU_PREV
    try:
        import psutil  # type: ignore

        return int(psutil.cpu_percent(interval=None))
    except Exception:  # noqa: BLE001 - optional dependency
        pass
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class FILETIME(ctypes.Structure):
                _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

            idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
            if not ctypes.windll.kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
            ):
                return 0

            def secs(ft: FILETIME) -> float:
                value = (ft.dwHighDateTime << 32) | ft.dwLowDateTime
                return value / 10_000_000

            total_now = secs(kernel) + secs(user)
            idle_now = secs(idle)
            prev, _CPU_PREV = _CPU_PREV, (total_now, idle_now)
            if prev is None:
                return 0
            total = total_now - prev[0]
            idle_delta = idle_now - prev[1]
            if total <= 0:
                return 0
            return max(0, min(100, int(round(100 * (total - idle_delta) / total))))
        with open("/proc/stat", "r", encoding="utf-8") as handle:
            parts = [float(p) for p in handle.readline().split()[1:]]
        idle_now = parts[3] + (parts[4] if len(parts) > 4 else 0)
        total_now = sum(parts)
        prev, _CPU_PREV = _CPU_PREV, (total_now, idle_now)
        if prev is None:
            return 0
        total = total_now - prev[0]
        idle_delta = idle_now - prev[1]
        if total <= 0:
            return 0
        return max(0, min(100, int(round(100 * (total - idle_delta) / total))))
    except Exception:  # noqa: BLE001 - best effort
        return 0


def _memory_percent() -> int:
    """Best-effort system memory usage percentage."""
    try:
        import psutil  # type: ignore

        return int(psutil.virtual_memory().percent)
    except Exception:  # noqa: BLE001 - optional dependency
        pass
    try:
        if os.name == "nt":
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = MEMORYSTATUSEX()
            status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.dwMemoryLoad)
        with open("/proc/meminfo", "r", encoding="utf-8") as handle:
            values: dict[str, int] = {}
            for line in handle:
                key, _, rest = line.partition(":")
                num = rest.strip().split()
                if num and num[0].isdigit():
                    values[key] = int(num[0])
        total = values.get("MemTotal", 0)
        available = values.get("MemAvailable", values.get("MemFree", 0))
        if total:
            return int(round(100 * (total - available) / total))
    except Exception:  # noqa: BLE001 - best effort
        pass
    return 0


def system_stats() -> dict[str, Any]:
    """CPU %, memory % and uptime for the right-hand System Info panel."""
    elapsed = max(0, int(time.monotonic() - _STARTED))
    hours, rem = divmod(elapsed, 3600)
    minutes, seconds = divmod(rem, 60)
    return {
        "cpu": _cpu_percent(),
        "memory": _memory_percent(),
        "uptime": f"{hours:02d}:{minutes:02d}:{seconds:02d}",
    }


def _tool_label(name: str) -> str:
    text = str(name or "").replace("_", " ").replace("-", " ").strip()
    return " ".join(word.capitalize() if word.islower() else word for word in text.split()) or "Tool"


def render_sidebar(data: dict[str, Any]) -> str:
    """Build the left-column markup: brand, navigation, recent chats and details."""
    lines: list[str] = []
    recent = data.get("recent_chats") or []
    chats_count = int(data.get("chats_count") or len(recent))

    def head(text: str) -> None:
        lines.append(f"[$loop-faint]{escape(text.upper())}[/]")

    def kv(label: str, value: str) -> None:
        lines.append(f"[$loop-dim]{escape(label):<10}[/] {value}")

    # ── brand ──────────────────────────────────────────────────────────
    lines.append("[$primary][b]∞✦ Loop[/b][/]")
    lines.append("[$loop-dim]Your AI Agent[/]")
    lines.append("")

    # ── navigation ─────────────────────────────────────────────────────
    nav_rows = [
        ("Chats", str(chats_count), True),
        ("Agents", str(len(data.get("agents") or []) or ""), False),
        ("Tools", str((data.get("workspace") or {}).get("tools", 0)), False),
        ("Workflows", "loop" if (data.get("loop") or {}).get("on") else "off", False),
        ("Memory", str((data.get("memory") or {}).get("count", 0)), False),
        ("Settings", "", False),
    ]
    for label, badge, active in nav_rows:
        if active:
            lines.append(f"[$primary][b]● {escape(label):<13}[/b][/] [$loop-dim]{escape(badge)}[/]")
        else:
            lines.append(f"[$loop-dim]○[/] {escape(label):<13} [$loop-faint]{escape(badge)}[/]")
    lines.append("")

    # ── recent chats ───────────────────────────────────────────────────
    lines.append(f"[$loop-faint]RECENT CHATS[/]  [$loop-dim]Clear All[/]")
    if not recent:
        lines.append("[$loop-faint]no chats yet[/]")
    for chat in recent[:6]:
        mark = "●" if chat.get("active") else "○"
        title = escape(_short(chat.get("title") or "Untitled", 16))
        when = escape(_short(chat.get("when") or "", 8))
        if chat.get("active"):
            lines.append(f"[$primary]{mark} {title:<16}[/] [$loop-dim]{when}[/]")
        else:
            lines.append(f"[$loop-dim]{mark} {title:<16} {when}[/]")
    lines.append("")

    # ── session / model ────────────────────────────────────────────────
    head("session")
    status = data.get("status") or "idle"
    tone = "warning" if status in ("busy", "running") else "success"
    kv("status", f"[${tone}]●[/] {escape(status)}")
    kv("provider", escape(data.get("provider") or "none"))
    kv("model", escape(data.get("model") or "none"))
    kv("agent", escape(data.get("agent") or "assistant"))
    if data.get("base_url"):
        lines.append(f"[$loop-faint]{escape(str(data['base_url'])[:28])}[/]")
    lines.append("")

    # ── context window ────────────────────────────────────────────────
    ctx = data.get("context") or {}
    head("context")
    limit = int(ctx.get("limit") or 0)
    tokens = int(ctx.get("tokens") or 0)
    pct = int(ctx.get("pct") or 0)
    kv("window", f"{limit:,}" if limit else "unknown")
    kv("used", f"{tokens:,} tok · {int(ctx.get('messages') or 0)} msg")
    if limit:
        color = "warning" if pct >= 80 else "primary"
        lines.append(f"[${color}]{_bar(pct)}[/] [$loop-dim]{pct}%[/]")
    lines.append("")

    # ── work loop ─────────────────────────────────────────────────────
    loop = data.get("loop") or {}
    head("work loop")
    on = bool(loop.get("on"))
    kv(
        "state",
        f"[{'$success' if on else '$loop-dim'}]{'● on' if on else '○ off'}[/]",
    )
    kv("limits", f"{loop.get('iterations', 12)} turns · {loop.get('rechecks', 3)} re-checks")
    lines.append("")

    # ── MCP ───────────────────────────────────────────────────────────
    mcp = data.get("mcp") or {}
    head("mcp")
    kv("connected", f"{mcp.get('enabled', 0)}/{mcp.get('total', 0)}")
    for server in (mcp.get("servers") or [])[:6]:
        ok = server.get("enabled", True) and server.get("last_status", "ok") != "error"
        dot = "[$loop-user]●[/]" if ok else "[$loop-faint]○[/]"
        state = str(server.get("status") or (server.get("last_status") or ("ready" if ok else "disabled")))
        lines.append(
            f"{dot} {escape(str(server.get('name', 'server'))[:16])} "
            f"[$loop-faint]{escape(server.get('transport', ''))} · {escape(state)}[/]"
        )
    if not mcp.get("servers"):
        lines.append("[$loop-faint]none configured[/]")
    lines.append("")

    # ── connectors ────────────────────────────────────────────────────
    conn = data.get("connectors") or {}
    head("connectors")
    kv("accounts", str(conn.get("count", 0)))
    for label in (conn.get("names") or [])[:4]:
        lines.append(f"[$loop-dim]·[/] {escape(str(label)[:26])}")
    lines.append("")

    # ── prompts given ─────────────────────────────────────────────────
    prompts = data.get("prompts") or {}
    head("prompts given")
    kv("count", str(prompts.get("count", 0)))
    given = bool(prompts.get("given"))
    kv("given yet", "[$success]yes[/]" if given else "[$loop-dim]no[/]")
    last = str(prompts.get("last") or "").replace("\n", " ").strip()
    if last:
        lines.append(f"[$loop-faint]last:[/] {escape(last[:30])}")
    lines.append("")

    # ── workspace ─────────────────────────────────────────────────────
    ws = data.get("workspace") or {}
    head("workspace")
    path = str(ws.get("path") or "")
    if path:
        lines.append(f"[$loop-dim]{escape(path[:30])}[/]")
        if len(path) > 30:
            lines.append(f"[$loop-faint]…{escape(path[-28:])}[/]")
    kv("tools", str(ws.get("tools", 0)))
    recent_tools = ws.get("recent_tools") or []
    if recent_tools:
        lines.append(f"[$loop-faint]recent:[/] {escape(' '.join(str(t) for t in recent_tools[-4:]))}")
    lines.append("")

    # ── security ──────────────────────────────────────────────────────
    sec = data.get("scans") or {}
    head("security")
    kv("scans", str(sec.get("total", 0)))
    kv(
        "findings",
        f"{sec.get('confirmed', 0)} confirmed · {sec.get('suspicious', 0)} suspicious",
    )
    lines.append("")

    # ── session history ───────────────────────────────────────────────
    hist = data.get("session") or {}
    head("history")
    kv("transcript", f"{hist.get('turns', 0)} turns")
    if hist.get("title"):
        lines.append(f"[$loop-faint]{escape(str(hist['title'])[:30])}[/]")
    lines.append("")

    # ── footer ─────────────────────────────────────────────────────────
    status_label = "Online" if status == "idle" else "Working"
    dot = "success" if status == "idle" else "warning"
    lines.append(f"[${dot}]●[/] {status_label}  [$loop-dim]∞✦[/]")
    lines.append(f"[$loop-faint]Loop v{data.get('version') or '0.1.0'} by LOOP STUDIO[/]")

    return "\n".join(lines)


def render_sidebar_compact(data: dict[str, Any]) -> str:
    """Small glyph-only sidebar used in compact mode (~8 content chars)."""
    status = data.get("status") or "idle"
    loop = (data.get("loop") or {}).get("on")
    mcp = data.get("mcp") or {}
    provider = str(data.get("provider") or "—")
    model = str(data.get("model") or "—")
    lines = [
        "[$primary]∞[/]",
        "[$warning]◐[/]" if status in ("busy", "running") else "[$success]●[/]",
        f"[$loop-dim]{escape(provider[:6])}[/]",
        f"[$loop-dim]{escape(model[:6])}[/]",
        f"[$loop-dim]mcp {mcp.get('enabled', 0)}/{mcp.get('total', 0)}[/]",
        f"[$loop-dim]loop {'●' if loop else '○'}[/]",
    ]
    return "\n".join(lines)


def render_right_sidebar(data: dict[str, Any]) -> str:
    """Build the right-column markup: status, tools, system info and actions."""
    lines: list[str] = []

    ctx = data.get("context") or {}
    tokens = int(ctx.get("tokens") or 0)
    token_text = f"{tokens / 1000:.1f}k tokens" if tokens >= 1000 else f"{tokens} tokens"
    tools_count = int((data.get("workspace") or {}).get("tools", 0))
    status = data.get("status") or "idle"

    # ── agent status ───────────────────────────────────────────────────
    pc = "warning" if status in ("busy", "running") else "success"
    lines.append(f"[$primary][b]AGENT STATUS[/b][/] [$loop-dim]│[/] [${pc}]●[/]")
    lines.append(f"[$loop-dim]Model[/]    {escape(_short(data.get('model') or 'none', 14))}")
    lines.append(f"[$loop-dim]Mode[/]     Agent Mode")
    lines.append(f"[$loop-dim]Tools[/]    {tools_count} enabled")
    lines.append(f"[$loop-dim]Context[/]  {escape(token_text)}")
    lines.append("")

    # ── active tools ───────────────────────────────────────────────────
    tools = [str(t) for t in (data.get("active_tools") or [])]
    lines.append("[$primary][b]ACTIVE TOOLS[/b][/]")
    for name in tools[:5]:
        lines.append(f"[$primary]✓[/] {escape(_short(_tool_label(name), 18))}")
    if len(tools) > 5:
        lines.append(f"[$loop-dim]… and {len(tools) - 5} more[/]")
    if not tools:
        lines.append("[$loop-faint]no tools recorded yet[/]")
    lines.append("")

    # ── system info ────────────────────────────────────────────────────
    system = data.get("system") or {}
    lines.append("[$primary][b]SYSTEM INFO[/b][/]")
    for label, key in (("CPU Usage", "cpu"), ("Memory Usage", "memory")):
        pct = int(system.get(key) or 0)
        lines.append(f"[$loop-dim]{label:<12}[/] {_bar(pct, 6)} [$loop-dim]{pct:>3}%[/]")
    lines.append(f"[$loop-dim]Uptime[/]       [$primary]◷[/] {escape(str(system.get('uptime') or '00:00:00'))}")
    lines.append("")

    # ── quick actions ──────────────────────────────────────────────────
    lines.append("[$primary][b]QUICK ACTIONS[/b][/]")
    actions = data.get("quick_actions") or [
        ("New Chat", "Ctrl+N"),
        ("Run Agent", "Ctrl+R"),
        ("Clear Context", "Ctrl+L"),
        ("Toggle Theme", "Ctrl+T"),
    ]
    for label, key in actions:
        lines.append(f"[$primary]›[/] {escape(label):<15} [$loop-faint]{escape(key)}[/]")

    return "\n".join(lines)


class Sidebar(VerticalScroll):
    """Collapsible navigation and session-detail sidebar."""

    def compose(self) -> ComposeResult:
        yield Static("", id="sidebar-body", markup=True)

    def update_data(self, data: dict[str, Any], compact: bool = False) -> None:
        try:
            markup = render_sidebar_compact(data) if compact else render_sidebar(data)
            self.query_one("#sidebar-body", Static).update(markup)
        except Exception:  # noqa: BLE001 - best effort
            pass


class RightSidebar(VerticalScroll):
    """Live status, active tools, system info and quick actions."""

    def compose(self) -> ComposeResult:
        yield Static("", id="right-sidebar-body", markup=True)

    def update_data(self, data: dict[str, Any]) -> None:
        try:
            self.query_one("#right-sidebar-body", Static).update(render_right_sidebar(data))
        except Exception:  # noqa: BLE001 - best effort
            pass
