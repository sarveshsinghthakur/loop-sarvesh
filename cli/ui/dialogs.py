"""Secondary modal screens: MCP, history, agents, connectors, settings, help."""
from __future__ import annotations

from rich.markup import escape
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Input, OptionList, Select, Static
from textual.widgets.option_list import Option

from backend.agents.engine import AGENT_PERSONAS
from backend.services.quick import MCP_PRESETS, connect_url, default_name, infer_auth_header

from . import commands
from .modals import BaseModal, ConfirmModal
from .session import relative_time

TRANSPORTS = [("stdio — local subprocess", "stdio"), ("http — streamable HTTP", "http"), ("sse — server-sent events", "sse")]


class MCPManager(BaseModal):
    """List, test, inspect and remove MCP servers."""

    wide = True

    def __init__(self, session) -> None:
        super().__init__()
        self.session = session
        self.title_text = "MCP servers"
        self.subtitle_text = "Real Model Context Protocol connections. Test opens a live session; tools are exposed to the agent as mcp_call_tool."
        self.hint_text = "↑↓ move   enter test + list tools   controls: add / delete"
        self._list = OptionList(id="mcp-list")
        self._detail = Static("", id="modal-status")
        self._servers: list[dict] = []

    def body(self) -> ComposeResult:
        yield self._list
        yield self._detail

    def buttons(self) -> list[tuple[str, str, str]]:
        return [
            ("Add server", "add", "primary"),
            ("Test + tools", "test", ""),
            ("Delete", "delete", "danger"),
            ("Close", "close", ""),
        ]

    @property
    def registry(self):
        return self.session.svc.mcp

    def on_mount(self) -> None:
        self._reload()

    def _reload(self) -> None:
        self._servers = self.registry.list_servers()
        self._list.clear_options()
        if not self._servers:
            self._list.add_option(
                Option("[dim]No MCP servers yet. Use Add server for stdio, HTTP or SSE.[/dim]", id="none", disabled=True)
            )
            return
        for srv in self._servers:
            self._list.add_option(Option(self._label(srv), id=srv["id"]))
        self._list.highlighted = 0

    def _label(self, srv: dict) -> str:
        color = {"ok": "$success", "error": "$error"}.get(srv.get("last_status"), "$loop-dim")
        target = srv.get("url") or " ".join([srv.get("command", ""), *srv.get("args", [])])
        dot = "●" if srv.get("enabled", True) else "○"
        return (
            f"{dot} [b]{escape(srv.get('name', ''))}[/b]  [dim]{escape(srv.get('transport', ''))}[/dim]  "
            f"[{color}]{escape(srv.get('last_status') or 'unknown')}[/{color}]"
            f"  [dim]{srv.get('tool_count', 0)} tools[/dim]\n   [dim]{escape(target)}[/dim]"
        )

    def _highlighted(self) -> dict | None:
        idx = self._list.highlighted
        if idx is None or idx >= len(self._servers):
            return None
        return self._servers[idx]

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.on_test()

    def on_test(self) -> None:
        srv = self._highlighted()
        if not srv:
            return
        self._detail.update(f"[dim]Connecting to {escape(srv['name'])}…[/dim]")
        self.run_worker(self._test(srv["id"]), exclusive=True, group="mcp")

    async def _test(self, server_id: str) -> None:
        result = await self.registry.test_server(server_id)
        self._reload()
        srv = next((s for s in self._servers if s["id"] == server_id), None)
        name = srv["name"] if srv else server_id
        if result.get("ok"):
            tools = result.get("tools") or []
            names = ", ".join(t["name"] for t in tools) or "(no tools)"
            self._detail.update(
                f"[$success]✓ {escape(name)}[/] [dim]— {len(tools)} tool(s): {escape(names)}[/dim]"
            )
        else:
            self._detail.update(f"[$error]✗ {escape(name)}[/] [dim]{escape(str(result.get('error') or 'no response'))}[/dim]")

    def on_add(self) -> None:
        self.dismiss({"action": "add"})

    def on_delete(self) -> None:
        srv = self._highlighted()
        if not srv:
            return

        def done(ok: bool | None) -> None:
            if ok:
                self.registry.remove_server(srv["id"])
                self._detail.update(f"[$success]Removed {escape(srv['name'])}.[/]")
                self._reload()

        self.app.push_screen(
            ConfirmModal(f"Remove {srv['name']}?", "The server configuration is deleted. Nothing is uninstalled.", "Remove", danger=True),
            callback=done,
        )


