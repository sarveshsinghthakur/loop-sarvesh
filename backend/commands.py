"""Shared slash-command service used by both the CLI and the GUI.

Every slash command (`/model`, `/provider`, `/mcp`, `/memory`, …) executes here
against the shared service container, so the terminal and browser behave
identically and read/write the same persisted state.
"""
from __future__ import annotations

import asyncio
import json
import shlex
from pathlib import Path
from typing import Any

from backend.agents.engine import AGENT_PERSONAS
from backend.core.errors import LoopError
from backend.schemas import ProviderCreate, ProviderUpdate
from backend.services import memory_store
from backend.services.selection import resolve_selection, set_selection

COMMANDS: list[dict[str, str]] = [
    {"name": "model", "usage": "/model [model-id | provider/model-id]", "description": "Show or change the active AI model"},
    {"name": "provider", "usage": "/provider [name|id | add <name> <kind> <base_url> [model] [key] | test [name|id]]", "description": "Show or change the active AI provider"},
    {"name": "mcp", "usage": "/mcp [list | add <name> [--transport stdio|http|sse] [--command CMD] [--arg X] [--url URL] [--env K=V] [--header K=V] [--cwd DIR] [--disabled] | remove <name> | test <name> | tools <name>]", "description": "Manage MCP servers shared with the GUI"},
    {"name": "memory", "usage": "/memory [list | search <query> | store <key> <content> | edit <key> <content> | forget <key>]", "description": "List or manage cross-thread memory (secrets are blocked)"},
    {"name": "connectors", "usage": "/connectors", "description": "List connected services"},
    {"name": "mail", "usage": "/mail [account:<name>] [gmail query]", "description": "Show the newest mail from the connected Gmail or Composio account"},
    {"name": "status", "usage": "/status", "description": "Show LOOP status (provider, model, connectors, MCP, scans)"},
    {"name": "agents", "usage": "/agents [list | team]", "description": "List available agents and collaboration roles"},
    {"name": "history", "usage": "/history", "description": "List recent conversations"},
    {"name": "scan", "usage": "/scan <path>", "description": "Scan a file or directory"},
    {"name": "schedule", "usage": "/schedule [list | parse <text> | <natural language> [--confirm] | pause|resume|delete|run <id>]", "description": "Create and manage scheduled tasks from plain English"},
    {"name": "tasks", "usage": "/tasks [list | pause|resume|stop <id> | report <id> | run|delete|history <id>]", "description": "Manage scheduled tasks, operator task timelines and reports"},
    {"name": "voice", "usage": "/voice [status | on | off | voices | say <text> | test]", "description": "Configure and use ElevenLabs voice"},
    {"name": "stt", "usage": "/stt <audio-file>", "description": "Transcribe an audio file with the configured speech provider (Gemini or ElevenLabs)"},
    {"name": "mic", "usage": "/mic [seconds] [--send]", "description": "Record from the microphone, transcribe it, and optionally send the text to the agent"},
    {"name": "call", "usage": "/call <number> [:: first message] --yes", "description": "Start an outbound phone call through ElevenLabs (needs explicit --yes)"},
    {"name": "computer", "usage": "/computer [status | on [url] | off | stop | url <url> | app <name> | folder <path> | screenshots on|off | windows | screenshot | open <target> --approve | plan <text> | run <text> --approve | inspect | applications | profiles [list|create <name>|use <id>|show <id>|delete <id>]]", "description": "Local computer use: permissions, screenshots, windows, opening apps, browser runs and saved profiles"},
    {"name": "image", "usage": "/image <prompt> [--ratio 16:9] | history | config", "description": "Generate images with the configured image provider"},
    {"name": "code", "usage": "/code analyze <root> | plan <root> :: <instruction> | preview <plan> | apply <plan> | run <root> :: <cmd> | git <root>", "description": "Coding agent: analyze, plan, diff, apply and run"},
    {"name": "agent", "usage": "/agent [list | show <id> | create <name> | enable|disable <id>]", "description": "Manage specialized agents"},
    {"name": "workflow", "usage": "/workflow [list | show <id> | create <json> | delete <id> | run <id> [--approve] | runs [id] | resume <run>]", "description": "Run and manage multi-agent workflows"},
    {"name": "workflows", "usage": "/workflows [list | show <id> | run <id> [--approve] | runs]", "description": "Workflow library with tags, descriptions and execution history"},
    {"name": "record", "usage": "/record [start [name] | pause | resume | stop | save [name] | list | show <id> | replay <id> --approve | script <id> | instruction <id> | add <type> <target> [:: value]]", "description": "Record computer interactions and save them as a workflow"},
    {"name": "macro", "usage": "/macro [list | show <name|id> | create <json> | delete <name|id> | run <name|id> --approve [key=value ...]]", "description": "Run saved automation macros (validated schema, variables, loops, approvals)"},
    {"name": "theme", "usage": "/theme [list | set <id> | show <id> | export <id> | import <json>]", "description": "Switch or manage themes (shared with the GUI)"},
    {"name": "reports", "usage": "/reports [list | show <task-id>]", "description": "View execution reports for computer and automation tasks"},
    {"name": "notifications", "usage": "/notifications [list | unread | read [id] | clear]", "description": "View the notification centre (task and approval updates)"},
    {"name": "permissions", "usage": "/permissions", "description": "Show computer, filesystem and per-agent permission state"},
    {"name": "plan", "usage": "/plan <objective> [--approve] | /plan approve <task-id> | /plan show <task-id>", "description": "Build an editable execution plan with risks and approval steps"},
    {"name": "team", "usage": "/team <objective>", "description": "Run one task with the collaborating specialist agents"},
    {"name": "doctor", "usage": "/doctor", "description": "Run local diagnostics (Python, DB, provider, MCP, connectors, workspace)"},
    {"name": "plugins", "usage": "/plugins [list | validate <path/to/plugin.json>]", "description": "Inspect and validate Developer Plugin SDK manifests"},
    {"name": "skills", "usage": "/skills [list | show <id> | enable|disable <id> | create <name> :: <instructions> | delete <id> | export <id> | import <path>]", "description": "Manage agent skills (reusable instruction packs)"},
    {"name": "storage", "usage": "/storage [test <url> | set <url> [--copy] | local]", "description": "Show or change where LOOP saves data (local file or Neon PostgreSQL)"},
    {"name": "clear", "usage": "/clear", "description": "Clear the current conversation / chat context"},
    {"name": "help", "usage": "/help", "description": "Show available slash commands"},
]

COMMAND_NAMES = [c["name"] for c in COMMANDS]


def catalog() -> list[dict[str, str]]:
    return [dict(c) for c in COMMANDS]


def _active(svc) -> dict:
    return resolve_selection(svc.db, svc.providers)


def _result(
    command: str,
    output: str,
    *,
    ok: bool = True,
    svc=None,
    data: Any = None,
    clear: bool = False,
    refresh: list[str] | None = None,
    extra: dict | None = None,
) -> dict:
    out: dict[str, Any] = {
        "ok": ok,
        "command": command,
        "output": output.strip(),
        "data": data,
        "clear": clear,
        "refresh": refresh or [],
    }
    if svc is not None:
        out["active"] = _active(svc)
    if extra:
        out.update(extra)
    return out


def _tokenize(text: str) -> list[str]:
    try:
        return shlex.split(text, posix=True)
    except Exception:
        return text.split()


def _find_provider(providers: list, ref: str):
    needle = (ref or "").strip()
    lower = needle.lower()
    for p in providers:
        if p.id == needle:
            return p
    for p in providers:
        if (p.name or "").lower() == lower:
            return p
    for p in providers:
        if (p.kind or "").lower() == lower:
            return p
    for p in providers:
        if p.id.startswith(needle):
            return p
    return None


# ---------------------------------------------------------------------------
# /model
# ---------------------------------------------------------------------------
def _cmd_model(svc, rest: str) -> dict:
    providers = svc.providers.list_providers()
    enabled = [p for p in providers if getattr(p, "enabled", True)]
    active = _active(svc)

    if not rest:
        lines = []
        if active.get("configured"):
            lines.append(f"**Active provider:** {active['provider_name']} (`{active['provider_kind']}`)")
            lines.append(f"**Active model:** `{active.get('model') or 'auto'}`")
        else:
            lines.append("No AI provider configured.")
        if enabled:
            lines.append("")
            lines.append("**Available providers / models**")
            for p in enabled:
                marker = " **(active)**" if p.id == active.get("provider_id") else ""
                model = p.default_model or "auto"
                fb = f" · fallback `{p.fallback_model}`" if p.fallback_model else ""
                lines.append(f"- `{p.name}` ({p.kind}): `{model}`{fb}{marker}")
        lines.append("")
        lines.append("Usage: `/model <model-id>` or `/model <provider>/<model-id>`")
        return _result("model", "\n".join(lines), svc=svc)

    if rest.strip().lower() in ("list", "ls"):
        return _cmd_model(svc, "")

    raw = rest.strip()
    if "/" in raw:
        provider_ref, model_id = raw.split("/", 1)
        provider_ref, model_id = provider_ref.strip(), model_id.strip()
        if not model_id:
            return _result("model", "Usage: `/model <provider>/<model-id>`", ok=False, svc=svc)
        target = _find_provider(enabled, provider_ref)
        if not target:
            return _result("model", f"Provider `{provider_ref}` not found. Run `/provider` to list providers.", ok=False, svc=svc)
    else:
        model_id = raw
        if not model_id:
            return _result("model", "Usage: `/model <model-id>`", ok=False, svc=svc)
        target = next((p for p in enabled if p.id == active.get("provider_id")), None) or (enabled[0] if enabled else None)
        if not target:
            return _result("model", "No provider configured. Add one first (`/provider add ...` or the AI Models page).", ok=False, svc=svc)

    svc.providers.update_provider(target.id, ProviderUpdate(default_model=model_id))
    set_selection(svc.db, svc.providers, provider_id=target.id, model=model_id)
    return _result(
        "model",
        f"Model set to `{model_id}` (provider: `{target.name}`).",
        svc=svc,
        data={"provider_id": target.id, "model": model_id},
        refresh=["providers", "state"],
    )


# ---------------------------------------------------------------------------
# /provider
# ---------------------------------------------------------------------------
async def _cmd_provider(svc, rest: str) -> dict:
    providers = svc.providers.list_providers()
    active = _active(svc)
    tokens = _tokenize(rest) if rest else []

    if not tokens or tokens[0].lower() in ("list", "ls"):
        if not providers:
            return _result("provider", "No AI providers configured. Add one with `/provider add <name> <kind> <base_url> [model] [api_key]`.", svc=svc)
        lines = ["**AI Providers**"]
        for p in providers:
            marker = " · **active**" if p.id == active.get("provider_id") else ""
            enabled = "" if getattr(p, "enabled", True) else " · disabled"
            lines.append(
                f"- `{p.name}` ({p.kind}) · id `{p.id[:8]}` · model `{p.default_model or 'auto'}` "
                f"· status {p.last_status or 'unknown'}{marker}{enabled}"
            )
        lines.append("")
        lines.append("Usage: `/provider <name|id>` · `/provider add <name> <kind> <base_url> [model] [api_key]` · `/provider test [name|id]`")
        return _result("provider", "\n".join(lines), svc=svc)

    sub = tokens[0].lower()

    if sub == "add":
        args = tokens[1:]
        if len(args) < 3:
            return _result("provider", "Usage: `/provider add <name> <kind> <base_url> [model] [api_key]`", ok=False, svc=svc)
        name, kind, base_url = args[0], args[1], args[2]
        model = args[3] if len(args) > 3 else ""
        api_key = args[4] if len(args) > 4 else None
        try:
            created = svc.providers.create_provider(
                ProviderCreate(name=name, kind=kind, base_url=base_url, default_model=model, api_key=api_key)
            )
        except Exception as exc:  # noqa: BLE001
            return _result("provider", f"Could not add provider: {exc}", ok=False, svc=svc)
        return _result(
            "provider",
            f"Provider `{created.name}` added (id `{created.id[:8]}`, {created.kind}, model `{created.default_model or 'auto'}`).",
            svc=svc,
            data=created.model_dump(),
            refresh=["providers", "state"],
        )

    if sub == "test":
        ref = tokens[1] if len(tokens) > 1 else active.get("provider_id") or ""
        target = _find_provider(providers, ref) if ref else None
        if not target:
            return _result("provider", f"Provider `{ref}` not found." if ref else "No provider configured to test.", ok=False, svc=svc)
        try:
            res = await svc.providers.test_connection(target.id)
        except Exception as exc:  # noqa: BLE001
            return _result("provider", f"`{target.name}` test failed: {exc}", ok=False, svc=svc)
        if res.get("ok"):
            return _result("provider", f"`{target.name}` connected — {len(res.get('models') or [])} model(s) available.", svc=svc, data=res, refresh=["providers"])
        return _result("provider", f"`{target.name}` test failed: {res.get('error') or 'unknown error'}", ok=False, svc=svc, data=res, refresh=["providers"])

    if sub == "use" and len(tokens) > 1:
        ref = " ".join(tokens[1:])
    else:
        ref = " ".join(tokens)

    target = _find_provider(providers, ref)
    if not target:
        return _result("provider", f"Provider `{ref}` not found. Run `/provider` to list providers.", ok=False, svc=svc)
    if not getattr(target, "enabled", True):
        svc.providers.update_provider(target.id, ProviderUpdate(enabled=True))
    set_selection(svc.db, svc.providers, provider_id=target.id, model=target.default_model or "")
    return _result(
        "provider",
        f"Active provider set to `{target.name}` ({target.kind}) · model `{target.default_model or 'auto'}`.",
        svc=svc,
        data={"provider_id": target.id, "model": target.default_model or ""},
        refresh=["providers", "state"],
    )


