"""Slash-command registry for the LOOP chat interface.

A single list drives the ``/`` palette, ``/help`` and direct command entry.
Handlers receive the running app plus the raw argument string after the command
name, so ``/model mistral`` and ``/model`` share one code path.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Command:
    name: str
    description: str
    handler: Callable[..., None]
    args_hint: str = ""
    aliases: tuple[str, ...] = ()
    group: str = "General"

    @property
    def signature(self) -> str:
        return f"/{self.name} {self.args_hint}".strip()


# ── handlers ────────────────────────────────────────────────────────────────

def _model(app, args: str) -> None:
    app.open_model_picker(args.strip())


def _provider(app, args: str) -> None:
    parts = args.strip().split()
    if parts and parts[0].lower() in ("add", "new", "create"):
        app.open_add_provider()
    elif parts and parts[0].lower() in ("remove", "delete", "rm"):
        app.open_provider_manager(delete=True)
    elif parts and parts[0].lower() == "test":
        app.open_provider_manager()
    else:
        app.open_provider_manager()


def _connectors(app, args: str) -> None:
    parts = args.strip().split()
    if parts and parts[0].lower() in ("add", "new", "create"):
        app.open_add_connector()
    else:
        app.open_connectors()


def _mcp(app, args: str) -> None:
    parts = args.strip().split()
    if parts and parts[0].lower() in ("add", "new", "create"):
        app.open_add_mcp()
    else:
        app.open_mcp_manager()


def _agent(app, args: str) -> None:
    name = args.strip()
    if name:
        app.set_agent(name)
    else:
        app.open_agent_picker()


def _loop(app, args: str) -> None:
    app.toggle_work_loop()


def _attach(app, args: str) -> None:
    path = args.strip().strip('"').strip("'")
    if path:
        app.attach_path(path)
    else:
        app.prompt_attach()


def _scan(app, args: str) -> None:
    path = args.strip().strip('"').strip("'")
    if not path:
        app.prompt_scan()
    else:
        app.run_scan(path)


def _history(app, args: str) -> None:
    app.open_history()


def _new(app, args: str) -> None:
    app.new_session()


def _clear(app, args: str) -> None:
    app.clear_transcript()


def _settings(app, args: str) -> None:
    app.open_settings()


def _sidebar(app, args: str) -> None:
    app.set_sidebar(args.strip())


def _copy(app, args: str) -> None:
    """``/copy`` last response · ``selection`` mouse-selected text · ``all`` transcript · anything else is copied as-is."""
    text = args.strip()
    key = text.lower()
    if key in ("", "last", "response", "reply"):
        app.copy_last_response()
    elif key in ("selection", "select", "selected"):
        app.copy_selection()
    elif key in ("all", "transcript", "chat", "everything"):
        app.copy_transcript()
    else:
        app.copy_text(args)


def _export(app, args: str) -> None:
    app.export_transcript(args.strip())


def _theme(app, args: str) -> None:
    name = args.strip()
    # Built-in TUI themes switch instantly; any other saved theme is persisted
    # through the shared backend theme service (and applies on the next launch).
    if name.lower() not in ("", "dark", "light"):
        app.run_backend_command(f"/theme set {name}")
        return
    app.set_theme_name(name)


def _schedule(app, args: str) -> None:
    app.run_backend_command(f"/schedule {args}".strip())


def _tasks(app, args: str) -> None:
    app.run_backend_command(f"/tasks {args}".strip())


def _voice(app, args: str) -> None:
    app.run_backend_command(f"/voice {args}".strip())


def _stt(app, args: str) -> None:
    app.run_backend_command(f"/stt {args}".strip())


def _mic(app, args: str) -> None:
    app.run_backend_command(f"/mic {args}".strip())


def _call(app, args: str) -> None:
    app.run_backend_command(f"/call {args}".strip())


def _computer(app, args: str) -> None:
    app.run_backend_command(f"/computer {args}".strip())


def _image(app, args: str) -> None:
    app.run_backend_command(f"/image {args}".strip())


def _code(app, args: str) -> None:
    app.run_backend_command(f"/code {args}".strip())


def _workflow(app, args: str) -> None:
    app.run_backend_command(f"/workflow {args}".strip())


def _workflows(app, args: str) -> None:
    app.run_backend_command(f"/workflows {args}".strip())


def _record(app, args: str) -> None:
    app.run_backend_command(f"/record {args}".strip())


def _macro(app, args: str) -> None:
    app.run_backend_command(f"/macro {args}".strip())


def _reports(app, args: str) -> None:
    app.run_backend_command(f"/reports {args}".strip())


def _notifications(app, args: str) -> None:
    app.run_backend_command(f"/notifications {args}".strip())


def _permissions(app, args: str) -> None:
    app.run_backend_command("/permissions")


def _plan(app, args: str) -> None:
    app.run_backend_command(f"/plan {args}".strip())


def _team(app, args: str) -> None:
    app.run_backend_command(f"/team {args}".strip())


def _compact(app, args: str) -> None:
    app.toggle_compact()


def _status(app, args: str) -> None:
    app.show_status()


def _doctor(app, args: str) -> None:
    app.run_backend_command("/doctor")


def _plugins(app, args: str) -> None:
    app.run_backend_command(f"/plugins {args}".strip())


def _help(app, args: str) -> None:
    app.show_help()


def _stop(app, args: str) -> None:
    app.stop_generation()


def _retry(app, args: str) -> None:
    app.regenerate()


def _exit(app, args: str) -> None:
    app.exit_loop()


def _run(app, args: str) -> None:
    app.run_shell(args.strip())


COMMANDS: tuple[Command, ...] = (
    Command("model", "Switch the active model (provider-aware)", _model, "[search]", ("m",), "AI"),
    Command("provider", "Manage AI providers — add, test, remove", _provider, "[add|test]", ("providers",), "AI"),
    Command("agent", "Switch the active LOOP agent", _agent, "[name]", ("agents",), "AI"),
    Command("loop", "Toggle the plan→act→verify work loop (re-checks until done)", _loop, "", ("work-loop", "verify"), "AI"),
    Command("schedule", "Create a scheduled task from plain English", _schedule, "<request>", (), "Actions"),
    Command("tasks", "List, pause, resume or run scheduled tasks", _tasks, "[list|pause|resume|run] <id>", (), "Actions"),
    Command("voice", "Voice: status, on/off, voices, say", _voice, "[status|on|off|voices|say]", (), "Actions"),
    Command("stt", "Transcribe an audio file (Gemini or ElevenLabs)", _stt, "<audio-file>", (), "Actions"),
    Command("mic", "Record from the microphone, transcribe it and optionally send it", _mic, "[seconds] [--send]", (), "Actions"),
    Command("call", "Start an outbound phone call (needs --yes)", _call, "<number> [:: message] --yes", (), "Actions"),
    Command("computer", "Local computer use: permissions, screenshots, windows, opening apps, browser runs", _computer, "[status|on|off|stop|screenshot|windows|open|plan|run]", (), "Actions"),
    Command("image", "Generate an image from a prompt", _image, "<prompt> [--ratio 16:9]", (), "Actions"),
    Command("code", "Coding agent: analyze, plan, diff, apply, run", _code, "analyze|plan|preview|apply|run", (), "Actions"),
    Command("workflow", "Run and inspect multi-agent workflows", _workflow, "[list|run|runs]", (), "Actions"),
    Command("workflows", "Workflow library with tags, history and runs", _workflows, "[list|show|run|runs]", (), "Actions"),
    Command("record", "Record computer interactions into a reusable workflow", _record, "[start|stop|save|list|replay]", (), "Actions"),
    Command("macro", "Run saved automation macros", _macro, "[list|run|show|create]", (), "Actions"),
    Command("plan", "Build and approve an editable execution plan", _plan, "<objective> [--approve] | approve <id>", (), "Actions"),
    Command("team", "Run a task with collaborating specialist agents", _team, "<objective>", (), "AI"),
    Command("reports", "View execution reports for tasks", _reports, "[list|show] <id>", (), "Actions"),
    Command("notifications", "View the notification centre", _notifications, "[list|unread|read|clear]", (), "Actions"),
    Command("permissions", "Show computer, filesystem and agent permissions", _permissions, "", (), "Settings"),
    Command("connectors", "Manage integrations — Drive, Gmail, GitHub, REST", _connectors, "", ("connector",), "Integrations"),
    Command("mcp", "Manage MCP servers and inspect their tools", _mcp, "[add]", (), "Integrations"),
    Command("attach", "Attach a local file (image, text, PDF…) to the next message", _attach, "[path]", (), "Workspace"),
    Command("run", "Run a terminal command in the workspace (same as !<command>)", _run, "<command>", ("shell",), "Workspace"),
    Command("scan", "Scan a file or folder for threats and vulnerabilities", _scan, "[path]", (), "Workspace"),
    Command("history", "Browse and resume previous sessions", _history, "", ("sessions",), "Session"),
    Command("new", "Start a new session", _new, "", ("reset",), "Session"),
    Command("clear", "Clear the transcript on screen", _clear, "", (), "Session"),
    Command("retry", "Regenerate the last response", _retry, "", ("regenerate",), "Session"),
    Command("stop", "Stop the current generation", _stop, "", (), "Session"),
    Command("sidebar", "Show, hide or toggle the session sidebar", _sidebar, "[on|off]", (), "Settings"),
    Command("copy", "Copy text: last response, mouse selection, whole transcript or given text", _copy, "[last|selection|all|text]", ("yank",), "Session"),
    Command("export", "Export the transcript to a Markdown file", _export, "[path]", ("save",), "Session"),
    Command("theme", "Switch between dark and light themes", _theme, "[dark|light]", (), "Settings"),
    Command("compact", "Toggle the compact layout", _compact, "", (), "Settings"),
    Command("settings", "Show and edit LOOP settings", _settings, "", ("config",), "Settings"),
    Command("status", "Show provider, connector, MCP and scan status", _status, "", (), "Settings"),
    Command("doctor", "Run local diagnostics (Python, DB, provider, MCP, workspace)", _doctor, "", ("diag",), "Settings"),
    Command("plugins", "List or validate Developer Plugin SDK manifests", _plugins, "[list|validate <path>]", (), "Integrations"),
    Command("help", "Show every command and keyboard shortcut", _help, "", ("?",), "Settings"),
    Command("exit", "Quit LOOP", _exit, "", ("quit", "q"), "Session"),
)

_BY_NAME: dict[str, Command] = {}
for _cmd in COMMANDS:
    _BY_NAME[_cmd.name] = _cmd
    for _alias in _cmd.aliases:
        _BY_NAME.setdefault(_alias, _cmd)


def lookup(name: str) -> Command | None:
    return _BY_NAME.get(name.strip().lstrip("/").lower())


def parse(text: str) -> tuple[Command | None, str]:
    """Split ``/model mistral`` into (Command, 'mistral')."""
    body = text.strip()[1:] if text.strip().startswith("/") else text.strip()
    if not body:
        return None, ""
    head, _, rest = body.partition(" ")
    return lookup(head), rest.strip()


def filter_commands(query: str) -> list[Command]:
    """Fuzzy-ish prefix/substring filter used by the live palette."""
    q = query.strip().lstrip("/").lower()
    if not q:
        return list(COMMANDS)
    starts: list[Command] = []
    contains: list[Command] = []
    for cmd in COMMANDS:
        haystack = " ".join((cmd.name, *cmd.aliases, cmd.description)).lower()
        if cmd.name.startswith(q) or any(a.startswith(q) for a in cmd.aliases):
            starts.append(cmd)
        elif q in haystack:
            contains.append(cmd)
    return starts + contains


def dispatch(app, text: str) -> bool:
    """Run a slash command. Returns True if the text was a known command."""
    cmd, args = parse(text)
    if cmd is None:
        return False
    cmd.handler(app, args)
    return True