class AddMcp(BaseModal):
    """Register an MCP server — preset or custom URL + key, or a stdio command."""

    wide = True

    def __init__(self, session) -> None:
        super().__init__()
        self.session = session
        self.title_text = "Add MCP server"
        self.subtitle_text = "Pick a preset (Composio = 1000+ apps) or paste any remote MCP URL + key. The URL and key are enough; headers are detected automatically."
        self.hint_text = "↑↓ choose a preset · type the key · enter saves and fetches tools"
        preset_options = [(p["name"] + " — URL + key", p["id"]) for p in MCP_PRESETS]
        preset_options += [
            ("Custom URL + key (remote MCP)", "url"),
            ("stdio command (local process)", "stdio"),
            ("Advanced (custom transport / headers)", "advanced"),
        ]
        self._preset = Select(preset_options, value=MCP_PRESETS[0]["id"] if MCP_PRESETS else "url", allow_blank=False, id="m-preset")
        self._name = Input(placeholder="e.g. composio", id="m-name")
        self._key = Input(placeholder="API key / token, e.g. ck_…", password=True, id="m-key")
        self._transport = Select(TRANSPORTS, value="http", allow_blank=False, id="m-transport")
        self._command = Input(placeholder="command, e.g. npx", id="m-command")
        self._args = Input(placeholder="arguments, space separated: -y @scope/server /path", id="m-args")
        self._env = Input(placeholder="env KEY=VALUE, comma separated (optional)", id="m-env")
        self._cwd = Input(placeholder="working directory (optional)", id="m-cwd")
        self._url = Input(placeholder="https://connect.composio.dev/mcp", id="m-url")
        self._headers = Input(placeholder="Header=Value, comma separated (optional)", id="m-headers")
        self._status = Static("", id="modal-status")
        self._presets = {p["id"]: p for p in MCP_PRESETS}
        self._quick_fields: list[Vertical] = []
        self._stdio_fields: list[Vertical] = []
        self._advanced_fields: list[Vertical] = []

    def _field(self, label: str, widget, ident: str = "") -> Vertical:
        box = Vertical(classes="field", id=ident or None)
        box.compose_add_child(Static(label, classes="label", markup=False))
        box.compose_add_child(widget)
        return box

    def body(self) -> ComposeResult:
        yield self._field("Preset", self._preset)
        yield self._field("Name", self._name)
        quick = [
            self._field("Server URL", self._url, "row-url"),
            self._field("API key / token", self._key, "row-key"),
        ]
        stdio = [
            self._field("Command", self._command, "row-command"),
            self._field("Arguments", self._args, "row-args"),
            self._field("Environment", self._env, "row-env"),
            self._field("Working directory", self._cwd, "row-cwd"),
        ]
        advanced = [
            self._field("Transport", self._transport, "row-transport"),
            self._field("Headers", self._headers, "row-headers"),
        ]
        self._quick_fields = quick
        self._stdio_fields = stdio
        self._advanced_fields = advanced
        for box in quick + stdio + advanced:
            yield box
        yield self._status

    def buttons(self) -> list[tuple[str, str, str]]:
        return [("Cancel", "close", ""), ("Save and test", "save", "primary")]

    def on_mount(self) -> None:
        self._apply_preset(str(self._preset.value) if self._preset.value not in (None, Select.BLANK) else "url")

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "m-preset" and event.value not in (None, Select.BLANK):
            self._apply_preset(str(event.value))
        elif event.select.id == "m-transport" and self._preset.value == "advanced":
            self._sync_mode("advanced")

    def _apply_preset(self, mode: str) -> None:
        preset = self._presets.get(mode)
        if preset:
            self._url.value = preset.get("url", "")
            if not self._name.value.strip() or self._name.value.strip().lower() in {p["id"] for p in MCP_PRESETS}:
                self._name.value = preset["id"]
            self._key.placeholder = preset.get("hint") or "API key / token"
            self._transport.value = preset.get("transport", "http")
            mode = "url"
        self._sync_mode(mode)

    def _sync_mode(self, mode: str) -> None:
        show_quick = mode in ("url", "advanced")
        show_stdio = mode == "stdio" or self._transport.value == "stdio"
        show_advanced = mode == "advanced"
        for box in self._quick_fields:
            box.display = show_quick or show_advanced
        for box in self._stdio_fields:
            box.display = show_stdio and not show_quick and mode != "advanced"
        for box in self._advanced_fields:
            box.display = show_advanced

    def on_save(self) -> None:
        mode = str(self._preset.value) if self._preset.value not in (None, Select.BLANK) else "url"
        preset = self._presets.get(mode)
        if preset:
            self._transport.value = preset.get("transport", "http")
            mode = "url"
        url = self._url.value.strip()
        if mode == "stdio" or (mode != "advanced" and self._transport.value == "stdio" and not url):
            name = self._name.value.strip()
            if not name:
                self._status.update("[$error]Name is required.[/]")
                return
            try:
                server = self.session.svc.mcp.add_server(
                    name,
                    "stdio",
                    command=self._command.value,
                    args=self._args.value,
                    env=self._env.value,
                    cwd=self._cwd.value,
                )
            except Exception as exc:  # noqa: BLE001
                self._status.update(f"[$error]{escape(str(exc))}[/]")
                return
            self.dismiss({"server": server})
            return

        if not url.startswith(("http://", "https://")):
            self._status.update("[$error]Server URL must start with http:// or https://[/]")
            return
        name = self._name.value.strip() or default_name(url)
        if mode == "advanced":
            transport = str(self._transport.value if self._transport.value not in (None, Select.BLANK) else "http")
            headers = self._headers.value.strip()
            key = self._key.value.strip()
            if key and not headers:
                header = infer_auth_header(url)
                value = f"Bearer {key}" if header.lower() == "authorization" else key
                headers = f"{header}={value}"
        else:
            transport = "sse" if url.rstrip("/").lower().endswith("/sse") else (preset or {}).get("transport", "http")
            headers = ""
            key = self._key.value.strip()
            if key:
                header = (preset or {}).get("header") or infer_auth_header(url)
                value = f"Bearer {key}" if header.lower() == "authorization" else key
                headers = f"{header}={value}"
        try:
            server = self.session.svc.mcp.add_server(
                name,
                transport,
                command=self._command.value if mode == "advanced" else "",
                args=self._args.value if mode == "advanced" else None,
                env=self._env.value if mode == "advanced" else None,
                cwd=self._cwd.value if mode == "advanced" else "",
                url=url,
                headers=headers,
            )
        except Exception as exc:  # noqa: BLE001
            self._status.update(f"[$error]{escape(str(exc))}[/]")
            return
        self.dismiss({"server": server})