# ---------------------------------------------------------------------------
# /mcp
# ---------------------------------------------------------------------------
def _parse_mcp_flags(tokens: list[str]) -> tuple[dict, str | None]:
    opts: dict[str, Any] = {"args": [], "env": {}, "headers": {}, "enabled": True}
    name = None
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t in ("--transport", "-t") and i + 1 < len(tokens):
            opts["transport"] = tokens[i + 1]; i += 2
        elif t in ("--command", "-c") and i + 1 < len(tokens):
            opts["command"] = tokens[i + 1]; i += 2
        elif t in ("--arg", "-a") and i + 1 < len(tokens):
            opts["args"].append(tokens[i + 1]); i += 2
        elif t == "--url" and i + 1 < len(tokens):
            opts["url"] = tokens[i + 1]; i += 2
        elif t == "--cwd" and i + 1 < len(tokens):
            opts["cwd"] = tokens[i + 1]; i += 2
        elif t in ("--env", "-e") and i + 1 < len(tokens):
            k, _, v = tokens[i + 1].partition("=")
            if k: opts["env"][k] = v
            i += 2
        elif t in ("--header", "-H") and i + 1 < len(tokens):
            k, _, v = tokens[i + 1].partition("=")
            if k: opts["headers"][k] = v
            i += 2
        elif t in ("--disabled", "--no-enable"):
            opts["enabled"] = False; i += 1
        elif t.startswith("-"):
            i += 1
        elif name is None:
            name = t; i += 1
        else:
            i += 1
    return opts, name


async def _cmd_mcp(svc, rest: str) -> dict:
    tokens = _tokenize(rest) if rest else []
    servers = svc.mcp.list_servers()
    sub = tokens[0].lower() if tokens else "list"

    if not tokens or sub in ("list", "ls", "status"):
        if not servers:
            lines = [
                "No MCP servers configured.",
                "Add one in **Connectors → MCP Servers** or with `/mcp add <name> --transport stdio --command <cmd> [--arg ...]`.",
            ]
            return _result("mcp", "\n".join(lines), svc=svc, data=[])
        lines = ["**MCP Servers**"]
        for s in servers:
            target = s.get("command") or s.get("url") or ""
            flag = "" if s.get("enabled", True) else " · disabled"
            lines.append(
                f"- `{s.get('name')}` · {s.get('transport')} · status {s.get('last_status') or 'unknown'}"
                f" · {s.get('tool_count', 0)} tools{flag} — `{target}`"
                + (f" ({s.get('last_error')})" if s.get("last_error") else "")
            )
        lines.append("")
        lines.append("Usage: `/mcp add <name> ...` · `/mcp test <name>` · `/mcp tools <name>` · `/mcp remove <name>`")
        return _result("mcp", "\n".join(lines), svc=svc, data=servers)

    if sub in ("add", "create"):
        opts, name = _parse_mcp_flags(tokens[1:])
        if not name:
            return _result("mcp", "Usage: `/mcp add <name> [--transport stdio|http|sse] [--command CMD] [--arg X] [--url URL] [--env K=V] [--header K=V] [--cwd DIR] [--disabled]`", ok=False, svc=svc)
        try:
            server = svc.mcp.add_server(
                name,
                opts.get("transport") or ("http" if opts.get("url") else "stdio"),
                command=opts.get("command", ""),
                args=opts.get("args") or [],
                env=opts.get("env") or {},
                cwd=opts.get("cwd", ""),
                url=opts.get("url", ""),
                headers=opts.get("headers") or {},
                enabled=opts.get("enabled", True),
            )
        except Exception as exc:  # noqa: BLE001
            return _result("mcp", f"Could not add MCP server: {exc}", ok=False, svc=svc)
        return _result(
            "mcp",
            f"MCP server `{server['name']}` added ({server['transport']}). Run `/mcp test {server['name']}` or use it directly from chat via the `mcp_list_tools` / `mcp_call_tool` tools.",
            svc=svc,
            data=server,
            refresh=["mcp"],
        )

    if sub in ("remove", "rm", "delete"):
        if len(tokens) < 2:
            return _result("mcp", "Usage: `/mcp remove <name|id>`", ok=False, svc=svc)
        ok = svc.mcp.remove_server(tokens[1])
        return _result("mcp", f"MCP server `{tokens[1]}` removed." if ok else f"MCP server `{tokens[1]}` not found.", ok=ok, svc=svc, refresh=["mcp"])

    if sub in ("enable", "disable"):
        if len(tokens) < 2:
            return _result("mcp", f"Usage: `/mcp {sub} <name>`", ok=False, svc=svc)
        srv = svc.mcp.get_server(tokens[1])
        if not srv:
            return _result("mcp", f"MCP server `{tokens[1]}` not found.", ok=False, svc=svc)
        svc.mcp.update_server(srv["id"], enabled=(sub == "enable"))
        return _result("mcp", f"MCP server `{srv['name']}` {'enabled' if sub == 'enable' else 'disabled'}.", svc=svc, refresh=["mcp"])

    if sub in ("test", "ping"):
        if len(tokens) < 2:
            return _result("mcp", "Usage: `/mcp test <name>`", ok=False, svc=svc)
        srv = svc.mcp.get_server(tokens[1])
        if not srv:
            return _result("mcp", f"MCP server `{tokens[1]}` not found.", ok=False, svc=svc)
        res = await svc.mcp.test_server(srv["id"])
        if res.get("ok"):
            tools = res.get("tools") or []
            names = ", ".join(f"`{t['name']}`" for t in tools[:20]) or "(none)"
            return _result("mcp", f"`{srv['name']}` connected — {len(tools)} tool(s): {names}", svc=svc, data=res, refresh=["mcp"])
        return _result("mcp", f"`{srv['name']}` failed: {res.get('error') or 'unknown error'}", ok=False, svc=svc, data=res, refresh=["mcp"])

    if sub == "tools":
        if len(tokens) < 2:
            return _result("mcp", "Usage: `/mcp tools <name>`", ok=False, svc=svc)
        srv = svc.mcp.get_server(tokens[1])
        if not srv:
            return _result("mcp", f"MCP server `{tokens[1]}` not found.", ok=False, svc=svc)
        try:
            tools = await svc.mcp.list_tools(srv["id"])
        except Exception as exc:  # noqa: BLE001
            return _result("mcp", f"`{srv['name']}`: {exc}", ok=False, svc=svc, refresh=["mcp"])
        lines = [f"**{srv['name']} tools ({len(tools)})**"]
        for t in tools:
            lines.append(f"- `{t['name']}` — {t.get('description') or 'no description'}")
        return _result("mcp", "\n".join(lines), svc=svc, data=tools, refresh=["mcp"])

    return _result("mcp", f"Unknown /mcp subcommand `{sub}`. Try `/mcp list`.", ok=False, svc=svc)


# ---------------------------------------------------------------------------
# /memory
# ---------------------------------------------------------------------------
def _cmd_memory(svc, rest: str, conversation_id: str | None) -> dict:
    raw = (rest or "").strip()
    tokens = _tokenize(raw) if raw else []
    sub = tokens[0].lower() if tokens else "list"

    if not tokens or sub in ("list", "ls"):
        items = memory_store.list_items(svc.db, limit=100)
        if not items:
            return _result("memory", "No memories stored yet. Facts shared in chat (or `/memory store <key> <content>`) appear here and are recalled in every conversation.", svc=svc, data=items)
        lines = [f"**Memory ({len(items)})** — shared across every conversation"]
        for it in items[:50]:
            thread = f" · thread `{it['source_thread'][:8]}`" if it.get("source_thread") else ""
            lines.append(f"- `{it['key']}`: {it['content'][:240]}{thread}")
        lines.append("")
        lines.append("Usage: `/memory store <key> <content>` · `/memory search <query>` · `/memory forget <key>`")
        return _result("memory", "\n".join(lines), svc=svc, data=items)

    if sub in ("search", "find"):
        query = raw[len(tokens[0]):].strip()
        items = memory_store.search(svc.db, query, limit=20)
        if not items:
            return _result("memory", f"No memories matched `{query}`.", ok=False, svc=svc, data=[])
        lines = [f"**Memory search** — `{query}` ({len(items)})"]
        for it in items:
            lines.append(f"- `{it['key']}`: {it['content'][:300]}")
        return _result("memory", "\n".join(lines), svc=svc, data=items)

    if sub in ("store", "save", "add", "remember", "edit", "update"):
        from backend.agents.engine import looks_like_secret

        remainder = raw[len(tokens[0]):].strip()
        if not remainder:
            return _result("memory", f"Usage: `/memory {sub} <key> <content>`", ok=False, svc=svc)
        if sub in ("edit", "update"):
            if len(tokens) < 3:
                return _result("memory", "Usage: `/memory edit <key> <new content>`", ok=False, svc=svc)
            key = tokens[1]
            content = remainder[len(key):].strip()
            existing = memory_store.search(svc.db, key, limit=10)
            if not any(it.get("key", "").lower() == key.lower() for it in existing):
                return _result("memory", f"No memory named `{key}` to edit.", ok=False, svc=svc)
        elif len(tokens) >= 3:
            key = tokens[1]
            content = remainder[len(key):].strip()
        else:
            content = remainder
            key = "note:" + "-".join(content.lower().split()[:4])[:40]
        if looks_like_secret(key) or looks_like_secret(content):
            return _result("memory", "Refusing to store secrets, API keys, or passwords in long-term memory.", ok=False, svc=svc)
        try:
            item = memory_store.store(
                svc.db, key, content,
                tags=["from-command"] + (["edited"] if sub in ("edit", "update") else []),
                source_thread=conversation_id,
                source="user",
            )
        except ValueError as exc:
            return _result("memory", str(exc), ok=False, svc=svc)
        verb = "Updated" if sub in ("edit", "update") else "Remembered"
        return _result("memory", f"{verb} `{item['key']}`: {item['content'][:200]}", svc=svc, data=item, refresh=["memory"])

    if sub in ("forget", "delete", "remove", "rm"):
        if len(tokens) < 2:
            return _result("memory", "Usage: `/memory forget <key>`", ok=False, svc=svc)
        ref = " ".join(tokens[1:])
        ok = memory_store.delete(svc.db, ref)
        return _result("memory", f"Forgot `{ref}`." if ok else f"No memory named `{ref}`.", ok=ok, svc=svc, refresh=["memory"])

    return _result("memory", f"Unknown /memory subcommand `{sub}`. Try `/memory list`.", ok=False, svc=svc)