class HistoryModal(BaseModal):
    """Browse previous sessions and resume them."""

    wide = True

    def __init__(self, session) -> None:
        super().__init__()
        self.session = session
        self.title_text = "Sessions"
        self.subtitle_text = "Every conversation is stored in the shared database — the same history the GUI sees."
        self.hint_text = "↑↓ move   enter resume   controls: delete"
        self._list = OptionList(id="history-list")
        self._status = Static("", id="modal-status")
        self._rows: list[dict] = []

    def body(self) -> ComposeResult:
        yield self._list
        yield self._status

    def buttons(self) -> list[tuple[str, str, str]]:
        return [("Delete", "delete", "danger"), ("Resume", "resume", "primary"), ("Close", "close", "")]

    def on_mount(self) -> None:
        self._reload()

    def _reload(self) -> None:
        self._rows = self.session.history(60)
        self._list.clear_options()
        if not self._rows:
            self._list.add_option(Option("[dim]No saved sessions yet.[/dim]", id="none", disabled=True))
            return
        active = self.session.conversation_id
        for row in self._rows:
            mark = "● " if row["id"] == active else "○ "
            self._list.add_option(
                Option(
                    f"{mark}[b]{escape(row['title'][:52])}[/b] [dim]{escape(row['agent'])} · {escape(row['model'] or '—')} · {relative_time(row['updated_at'])}[/dim]",
                    id=row["id"],
                )
            )
        self._list.highlighted = 0

    def _highlighted(self) -> dict | None:
        idx = self._list.highlighted
        if idx is None or idx >= len(self._rows):
            return None
        return self._rows[idx]

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.on_resume()

    def on_resume(self) -> None:
        row = self._highlighted()
        if row:
            self.dismiss({"conversation_id": row["id"]})

    def on_delete(self) -> None:
        row = self._highlighted()
        if not row:
            return

        def done(ok: bool | None) -> None:
            if not ok:
                return
            from sqlalchemy import delete

            from backend.database.models import Conversation, Message

            try:
                with self.session.svc.db.session() as s:
                    s.execute(delete(Message).where(Message.conversation_id == row["id"]))
                    s.execute(delete(Conversation).where(Conversation.id == row["id"]))
                    s.flush()
                if self.session.conversation_id == row["id"]:
                    self.session.set_conversation(None)
                self._status.update("[$success]Deleted.[/]")
            except Exception as exc:  # noqa: BLE001
                self._status.update(f"[$error]{escape(str(exc))}[/]")
            self._reload()

        self.app.push_screen(
            ConfirmModal(f"Delete “{row['title'][:40]}”?", "The conversation and its messages are removed.", "Delete", danger=True),
            callback=done,
        )


class AgentPicker(BaseModal):
    def __init__(self, session, agents: list[dict] | None = None) -> None:
        super().__init__()
        self.session = session
        self.title_text = "Select agent"
        self.subtitle_text = "The agent changes the system persona and the tools the model is told about."
        self.hint_text = "↑↓ move   enter select"
        self._list = OptionList(id="agent-list")
        if agents:
            self._names = [a["id"] for a in agents]
            self._descriptions = {a["id"]: a.get("description") or a.get("name", "") for a in agents}
        else:
            self._names = list(AGENT_PERSONAS.keys())
            self._descriptions = dict(AGENT_PERSONAS)

    def body(self) -> ComposeResult:
        yield self._list

    def buttons(self) -> list[tuple[str, str, str]]:
        return [("Select", "select", "primary"), ("Close", "close", "")]

    def on_mount(self) -> None:
        current = self.session.agent
        for name in self._names:
            mark = "● " if name == current else "○ "
            self._list.add_option(Option(f"{mark}[b]{escape(name)}[/b] [dim]{escape(self._descriptions.get(name, ''))}[/dim]", id=name))
        self._list.highlighted = max(0, self._names.index(current)) if current in self._names else 0

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option.id:
            self.dismiss(event.option.id)

    def on_select(self) -> None:
        idx = self._list.highlighted
        if idx is not None and idx < len(self._names):
            self.dismiss(self._names[idx])