# ---------------------------------------------------------------------------
# plain commands
# ---------------------------------------------------------------------------
def _cmd_connectors(svc) -> dict:
    cm = svc.connectors
    specs = cm.list_specs()
    accounts = cm.list_accounts()
    lines = ["**Connectors**"]
    for s in specs:
        n = sum(1 for a in accounts if a.get("connector_id") == s["id"])
        lines.append(f"- `{s['id']}` — {s['name']} · {s['auth_type']} · {n} account(s)")
    mcp_servers = svc.mcp.list_servers()
    lines.append("")
    lines.append(f"**MCP servers:** {len(mcp_servers)} configured")
    if accounts:
        lines.append("")
        lines.append("**Accounts**")
        for a in accounts:
            lines.append(f"- `{a['name']}` ({a['connector_id']}) · {a['status']}")
    return _result("connectors", "\n".join(lines), svc=svc, data={"specs": specs, "accounts": accounts, "mcp": mcp_servers})


async def _cmd_mail(svc, rest: str) -> dict:
    account = ""
    words: list[str] = []
    for word in (rest or "").split():
        if word.lower().startswith("account:"):
            account = word.split(":", 1)[1].strip()
            continue
        words.append(word)
    query = " ".join(words).strip()
    try:
        data = await svc.email.latest(query=query, max_results=5, account=account)
    except Exception as exc:  # noqa: BLE001 - report the real reason to the CLI user
        return _result("mail", f"Could not read mail: {exc}", ok=False, svc=svc)
    messages = data.get("messages") or []
    label = data.get("account") or data.get("source") or ""
    lines = ["**Latest mail**" + (f" · `{query}`" if query else "") + (f" · `{label}`" if label else "")]
    if data.get("note"):
        lines.append(f"_{data['note']}_")
    if messages:
        for m in messages:
            lines.append(
                f"- **{m.get('subject') or '(no subject)'}** — {m.get('from') or 'unknown sender'} · {m.get('date') or ''}"
            )
            snippet = (m.get("snippet") or m.get("body") or "").strip().replace("\n", " ")
            if snippet:
                lines.append(f"  {snippet[:180]}")
    else:
        text = json.dumps(data.get("result") or data, ensure_ascii=False)[:1200]
        lines.append(f"- Source: `{data.get('source')}`")
        lines.append(f"- Result: {text}")
    return _result("mail", "\n".join(lines), svc=svc, data=data)


def _cmd_status(svc) -> dict:
    active = _active(svc)
    providers = svc.providers.list_providers()
    accounts = svc.connectors.list_accounts()
    dash = svc.scanner.dashboard()
    mcp_servers = svc.mcp.list_servers()
    memories = memory_store.list_items(svc.db, limit=500)
    lines = ["**LOOP Status**"]
    if active.get("configured"):
        provider = next((p for p in providers if p.id == active["provider_id"]), None)
        lines.append(f"- **Provider:** {active['provider_name']} ({active['provider_kind']})")
        lines.append(f"- **Model:** {active.get('model') or 'auto'}")
        lines.append(f"- **Status:** {provider.last_status or 'unknown' if provider else 'unknown'}")
    else:
        lines.append("- **Provider:** none configured")
    lines.append(f"- **Providers:** {len(providers)} configured, {sum(1 for p in providers if p.last_status == 'ok')} connected")
    lines.append(f"- **Connectors:** {len(accounts)} account(s)")
    lines.append(f"- **MCP servers:** {len(mcp_servers)} ({sum(1 for s in mcp_servers if s.get('enabled', True))} enabled)")
    lines.append(f"- **Memory:** {len(memories)} item(s)")
    lines.append(f"- **Scans:** {dash['total_scans']} total, {dash['total_files_scanned']} files scanned")
    lines.append(f"- **Findings:** {dash['confirmed_detections']} confirmed, {dash['suspicious_files']} suspicious")
    lines.append(f"- **Quarantined:** {dash['files_quarantined']} · **Remediated:** {dash['files_remediated']}")
    return _result("status", "\n".join(lines), svc=svc, data={
        "provider": active, "providers": len(providers), "connectors": len(accounts),
        "mcp_servers": len(mcp_servers), "memories": len(memories), "dashboard": dash,
    })


def _cmd_agents(svc=None, rest: str = "") -> dict:
    sub = (rest or "").strip().lower()
    if sub in ("team", "roles") and svc is not None:
        roles = svc.operator.team.roles()
        lines = ["**Collaborating agents**", ""]
        for r in roles:
            lines.append(f"- `{r['role']}` → agent `{r['agent']}` · model {r['model']} · {r['purpose']}")
        lines += ["", "Run one task with the team: `/team <objective>` (or POST /api/operator/team/run)."]
        return _result("agents", "\n".join(lines), svc=svc, data=roles)
    lines = ["**Agents**"]
    for name, desc in AGENT_PERSONAS.items():
        lines.append(f"- `{name}` — {desc}")
    if svc is not None:
        lines.append("")
        lines.append("Use `/agents team` to see the multi-agent collaboration roles.")
    return _result("agents", "\n".join(lines), svc=svc, data=[{"id": k, "description": v} for k, v in AGENT_PERSONAS.items()])


def _cmd_history(svc) -> dict:
    from sqlalchemy import select

    from backend.database.models import Conversation

    with svc.db.session() as s:
        rows = s.execute(select(Conversation).order_by(Conversation.updated_at.desc()).limit(20)).scalars().all()
    if not rows:
        return _result("history", "No previous conversations.", svc=svc, data=[])
    lines = ["**Recent conversations**"]
    for r in rows:
        lines.append(f"- `{r.id[:8]}` · {r.title[:50]} · {r.agent} · {r.model or 'auto'} · {r.id}")
    return _result("history", "\n".join(lines), svc=svc, data=[{"id": r.id, "title": r.title, "agent": r.agent, "model": r.model} for r in rows])


def _cmd_scan(svc, rest: str) -> dict:
    path = (rest or "").strip().strip('"').strip("'")
    if not path:
        return _result("scan", "Usage: `/scan <path>`", ok=False, svc=svc)
    try:
        scan_id = svc.scanner.create_scan(path, recursive=True)
        stats = svc.scanner.scan_path(path, recursive=True, scan_id=scan_id)
        scan = svc.scanner.get_scan(scan_id)
        findings = scan.get("findings", []) if scan else []
    except Exception as exc:  # noqa: BLE001
        return _result("scan", f"Scan error: {exc}", ok=False, svc=svc)
    lines = [
        f"**Scan complete** — `{path}`",
        f"- Files scanned: {stats.get('scanned', 0)}",
        f"- Findings: {stats.get('findings', 0)}",
        f"- Duration: {stats.get('duration_s', 0)}s",
    ]
    for sev, n in (stats.get("by_severity") or {}).items():
        if n:
            lines.append(f"  - {sev}: {n}")
    if findings:
        lines.append("")
        lines.append("**Top findings**")
        for f in findings[:12]:
            name = str(f.get("file_name") or f.get("file_path") or "").split("\\")[-1].split("/")[-1]
            lines.append(
                f"- [{f.get('severity', 'Low')}] {name} · {f.get('scanner', '')} · "
                f"{f.get('threat_category', '')} — {str(f.get('evidence', ''))[:100]}"
            )
        if len(findings) > 12:
            lines.append(f"- …and {len(findings) - 12} more")
    else:
        lines.append("")
        lines.append("No findings.")
    return _result("scan", "\n".join(lines), svc=svc, data={"scan_id": scan_id, "stats": stats}, refresh=["security", "tasks"])


def _match(items: list[dict], ref: str):
    ref = (ref or "").strip()
    if not ref:
        return None
    return next((i for i in items if i.get("id") == ref), None) or next(
        (i for i in items if str(i.get("id", "")).startswith(ref)), None
    )


def _cmd_schedule(svc, rest: str) -> dict:
    raw = (rest or "").strip()
    if not raw or raw.lower() in ("list", "ls"):
        tasks = svc.schedules.list()
        if not tasks:
            return _result("schedule", "No scheduled tasks. Try `/schedule remind me to check my email every morning at 9`.", svc=svc, data=[])
        lines = ["**Scheduled tasks**"]
        for t in tasks:
            state = "paused" if t["paused"] else "enabled" if t["enabled"] else "disabled"
            lines.append(f"- `{t['id'][:8]}` · {t['name']} · {t['when']} · {t['kind']} · {state} · next {t['next_run'] or '—'}")
        return _result("schedule", "\n".join(lines), svc=svc, data=tasks)

    tokens = _tokenize(raw)
    lower = tokens[0].lower() if tokens else ""
    confirmed = "--confirm" in [t.lower() for t in tokens]
    timezone_name = "UTC"
    for i, token in enumerate(tokens):
        if token == "--tz" and i + 1 < len(tokens):
            timezone_name = tokens[i + 1]

    if lower == "parse":
        text = raw[len(tokens[0]):].strip()
        return _result("schedule", json.dumps(svc.schedules.parse(text, timezone_name), indent=2), svc=svc)

    if lower in ("pause", "resume", "delete", "rm", "run") and len(tokens) >= 2:
        task = _match(svc.schedules.list(), tokens[1])
        if not task:
            return _result("schedule", f"No scheduled task matches `{tokens[1]}`.", ok=False, svc=svc)
        try:
            if lower == "pause":
                svc.schedules.pause(task["id"])
                return _result("schedule", f"Paused `{task['name']}`.", svc=svc)
            if lower == "resume":
                svc.schedules.resume(task["id"])
                return _result("schedule", f"Resumed `{task['name']}`.", svc=svc)
            if lower in ("delete", "rm"):
                svc.schedules.delete(task["id"])
                return _result("schedule", f"Deleted `{task['name']}`.", svc=svc)
            result = asyncio.run(svc.schedules.run_now(task["id"]))
            return _result("schedule", f"Ran `{task['name']}`: {'ok' if result.get('ok') else result.get('error')}", ok=bool(result.get("ok")), svc=svc, data=result)
        except Exception as exc:  # noqa: BLE001
            return _result("schedule", f"{lower} failed: {exc}", ok=False, svc=svc)

    text = raw
    for flag in ("--confirm", "--tz"):
        text = text.replace(flag, " ").strip()
    if timezone_name != "UTC":
        text = text.replace(timezone_name, "").strip()
    result = svc.schedules.create(text, timezone_name=timezone_name, confirm=confirmed)
    if not result.get("created"):
        preview = result.get("preview") or {}
        lines = [
            "**I need one confirmation before I schedule this.**",
            f"- {result.get('reason')}",
            f"- Understood: {preview.get('when_text')}",
            f"- Action: {preview.get('name')} ({preview.get('kind')})",
            "",
            f"Run `/schedule {text} --confirm` to save it.",
        ]
        return _result("schedule", "\n".join(lines), ok=False, svc=svc, data=result)
    task = result["task"]
    note = " It is disabled until you approve it." if task.get("requires_approval") else ""
    return _result("schedule", f"Scheduled `{task['name']}` — {task['when']} ({task['timezone']}).{note}", svc=svc, data=task, refresh=["schedule"])