class ConnectorsModal(BaseModal):
    def __init__(self, session) -> None:
        super().__init__()
        self.session = session
        self.title_text = "Connectors"
        self.subtitle_text = "Connected services are real accounts. OAuth setup runs in the local GUI (loop serve); custom REST APIs work headlessly."
        self.hint_text = "↑↓ move   enter show accounts for a connector   tab to buttons: add / refresh"
        self._list = OptionList(id="connector-list")
        self._status = Static("", id="modal-status")
        self._specs: list[dict] = []
        self._accounts: list[dict] = []

    def body(self) -> ComposeResult:
        yield self._list
        yield self._status

    def buttons(self) -> list[tuple[str, str, str]]:
        return [("Add connector", "add", "primary"), ("Refresh", "refresh", ""), ("Close", "close", "")]

    def on_mount(self) -> None:
        self._reload()

    def _reload(self) -> None:
        try:
            self._specs = self.session.svc.connectors.list_specs()
            self._accounts = self.session.svc.connectors.list_accounts()
        except Exception:  # noqa: BLE001
            self._specs, self._accounts = [], []
        self._list.clear_options()
        if not self._specs:
            self._list.add_option(Option("[dim]No connectors available.[/dim]", id="none", disabled=True))
            return
        for spec in self._specs:
            count = sum(1 for a in self._accounts if a["connector_id"] == spec["id"])
            badge = f"[$success]{count} account(s)[/]" if count else "[dim]not connected[/dim]"
            self._list.add_option(Option(f"[b]{escape(spec['name'])}[/b] [dim]{escape(spec['id'])} · {escape(spec['auth_type'])}[/dim]  {badge}", id=spec["id"]))
        self._list.highlighted = 0

    def on_refresh(self) -> None:
        self._reload()

    def on_add(self) -> None:
        self.dismiss({"action": "add"})

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        cid = event.option.id or ""
        rows = [a for a in self._accounts if a["connector_id"] == cid]
        if not rows:
            self._status.update(f"[dim]No accounts for {escape(cid)}. Use Add connector.[/dim]")
            return
        lines = "\n".join(f"[dim]{escape(a['id'][:8])}[/dim]  {escape(a['name'])}  [dim]{escape(a['status'])}[/dim]" for a in rows)
        self._status.update(lines)


class AddConnector(BaseModal):
    """Create a connector account from a preset, a custom REST API or a custom class."""

    wide = True

    KIND_QUICK = "quick"
    KIND_PRESET = "preset"
    KIND_CUSTOM_API = "custom-api"
    KIND_CLASS = "custom-class"

    def __init__(self, session) -> None:
        super().__init__()
        self.session = session
        self.title_text = "Add connector"
        self.subtitle_text = "Paste a base URL and key. An MCP URL (e.g. Composio https://connect.composio.dev/mcp) becomes an MCP server; any other URL becomes a REST connector."
        self.hint_text = "tab moves between fields · enter connects · esc cancels"
        try:
            specs = session.svc.connectors.list_specs()
        except Exception:  # noqa: BLE001
            specs = []
        self._specs = {s["id"]: s for s in specs}
        self._options = [
            ("Quick connect — base URL + key (Composio MCP, REST API…)", "quick"),
            ("Built-in connector (GitHub, Notion, Slack, Drive, Gmail…)", "preset"),
            ("Custom REST API (advanced auth options)", "custom-api"),
            ("Custom Python connector class (module:Class)", "custom-class"),
        ]
        self._kind = Select(self._options, value=self.KIND_QUICK, allow_blank=False, id="c-kind")
        preset_choices = [(f"{s['name']} ({s['id']})", s["id"]) for s in specs if s["id"] != "custom-api"]
        if not preset_choices:
            preset_choices = [("(none)", "")]
        self._connector = Select(preset_choices, id="c-connector", allow_blank=False)
        self._name = Input(placeholder="Account / server name (optional)", id="c-name")
        self._base_url = Input(placeholder="https://connect.composio.dev/mcp or https://api.example.com", id="c-base-url")
        self._secret = Input(placeholder="API key / token (e.g. ck_… )", password=True, id="c-secret")
        self._email = Input(placeholder="account email (Jira only)", id="c-email")
        self._auth_type = Select(
            [("bearer", "bearer"), ("header (API key header)", "header"), ("query (?key=)", "query"), ("basic (user:pass)", "basic"), ("none", "none")],
            value="bearer", allow_blank=False, id="c-auth-type",
        )
        self._auth_header = Input(placeholder="header or query param name (optional)", id="c-auth-header")
        self._test_path = Input(placeholder="test path, e.g. /models or /ping (optional)", id="c-test-path")
        self._custom_id = Input(placeholder="connector id, e.g. my-api", id="c-custom-id")
        self._class_path = Input(placeholder="package.module:ClassName", id="c-class-path")
        self._desc = Input(placeholder="display name (optional)", id="c-display")
        self._status = Static("", id="modal-status")

    def body(self) -> ComposeResult:
        def field(label: str, widget) -> ComposeResult:
            with Vertical(classes="field"):
                yield Static(label, classes="label", markup=False)
                yield widget

        yield from field("What are you adding?", self._kind)
        yield from field("Built-in connector", self._connector)
        with Horizontal():
            with Vertical(classes="field"):
                yield Static("Account name", classes="label", markup=False)
                yield self._name
            with Vertical(classes="field"):
                yield Static("Custom connector id (class mode)", classes="label", markup=False)
                yield self._custom_id
        yield from field("Base URL (custom API / Jira)", self._base_url)
        with Horizontal():
            with Vertical(classes="field"):
                yield Static("Auth type (custom API)", classes="label", markup=False)
                yield self._auth_type
            with Vertical(classes="field"):
                yield Static("Auth header / query param (optional)", classes="label", markup=False)
                yield self._auth_header
        yield from field("API key / token", self._secret)
        with Horizontal():
            with Vertical(classes="field"):
                yield Static("Email (Jira only)", classes="label", markup=False)
                yield self._email
            with Vertical(classes="field"):
                yield Static("Test path (custom API)", classes="label", markup=False)
                yield self._test_path
        yield from field("Python class path (module:Class)", self._class_path)
        yield from field("Display name (custom class)", self._desc)
        yield self._status

    def buttons(self) -> list[tuple[str, str, str]]:
        return [("Cancel", "close", ""), ("Create account", "create", "primary")]

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "c-kind":
            self._sync_visibility()

    def _sync_visibility(self) -> None:
        kind = str(self._kind.value)
        show = {
            "c-connector": kind == self.KIND_PRESET,
            "c-base-url": kind in (self.KIND_QUICK, self.KIND_CUSTOM_API, self.KIND_PRESET),
            "c-auth-type": kind == self.KIND_CUSTOM_API,
            "c-auth-header": kind == self.KIND_CUSTOM_API,
            "c-test-path": kind == self.KIND_CUSTOM_API,
            "c-custom-id": kind == self.KIND_CLASS,
            "c-class-path": kind == self.KIND_CLASS,
            "c-display": kind == self.KIND_CLASS,
            "c-secret": kind in (self.KIND_QUICK, self.KIND_PRESET, self.KIND_CUSTOM_API),
        }
        for ident, visible in show.items():
            try:
                self.query_one(f"#{ident}").display = visible
            except Exception:  # noqa: BLE001
                pass
        try:
            self._secret.placeholder = "API key / token (e.g. ck_… )" if kind == self.KIND_QUICK else "API key / token / OAuth client id"
            self._base_url.placeholder = "https://connect.composio.dev/mcp or https://api.example.com" if kind == self.KIND_QUICK else "https://api.example.com"
        except Exception:  # noqa: BLE001
            pass

    def on_mount(self) -> None:
        super().on_mount()
        self.call_after_refresh(self._sync_visibility)

    def on_create(self) -> None:
        svc = self.session.svc
        kind = str(self._kind.value)
        # Accept either the kwargs spelling or the CLI name as well.
        if not isinstance(kind, str):
            self._status.update("[$error]Pick what to add.[/]")
            return
        name = self._name.value.strip()
        secret = self._secret.value.strip() or None
        if kind == self.KIND_QUICK:
            url = self._base_url.value.strip()
            if not url.startswith(("http://", "https://")):
                self._status.update("[$error]Base URL must start with http:// or https://[/]")
                return
            self._status.update("[dim]Connecting…[/dim]")
            self.run_worker(self._quick_connect(url, secret or "", name), exclusive=True, group="connector-quick")
            return
        if kind == self.KIND_CLASS:
            class_path = self._class_path.value.strip()
            cid = (self._custom_id.value or "").strip() or class_path.rsplit(":", 1)[-1].lower()
            if not class_path or ":" not in class_path:
                self._status.update("[$error]Class path is required, e.g. mypkg.myconnector:MyConnector[/]")
                return
            try:
                svc.connectors.register_custom_connector(cid, class_path, display_name=self._desc.value.strip() or None, auth_type="api_key")
            except Exception as exc:  # noqa: BLE001
                self._status.update(f"[$error]{escape(str(exc))}[/]")
                return
            kind = self.KIND_PRESET
            self._connector.set_options([(f"{self._desc.value.strip() or cid} ({cid})", cid)])
            self._connector.value = cid
            self._status.update(f"[$success]Registered {escape(cid)} — fill the secret and press Create again.[/]")
            self._sync_visibility()
            return
        try:
            if kind == self.KIND_CUSTOM_API:
                base_url = self._base_url.value.strip()
                if not base_url.startswith(("http://", "https://")):
                    self._status.update("[$error]Base URL must start with http:// or https://[/]")
                    return
                config = {
                    "base_url": base_url.rstrip("/"),
                    "auth_type": str(self._auth_type.value or "bearer"),
                    "auth_header": self._auth_header.value.strip(),
                    "test_path": self._test_path.value.strip(),
                }
                account = svc.connectors.create_account("custom-api", name or "custom-api", config, client_secret=secret)
                display = "Custom API"
            else:
                cid = str(self._connector.value or "")
                if not cid or cid not in self._specs:
                    self._status.update("[$error]Pick a connector.[/]")
                    return
                spec = self._specs[cid]
                auth_kind = spec.get("auth_type", "api_key")
                config = {}
                if cid == "jira":
                    base_url = self._base_url.value.strip()
                    if not base_url.startswith(("http://", "https://")):
                        self._status.update("[$error]Jira needs a site URL starting with https://[/]")
                        return
                    config = {"base_url": base_url.rstrip("/"), "email": self._email.value.strip()}
                elif auth_kind == "oauth2":
                    if secret:
                        config["client_id"] = secret
                    secret = None
                account = svc.connectors.create_account(cid, name or cid, config, client_secret=secret)
                display = spec.get("name", cid)
        except Exception as exc:  # noqa: BLE001
            self._status.update(f"[$error]Could not create account: {escape(str(exc))}[/]")
            return
        self.dismiss({"account": account, "name": display})

    async def _quick_connect(self, url: str, key: str, name: str) -> None:
        try:
            result = await connect_url(self.session.svc, url, key, name=name)
        except Exception as exc:  # noqa: BLE001
            self._status.update(f"[$error]{escape(str(exc))}[/]")
            return
        self.dismiss(result)