def _cmd_tasks(svc, rest: str) -> dict:
    raw = (rest or "").strip()
    tokens = _tokenize(raw)
    if not raw or raw.lower() == "list":
        tasks = svc.schedules.list()
        operator_tasks = svc.operator.tasks.list(limit=25)
        lines: list[str] = []
        if tasks:
            lines.append("**Scheduled tasks**")
            for t in tasks:
                lines.append(f"- `{t['id'][:8]}` · {t['name']} · {t['when']} · {t['last_status'] or 'new'}")
        if operator_tasks:
            if lines:
                lines.append("")
            lines.append("**Operator tasks**")
            for t in operator_tasks:
                lines.append(f"- `{t['id'][:8]}` · {t['name'][:60]} · {t['status']} · step {t['current_step']}/{t['step_total']} · retries {t['retries']}")
        if not lines:
            return _result("tasks", "No tasks yet. Create one with `/plan <objective>` or run a macro.", svc=svc, data=[])
        lines += ["", "Pause/resume/stop an operator task: `/tasks pause|resume|stop <id>` · report: `/tasks report <id>`."]
        return _result("tasks", "\n".join(lines), svc=svc, data=tasks, extra={"operator_tasks": operator_tasks})
    sub = tokens[0].lower()
    if sub == "history":
        task = _match(svc.schedules.list(), tokens[1]) if len(tokens) > 1 else None
        runs = svc.schedules.history(task["id"] if task else None)
        if not runs:
            return _result("tasks", "No scheduled runs recorded yet.", svc=svc, data=[])
        lines = ["**Schedule run history**"]
        for r in runs[:25]:
            lines.append(f"- {r['started_at']} · {r['status']} · attempt {r['attempt']} · {r['output'][:160] or r['error'][:160]}")
        return _result("tasks", "\n".join(lines), svc=svc, data=runs)
    if sub == "report":
        if len(tokens) < 2:
            return _result("tasks", "Usage: `/tasks report <task-id>`", ok=False, svc=svc)
        try:
            report = svc.operator.tasks.report(tokens[1])
        except Exception as exc:  # noqa: BLE001
            return _result("tasks", f"Report failed: {exc}", ok=False, svc=svc)
        return _result("tasks", report["markdown"], svc=svc, data=report)
    if sub in ("pause", "resume", "stop") and len(tokens) > 1:
        operator_tasks = svc.operator.tasks.list(limit=200)
        match = next((t for t in operator_tasks if t["id"] == tokens[1] or t["id"].startswith(tokens[1])), None)
        if match:
            try:
                action = {"pause": svc.operator.tasks.pause, "resume": svc.operator.tasks.resume, "stop": svc.operator.tasks.stop}[sub]
                updated = action(match["id"])
                return _result("tasks", f"Task `{match['id'][:8]}` is now {updated['status']}.", svc=svc, data=updated)
            except Exception as exc:  # noqa: BLE001
                return _result("tasks", f"Task {sub} failed: {exc}", ok=False, svc=svc)
        if sub in ("pause", "resume"):
            return _cmd_schedule(svc, f"{sub} {tokens[1]}")
    if sub in ("delete", "run") and len(tokens) > 1:
        return _cmd_schedule(svc, f"{sub} {tokens[1]}")
    return _result("tasks", "Usage: `/tasks [list | pause|resume|stop <id> | report <id> | delete|run|history <id>]`", ok=False, svc=svc)


async def _cmd_voice(svc, rest: str) -> dict:
    raw = (rest or "").strip()
    sub = raw.split()[0].lower() if raw else "status"
    if sub in ("on", "off"):
        cfg = svc.voice.update_config({"enabled": sub == "on"})
        return _result("voice", f"Voice mode is {'on' if cfg['enabled'] else 'off'}.", svc=svc, data=cfg, refresh=["voice"])
    if sub == "voices":
        try:
            voices = await svc.voice.voices()
        except Exception as exc:  # noqa: BLE001
            return _result("voice", f"Could not list voices: {exc}", ok=False, svc=svc)
        lines = ["**ElevenLabs voices**"] + [f"- `{v['voice_id']}` — {v['name']} ({v.get('category')})" for v in voices]
        return _result("voice", "\n".join(lines), svc=svc, data=voices)
    if sub == "test":
        return _result("voice", str(await svc.voice.test()), svc=svc)
    if sub == "say":
        text = raw[3:].strip()
        if not text:
            return _result("voice", "Usage: `/voice say <text>`", ok=False, svc=svc)
        try:
            result = await svc.voice.synthesize(text)
        except Exception as exc:  # noqa: BLE001
            return _result("voice", f"Speech failed: {exc}", ok=False, svc=svc)
        return _result("voice", f"Audio saved to `{result.get('file')}` (see the GUI Voice page).", svc=svc, data={"file": result.get("file")})
    cfg = svc.voice.get_config()
    provider = cfg.get("provider", "gemini")
    label = "Google Gemini" if provider == "gemini" else "ElevenLabs"
    lines = [
        f"**Voice ({label})**",
        f"- Mode: {'on' if cfg['enabled'] else 'off'}",
        f"- API key: {'set' if cfg['has_key'] else 'not set'}",
        f"- Voice: {cfg['voice_name']} (`{cfg['voice_id']}`)",
        f"- TTS model: {cfg['model_id']} · STT model: {cfg['stt_model']}",
        "",
        "Set the API key in GUI → Voice, or switch provider there. Use `/voice on`, `/voice voices`, `/voice say <text>`.",
    ]
    return _result("voice", "\n".join(lines), svc=svc, data=cfg)


async def _cmd_image(svc, rest: str) -> dict:
    raw = (rest or "").strip()
    sub = raw.split()[0].lower() if raw else ""
    if not raw or sub in ("help", "config"):
        cfg = svc.images.get_config()
        return _result("image", f"**Image provider:** {cfg['provider']} · model `{cfg['model']}` · key {'set' if cfg['has_key'] else 'not set'}\n\nUsage: `/image <prompt> [--ratio 16:9]` or `/image history`.", svc=svc, data=cfg)
    if sub == "history":
        items = svc.images.history(20)
        lines = ["**Recent images**"] + [f"- `{i['id'][:8]}` · {i['prompt'][:80]} · {i['aspect_ratio']} · {i['status']}" for i in items]
        return _result("image", "\n".join(lines) if items else "No images generated yet.", svc=svc, data=items)
    ratio = "1:1"
    tokens = raw.split()
    if "--ratio" in tokens:
        idx = tokens.index("--ratio")
        if idx + 1 < len(tokens):
            ratio = tokens[idx + 1]
        tokens = tokens[:idx] + tokens[idx + 2:]
    prompt = " ".join(tokens)
    if not prompt:
        return _result("image", "Usage: `/image <prompt>`", ok=False, svc=svc)
    try:
        result = await svc.images.generate(prompt, ratio=ratio)
    except Exception as exc:  # noqa: BLE001
        return _result("image", f"Image generation failed: {exc}", ok=False, svc=svc)
    first = (result.get("images") or [{}])[0]
    return _result("image", f"Generated image `{first.get('image_path')}` ({ratio}). Open GUI → Images to preview and export.", svc=svc, data=result, refresh=["images"])


async def _cmd_code(svc, rest: str) -> dict:
    raw = (rest or "").strip()
    tokens = raw.split()
    if not raw:
        return _result("code", "Usage: `/code analyze <root>` · `/code plan <root> :: <instruction>` · `/code apply <plan_id>`", ok=False, svc=svc)
    sub = tokens[0].lower()
    try:
        if sub == "analyze":
            info = svc.coding.analyze(raw[len(tokens[0]):].strip())
            lines = [f"**{info['root']}**", f"- Files: {info['file_count']} · folders: {info['dir_count']} · size: {info['total_bytes']} bytes", f"- Languages: {info['languages']}", f"- Manifests: {info['manifests']}"]
            return _result("code", "\n".join(lines), svc=svc, data=info)
        if sub == "plan":
            remainder = raw[len(tokens[0]):].strip()
            if "::" not in remainder:
                return _result("code", "Usage: `/code plan <root> :: <instruction>`", ok=False, svc=svc)
            root, instruction = [p.strip() for p in remainder.split("::", 1)]
            plan = await svc.coding.plan(instruction, root)
            lines = [f"**Plan `{plan['id'][:8]}`** — {plan.get('summary', '')}", ""]
            for f in plan.get("files", []):
                lines.append(f"- {f['action']}: `{f['path']}`")
            lines += [""]
            for cmd in plan.get("commands", []):
                lines.append(f"- command: `{cmd}`")
            lines.append(f"\nPreview: `/code preview {plan['id'][:8]}` · Apply: `/code apply {plan['id'][:8]}` (needs `--approve`).")
            return _result("code", "\n".join(lines), svc=svc, data=plan)
        if sub == "preview":
            plan_id = svc.coding.get_plan(tokens[1]) if len(tokens) > 1 else None
            if not plan_id:
                return _result("code", "Plan not found. Create one with `/code plan`.", ok=False, svc=svc)
            preview = svc.coding.preview(tokens[1])
            lines = [f"**Preview of `{tokens[1][:8]}`**"]
            for p in preview:
                lines.append(f"\n`{p['path']}` ({p['action']})\n```diff\n{p['diff'][:2000]}\n```")
            return _result("code", "\n".join(lines), svc=svc, data=preview)
        if sub == "apply":
            if len(tokens) < 2:
                return _result("code", "Usage: `/code apply <plan_id> --approve`", ok=False, svc=svc)
            approved = "--approve" in raw
            plan = svc.coding.get_plan(tokens[1])
            if not plan:
                return _result("code", "Plan not found. Create one with `/code plan`.", ok=False, svc=svc)
            result = await svc.coding.apply(plan["id"], approved=approved)
            return _result("code", f"Applied {len([f for f in result['files'] if f.get('ok')])} file(s). Backup: `{result.get('backup_dir')}`", svc=svc, data=result)
        if sub == "run":
            remainder = raw[len(tokens[0]):].strip()
            if "::" not in remainder:
                return _result("code", "Usage: `/code run <root> :: <command> --approve`", ok=False, svc=svc)
            root, command = [p.strip() for p in remainder.split("::", 1)]
            result = svc.coding.run(root, command, approved="--approve" in raw)
            return _result("code", f"exit {result.get('exit_code')}\n```\n{(result.get('stdout') or result.get('error') or '')[-4000:]}\n```", ok=bool(result.get("ok")), svc=svc, data=result)
        if sub == "git":
            return _result("code", json.dumps(svc.coding.git(raw[len(tokens[0]):].strip()), indent=2)[:8000], svc=svc)
    except Exception as exc:  # noqa: BLE001
        return _result("code", f"code failed: {exc}", ok=False, svc=svc)
    return _result("code", f"Unknown /code subcommand `{sub}`.", ok=False, svc=svc)


def _cmd_agent(svc, rest: str) -> dict:
    raw = (rest or "").strip()
    tokens = _tokenize(raw)
    if not raw or raw.lower() == "list":
        agents = svc.agent_manager.list()
        lines = ["**Agents**"]
        for a in agents:
            lines.append(f"- `{a['id']}` · {a['name']} · {'on' if a['enabled'] else 'off'} · {a['description'][:100]}")
        return _result("agent", "\n".join(lines), svc=svc, data=agents)
    sub = tokens[0].lower()
    if sub == "show" and len(tokens) > 1:
        agent = svc.agent_manager.get(tokens[1])
        if not agent:
            return _result("agent", f"No agent `{tokens[1]}`.", ok=False, svc=svc)
        return _result("agent", json.dumps(agent, indent=2), svc=svc, data=agent)
    if sub in ("enable", "disable") and len(tokens) > 1:
        try:
            agent = svc.agent_manager.set_enabled(tokens[1], sub == "enable")
        except ValueError as exc:
            return _result("agent", str(exc), ok=False, svc=svc)
        return _result("agent", f"`{agent['id']}` is now {'enabled' if agent['enabled'] else 'disabled'}.", svc=svc)
    if sub == "create" and len(tokens) > 1:
        name = raw[len(tokens[0]):].strip()
        agent = svc.agent_manager.create(name=name, description="Custom agent", instructions=f"You are {name}.")
        return _result("agent", f"Created agent `{agent['id']}`. Edit its instructions in GUI → Agents.", svc=svc, data=agent)
    return _result("agent", "Usage: `/agent [list | show <id> | create <name> | enable|disable <id>]`", ok=False, svc=svc)