class SettingsModal(BaseModal):
    wide = True

    def __init__(self, session, app_ref) -> None:
        super().__init__()
        self.session = session
        self.app_ref = app_ref
        self.title_text = "Settings"
        self.hint_text = "Toggles save immediately and are shared with the GUI."
        self._path = Input(placeholder="directory to authorize, e.g. C:\\projects or ~/work", id="s-path")

    def body(self) -> ComposeResult:
        s = self.session.svc.settings
        theme = self.session.theme
        yield Static(
            f"[dim]theme[/dim] {escape(theme)}    [dim]layout[/dim] {'compact' if self.session.compact else 'comfortable'}\n"
            f"[dim]model[/dim] {escape(self.session.active_model() or 'none')}    "
            f"[dim]provider[/dim] {escape(self.session.active_provider().name if self.session.active_provider() else 'none')}\n"
            f"[dim]autonomous mode[/dim] {'on' if s.autonomous_mode else 'off'}    "
            f"[dim]local only[/dim] {'on' if s.local_only else 'off'}    "
            f"[dim]cloud consent[/dim] {'on' if s.cloud_content_consent else 'off'}\n"
            f"[dim]data dir[/dim] {escape(str(s.data_dir))}\n"
            f"[dim]authorized dirs[/dim] {escape(', '.join(s.allowed_dirs) or 'none')}",
            classes="kv",
            markup=True,
        )
        with Vertical(classes="field"):
            yield Static("Authorize a directory for scanning and file tools", classes="label", markup=False)
            yield self._path
        yield Static("", id="modal-status", markup=True)

    def buttons(self) -> list[tuple[str, str, str]]:
        return [
            ("Theme", "theme", ""),
            ("Compact", "compact", ""),
            ("Autonomous", "autonomous", ""),
            ("Authorize", "authorize", "primary"),
            ("Close", "close", ""),
        ]

    def on_theme(self) -> None:
        self.session.set_theme("light" if self.session.theme == "dark" else "dark")
        self.app_ref.apply_theme()
        self.dismiss({"refresh": True})

    def on_compact(self) -> None:
        self.session.toggle_compact()
        self.dismiss({"refresh": True})

    def on_autonomous(self) -> None:
        s = self.session.svc.settings
        s.autonomous_mode = not s.autonomous_mode
        self.session.svc.save_flags()
        self.query_one("#modal-status", Static).update(
            f"[dim]autonomous mode is now[/dim] {'on' if s.autonomous_mode else 'off'} [dim]— this lets approved-capable tools run without a prompt.[/dim]"
        )

    def on_authorize(self) -> None:
        path = self._path.value.strip().strip('"').strip("'")
        if not path:
            self.query_one("#modal-status", Static).update("[$error]Enter a directory path first.[/]")
            return
        try:
            resolved = self.session.svc.authorize_dir(path)
            self.query_one("#modal-status", Static).update(f"[$success]Authorized[/] [dim]{escape(str(resolved))}[/dim]")
        except Exception as exc:  # noqa: BLE001
            self.query_one("#modal-status", Static).update(f"[$error]{escape(str(exc))}[/]")


class HelpModal(BaseModal):
    wide = True

    def __init__(self) -> None:
        super().__init__()
        self.title_text = "LOOP help"
        self.hint_text = "esc close"

    def body(self) -> ComposeResult:
        groups: dict[str, list[str]] = {}
        for cmd in commands.COMMANDS:
            groups.setdefault(cmd.group, []).append(f"[$primary b]{escape(cmd.signature):<22}[/] {escape(cmd.description)}")
        chunks = ["[b]Commands[/b]"]
        for group, lines in groups.items():
            chunks.append(f"\n[dim]{escape(group)}[/dim]")
            chunks.extend(lines)
        chunks.append(
            "\n[b]Keys[/b]\n"
            "[$primary b]enter              [/] send message\n"
            "[$primary b]shift+enter        [/] newline\n"
            "[$primary b]/                  [/] open the command palette\n"
            "[$primary b]tab                [/] complete the highlighted command\n"
            "[$primary b]↑ / ↓              [/] palette or prompt history\n"
            "[$primary b]ctrl+n             [/] new session\n"
            "[$primary b]ctrl+c             [/] stop generation, clear input, then tap twice to quit\n"
            "[$primary b]!<command>          [/] run a terminal command (or /run <command>)\n"
            "[$primary b]ctrl+l             [/] clear the transcript\n"
            "[$primary b]ctrl+p             [/] command / model search\n"
            "[$primary b]ctrl+t             [/] toggle theme\n"
            "[$primary b]ctrl+s             [/] toggle sidebar\n"
            "[$primary b]ctrl+end           [/] jump to latest output\n"
            "[$primary b]ctrl+q             [/] quit"
        )
        yield Static("\n".join(chunks), classes="kv", markup=True)


class ToolListModal(BaseModal):
    """Read-only view of the tools the agent can call."""

    wide = True

    def __init__(self, session) -> None:
        super().__init__()
        self.session = session
        self.title_text = "Agent tools"
        self.subtitle_text = "Registered tools. Tools marked ⚠ need your approval before they run."
        self.hint_text = "esc close"

    def body(self) -> ComposeResult:
        specs = self.session.svc.tools.list()
        lines = []
        for spec in specs:
            gate = " [$warning b][/]" if (spec.requires_approval or spec.modifies_external) else ""
            lines.append(f"[b]{escape(spec.name)}[/b]{gate} [dim]{escape(spec.description[:110])}[/dim]")
        yield Static("\n".join(lines) or "[dim]No tools registered.[/dim]", classes="kv", markup=True)