def _cmd_workflow(svc, rest: str) -> dict:
    raw = (rest or "").strip()
    tokens = raw.split()
    if not raw or raw.lower() == "list":
        flows = svc.workflows.list()
        lines = ["**Workflows**"] + [f"- `{f['id'][:8]}` · {f['name']} · {len(f['steps'])} step(s) · trigger {f['trigger'].get('type', 'manual')}" for f in flows]
        return _result("workflow", "\n".join(lines) if flows else "No workflows yet. Create one in GUI → Workflows.", svc=svc, data=flows)
    sub = tokens[0].lower()
    try:
        if sub == "create":
            payload = raw[len(tokens[0]):].strip()
            if not payload:
                return _result("workflow", "Usage: `/workflow create <json>` with name, trigger and steps.", ok=False, svc=svc)
            data = json.loads(payload)
            flow = svc.workflows.create(
                name=data.get("name", "Untitled workflow"),
                description=data.get("description", ""),
                trigger=data.get("trigger"), steps=data.get("steps") or [],
                enabled=bool(data.get("enabled", True)),
            )
            return _result("workflow", f"Created workflow `{flow['id'][:8]}` ({flow['name']}).", svc=svc, data=flow)
        if sub == "delete" and len(tokens) > 1:
            flow = _match(svc.workflows.list(), tokens[1])
            if not flow:
                return _result("workflow", "Workflow not found.", ok=False, svc=svc)
            svc.workflows.delete(flow["id"])
            return _result("workflow", f"Deleted workflow `{flow['name']}`.", svc=svc)
        if sub == "show" and len(tokens) > 1:
            flow = _match(svc.workflows.list(), tokens[1])
            if not flow:
                return _result("workflow", "Workflow not found.", ok=False, svc=svc)
            return _result("workflow", json.dumps(flow, indent=2)[:8000], svc=svc, data=flow)
        if sub == "run" and len(tokens) > 1:
            flow = _match(svc.workflows.list(), tokens[1])
            if not flow:
                return _result("workflow", "Workflow not found.", ok=False, svc=svc)
            run = svc.workflows.run(flow["id"], "cli", "--approve" in raw)
            return _result("workflow", f"Run `{run['id'][:8]}`: {run['status']}.", svc=svc, data=run)
        if sub == "runs":
            runs = svc.workflows.runs(tokens[1] if len(tokens) > 1 else None)
            lines = [f"- {r['started_at']} · {r['status']} · {len(r['log'])} step(s)" for r in runs]
            return _result("workflow", "\n".join(lines) or "No workflow runs yet.", svc=svc, data=runs)
        if sub == "resume" and len(tokens) > 1:
            run = svc.workflows.resume(tokens[1], True)
            return _result("workflow", f"Resumed: {run['status']}.", svc=svc, data=run)
    except Exception as exc:  # noqa: BLE001
        return _result("workflow", f"workflow failed: {exc}", ok=False, svc=svc)
    return _result("workflow", "Usage: `/workflow [list | show <id> | run <id> [--approve] | runs [id] | resume <run>]`", ok=False, svc=svc)


def _cmd_workflows(svc, rest: str) -> dict:
    raw = (rest or "").strip()
    tokens = raw.split()
    if not raw or raw.lower() == "list" or tokens[0].lower() not in ("run", "show", "runs"):
        flows = svc.workflows.list()
        lines = ["**Workflow library**", ""]
        for f in flows:
            tags = ", ".join((f.get("trigger") or {}).get("tags") or [])
            runs = svc.workflows.runs(f["id"], limit=1)
            last = f" · last run {runs[0]['status']}" if runs else ""
            lines.append(f"- `{f['id'][:8]}` · {f['name']} · {len(f['steps'])} step(s){' · ' + tags if tags else ''}{last}")
        lines += ["", "Run: `/workflows run <id> --approve` · details: `/workflows show <id>`."]
        return _result("workflows", "\n".join(lines) if flows else "No saved workflows yet. Record one with `/record start`.", svc=svc, data=flows)
    return _cmd_workflow(svc, rest)


async def _cmd_record(svc, rest: str) -> dict:
    raw = (rest or "").strip()
    tokens = raw.split()
    sub = tokens[0].lower() if tokens else "list"
    rec = svc.operator.recorder
    try:
        if sub == "list":
            items = rec.list()
            active = rec.active()
            lines = ["**Recordings**"]
            for r in items:
                lines.append(f"- `{r['id'][:8]}` · {r['name']} · {r['status']} · {r['event_count']} event(s) · {r['redacted']} redacted")
            if active:
                lines.append(f"\nActive: `{active['id'][:8]}` ({active['status']}).")
            lines += ["", "Start: `/record start <name>` · stop: `/record stop` · save: `/record save <name>`."]
            return _result("record", "\n".join(lines) if items else "No recordings yet.", svc=svc, data=items)
        if sub == "start":
            name = raw[len(tokens[0]):].strip() or "Recording"
            item = rec.start(name)
            return _result("record", f"Recording `{item['id'][:8]}` started. Add events with `/record add ...` or the GUI recorder, then `/record save`.", svc=svc, data=item)
        if sub in ("pause", "resume", "stop"):
            item = {"pause": rec.pause, "resume": rec.resume, "stop": rec.stop}[sub]()
            return _result("record", f"Recording `{item['id'][:8]}` is now {item['status']}.", svc=svc, data=item)
        if sub == "save":
            active = rec.active()
            target = active
            if not target:
                stopped = [r for r in rec.list() if r["status"] == "stopped"]
                target = stopped[0] if stopped else None
            if not target:
                return _result("record", "No recording to save.", ok=False, svc=svc)
            name = raw[len(tokens[0]):].strip() or target["name"]
            flow = rec.save(target["id"], name=name)
            return _result("record", f"Saved workflow `{flow['id'][:8]}` ({flow['name']}) with {len(flow['steps'])} step(s). Run it with `/workflow run {flow['id'][:8]} --approve`.", svc=svc, data=flow)
        if sub in ("show", "script", "instruction", "replay") and len(tokens) > 1:
            item = rec.get(tokens[1]) or next((r for r in rec.list() if r["id"].startswith(tokens[1])), None)
            if not item:
                return _result("record", "Recording not found.", ok=False, svc=svc)
            if sub == "show":
                return _result("record", json.dumps(item, indent=2)[:8000], svc=svc, data=item)
            if sub == "script":
                return _result("record", "```python\n" + rec.to_playwright(item) + "\n```", svc=svc, data={"script": rec.to_playwright(item)})
            if sub == "instruction":
                return _result("record", rec.to_instruction(item), svc=svc)
            result = await asyncio.to_thread(rec.replay, item["id"], approved="--approve" in raw)
            return _result("record", f"Replay {result['result'].get('status')}: {len(result['result'].get('results') or [])} action(s).", ok=result["result"].get("status") == "completed", svc=svc, data=result)
        if sub == "add" and len(tokens) > 2:
            kind = tokens[1].lower()
            remainder = raw.split(None, 2)[2]
            target, _, value = remainder.partition("::")
            item = rec.add(kind, target=target.strip(), value=value.strip(), description=f"{kind} {target.strip()}")
            return _result("record", f"Recorded {kind}. {item['event_count']} event(s) so far.", svc=svc, data=item)
    except Exception as exc:  # noqa: BLE001
        return _result("record", f"record failed: {exc}", ok=False, svc=svc)
    return _result("record", "Usage: `/record [start [name] | pause | resume | stop | save [name] | list | show <id> | replay <id> --approve | script <id> | instruction <id> | add <type> <target> [:: value]]`", ok=False, svc=svc)


async def _cmd_macro(svc, rest: str) -> dict:
    raw = (rest or "").strip()
    tokens = raw.split()
    sub = tokens[0].lower() if tokens else "list"
    macros = svc.operator.macros
    try:
        if sub == "list":
            items = macros.list()
            lines = ["**Macros**"] + [f"- `{m['id'][:8]}` · {m['name']} · {len(m['steps'])} step(s){' · inputs: ' + ', '.join(m['inputs']) if m['inputs'] else ''}" for m in items]
            lines += ["", "Run: `/macro run <name|id> --approve` · create: `/macro create {json}`."]
            return _result("macro", "\n".join(lines) if items else "No macros saved yet.", svc=svc, data=items)
        if sub in ("show", "delete") and len(tokens) > 1:
            item = macros.get(tokens[1])
            if not item:
                return _result("macro", "Macro not found.", ok=False, svc=svc)
            if sub == "show":
                return _result("macro", json.dumps(item, indent=2)[:8000], svc=svc, data=item)
            macros.delete(item["id"])
            return _result("macro", f"Deleted macro `{item['name']}`.", svc=svc)
        if sub == "create":
            payload = raw[len(tokens[0]):].strip()
            if not payload:
                return _result("macro", "Usage: `/macro create {\"name\": ..., \"steps\": [...]}`", ok=False, svc=svc)
            item = macros.create(json.loads(payload))
            return _result("macro", f"Created macro `{item['id'][:8]}` ({item['name']}).", svc=svc, data=item)
        if sub == "run" and len(tokens) > 1:
            item = macros.get(tokens[1])
            if not item:
                return _result("macro", "Macro not found.", ok=False, svc=svc)
            inputs: dict = {}
            for token in tokens[2:]:
                if token.startswith("--") or "=" not in token:
                    continue
                key, value = token.split("=", 1)
                inputs[key] = value
            result = await asyncio.to_thread(macros.run, item["id"], inputs=inputs, approved="--approve" in raw)
            task = result["task"]
            return _result("macro", f"Macro `{item['name']}`: {task['status']}. Task `{task['id'][:8]}`.", ok=task["status"] == "COMPLETED", svc=svc, data=result)
    except Exception as exc:  # noqa: BLE001
        return _result("macro", f"macro failed: {exc}", ok=False, svc=svc)
    return _result("macro", "Usage: `/macro [list | show <name|id> | create <json> | delete <name|id> | run <name|id> --approve [key=value ...]]`", ok=False, svc=svc)


def _cmd_reports(svc, rest: str) -> dict:
    raw = (rest or "").strip()
    tokens = raw.split()
    if tokens and tokens[0].lower() == "show" and len(tokens) > 1:
        try:
            report = svc.operator.tasks.report(tokens[1])
        except Exception as exc:  # noqa: BLE001
            return _result("reports", f"Report failed: {exc}", ok=False, svc=svc)
        return _result("reports", report["markdown"], svc=svc, data=report)
    tasks = svc.operator.tasks.list(limit=40)
    lines = ["**Execution reports**"] + [f"- `{t['id'][:8]}` · {t['name'][:70]} · {t['status']} · {t['current_step']}/{t['step_total']} steps" for t in tasks]
    lines += ["", "Show one with `/reports show <task-id>`."]
    return _result("reports", "\n".join(lines) if tasks else "No tasks recorded yet.", svc=svc, data=tasks)


def _cmd_notifications(svc, rest: str) -> dict:
    raw = (rest or "").strip()
    tokens = raw.split()
    sub = tokens[0].lower() if tokens else "list"
    store = svc.operator.notifications
    if sub == "read":
        count = store.mark_read(tokens[1] if len(tokens) > 1 else None)
        return _result("notifications", f"Marked {count} notification(s) as read.", svc=svc)
    if sub == "clear":
        return _result("notifications", f"Cleared {store.clear()} notification(s).", svc=svc)
    items = store.list(unread_only=sub == "unread")
    lines = [f"**Notifications** ({store.unread_count()} unread)"]
    for n in items[:30]:
        mark = "•" if not n["read"] else "✓"
        lines.append(f"- {mark} {n['created_at'] or ''} · [{n['level']}] {n['title']} — {n['body'][:120]}")
    lines += ["", "Read all: `/notifications read` · clear: `/notifications clear`. External delivery is not configured."]
    return _result("notifications", "\n".join(lines) if items else "No notifications. External delivery is not configured.", svc=svc, data=items)


def _cmd_permissions(svc) -> dict:
    summary = svc.operator.permissions_summary()
    c = summary["computer"]
    local = summary["local"]
    lines = [
        "**Permissions**",
        f"- Browser automation: {'enabled' if c['enabled'] else 'disabled'} · allowlist: {', '.join(c['allowlist']) or '—'}",
        f"- Emergency stop: {'ACTIVE' if c['emergency_stop'] else 'off'}",
        f"- Local computer: {'enabled' if local['enabled'] else 'disabled'} · screenshots: {'allowed' if local['allow_screenshots'] else 'blocked'}",
        f"- Apps: {', '.join(local['apps']) or '—'}",
        f"- Folders: {', '.join(local['folders']) or '—'}",
        f"- URLs: {', '.join(local['urls']) or '—'}",
        f"- Filesystem allowlist: {', '.join(summary['filesystem_allowlist']) or '—'}",
        f"- Transfer size limit: {summary['transfer_limit_mb']} MB",
        "",
        "Change computer permissions with `/computer on|off|url|app|folder|screenshots`.",
    ]
    return _result("permissions", "\n".join(lines), svc=svc, data=summary)


async def _cmd_plan(svc, rest: str) -> dict:
    raw = (rest or "").strip()
    tokens = raw.split()
    if not raw:
        return _result("plan", "Usage: `/plan <objective>` · `/plan show <task-id>` · `/plan approve <task-id>`", ok=False, svc=svc)
    sub = tokens[0].lower()
    try:
        if sub in ("show", "approve") and len(tokens) > 1:
            task_id = tokens[1]
            if sub == "show":
                task = svc.operator.tasks.get(task_id)
                if not task:
                    return _result("plan", "Plan not found.", ok=False, svc=svc)
                lines = [f"**Plan for:** {task['objective']}", ""]
                for i, step in enumerate(task["steps"]):
                    lines.append(f"{i + 1}. {step.get('title')} · approval {'yes' if step.get('requires_approval') else 'no'} · {step.get('status', 'pending')}")
                lines += ["", f"Approve all: `/plan approve {task_id}`."]
                return _result("plan", "\n".join(lines), svc=svc, data=task)
            result = svc.operator.approve_plan(task_id, approve_all=True)
            return _result("plan", f"Plan approved ({len(result['plan']['steps'])} step(s)). Task is {result['task']['status']}.", svc=svc, data=result)
        result = svc.operator.plan_task(raw)
        plan, task = result["plan"], result["task"]
        lines = [f"**Plan `{task['id'][:8]}`** — {plan['objective']}", f"- Environment: {plan['environment']} · tools: {', '.join(plan['tools']) or '—'}", ""]
        for i, step in enumerate(plan["steps"]):
            lines.append(f"{i + 1}. {step['title']} · {'approval' if step.get('requires_approval') else 'auto'}")
        if plan["risks"]:
            lines += ["", "**Risks**"] + [f"- {r}" for r in plan["risks"]]
        if plan["approvals"]:
            lines += ["", "**Approvals needed**"] + [f"- {a}" for a in plan["approvals"]]
        lines += ["", f"Approve all: `/plan approve {task['id']}` · show: `/plan show {task['id']}`."]
        return _result("plan", "\n".join(lines), svc=svc, data=result)
    except Exception as exc:  # noqa: BLE001
        return _result("plan", f"plan failed: {exc}", ok=False, svc=svc)


async def _cmd_team(svc, rest: str) -> dict:
    objective = (rest or "").strip()
    if not objective:
        return _result("team", "Usage: `/team <objective>`. See `/agents team` for the roles.", ok=False, svc=svc)
    try:
        task = await svc.operator.team.run(objective)
    except Exception as exc:  # noqa: BLE001
        return _result("team", f"team run failed: {exc}", ok=False, svc=svc)
    lines = [f"**Team task `{task['id'][:8]}`:** {task['status']}"]
    for step in task.get("steps") or []:
        lines.append(f"- {step.get('title')} · {step.get('status')}")
    report = next((r.get("output") for r in (task.get("results") or []) if r.get("role") == "report"), "")
    if not report:
        final = svc.operator.tasks.report(task["id"])
        report = final["markdown"]
    return _result("team", "\n".join(lines) + "\n\n" + report[:6000], ok=task["status"] == "COMPLETED", svc=svc, data=task)


def _cmd_theme(svc, rest: str) -> dict:
    raw = (rest or "").strip()
    tokens = raw.split()
    if not raw or raw.lower() == "list":
        themes = svc.themes.list()
        lines = ["**Themes**"] + [f"- `{t['id']}` · {t['name']}{' (active)' if t['active'] else ''}{'' if t['builtin'] else ' · custom'}" for t in themes]
        return _result("theme", "\n".join(lines), svc=svc, data=themes)
    sub = tokens[0].lower()
    try:
        if sub in ("set", "use") and len(tokens) > 1:
            theme = svc.themes.set_active(tokens[1])
            return _result("theme", f"Theme set to `{theme['id']}` ({theme['name']}).", svc=svc, data=theme, refresh=["theme"])
        if sub == "show" and len(tokens) > 1:
            theme = svc.themes.get(tokens[1])
            return _result("theme", json.dumps(theme, indent=2), svc=svc, data=theme)
        if sub == "export" and len(tokens) > 1:
            return _result("theme", json.dumps(svc.themes.export(tokens[1]), indent=2), svc=svc)
        if sub == "import":
            payload = raw[len(tokens[0]):].strip()
            theme = svc.themes.import_json(payload, activate=True)
            return _result("theme", f"Imported and activated `{theme['id']}`.", svc=svc, data=theme, refresh=["theme"])
    except Exception as exc:  # noqa: BLE001
        return _result("theme", f"theme failed: {exc}", ok=False, svc=svc)
    return _result("theme", "Usage: `/theme [list | set <id> | show <id> | export <id> | import <json>]`", ok=False, svc=svc)


async def _cmd_stt(svc, rest: str) -> dict:
    raw = (rest or "").strip().strip('"').strip("'")
    if not raw:
        return _result("stt", "Usage: `/stt <audio-file>`. For live speech use `/mic [seconds]`.", ok=False, svc=svc)
    path = Path(raw).expanduser()
    if not path.is_file():
        return _result("stt", f"Audio file not found: `{path}`", ok=False, svc=svc)
    if path.stat().st_size > 25 * 1024 * 1024:
        return _result("stt", "Audio file is larger than 25 MB.", ok=False, svc=svc)
    try:
        result = await svc.voice.transcribe(path.read_bytes(), filename=path.name)
    except Exception as exc:  # noqa: BLE001
        return _result("stt", f"Transcription failed: {exc}", ok=False, svc=svc)
    text = (result.get("text") or "").strip()
    body = text or "(no speech detected)"
    return _result("stt", f"**{path.name}**\n\n{body}", svc=svc, data=result)


async def _cmd_mic(svc, rest: str) -> dict:
    from backend.voice.record import availability, record

    tokens = (rest or "").split()
    send = "--send" in tokens
    tokens = [t for t in tokens if t != "--send"]
    seconds = 5.0
    if tokens:
        try:
            seconds = float(tokens[0])
        except ValueError:
            return _result("mic", "Usage: `/mic [seconds] [--send]`", ok=False, svc=svc)
    ok, reason = availability()
    if not ok:
        return _result("mic", reason, ok=False, svc=svc)
    try:
        audio, filename, duration = await asyncio.to_thread(record, seconds)
        result = await svc.voice.transcribe(audio, filename=filename)
    except Exception as exc:  # noqa: BLE001
        return _result("mic", f"Recording or transcription failed: {exc}", ok=False, svc=svc)
    text = (result.get("text") or "").strip()
    lines = [f"**Heard ({duration}s):** {text or '(no speech detected)'}"]
    data: dict = {"text": text, "seconds": duration}
    if send and text:
        try:
            reply = await svc.agent.run(message=text, agent="voice")
        except Exception as exc:  # noqa: BLE001
            return _result("mic", f"Heard: {text}\n\nSending to the agent failed: {exc}", ok=False, svc=svc)
        lines += ["", f"**LOOP:** {reply.get('content') or ''}"]
        data["reply"] = reply
    elif not send:
        lines.append("")
        lines.append("Add `--send` to pass the transcript to the agent.")
    return _result("mic", "\n".join(lines), svc=svc, data=data)


async def _cmd_call(svc, rest: str) -> dict:
    raw = (rest or "").strip()
    if not raw:
        return _result("call", "Usage: `/call <number> [:: first message] --yes`. Outbound calls need an ElevenLabs agent and phone number in Voice settings.", ok=False, svc=svc)
    approved = "--yes" in raw.split()
    clean = raw.replace("--yes", " ").strip()
    number, _, message = clean.partition("::")
    number = number.strip()
    message = message.strip()
    if not number:
        return _result("call", "Usage: `/call <number> [:: first message] --yes`", ok=False, svc=svc)
    if not approved:
        return _result(
            "call",
            "**Approval needed.** An outbound call leaves your phone line.\n\n"
            f"Run `/call {number}" + (f" :: {message}" if message else "") + " --yes` to place it.",
            ok=False, svc=svc,
        )
    try:
        result = await svc.voice.outbound_call(number, authorized=True, first_message=message)
    except Exception as exc:  # noqa: BLE001
        return _result("call", f"Call failed: {exc}", ok=False, svc=svc)
    return _result("call", f"Call started to `{number}`. Check the ElevenLabs dashboard for the live conversation.", svc=svc, data=result)


async def _cmd_computer(svc, rest: str) -> dict:
    raw = (rest or "").strip()
    tokens = raw.split()
    sub = tokens[0].lower() if tokens else "status"
    local = svc.local_computer

    if sub == "local":
        state = local.status()
        return _result("computer", json.dumps(state, indent=2, default=str), svc=svc, data=state)

    if sub == "run" and len(tokens) > 1:
        instruction = raw[len(tokens[0]):].strip()
        try:
            result = await svc.computer.run_instruction(instruction, approved="--approve" in raw)
        except Exception as exc:  # noqa: BLE001
            return _result("computer", f"{exc}", ok=False, svc=svc)
        return _result("computer", result["report"].get("message", "Task finished"), svc=svc, data=result)

    if sub == "status":
        state = local.status()
        perms = state["permissions"]
        caps = state["capabilities"]
        lines = [
            "**Local computer**",
            f"- Enabled: {'yes' if perms['enabled'] else 'no'}",
            f"- Screen capture allowed: {'yes' if perms['allow_screenshots'] else 'no'}",
            f"- App allowlist: {', '.join(perms['apps']) or '—'}",
            f"- Folder allowlist: {', '.join(perms['folders']) or '—'}",
            f"- URL trusted sites (optional): {', '.join(perms['urls']) or 'any (no restriction)'}",
            f"- Screenshot backend: {caps['screenshot'] or 'not available'}",
            f"- Window backend: {caps['windows'] or 'not available'}",
            f"- Browser automation: {'ready' if svc.computer.available()[0] else svc.computer.available()[1]}",
            "",
            "Enable with `/computer on` (optionally followed by trusted sites) · add apps with `/computer app <name>` · allow screenshots with `/computer screenshots on`.",
        ]
        return _result("computer", "\n".join(lines), svc=svc, data=state)

    if sub == "permissions":
        return _result("computer", json.dumps(local.permissions(), indent=2), svc=svc, data=local.permissions())

    if sub in ("on", "enable"):
        values: dict = {"enabled": True}
        targets = [t for t in tokens[1:] if not t.startswith("--")]
        if targets:
            values["urls"] = sorted(set(local.permissions()["urls"]) | set(targets))
        updated = local.update_permissions(values)
        svc.computer.sync_permissions(updated)
        lines = [f"Local computer enabled. Trusted sites: {', '.join(updated['urls']) or 'any (no restriction)'}"]
        if svc.computer.enabled:
            lines.append(f"Browser runs enabled. Any public http(s) URL may be opened. Trusted sites: {', '.join(sorted(svc.computer.allowlist)) or 'none (all allowed)'}")
        else:
            lines.append("Browser runs stay off until computer use is enabled, e.g. `/computer on`.")
        return _result("computer", "\n".join(lines), svc=svc, data=updated)

    if sub in ("off", "disable"):
        updated = local.update_permissions({"enabled": False})
        svc.computer.sync_permissions(updated)
        return _result("computer", "Local computer disabled.", svc=svc, data=updated)

    if sub == "stop":
        svc.computer.emergency_stop()
        local.update_permissions({"enabled": False})
        return _result("computer", "Emergency stop active. Computer use is disabled.", svc=svc)

    if sub in ("url", "app", "folder") and len(tokens) > 1:
        key = {"url": "urls", "app": "apps", "folder": "folders"}[sub]
        value = raw[len(tokens[0]):].strip().strip('"').strip("'")
        current = local.permissions()
        updated = local.update_permissions({key: sorted(set(current[key]) | {value})})
        svc.computer.sync_permissions(updated)
        extra = " Browser runs use this URL list." if key == "urls" else ""
        return _result("computer", f"Added `{value}` to the {sub} allowlist.{extra}", svc=svc, data=updated)

    if sub == "screenshots" and len(tokens) > 1:
        on = tokens[1].lower() in ("on", "yes", "true", "1")
        updated = local.update_permissions({"allow_screenshots": on})
        return _result("computer", f"Screen capture {'allowed' if on else 'blocked'}.", svc=svc, data=updated)

    if sub == "screenshot":
        try:
            result = local.screenshot()
        except Exception as exc:  # noqa: BLE001
            return _result("computer", f"{exc}", ok=False, svc=svc)
        return _result("computer", f"Screenshot saved to `{result['path']}` ({result['backend']}).", svc=svc, data=result)

    if sub == "windows":
        try:
            rows = local.windows()
        except Exception as exc:  # noqa: BLE001
            return _result("computer", f"{exc}", ok=False, svc=svc)
        lines = ["**Visible windows**"] + [f"- `{r['app']}` · {r['title']}" for r in rows]
        return _result("computer", "\n".join(lines) if rows else "No visible windows.", svc=svc, data=rows)

    if sub == "open" and len(tokens) > 1:
        target = raw[len(tokens[0]):].replace("--approve", "").strip()
        try:
            result = local.open_target(target, approved="--approve" in raw)
        except Exception as exc:  # noqa: BLE001
            return _result("computer", f"{exc}", ok=False, svc=svc)
        return _result("computer", f"Opened `{target}`.", svc=svc, data=result)

    if sub == "profiles":
        ctx = svc.operator.context
        action = tokens[1].lower() if len(tokens) > 1 else "list"
        if action == "list":
            profiles = ctx.list_profiles()
            lines = ["**Computer profiles**"] + [f"- `{p['id'][:8]}` · {p['name']} ({p['kind']}) · apps {len(p['apps'])} · urls {len(p['urls'])}" for p in profiles]
            lines += ["", "Create: `/computer profiles create <name> [:: kind]` · activate: `/computer profiles use <id>`."]
            return _result("computer", "\n".join(lines) if profiles else "No computer profiles saved.", svc=svc, data=profiles)
        if action == "create" and len(tokens) > 2:
            rest_name = raw.split(None, 2)[2]
            name, _, kind = rest_name.partition("::")
            try:
                profile = ctx.create_profile(name=name.strip(), kind=(kind.strip() or "custom"))
            except Exception as exc:  # noqa: BLE001
                return _result("computer", f"Profile create failed: {exc}", ok=False, svc=svc)
            return _result("computer", f"Created profile `{profile['id'][:8]}` ({profile['name']}). Add apps and URLs in GUI → Computer → Profiles.", svc=svc, data=profile)
        if action in ("use", "show", "delete") and len(tokens) > 2:
            ref = tokens[2]
            profiles = ctx.list_profiles()
            match = next((p for p in profiles if p["id"] == ref or p["id"].startswith(ref) or p["name"].lower() == ref.lower()), None)
            if not match:
                return _result("computer", "Profile not found.", ok=False, svc=svc)
            if action == "show":
                return _result("computer", json.dumps(match, indent=2), svc=svc, data=match)
            if action == "delete":
                ctx.delete_profile(match["id"])
                return _result("computer", f"Deleted profile `{match['name']}`.", svc=svc)
            activated = ctx.activate_profile(match["id"])
            lines = [f"Activated profile `{match['name']}`."]
            if activated["restore"]["apps"] or activated["restore"]["urls"]:
                lines.append("Nothing was opened. Use `/computer open <target> --approve` to restore an app or URL.")
            return _result("computer", "\n".join(lines), svc=svc, data=activated)
        return _result("computer", "Usage: `/computer profiles [list | create <name> [:: kind] | use <id> | show <id> | delete <id>]`", ok=False, svc=svc)

    if sub == "applications":
        perms = local.permissions()
        context = svc.operator.context.get()
        apps = sorted(set(perms["apps"]) | set(context["apps"]))
        lines = ["**Authorized applications**"] + ([f"- `{a}`" for a in apps] if apps else ["No applications authorized yet."])
        lines += ["", "Add one with `/computer app <name>`. Context apps come from saved profiles."]
        return _result("computer", "\n".join(lines), svc=svc, data=apps)

    if sub == "inspect":
        state = local.status()
        windows: list = []
        windows_error = ""
        try:
            if state["permissions"]["enabled"]:
                windows = local.windows()
        except Exception as exc:  # noqa: BLE001
            windows_error = str(exc)
        context = svc.operator.context.get()
        lines = [
            "**Computer state**",
            f"- Enabled: {'yes' if state['permissions']['enabled'] else 'no'}",
            f"- Browser runs: {'ready' if svc.computer.enabled else 'off'} · allowlist: {', '.join(sorted(svc.computer.allowlist)) or '—'}",
            f"- Screenshot backend: {state['capabilities']['screenshot'] or 'unavailable'}",
            f"- Window backend: {state['capabilities']['windows'] or 'unavailable'}",
            f"- Windows: {len(windows)}" if not windows_error else f"- Windows: unavailable ({windows_error})",
            f"- Workspace: {context['workspace'] or '—'}",
            f"- Browser: {context['browser'] or '—'}",
        ]
        for w in windows[:15]:
            lines.append(f"  - `{w['app']}` · {w['title']}")
        return _result("computer", "\n".join(lines), svc=svc, data={"state": state, "windows": windows})

    if sub == "plan":
        instruction = raw[len(tokens[0]):].strip()
        if not instruction:
            return _result("computer", "Usage: `/computer plan <instruction>`", ok=False, svc=svc)
        try:
            actions = await svc.computer.plan(instruction)
        except Exception as exc:  # noqa: BLE001
            return _result("computer", f"{exc}", ok=False, svc=svc)
        lines = ["**Browser plan**", ""] + [f"{i + 1}. {a.type} · {a.target or a.value or ''} · {a.description}" for i, a in enumerate(actions)]
        lines.append("")
        lines.append("Run it with `/computer run <same instruction> --approve`.")
        return _result("computer", "\n".join(lines), svc=svc, data=[a.__dict__ for a in actions])

    if sub == "run":
        instruction = raw[len(tokens[0]):].replace("--approve", "").strip()
        if not instruction:
            return _result("computer", "Usage: `/computer run <instruction> --approve`", ok=False, svc=svc)
        try:
            actions = await svc.computer.plan(instruction)
            results = await svc.computer.execute(actions, approved="--approve" in raw)
        except Exception as exc:  # noqa: BLE001
            return _result("computer", f"{exc}", ok=False, svc=svc)
        ok = all(r.get("ok") for r in results) if results else True
        lines = [f"- {r.get('action')}: {'ok' if r.get('ok') else r.get('error')}" + (f" → {r.get('path')}" if r.get("path") else "") for r in results]
        return _result("computer", "\n".join(lines), ok=ok, svc=svc, data=results)

    return _result("computer", "Usage: `/computer [status | on [url] | off | stop | url <url> | app <name> | folder <path> | screenshots on|off | windows | screenshot | open <target> --approve | plan <text> | run <text> --approve]`", ok=False, svc=svc)


async def _cmd_icons(svc, rest: str) -> dict:
    from backend.services import icons as icon_service

    tokens = (rest or "").split()
    sub = tokens[0].lower() if tokens else "list"
    if sub in ("list", "registry"):
        rows = icon_service.registry(svc.db)
        lines = ["**Icon registry**"] + [f"- `{r['entity']}` · {r['name']} ({r['category']}) → {r['icon']}" for r in rows[:80]]
        return _result("icons", "\n".join(lines), svc=svc, data=rows)
    if sub == "search" and len(tokens) > 1:
        query = " ".join(tokens[1:])
        rows = icon_service.search_icons(svc.settings, query)
        lines = ["**Icon search**"] + [f"- {r.get('icon')} · {r.get('name')}" for r in rows[:40]]
        return _result("icons", "\n".join(lines), svc=svc, data=rows)
    if sub == "set" and len(tokens) > 2:
        entity, icon = tokens[1], " ".join(tokens[2:])
        icon_service.save_override(svc.db, entity, icon)
        return _result("icons", f"Set icon for `{entity}` to `{icon}`.", svc=svc)
    if sub == "upload" and len(tokens) > 1:
        path = tokens[1]
        entity = tokens[2] if len(tokens) > 2 else ""
        from pathlib import Path

        svg = Path(path).read_text(encoding="utf-8")
        stored = icon_service.store_custom(svc.settings, svc.db, Path(path).stem, svg, entity)
        return _result("icons", f"Uploaded icon `{stored['key']}`.", svc=svc, data=stored)
    if sub == "resolve" and len(tokens) > 1:
        name = " ".join(tokens[1:])
        return _result("icons", json.dumps(icon_service.resolve(name, "", svc.db), indent=2), svc=svc)
    return _result("icons", "Usage: /icons [list|search <q>|set <entity> <icon>|upload <path> [entity]|resolve <name>]", svc=svc)


def _cmd_doctor(svc) -> dict:
    """Run system diagnostics — delegates to backend.services.diagnostics if present."""
    import platform
    import sys

    # Prefer @backend's shared diagnostics helper when available.
    for mod_name, fn_name in (
        ("backend.services.diagnostics", "run_diagnostics"),
        ("backend.services.doctor", "run_doctor"),
        ("backend.services.doctor", "diagnose"),
    ):
        try:
            mod = __import__(mod_name, fromlist=[fn_name])
            fn = getattr(mod, fn_name, None)
            if callable(fn):
                report = fn(svc)
                if isinstance(report, dict):
                    lines = ["**LOOP Doctor**"]
                    for check in report.get("checks", []):
                        icon = "✓" if check.get("ok") else ("!" if check.get("warn") else "✗")
                        lines.append(f"- {icon} **{check.get('name', 'check')}**: {check.get('detail', '')}")
                    return _result("doctor", "\n".join(lines), ok=bool(report.get("ok", True)), svc=svc, data=report)
        except ImportError:
            continue
        except Exception as exc:  # noqa: BLE001
            return _result("doctor", f"Diagnostics helper failed: {exc}", ok=False, svc=svc)

    # Built-in fallback diagnostics.
    checks: list[dict[str, Any]] = []
    checks.append({"name": "python", "ok": sys.version_info >= (3, 10), "detail": f"{platform.python_version()} ({platform.system()} {platform.release()})"})
    try:
        active = _active(svc)
        checks.append({
            "name": "provider",
            "ok": bool(active.get("configured")),
            "detail": f"{active.get('provider_name')} / {active.get('model') or 'auto'}" if active.get("configured") else "none configured",
        })
    except Exception as exc:  # noqa: BLE001
        checks.append({"name": "provider", "ok": False, "detail": str(exc)})
    try:
        with svc.db.session() as s:
            s.execute(__import__("sqlalchemy").text("SELECT 1"))
        checks.append({"name": "database", "ok": True, "detail": "reachable"})
    except Exception as exc:  # noqa: BLE001
        checks.append({"name": "database", "ok": False, "detail": str(exc)})
    try:
        mcp_servers = svc.mcp.list_servers()
        enabled = sum(1 for m in mcp_servers if m.get("enabled", True))
        checks.append({"name": "mcp", "ok": True, "detail": f"{enabled}/{len(mcp_servers)} enabled"})
    except Exception as exc:  # noqa: BLE001
        checks.append({"name": "mcp", "ok": False, "detail": str(exc)})
    try:
        accounts = svc.connectors.list_accounts()
        checks.append({"name": "connectors", "ok": True, "detail": f"{len(accounts)} account(s)"})
    except Exception as exc:  # noqa: BLE001
        checks.append({"name": "connectors", "ok": False, "detail": str(exc)})
    try:
        allowed = list(getattr(svc.settings, "allowed_dirs", []) or [])
        checks.append({"name": "workspace", "ok": True, "detail": f"{len(allowed)} authorized dir(s)"})
    except Exception as exc:  # noqa: BLE001
        checks.append({"name": "workspace", "ok": False, "detail": str(exc)})

    overall_ok = all(c["ok"] for c in checks)
    lines = ["**LOOP Doctor**"]
    for c in checks:
        icon = "✓" if c["ok"] else "✗"
        lines.append(f"- {icon} **{c['name']}**: {c['detail']}")
    return _result("doctor", "\n".join(lines), ok=overall_ok, svc=svc, data={"ok": overall_ok, "checks": checks})


def _cmd_storage(svc, rest: str) -> dict:
    """Show or change the storage backend. A restart applies the change."""
    from backend.database import storage

    text = (rest or "").strip()
    if not text or text == "show":
        st = storage.status(svc.settings)
        active = st["active"]
        counts = st.get("counts") or {}
        lines = [
            f"Storage: {active['label']}",
            f"Address: {active['url'] or active['path']}",
            f"Choice: {st['source']} (env = LOOP_DATABASE_URL, file = saved choice, default = local file)",
            f"Local file: {st['local']['path']} ({'present' if st['local']['exists'] else 'missing'}, {st['local']['size_bytes']} bytes)",
            "Data: " + ", ".join(f"{k} {v}" for k, v in counts.items()) if counts else "Data: none yet",
            "Use Neon: /storage set postgresql://user:password@host/db?sslmode=require [--copy]",
            "Back to the local file: /storage local",
        ]
        return _result("storage", "\n".join(lines), svc=svc)
    sub, _, value = text.partition(" ")
    value = value.strip()
    if sub == "test":
        res = storage.test_connection(value)
        if res["ok"]:
            return _result("storage", f"Connection OK in {res['latency_ms']} ms ({res['version'][:80]}).", svc=svc)
        return _result("storage", f"Connection failed: {res['error']}", ok=False, svc=svc)
    if sub == "set":
        copy_local = "--copy" in value
        url = value.replace("--copy", "").strip()
        res = storage.apply_choice(url, copy_local=copy_local, settings=svc.settings)
        if not res.get("ok"):
            return _result("storage", f"Not saved: {res.get('error')}", ok=False, svc=svc)
        copied = res.get("copied") or {}
        extra = f" Copied {sum(copied.values())} row(s)." if copied else ""
        return _result("storage", f"{res.get('message')}{extra}", svc=svc)
    if sub == "local":
        res = storage.use_local(svc.settings)
        if not res.get("ok"):
            return _result("storage", f"Not changed: {res.get('error')}", ok=False, svc=svc)
        return _result("storage", str(res.get("message")), svc=svc)
    return _result("storage", "Usage: `/storage [test <url> | set <url> [--copy] | local]`", ok=False, svc=svc)


def _cmd_skills(svc, rest: str) -> dict:
    raw = (rest or "").strip()
    tokens = _tokenize(raw) if raw else []
    sub = tokens[0].lower() if tokens else "list"
    arg = raw[len(tokens[0]):].strip() if tokens else ""
    service = svc.skills

    if sub in ("list", ""):
        skills = service.list()
        lines = [f"**Skills** ({len(skills)})"]
        if not skills:
            lines.append("No skills yet. Create one with `/skills create <name> :: <instructions>`.")
        for sk in skills:
            state = "on" if sk["enabled"] else "off"
            agents = ", ".join(sk["agents"]) or "all agents"
            lines.append(f"- `{sk['id']}` · {sk['name']} · {state} · {agents}")
        return _result("skills", "\n".join(lines), svc=svc, data={"skills": skills})

    if sub == "show":
        sid = arg.strip()
        skill = service.get(sid)
        if not skill:
            return _result("skills", f"Skill `{sid}` not found.", ok=False, svc=svc)
        return _result("skills", f"**{skill['name']}** (`{skill['id']}`)\n\n{skill['instructions']}", svc=svc, data=skill)

    if sub in ("enable", "disable"):
        sid = arg.strip()
        try:
            skill = service.set_enabled(sid, sub == "enable")
        except ValueError as exc:
            return _result("skills", str(exc), ok=False, svc=svc)
        return _result("skills", f"Skill `{sid}` is now {'on' if skill['enabled'] else 'off'}.", svc=svc, data=skill)

    if sub == "create":
        if "::" not in arg:
            return _result("skills", "Usage: `/skills create <name> :: <instructions>`", ok=False, svc=svc)
        name, instructions = arg.split("::", 1)
        try:
            skill = service.create(name.strip(), instructions.strip())
        except ValueError as exc:
            return _result("skills", str(exc), ok=False, svc=svc)
        return _result("skills", f"Created skill `{skill['id']}`.", svc=svc, data=skill)

    if sub == "delete":
        sid = arg.strip()
        if not service.delete(sid):
            return _result("skills", "Built-in skills cannot be deleted. Disable it instead.", ok=False, svc=svc)
        return _result("skills", f"Skill `{sid}` deleted.", svc=svc, data={"id": sid})

    if sub == "export":
        sid = arg.strip()
        try:
            text = service.export_json(sid)
        except ValueError as exc:
            return _result("skills", str(exc), ok=False, svc=svc)
        target = Path(svc.settings.data_dir) / "exports"
        target.mkdir(parents=True, exist_ok=True)
        path = target / f"skill-{sid}.json"
        path.write_text(text, encoding="utf-8")
        return _result("skills", f"Exported `{sid}` to `{path}`.", svc=svc, data={"path": str(path)})

    if sub == "import":
        path = Path(arg.strip().strip('"').strip("'"))
        if not path.is_file():
            return _result("skills", f"File not found: {path}", ok=False, svc=svc)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            skill = service.import_skill(payload, overwrite=True)
        except (ValueError, json.JSONDecodeError) as exc:
            return _result("skills", f"Import failed: {exc}", ok=False, svc=svc)
        return _result("skills", f"Imported skill `{skill['id']}`.", svc=svc, data=skill)

    return _result("skills", "Usage: `/skills [list | show <id> | enable|disable <id> | create <name> :: <instructions> | delete <id> | export <id> | import <path>]`", ok=False, svc=svc)


def _cmd_plugins(svc, rest: str) -> dict:
    from backend.agents.plugins import discover_plugins, plugins_dir, validate_manifest_file

    raw = (rest or "").strip()
    tokens = _tokenize(raw) if raw else []
    sub = tokens[0].lower() if tokens else "list"

    if sub == "validate":
        if len(tokens) < 2:
            return _result("plugins", "Usage: `/plugins validate <path/to/plugin.json>`", ok=False, svc=svc)
        target = raw[len(tokens[0]):].strip().strip('"').strip("'")
        try:
            manifest = validate_manifest_file(target)
        except Exception as exc:  # noqa: BLE001
            return _result("plugins", f"Invalid plugin manifest: {exc}", ok=False, svc=svc)
        return _result("plugins", f"Valid plugin manifest: `{manifest.id}` v{manifest.version} ({manifest.entry}).", svc=svc, data=manifest.to_dict())

    root = plugins_dir(svc.settings)
    manifests, errors = discover_plugins(root)
    lines = [f"**Plugins** (`{root}`)"]
    if not manifests and not errors:
        lines.append("No plugins installed. Place `<plugin-id>/plugin.json` in the plugins folder and validate with `/plugins validate <path>`.")
    for m in manifests:
        state = "enabled" if m.enabled else "disabled"
        lines.append(f"- `{m.id}` v{m.version} · {m.name} · {state} · entry `{m.entry}`")
    for err in errors:
        lines.append(f"- ✗ `{err['path']}`: {err['error']}")
    return _result("plugins", "\n".join(lines), ok=not errors, svc=svc, data={"plugins": [m.to_dict() for m in manifests], "errors": errors})


def _cmd_help() -> dict:
    lines = ["**LOOP slash commands**", ""]
    for c in COMMANDS:
        lines.append(f"- `{c['usage']}` — {c['description']}")
    lines.append("")
    lines.append("Commands run against the same shared backend from both the GUI chat and the CLI, so model/provider/MCP/memory changes apply everywhere.")
    return _result("help", "\n".join(lines), data=catalog())


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------
async def execute_command(
    svc,
    text: str,
    *,
    surface: str = "gui",
    conversation_id: str | None = None,
) -> dict:
    """Execute one slash command against the shared services."""
    raw = (text or "").strip()
    if not raw.startswith("/"):
        return _result("", "Commands must start with `/`. Type `/help` to list them.", ok=False)
    body = raw[1:].strip()
    if not body:
        return _cmd_help()
    name = body.split(None, 1)[0].lower()
    rest = body[len(name):].strip()

    try:
        if name == "model":
            return _cmd_model(svc, rest)
        if name == "provider":
            return await _cmd_provider(svc, rest)
        if name == "mcp":
            return await _cmd_mcp(svc, rest)
        if name == "memory":
            return _cmd_memory(svc, rest, conversation_id)
        if name == "connectors":
            return _cmd_connectors(svc)
        if name == "mail":
            return await _cmd_mail(svc, rest)
        if name == "status":
            return _cmd_status(svc)
        if name == "agents":
            return _cmd_agents(svc, rest)
        if name == "history":
            return _cmd_history(svc)
        if name == "scan":
            return await asyncio.to_thread(_cmd_scan, svc, rest)
        if name == "schedule":
            return await asyncio.to_thread(_cmd_schedule, svc, rest)
        if name == "tasks":
            return await asyncio.to_thread(_cmd_tasks, svc, rest)
        if name == "voice":
            return await _cmd_voice(svc, rest)
        if name == "stt":
            return await _cmd_stt(svc, rest)
        if name == "mic":
            return await _cmd_mic(svc, rest)
        if name == "call":
            return await _cmd_call(svc, rest)
        if name == "computer":
            return await _cmd_computer(svc, rest)
        if name == "icons":
            return await _cmd_icons(svc, rest)
        if name == "image":
            return await _cmd_image(svc, rest)
        if name == "code":
            return await _cmd_code(svc, rest)
        if name == "agent":
            return _cmd_agent(svc, rest)
        if name == "workflow":
            return await asyncio.to_thread(_cmd_workflow, svc, rest)
        if name == "workflows":
            return await asyncio.to_thread(_cmd_workflows, svc, rest)
        if name == "record":
            return await _cmd_record(svc, rest)
        if name == "macro":
            return await _cmd_macro(svc, rest)
        if name == "reports":
            return _cmd_reports(svc, rest)
        if name == "notifications":
            return _cmd_notifications(svc, rest)
        if name == "permissions":
            return _cmd_permissions(svc)
        if name == "plan":
            return await _cmd_plan(svc, rest)
        if name == "team":
            return await _cmd_team(svc, rest)
        if name == "theme":
            return _cmd_theme(svc, rest)
        if name == "doctor":
            return _cmd_doctor(svc)
        if name == "plugins":
            return _cmd_plugins(svc, rest)
        if name == "skills":
            return _cmd_skills(svc, rest)
        if name == "storage":
            return _cmd_storage(svc, rest)
        if name == "clear":
            return _result("clear", "Chat context cleared. Memories are kept — use `/memory` to review them.", svc=svc, clear=True)
        if name == "help":
            return _cmd_help()
        if name in ("exit", "quit"):
            return _result(name, "Use the CLI /exit command to leave the terminal session.", ok=False, svc=svc)
    except LoopError as exc:
        return _result(name, f"{name} failed: {exc}", ok=False, svc=svc)
    except Exception as exc:  # noqa: BLE001 - surface a clean error to the caller
        return _result(name, f"{name} failed: {exc}", ok=False, svc=svc)

    return _result(name, f"Unknown command `/{name}`. Type `/help` to list available commands.", ok=False, svc=svc)
