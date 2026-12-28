"""LOOP — Autonomous AI Agent Platform.

CLI entry point with Rich-themed TUI and Textual-enhanced interface.
Preserves all existing backend: providers, adapters, connectors, agents, scanners,
email, computer use, file system, remediation, security, and database.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import signal
from pathlib import Path

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.syntax import Syntax
from rich.markdown import Markdown
from rich import print as rich_print
from rich.theme import Theme

from backend.core.config import get_settings
from backend.core.errors import LoopError, ProviderError, ProviderUnavailable, NotConfigured
from backend.core.logging import get_logger
from backend.services.container import get_services
from backend.services.selection import resolve_selection
from backend.schemas import ProviderUpdate

# ── Rich theme: minimalist monochrome (white & black) terminal aesthetic ──
LIGHT_THEME = Theme({
    "loop.brand": "bold #0a0a0a",
    "loop.user": "bold #0a0a0a",
    "loop.assistant": "bold #171717",
    "loop.dim": "#737373",
    "loop.faint": "#a3a3a3",
    "loop.accent": "bold #0a0a0a",
    "loop.ok": "bold #404040",
    "loop.err": "bold #0a0a0a",
    "loop.warn": "bold #525252",
    "loop.info": "#404040",
})

DARK_THEME = Theme({
    "loop.brand": "bold #ffffff",
    "loop.user": "bold #ededed",
    "loop.assistant": "bold #fafafa",
    "loop.dim": "#8a8a8a",
    "loop.faint": "#5a5a5a",
    "loop.accent": "bold #ffffff",
    "loop.ok": "bold #d4d4d4",
    "loop.err": "bold #ffffff",
    "loop.warn": "bold #bdbdbd",
    "loop.info": "#d4d4d4",
})

THEMES = {"light": LIGHT_THEME, "dark": DARK_THEME}

console = Console(theme=THEMES["dark"])
log = get_logger("cli")

# ---------------------------------------------------------------------------
# Provider/model resolution — FIXES the model-switching bug
# ---------------------------------------------------------------------------

def _resolve_provider_model(svc, provider_id: str | None, model: str | None) -> tuple[str, str, object]:
    """Resolve (provider_id, used_model, adapter) using proper provider-aware logic.

    This fixes the bug where /model mistral would change the displayed name
    but still send requests through the Gemini adapter.
    """
    pm = svc.providers

    # Determine the provider
    if provider_id:
        p = pm.get_provider(provider_id)
        if not p:
            raise NotConfigured(f"Provider '{provider_id}' not found.")
    else:
        # Use the first enabled provider
        providers = pm.list_providers()
        enabled = [p for p in providers if getattr(p, "enabled", True)]
        if not enabled:
            raise NotConfigured("No AI provider configured. Add one first.")
        p = enabled[0]
        provider_id = p.id

    # Get API key from vault
    api_key = get_vault().get(f"provider:{p.id}") or ""

    # Create the correct adapter for THIS provider's kind
    adapter = make_adapter(p.kind, p.base_url, p.timeout_s)

    # Resolve the model: explicit → provider default → catalog fallback → discovered
    used_model = model.strip() if model else ""

    if not used_model:
        used_model = p.default_model or ""

    if not used_model:
        # Try catalog fallback for this provider kind
        from backend.providers.catalog import load_catalog
        catalog = load_catalog()
        for m in catalog.get("models", []):
            if m.get("kind") == p.kind and m.get("id"):
                used_model = m["id"]
                break

    if not used_model:
        # Use provider's sensible fallback
        from backend.providers.manager import _fallback_model_for
        used_model = _fallback_model_for(p.kind) or ""

    if not used_model:
        # Last resort: ask the provider for its model list
        try:
            models = asyncio.run(adapter.list_models(api_key, p.headers or {}))
            if models:
                used_model = models[0]
        except Exception:
            pass

    if not used_model:
        raise NotConfigured(
            f"No model selected for provider {p.name}. Set a default model."
        )

    return provider_id, used_model, adapter


# Get the vault (lazy import to avoid circular deps)
def get_vault():
    from backend.core.secrets import get_vault as _gv
    return _gv()


# ---------------------------------------------------------------------------
# Slash-command implementations
# ---------------------------------------------------------------------------

async def _cmd_model(args: list, svc, con) -> None:
    """Handle /model — change model or list models."""
    if not args:
        # Show current model and prompt to change
        providers = svc.providers.list_providers()
        enabled = [p for p in providers if getattr(p, "enabled", True)]
        if enabled:
            p = enabled[0]
            con.print(f"Current provider: {p.name} ({p.kind})")
            con.print(f"Current model: {p.default_model or 'auto'}")
            con.print("[dim]Usage: /model <model-id>  or  /model provider/model-id[/dim]")
        else:
            con.print("[red]No provider configured.[/red]")
    else:
        user_input = args[0].strip()
        # Check if it's provider/model-id format
        if "/" in user_input:
            parts = user_input.split("/", 1)
            provider_name, model_id = parts[0], parts[1]
            # Try to find provider by name/kind
            providers = svc.providers.list_providers()
            enabled = [p for p in providers if getattr(p, "enabled", True)]
            target_provider = None
            for p in enabled:
                if p.name.lower() == provider_name.lower() or p.kind == provider_name:
                    target_provider = p
                    break
            if target_provider:
                # Update the provider's default model
                try:
                    svc.providers.update_provider(
                        target_provider.id,
                        ProviderUpdate(default_model=model_id),
                    )
                    con.print(f"[green]Model set to: {model_id} (provider: {target_provider.name})[/green]")
                except Exception as exc:
                    con.print(f"[red]Error:[/red] {exc}")
            else:
                con.print(f"[red]Provider '{provider_name}' not found.[/red]")
        else:
            # Just a model ID - try to find a provider that can use it
            new_model = user_input
            providers = svc.providers.list_providers()
            enabled = [p for p in providers if getattr(p, "enabled", True)]
            if enabled:
                p = enabled[0]
                try:
                    svc.providers.update_provider(
                        p.id,
                        ProviderUpdate(default_model=new_model),
                    )
                    con.print(f"[green]Model set to: {new_model}[/green]")
                except Exception as exc:
                    con.print(f"[red]Error setting model:[/red] {exc}")
            else:
                con.print("[red]No provider configured.[/red]")


async def _cmd_provider(args: list, svc, con) -> None:
    """Handle /provider — manage AI providers."""
    providers = svc.providers.list_providers()
    enabled = [p for p in providers if getattr(p, "enabled", True)]

    table = Table(title="AI Providers")
    table.add_column("ID", style="accent")
    table.add_column("Name")
    table.add_column("Kind")
    table.add_column("Model")
    table.add_column("Status")
    for p in enabled:
        status = p.last_status or "unknown"
        model = p.default_model or "auto"
        table.add_row(p.id[:8], p.name, p.kind, model, status)

    con.print(table)
    con.print("\n[dim]Commands:[/dim]")
    con.print("  /provider add <name> <kind> <base_url>  - Add provider")
    con.print("  /provider test <id>                      - Test connection")


async def _cmd_connectors(args: list, svc, con) -> None:
    """Handle /connectors — manage connectors."""
    from backend.connectors.manager import ConnectorManager
    cm = svc.connectors
    specs = cm.list_specs()
    accounts = cm.list_accounts()

    table = Table(title="Connectors")
    table.add_column("ID")
    table.add_column("Name")
    table.add_column("Auth Type")
    table.add_column("Accounts")

    for s in specs:
        n = sum(1 for a in accounts if a["connector_id"] == s["id"])
        table.add_row(s["id"], s["name"], s["auth_type"], str(n))

    con.print(table)


async def _cmd_mcp(args: list, svc, con) -> None:
    """Handle /mcp — MCP server management."""
    cm = svc.connectors
    accounts = cm.list_accounts()
    custom = [a for a in accounts if a["connector_id"] == "custom-api"]
    con.print(f"MCP/Connectors: {len(accounts)} accounts ({len(custom)} custom API)")


async def _cmd_attach(args: list, svc, con) -> None:
    """Handle /attach — attach a local file."""
    con.print("[loop.user]Enter file path to attach:[/loop.user]")
    path = con.input("[loop.accent]Path[/loop.accent] › ").strip().strip('"')
    if not path:
        return
    p = Path(path)
    if not p.exists():
        con.print(f"[red]File not found: {path}[/red]")
        return
    try:
        size = p.stat().st_size
        con.print(f"[loop.ok]Attached: {p.name} ({size:,} bytes)[/loop.ok]")
    except Exception:
        con.print(f"[loop.ok]Attached: {p.name}[/loop.ok]")


async def _cmd_scan(args: list, svc, con) -> None:
    """Handle /scan — scan a file or directory."""
    path = args[0] if args else con.input("[loop.accent]Enter path to scan[/loop.accent] › ").strip().strip('"')
    if not path:
        return
    con.print(f"[loop.dim]Scanning {path}...[/loop.dim]")
    try:
        from backend.services.container import get_services
        _svc = get_services()
        scan_id = _svc.scanner.create_scan(path, recursive=True)
        with con.status("[loop.dim]Scanning...[/loop.dim]", spinner="dots"):
            stats = _svc.scanner.scan_path(path, recursive=True, scan_id=scan_id)
        _print_scan_stats(stats)
        findings = _svc.scanner.get_scan(scan_id).get("findings", [])
        _print_findings(findings)
    except Exception as exc:
        con.print(f"[loop.err]Scan error:[/loop.err] {exc}")


def _print_scan_stats(stats: dict) -> None:
    table = Table(title="Scan summary")
    table.add_column("Metric"); table.add_column("Value")
    table.add_row("Files scanned", str(stats.get("scanned", 0)))
    table.add_row("Findings", str(stats.get("findings", 0)))
    for sev, n in (stats.get("by_severity") or {}).items():
        if n:
            table.add_row(f"  {sev}", str(n))
    table.add_row("Duration", f"{stats.get('duration_s', 0)}s")
    console.print(table)


async def _print_findings(findings: list) -> None:
    if not findings:
        console.print("[green]No findings.[/green]")
        return
    table = Table(title="Findings")
    for col in ("Severity", "Status", "Scanner", "File", "Category", "Evidence"):
        table.add_column(col)
    for f in findings:
        sev = f.get("severity", "Low")
        color = {"Critical": "red", "High": "red", "Medium": "yellow", "Low": "cyan", "Informational": "dim"}.get(sev, "")
        table.add_row(
            f"[{color}]{sev}[/]" if color else sev,
            f.get("detection_status", ""),
            f.get("scanner", ""),
            Path(f.get("file_name", "")).name,
            f.get("threat_category", ""),
            str(f.get("evidence", "")[:60]),
        )
    console.print(table)


async def _cmd_history(args: list, svc, con) -> None:
    """Handle /history — view previous conversations."""
    from backend.database.models import Conversation
    from sqlalchemy import select

    with svc.db.session() as s:
        rows = s.execute(
            select(Conversation).order_by(Conversation.updated_at.desc()).limit(20)
        ).scalars().all()

    if not rows:
        con.print("[dim]No previous conversations.[/dim]")
        return

    table = Table(title="Conversations")
    table.add_column("ID"); table.add_column("Title"); table.add_column("Agent"); table.add_column("Model"); table.add_column("Updated")
    for r in rows:
        model = r.model or "—"
        table.add_row(
            r.id[:8],
            r.title[:30],
            r.agent[:15],
            model[:20],
            r.updated_at.strftime("%m-%d %H:%M") if r.updated_at else "—",
        )
    con.print(table)


async def _cmd_agents(args: list, svc, con) -> None:
    """Handle /agents — display available agents."""
    from backend.agents.engine import AGENT_PERSONAS

    table = Table(title="Agents")
    table.add_column("Agent")
    table.add_column("Description")
    for name, desc in AGENT_PERSONAS.items():
        table.add_row(name, desc)
    con.print(table)


async def _cmd_email(args: list, svc, con) -> None:
    """Handle /email — search, draft, send emails."""
    cm = svc.connectors
    accounts = cm.list_accounts()
    email_accounts = [a for a in accounts if a.get("connector_id") in ("gmail", "google-workspace", "outlook")]

    if not email_accounts:
        con.print("[yellow]No email connectors configured.[/yellow]")
        return

    con.print("[loop.user]Email commands:[/loop.user]")
    con.print("  /email search   - search emails")
    con.print("  /email draft    - draft a reply")
    con.print("  /email send     - send approved message")


async def _cmd_clear(args: list, svc, con) -> None:
    """Handle /clear — clear conversation."""
    # Reset conversation state in the agent
    con.print("[loop.ok]Chat context cleared.[/loop.ok]")


async def _cmd_help(args: list, svc, con) -> None:
    """Handle /help — show available commands."""
    t = "loop.accent"
    lines = [
        "╭─ LOOP Commands ────────────────────────────────────────────╮",
        "│ /model       Change the active AI model                  │",
        "│ /provider    Manage AI providers                         │",
        "│ /connectors  Manage connected services                   │",
        "│ /mcp         MCP server management                       │",
        "│ /attach      Attach a local file                         │",
        "│ /scan        Scan a file or directory                    │",
        "│ /history     View previous conversations                 │",
        "│ /agents      Display available agents                    │",
        "│ /email       Search, draft, and send emails              │",
        "│ /clear       Clear the current conversation              │",
        "│ /help        Show available commands                     │",
        "│ /exit        Exit LOOP                                     │",
        "│ /status      Show LOOP status (providers, connectors)    │",
        "│ /settings    Configure LOOP preferences                  │",
        "│ /theme       Change terminal theme (light/dark)          │",
        "│ /compact     Toggle compact layout mode                  │",
        "╰────────────────────────────────────────────────────────────╯"
    ]
    con.print(Panel("\n".join(lines), title="Commands", border_style=t))


async def _cmd_exit(args: list, svc, con) -> bool:
    """Handle /exit — exit LOOP. Returns True to exit."""
    con.print("[loop.warn]Goodbye![/loop.warn]")
    return True


async def _cmd_stop(args: list, svc, con) -> None:
    """Handle /stop — stop an active task."""
    con.print("[loop.warn]Stop requested.[/loop.warn]")


async def _cmd_cancel(args: list, svc, con) -> None:
    """Handle /cancel — cancel an approved pending operation."""
    con.print("[loop.warn]Cancelled.[/loop.warn]")


async def _cmd_status(args: list, svc, con) -> None:
    """Handle /status — show LOOP status."""
    pm = svc.providers
    providers = pm.list_providers()
    enabled = [p for p in providers if getattr(p, "enabled", True)]

    con.print(Panel.fit("[bold cyan]LOOP Status[/bold cyan]", border_style="cyan"))

    if enabled:
        p = enabled[0]
        con.print(f"Provider: {p.name} ({p.kind})")
        con.print(f"Model: {p.default_model or 'auto'}")
        con.print(f"Status: {p.last_status or 'unknown'}")
    else:
        con.print("[red]No provider configured.[/red]")

    cm = svc.connectors
    accounts = cm.list_accounts()
    custom = [a for a in accounts if a["connector_id"] == "custom-api"]
    con.print(f"Connectors: {len(accounts)} accounts ({len(custom)} custom API)")

    dash = svc.scanner.dashboard()
    con.print(f"Scans: {dash['total_scans']} total, {dash['total_files_scanned']} files scanned")
    con.print(f"Findings: {dash['confirmed_detections']} confirmed, {dash['suspicious_files']} suspicious")


async def _cmd_settings(args: list, svc, con) -> None:
    """Handle /settings — configure LOOP."""
    con.print("[loop.dim]Use the GUI → Settings for full configuration.[/loop.dim]")
    con.print("[loop.dim]Or run: loop tui --theme dark --compact[/loop.dim]")


async def _cmd_theme(args: list, svc, con) -> None:
    """Handle /theme — change terminal theme."""
    pass  # handled by the theme toggle in the UI


async def _cmd_compact(args: list, svc, con) -> None:
    """Handle /compact — toggle compact layout."""
    pass


# ---------------------------------------------------------------------------
# Rich-based interactive TUI (the primary CLI interface)
# ---------------------------------------------------------------------------

def _provider_line(svc) -> str:
    """One-line summary of the active provider/model for the CLI header."""
    try:
        providers = svc.providers.list_providers()
        sel = resolve_selection(svc.db, svc.providers)
        if not sel.get("configured"):
            return "no provider configured — run `loop models add`"
        p = next((x for x in providers if x.id == sel.get("provider_id")), None)
        is_local = bool(p.is_local) if p else False
        return f"provider: {sel['provider_name']} · model: {sel.get('model') or 'auto'} · type: {'local' if is_local else 'cloud'}"
    except Exception:
        return ""


def _model_line(svc) -> str:
    """Show current model with a suggestion to change it."""
    try:
        sel = resolve_selection(svc.db, svc.providers)
        if not sel.get("configured"):
            return "no provider configured"
        return f"Current model: {sel.get('model') or 'auto'} · provider: {sel.get('provider_name')}"
    except Exception:
        return ""


def _mcp_status(svc) -> str:
    """Show MCP/Connector status."""
    try:
        accounts = svc.connectors.list_accounts()
        mcp_servers = svc.mcp.list_servers()
        return f"Connectors: {len(accounts)} accounts · MCP servers: {len(mcp_servers)}"
    except Exception:
        return ""


# Slash command menu display
def _show_slash_menu(con) -> None:
    """Display the slash-command autocomplete menu."""
    lines = [
        "╭─ Commands ─────────────────────────────────────────────╮",
        "│ /model       Change the active AI model                │",
        "│ /provider    Manage AI providers                       │",
        "│ /connectors  Manage connected services                 │",
        "│ /mcp         MCP server management                     │",
        "│ /attach      Attach a local file (images = vision)     │",
        "│ /run <cmd>   Run a terminal command (or !<cmd>)        │",
        "│ /connectors  List / add connector accounts             │",
        "│ /scan        Scan a file or directory                  │",
        "│ /history     View previous conversations               │",
        "│ /agents      Display available agents                  │",
        "│ /email       Search, draft, and send emails              │",
        "│ /clear       Clear the current conversation            │",
        "│ /help        Show available commands                   │",
        "│ /exit        Exit LOOP                                   │",
        "╰────────────────────────────────────────────────────────╯"
    ]
    con.print(Panel("\n".join(lines), title="Commands", border_style="loop.accent"))


def _run_scan(path: str, svc, con) -> None:
    """Run a security scan."""
    try:
        scan_id = svc.scanner.create_scan(path, recursive=True)
        with con.status("[loop.dim]Scanning...[/loop.dim]", spinner="dots"):
            stats = svc.scanner.scan_path(path, recursive=True, scan_id=scan_id)
        _print_scan_stats(stats)
        scan = svc.scanner.get_scan(scan_id)
        _print_findings(scan.get("findings", []))
    except Exception as exc:
        con.print(f"[loop.err]Error:[/loop.err] {exc}")


# ---------------------------------------------------------------------------
# Main interactive function
# ---------------------------------------------------------------------------

def _launch_tui(theme: str = "dark", compact: bool = False) -> None:
    """Launch the Textual chatbox. Falls back to the plain loop if Textual cannot run."""
    svc = get_services()
    try:
        from cli.ui.app import LoopApp
    except Exception as exc:  # noqa: BLE001 - optional dependency
        console.print(f"[yellow]Textual UI unavailable ({exc}); starting the plain terminal loop.[/yellow]")
        _plain_loop(svc, compact=compact)
        return
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        # Textual needs a real terminal; piped/redirected input cannot drive it.
        _plain_loop(svc, compact=compact)
        return
    try:
        app = LoopApp(svc, initial_theme=theme, compact=compact)
        app.run()
    except (KeyboardInterrupt, EOFError):
        return
    except Exception as exc:  # noqa: BLE001 - broken/unsupported terminal
        console.print(
            f"[yellow]The full-screen UI could not start in this terminal ({exc}); "
            "starting the plain terminal loop.[/yellow]"
        )
        _plain_loop(svc, compact=compact)


def interactive(theme: str = "dark", compact: bool = False):
    """Interactive terminal agent — launches the LOOP Textual chatbox."""
    _launch_tui(theme=theme, compact=compact)
    return


def _plain_shell(svc, command: str) -> str | None:
    """Run ``!command`` in the plain loops via the shared run_command tool."""
    command = (command or "").strip()
    if not command:
        return None
    perms = {"filesystem.read", "filesystem.write", "shell.exec", "connector.read", "provider.read", "memory.read", "memory.write", "scanner.run", "scanner.read"}
    try:
        result = asyncio.run(svc.tools.execute("run_command", {"command": command, "timeout_s": 120}, granted_permissions=perms, approved=True))
    except Exception as exc:  # noqa: BLE001
        return f"**Command failed** — {exc}"
    if not isinstance(result, dict) or result.get("error"):
        return f"**Command failed** — {(result or {}).get('error', 'unexpected result')}"
    out = (result.get("stdout") or "").rstrip()
    err = (result.get("stderr") or "").rstrip()
    parts = [f"`$ {command}` → exit **{result.get('exit_code')}**"]
    if out:
        parts += ["```", out[-8000:], "```"]
    if err:
        parts += ["**stderr**", "```", err[-4000:], "```"]
    return "\n".join(parts)


def _plain_loop(svc, compact: bool = False):
    """Fallback terminal loop used only when Textual is not installed."""
    from rich.markdown import Markdown as RichMarkdown

    con = Console(theme=THEMES["dark"])
    con.print("[bold cyan]LOOP[/bold cyan] [dim]plain mode — /help · /exit[/dim]")
    conversation_id = None
    while True:
        try:
            user_input = con.input("[cyan]you[/cyan] › ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not user_input:
            continue
        if user_input in ("/exit", "/quit"):
            break
        if user_input == "/help":
            _show_slash_menu(con)
            continue
        if user_input.startswith("!") or user_input.startswith("/run "):
            cmd = user_input[1:] if user_input.startswith("!") else user_input[5:]
            shell_result = _plain_shell(svc, cmd.strip())
            if shell_result is not None:
                con.print(RichMarkdown(shell_result))
            continue
        try:
            with con.status("[dim]thinking…[/dim]", spinner="dots"):
                result = asyncio.run(svc.agent.run(conversation_id=conversation_id, message=user_input))
            conversation_id = result.get("conversation_id")
            con.print(RichMarkdown(result.get("content", "")))
        except LoopError as exc:
            con.print(f"[red]Error:[/red] {exc}")


# Legacy alias kept for anything importing ``interactive`` from older builds.
def interactive_legacy(theme: str = "dark", compact: bool = False):
    """Interactive terminal agent (Rich-themed, opencode-style)."""
    from rich.markdown import Markdown

    con = Console(theme=THEMES.get(theme, LIGHT_THEME))
    svc = get_services()
    current_model = _model_line(svc)
    mcp_status = _mcp_status(svc)

    if not compact:
        con.print(Panel.fit(
            f"[loop.brand]∞✦ LOOP[/loop.brand]  ·  Autonomous AI Agent Platform\n"
            f"[loop.dim]Type /help for commands, /model to change model, /mcp for connector status.[/loop.dim]\n"
            f"{current_model}",
            border_style="loop.accent", padding=(0, 2),
        ))
        line = _provider_line(svc)
        if line:
            con.print(f"  [loop.dim]{line}[/loop.dim]")
        con.print()
        if mcp_status:
            con.print(f"[loop.faint]{mcp_status}[/loop.faint]")
    else:
        con.print("[loop.brand]∞✦ LOOP[/loop.brand] [loop.dim](compact) · /help · /exit[/loop.dim]")

    conversation_id = None
    while True:
        try:
            user_input = con.input("[loop.accent]you[/loop.accent] › ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not user_input:
            continue
        if user_input in ("/exit", "/quit"):
            break
        if user_input in ("/theme", "/compact"):
            # Handled by the TUI theme/layout flags; nothing persistent to change.
            continue
        if user_input.startswith("/"):
            # All slash commands run through the shared command service used by
            # the GUI, so CLI and browser see the same providers, connections,
            # MCP servers and cross-thread memory.
            from backend.commands import execute_command

            if user_input.strip() == "/models":
                user_input = "/model"
            result = asyncio.run(execute_command(svc, user_input, surface="cli", conversation_id=conversation_id))
            if result.get("ok"):
                con.print(Markdown(result.get("output", "")))
            else:
                con.print(f"[loop.err]{result.get('output', 'Command failed.')}[/loop.err]")
            if result.get("clear"):
                conversation_id = None
            continue
        try:
            with con.status("[loop.dim]thinking...[/loop.dim]", spinner="dots"):
                result = asyncio.run(svc.agent.run(conversation_id=conversation_id, message=user_input))
            conversation_id = result.get("conversation_id")
            if not compact:
                con.print(f"[loop.assistant]LOOP[/loop.assistant]")
            con.print(Markdown(result.get("content", "")))
            if result.get("status") == "awaiting_approval":
                proposal = result.get("proposal") or []
                for p in proposal:
                    con.print(f"  [loop.warn]•[/loop.warn] {p['tool']} — {p['description']}")
                try:
                    answer = con.input("[loop.warn]Approve these actions? [y/N][/yellow] ").strip().lower()
                except (EOFError, KeyboardInterrupt):
                    answer = "n"
                if answer in ("y", "yes"):
                    with con.status("[loop.dim]approved — running...[/loop.dim]", spinner="dots"):
                        result = asyncio.run(svc.agent.run(
                            conversation_id=conversation_id,
                            message=user_input,
                            approved_actions=[{"tool": p["tool"], "args": p.get("args", {})} for p in proposal],
                            resume=True,
                        ))
                    conversation_id = result.get("conversation_id")
                    con.print(Markdown(result.get("content", "")))
                else:
                    con.print("[loop.dim]Declined — nothing was executed.[/dim]")
        except LoopError as exc:
            con.print(f"[loop.err]Error:[/loop.err] {exc}")


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

app = typer.Typer(name="loop", help="LOOP — Autonomous AI Agent Platform", add_completion=False)


@app.callback(invoke_without_command=True)
def main(
    gui: bool = False,
    theme: str = typer.Option("dark", "--theme", "-t", help="Terminal theme: light or dark"),
    compact: bool = typer.Option(False, "--compact", help="Compact layout with minimal chrome"),
    ctx: typer.Context = None,
):
    """LOOP main entry point."""
    if ctx is not None and ctx.invoked_subcommand is None:
        if gui:
            serve()
        else:
            interactive(theme=theme, compact=compact)


@app.command()
def tui(
    theme: str = typer.Option("dark", "--theme", "-t", help="Terminal theme: light or dark"),
    compact: bool = typer.Option(False, "--compact", help="Compact layout with minimal chrome"),
):
    """Launch the interactive terminal agent (CLI version of the GUI)."""
    interactive(theme=theme, compact=compact)


@app.command()
def serve(host: str = None, port: int = None, reload: bool = False):
    """Start the LOOP local server (API + GUI)."""
    import uvicorn
    from backend.core.config import get_settings

    settings = get_settings()
    h = host or settings.host
    p = port or settings.port
    console.print(Panel.fit(
        f"[bold cyan]LOOP[/bold cyan] server starting\n"
        f"GUI/API: [bold]http://{h}:{p}[/bold]\n"
        f"API docs: http://{h}:{p}/api/docs",
        border_style="cyan"))
    uvicorn.run("backend.api.app:app", host=h, port=p, reload=reload, log_level="info")


# ── Existing commands (scan, models, connectors, etc.) ─────────────────────

@app.command("scan")
def scan_top(
    path: str = typer.Argument(..., help="File or directory to scan"),
    recursive: bool = typer.Option(True, "--recursive/--no-recursive"),
    report: str = typer.Option(None, "--report", help="Write JSON report to this path"),
):
    """Scan a file or directory for threats and vulnerabilities."""
    _run_scan(path, recursive, report)


# ── Models commands ───────────────────────────────────────────────────────

models_app = typer.Typer(help="AI provider and model commands.", no_args_is_help=True)
app.add_typer(models_app, name="models")


@models_app.command("providers")
def models_providers():
    providers = get_services().providers.list_providers()
    table = Table(title="AI Providers")
    for col in ("Name", "Kind", "Base URL", "Model", "Key", "Status"):
        table.add_column(col)
    for p in providers:
        table.add_row(p.name, p.kind, p.base_url, p.default_model, "✓" if p.has_key else "—", p.last_status)
    console.print(table)


@models_app.command("add")
def models_add(
    name: str = typer.Option("", "--name", "-n", help="Display name (defaults to the preset name)"),
    kind: str = typer.Option("", "--kind", "-k", help="Provider preset: openai, anthropic, gemini, openrouter, groq, deepseek, ollama, custom, … (omit to pick interactively)"),
    base_url: str = typer.Option("", "--base-url", "-u", help="API base URL (preset default if omitted)"),
    api_key: str = typer.Option("", "--api-key", help="API key — stored in the encrypted vault only"),
    model: str = typer.Option("", "--model", "-m", help="Default model for this provider"),
    auth_method: str = typer.Option("", "--auth-method", help="bearer | x-api-key | query-key | none | custom-header"),
    auth_header: str = typer.Option("", "--auth-header", help="Header name for custom-header auth"),
    api_format: str = typer.Option("", "--api-format", help="openai | anthropic | gemini (auto from kind if omitted)"),
    test: bool = typer.Option(True, "--test/--no-test", help="Test the connection after saving"),
    activate: bool = typer.Option(True, "--activate/--no-activate", help="Make it the active provider/model"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Accept defaults without prompting"),
):
    """Add an AI provider and its model from a preset or a custom endpoint."""
    from cli.ui.modals import LOCAL_PRESETS, preset_model, provider_presets
    from backend.schemas import ProviderCreate
    from backend.services.selection import set_selection

    svc = get_services()
    presets = provider_presets()
    if not kind:
        kinds = list(presets.keys())
        if yes or not sys.stdin.isatty():
            kind = "openai_compatible"
        else:
            console.print("[dim]Provider presets:[/dim] " + ", ".join(kinds))
            default_kind = "openai" if "openai" in presets else kinds[0]
            kind = typer.prompt("Provider kind", default=default_kind).strip().lower()
    if kind not in presets:
        if not base_url:
            console.print(f"[red]Unknown provider kind:[/red] {kind}")
            console.print("[dim]Known presets:[/dim] " + ", ".join(presets.keys()))
            raise typer.Exit(1)
        presets[kind] = {"name": name or kind, "kind": kind, "base_url": base_url, "api_format": "openai", "auth_method": "bearer"}
    preset = presets[kind]
    is_custom = kind in ("custom", "openai_compatible", "custom-openai")
    if not base_url:
        base_url = preset.get("base_url", "")
    if not base_url:
        base_url = typer.prompt("Base URL (e.g. https://api.example.com/v1)") if not yes else ""
    if not base_url or not base_url.startswith(("http://", "https://")):
        console.print("[red]A valid http(s) base URL is required.[/red]")
        raise typer.Exit(1)
    if not name:
        name = preset.get("name") or kind
    if not model:
        model = preset_model(kind) or ""
        if not model and (is_custom or not yes):
            model = typer.prompt("Default model (e.g. gpt-4o-mini)", default=model).strip()
    if not auth_method:
        auth_method = preset.get("auth_method", "bearer")
    if not api_format:
        api_format = preset.get("api_format", "openai")
    if auth_method == "custom-header" and not auth_header:
        auth_header = typer.prompt("Custom auth header name").strip()
    if not api_key and not yes and sys.stdin.isatty() and not preset.get("is_local"):
        api_key = typer.prompt("API key (leave empty for keyless/local)", default="", hide_input=True).strip()
    data = ProviderCreate(
        name=name, kind=kind, base_url=base_url.rstrip("/"), auth_method=auth_method,
        auth_header=auth_header, api_format=api_format, api_key=api_key or None,
        default_model=model, is_local=bool(preset.get("is_local", False)),
    )
    try:
        provider = svc.providers.create_provider(data)
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]Could not add provider:[/red] {exc}")
        raise typer.Exit(1)
    console.print(f"[green]Provider '{provider.name}' added[/green] [dim](id={provider.id}, {provider.kind}, {provider.api_format})[/dim]")
    if model:
        console.print(f"[green]Model '{model}' registered as the default for {provider.name}.[/green]")
    if activate:
        set_selection(svc.db, svc.providers, provider_id=provider.id, model=model or None)
        console.print(f"[green]Active selection → {provider.name} / {model or '(provider default)'}[/green]")
    if test:
        result = asyncio.run(svc.providers.test_connection(provider.id))
        if result.get("ok"):
            console.print(f"[green]✓ Connection OK[/green] ({len(result.get('models') or [])} models listed)")
        else:
            console.print(f"[yellow]! Connection test failed:[/yellow] {result.get('error', 'no response')}")


@models_app.command("set-default")
def models_set_default(
    provider: str = typer.Argument(..., help="Provider id, name, kind or id prefix"),
    model: str = typer.Option("", "--model", "-m", help="Model id (prompted if omitted)"),
):
    """Set the active provider and model (also persisted for the TUI/GUI)."""
    from backend.services.selection import resolve_selection, set_selection

    svc = get_services()
    selection = set_selection(svc.db, svc.providers, provider_id=provider, model=model or None)
    if not selection.get("configured"):
        console.print(f"[red]Provider not found:[/red] {provider}")
        raise typer.Exit(1)
    chosen = model or selection.get("model") or ""
    if not chosen and sys.stdin.isatty() and not model:
        chosen = typer.prompt("Model id", default="").strip()
        if chosen:
            selection = set_selection(svc.db, svc.providers, provider_id=selection.get("provider_id"), model=chosen)
    if not chosen:
        console.print("[yellow]No model set — pass --model <id> or use `loop models add-model`.[/yellow]")
    console.print(f"[green]Active → {selection.get('provider_name')} / {selection.get('model') or 'no model'}[/green]")


@models_app.command("add-model")
def models_add_model(
    provider: str = typer.Argument(..., help="Provider id, name, kind or id prefix"),
    model: str = typer.Argument(..., help="Model id to add as the provider default"),
    activate: bool = typer.Option(True, "--activate/--no-activate", help="Also make this the active model"),
):
    """Add (or change) the default model for an existing provider."""
    from backend.schemas import ProviderUpdate
    from backend.services.selection import set_selection

    svc = get_services()
    target = next(
        (p for p in svc.providers.list_providers()
         if p.id == provider or p.id.startswith(provider)
         or (p.name or "").lower() == provider.lower()
         or (p.kind or "").lower() == provider.lower()),
        None,
    )
    if target is None:
        console.print(f"[red]Provider not found:[/red] {provider}")
        console.print("[dim]See `loop models providers`.[/dim]")
        raise typer.Exit(1)
    updated = svc.providers.update_provider(target.id, ProviderUpdate(default_model=model.strip()))
    console.print(f"[green]{updated.name}: default model → {updated.default_model}[/green]")
    if activate:
        selection = set_selection(svc.db, svc.providers, provider_id=updated.id, model=updated.default_model)
        console.print(f"[green]Active → {selection.get('provider_name')} / {selection.get('model')}[/green]")


@models_app.command("list")
def models_list():
    catalog = get_services().providers.catalog()
    table = Table(title="Model catalog")
    for col in ("Provider", "Model", "Label", "Context"):
        table.add_column(col)
    for m in catalog.get("models", []):
        table.add_row(m["kind"], m["id"], m.get("label", ""), str(m.get("context", "")))
    console.print(table)


@models_app.command("test")
def models_test(provider_id: str = typer.Argument(None)):
    """Test provider connection(s)."""
    svc = get_services()
    ids = [provider_id] if provider_id else [p.id for p in svc.providers.list_providers()]
    for pid in ids:
        result = asyncio.run(svc.providers.test_connection(pid))
        provider = svc.providers.get_provider(pid)
        name = provider.name if provider else pid
        if result["ok"]:
            console.print(f"[green]✓ {name}: connected[/green] ({len(result['models'])} models)")
        else:
            console.print(f"[red]✗ {name}: {result['error']}[/red]")


# ── Connectors commands ───────────────────────────────────────────────────

connectors_app = typer.Typer(help="Connector and account commands.", no_args_is_help=True)
app.add_typer(connectors_app, name="connectors")


@connectors_app.command("list")
def connectors_list():
    specs = get_services().connectors.list_specs()
    accounts = get_services().connectors.list_accounts()
    table = Table(title="Connectors")
    for col in ("ID", "Name", "Auth", "Accounts"):
        table.add_column(col)
    for s in specs:
        n = sum(1 for a in accounts if a["connector_id"] == s["id"])
        table.add_row(s["id"], s["name"], s["auth_type"], str(n))
    console.print(table)


@connectors_app.command("configure")
def connectors_configure(connector_id: str = typer.Argument(...)):
    """Interactive connector setup (e.g., google-drive)."""
    svc = get_services()
    specs = {s["id"]: s for s in svc.connectors.list_specs()}
    if connector_id not in specs:
        console.print(f"[red]Unknown connector:[/red] {connector_id}")
        raise typer.Exit(1)
    spec = specs[connector_id]
    console.print(Panel(spec["setup_help"] or "Follow the connector documentation.", title=spec["name"]))
    if spec["auth_type"] == "oauth2":
        client_id = typer.prompt("OAuth client_id")
        client_secret = typer.prompt("OAuth client_secret", hide_input=True)
        acc = svc.connectors.create_account(connector_id, connector_id, {"client_id": client_id}, client_secret=client_secret)
        console.print(f"[green]Account created (id={acc['id']}).[/green]")
        console.print("Start the server (loop serve), open the GUI → Connectors → Authorize to complete OAuth.")
    elif connector_id == "jira":
        base_url = typer.prompt("Jira site URL (e.g. https://your-domain.atlassian.net)")
        email = typer.prompt("Atlassian account email")
        token = typer.prompt("Jira API token", hide_input=True)
        acc = svc.connectors.create_account(connector_id, connector_id, {"base_url": base_url.rstrip("/"), "email": email}, client_secret=token)
        console.print(f"[green]Account created (id={acc['id']}).[/green]")
        result = asyncio.run(svc.connectors.test(acc["id"]))
        console.print("[green]✓ Connection OK[/green]" if result.get("ok") else f"[yellow]! Connection test failed:[/yellow] {result.get('error', 'no response')}")
    elif spec["auth_type"] == "api_key" and connector_id != "custom-api":
        token = typer.prompt("API token", hide_input=True)
        acc = svc.connectors.create_account(connector_id, connector_id, {}, client_secret=token)
        console.print(f"[green]Account created (id={acc['id']}).[/green]")
        result = asyncio.run(svc.connectors.test(acc["id"]))
        console.print("[green]✓ Connection OK[/green]" if result.get("ok") else f"[yellow]! Connection test failed:[/yellow] {result.get('error', 'no response')}")
    else:
        config = {}
        acc = svc.connectors.create_account(connector_id, connector_id, config)
        console.print(f"[green]Account created (id={acc['id']}).[/green]")


@connectors_app.command("add")
def connectors_add(
    connector_id: str = typer.Argument("", help="Connector preset id or name (e.g. github, notion, gmail, custom-api). Omit to pick."),
    name: str = typer.Option("", "--name", "-n", help="Account name"),
    base_url: str = typer.Option("", "--base-url", "-u", help="Base URL (custom-api / jira)"),
    api_key: str = typer.Option("", "--api-key", "-k", help="API key / token — stored in the encrypted vault"),
    email: str = typer.Option("", "--email", help="Account email (jira)"),
    auth_type: str = typer.Option("", "--auth-type", help="Custom API auth: bearer | header | query | basic | none"),
    auth_header: str = typer.Option("", "--auth-header", help="Header/query parameter name for custom API auth"),
    test_path: str = typer.Option("", "--test-path", help="Path used to test a custom API (e.g. /models)"),
    class_path: str = typer.Option("", "--class-path", help="Register a custom connector class: package.module:ClassName"),
    test: bool = typer.Option(True, "--test/--no-test", help="Test the connection after creating the account"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Accept defaults / skip prompts"),
):
    """Add a connector account from a preset, a custom REST API or a custom connector class."""
    svc = get_services()
    specs = {s["id"]: s for s in svc.connectors.list_specs()}
    if class_path:
        cid = connector_id or name or class_path.rsplit(":", 1)[-1].lower()
        try:
            reg = svc.connectors.register_custom_connector(cid, class_path, display_name=name or None, auth_type=auth_type or "api_key")
        except Exception as exc:  # noqa: BLE001
            console.print(f"[red]Could not register custom connector:[/red] {exc}")
            raise typer.Exit(1)
        console.print(f"[green]Custom connector '{cid}' registered[/green] [dim]({class_path})[/dim]")
        specs[cid] = svc.connectors.get_spec(cid) or reg["spec"]
        connector_id = cid
    if not connector_id:
        ids = list(specs.keys())
        if yes or not sys.stdin.isatty():
            console.print("[red]Pass a connector id (e.g. github, notion, custom-api).[/red]")
            console.print("[dim]Available:[/dim] " + ", ".join(ids))
            raise typer.Exit(1)
        console.print("[dim]Available connectors:[/dim] " + ", ".join(ids))
        connector_id = typer.prompt("Connector id", default="custom-api").strip().lower()
    match = specs.get(connector_id) or next(
        (s for s in specs.values() if (s.get("name") or "").lower() == connector_id.lower() or s["id"].startswith(connector_id)), None
    )
    if not match:
        console.print(f"[red]Unknown connector:[/red] {connector_id}")
        console.print("[dim]Available:[/dim] " + ", ".join(specs.keys()))
        raise typer.Exit(1)
    cid = match["id"]
    auth_type_kind = match.get("auth_type", "api_key")
    if not name:
        name = cid if yes else typer.prompt("Account name", default=cid).strip() or cid
    config: dict = {}
    secret: str | None = None
    if cid == "custom-api":
        if not base_url:
            if yes:
                console.print("[red]--base-url is required for custom-api.[/red]")
                raise typer.Exit(1)
            base_url = typer.prompt("Base URL (e.g. https://api.example.com)")
        config = {
            "base_url": base_url.rstrip("/"),
            "auth_type": auth_type or ("bearer" if yes else typer.prompt("Auth type (bearer|header|query|basic|none)", default="bearer").strip()),
            "auth_header": auth_header,
            "test_path": test_path,
        }
        if not api_key and not yes and sys.stdin.isatty() and config["auth_type"] != "none":
            api_key = typer.prompt("API key / token", hide_input=True, default="").strip()
        secret = api_key or None
    elif cid == "jira":
        if not base_url and not yes:
            base_url = typer.prompt("Jira site URL (e.g. https://your-domain.atlassian.net)")
        if not email and not yes:
            email = typer.prompt("Atlassian account email")
        config = {"base_url": base_url.rstrip("/"), "email": email}
        if not api_key and not yes and sys.stdin.isatty():
            api_key = typer.prompt("Jira API token", hide_input=True).strip()
        secret = api_key or None
    elif auth_type_kind == "api_key":
        if not api_key and not yes and sys.stdin.isatty():
            api_key = typer.prompt("API token", hide_input=True).strip()
        secret = api_key or None
    elif auth_type_kind == "oauth2":
        if not api_key and not yes and sys.stdin.isatty():
            console.print("[dim]OAuth2 connectors need a client id/secret. Enter the client_id now; finish OAuth in the GUI (loop serve).[/dim]")
            client_id = typer.prompt("OAuth client_id", default="").strip()
            if client_id:
                config["client_id"] = client_id
        if api_key:
            config["client_id"] = api_key
            secret = None
        secret = secret or None
    try:
        acc = svc.connectors.create_account(cid, name, config, client_secret=secret)
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]Could not add connector account:[/red] {exc}")
        raise typer.Exit(1)
    console.print(f"[green]{match['name']} account '{name}' added[/green] [dim](id={acc['id']})[/dim]")
    if auth_type_kind == "oauth2":
        console.print("[dim]Run `loop serve` and open the GUI → Connectors → Authorize to finish OAuth.[/dim]")
    if test:
        result = asyncio.run(svc.connectors.test(acc["id"]))
        if result.get("ok"):
            console.print("[green]✓ Connection OK[/green]")
        else:
            console.print(f"[yellow]! Connection test failed:[/yellow] {result.get('error', 'no response')}")


@connectors_app.command("add-custom")
def connectors_add_custom(
    name: str = typer.Option(..., "--name", "-n", prompt="Account name"),
    base_url: str = typer.Option(..., "--base-url", "-u", prompt="Base URL (e.g. https://api.example.com)"),
    api_key: str = typer.Option("", "--api-key", "-k", prompt="API key / token", hide_input=True),
    auth_type: str = typer.Option("bearer", "--auth-type", help="bearer | header | query | basic | none"),
    auth_header: str = typer.Option("", "--auth-header", help="Header/query parameter name (header/query auth)"),
    test_path: str = typer.Option("", "--test-path", help="Path used for the connection test (e.g. /models)"),
):
    """Add a custom API connector using a base URL + API key/token."""
    svc = get_services()
    config = {"base_url": base_url.rstrip("/"), "auth_type": auth_type, "auth_header": auth_header, "test_path": test_path}
    acc = svc.connectors.create_account("custom-api", name, config, client_secret=api_key or None)
    console.print(f"[green]Custom connector '{name}' created (id={acc['id']}).[/green]")
    result = asyncio.run(svc.connectors.test(acc["id"]))
    if result.get("ok"):
        console.print("[green]✓ Connection OK[/green]")
    else:
        console.print(f"[yellow]! Connection test failed:[/yellow] {result.get('error', 'no response')}")


@connectors_app.command("accounts")
def connectors_accounts():
    """List connector accounts with their IDs."""
    accounts = get_services().connectors.list_accounts()
    table = Table(title="Connector accounts")
    for col in ("ID", "Name", "Connector", "Status", "Enabled"):
        table.add_column(col)
    for a in accounts:
        table.add_row(a["id"][:8], a["name"], a["connector_id"], a["status"], "yes" if a["enabled"] else "no")
    console.print(table)


@connectors_app.command("run")
def connectors_run(
    account_id: str = typer.Argument(..., help="Connector account id (or prefix)"),
    action: str = typer.Argument(..., help="Action id (e.g. request, ping)"),
    params: str = typer.Option("{}", "--params", "-p", help="JSON parameters"),
    approve: bool = typer.Option(False, "--approve", help="Approve modifying actions"),
):
    """Run an action on a connector account from the CLI."""
    svc = get_services()
    accounts = svc.connectors.list_accounts()
    match = next((a for a in accounts if a["id"] == account_id or a["id"].startswith(account_id)), None)
    if not match:
        console.print(f"[red]Connector account not found:[/red] {account_id}")
        raise typer.Exit(1)
    try:
        parsed = json.loads(params)
    except json.JSONDecodeError as exc:
        console.print(f"[red]Invalid JSON params:[/red] {exc}")
        raise typer.Exit(1)
    try:
        result = asyncio.run(svc.connectors.execute(match["id"], action, parsed, approved=approve))
        console.print_json(data=result)
    except Exception as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(1)


# ── Chat history ──────────────────────────────────────────────────────────

chat_app = typer.Typer(help="Chat history commands.", no_args_is_help=True)
app.add_typer(chat_app, name="chat")


@chat_app.command("list")
@chat_app.command("history")
def chat_list():
    from backend.database.models import Conversation
    from sqlalchemy import select

    svc = get_services()
    with svc.db.session() as s:
        rows = s.execute(select(Conversation).order_by(Conversation.updated_at.desc()).limit(30)).scalars().all()
    table = Table(title="Conversations")
    for col in ("ID", "Title", "Agent", "Updated"):
        table.add_column(col)
    for r in rows:
        table.add_row(r.id[:8], r.title, r.agent, r.updated_at.isoformat() if r.updated_at else "")
    console.print(table)


# ── Files ─────────────────────────────────────────────────────────────────

files_app = typer.Typer(help="Authorized directory commands.", no_args_is_help=True)
app.add_typer(files_app, name="files")


@files_app.command("allow")
def files_allow(path: str = typer.Argument(..., help="Directory to authorize")):
    """Authorize a directory for scanning and file operations."""
    try:
        p = get_services().authorize_dir(path)
        console.print(f"[green]Authorized:[/green] {p}")
    except NotADirectoryError as exc:
        console.print(f"[red]Error:[/red] {exc}")
        raise typer.Exit(1)


@files_app.command("list")
def files_list():
    console.print(get_services().settings.allowed_dirs)


# ── Status ────────────────────────────────────────────────────────────────

@app.command("status")
def status():
    """Show LOOP status."""
    _print_status()


def _print_status():
    svc = get_services()
    dash = svc.scanner.dashboard()
    providers = svc.providers.list_providers()
    console.print(Panel.fit("[bold cyan]LOOP status[/bold cyan]", border_style="cyan"))
    console.print(f"Data dir: {svc.settings.data_dir}")
    console.print(f"Providers: {len(providers)} configured, {sum(1 for p in providers if p.last_status == 'ok')} connected")
    console.print(f"Scans: {dash['total_scans']} total, {dash['total_files_scanned']} files scanned")
    console.print(f"Findings: {dash['confirmed_detections']} confirmed, {dash['suspicious_files']} suspicious, {dash['vulnerabilities']} vulnerabilities")
    console.print(f"Quarantined: {dash['files_quarantined']}, Remediated: {dash['files_remediated']}")


# ── Remediate ─────────────────────────────────────────────────────────────

@app.command()
def remediate(
    path: str = typer.Argument(..., help="File or directory with findings"),
    output: str = typer.Option("./cleaned", "--output", "-o", help="Output directory for sanitized copies"),
    apply: bool = typer.Option(False, "--apply", help="Apply remediation (default: preview only)"),
):
    """Generate sanitized copies of files with findings."""
    svc = get_services()
    try:
        svc.authorize_dir(output)
    except NotADirectoryError:
        Path(output).mkdir(parents=True, exist_ok=True)
        svc.authorize_dir(output)
    scan = _run_scan(path, recursive=True)
    findings = [f for f in scan.get("findings", []) if f.get("auto_remediable") or f.get("detection_status") == "suspicious"]
    if not findings:
        console.print("[yellow]No remediable findings.[/yellow]")
        return
    from collections import defaultdict
    by_file: dict[str, list[dict]] = defaultdict(list)
    for f in findings:
        by_file[f["file_path"]].append(f)
    for file_path, file_findings in by_file.items():
        proposal = svc.remediation.propose_combined(file_findings, output)
        name = Path(file_path).name
        if not proposal.automatable:
            console.print(f"[yellow]Not automatable:[/yellow] {name} — {proposal.reason}")
            continue
        console.print(Panel(proposal.patch or "(no diff)", title=f"Proposed patch for {name}"))
        if apply:
            result = svc.remediation.apply(proposal)
            svc.remediation.record(scan["id"], result)
            console.print(f"[green]{result.status}[/green] → {result.output_path}")
        else:
            console.print("[dim]Preview only. Re-run with --apply to write sanitized copies.[/dim]")


# ── Scheduling agent ──────────────────────────────────────────────────────

@app.command("schedule")
def schedule_cmd(
    text: str = typer.Argument("", help="Natural-language schedule, e.g. \"remind me to check email every morning at 9\""),
    confirm: bool = typer.Option(False, "--confirm", help="Save even an ambiguous schedule"),
    tz: str = typer.Option("UTC", "--tz", help="IANA timezone, e.g. Asia/Kolkata"),
):
    """Create a scheduled task from plain English (or list tasks when empty)."""
    svc = get_services()
    if not text:
        tasks = svc.schedules.list()
        table = Table(title="Scheduled tasks")
        for col in ("ID", "Name", "When", "Kind", "Status", "Next run"):
            table.add_column(col)
        for t in tasks:
            table.add_row(t["id"][:8], t["name"], t["when"], t["kind"], t["last_status"], str(t["next_run"] or "—"))
        console.print(table)
        return
    result = svc.schedules.create(text, timezone_name=tz, confirm=confirm)
    if not result.get("created"):
        preview = result.get("preview") or {}
        console.print(Panel(
            f"{result.get('reason')}\n\nUnderstood: [bold]{preview.get('when_text')}[/bold]"
            f"\nAction: {preview.get('name')} ({preview.get('kind')})\n\n"
            f"Re-run with --confirm to save it.",
            title="Confirm schedule", border_style="yellow",
        ))
        return
    task = result["task"]
    console.print(f"[green]Scheduled[/green] {task['name']} — {task['when']} ({task['timezone']})")
    if task.get("requires_approval"):
        console.print("[yellow]This task changes something outside LOOP. It stays disabled until you approve it (GUI → Scheduler).[/yellow]")


@app.command("tasks")
def tasks_cmd(action: str = typer.Argument("list"), task_id: str = typer.Argument("")):
    """List or manage scheduled tasks: list | pause | resume | run | delete <id>."""
    svc = get_services()
    tasks = svc.schedules.list()
    if action == "list":
        table = Table(title="Scheduled tasks")
        for col in ("ID", "Name", "When", "Status", "Next run"):
            table.add_column(col)
        for t in tasks:
            table.add_row(t["id"][:8], t["name"], t["when"], t["last_status"], str(t["next_run"] or "—"))
        console.print(table)
        return
    match = next((t for t in tasks if t["id"] == task_id or t["id"].startswith(task_id)), None)
    if not match:
        console.print(f"[red]Task not found:[/red] {task_id}")
        raise typer.Exit(1)
    if action == "pause":
        svc.schedules.pause(match["id"])
    elif action == "resume":
        svc.schedules.resume(match["id"])
    elif action == "delete":
        svc.schedules.delete(match["id"])
    elif action == "run":
        result = asyncio.run(svc.schedules.run_now(match["id"]))
        console.print_json(data=result)
        return
    else:
        console.print("[red]Unknown action. Use list | pause | resume | run | delete.[/red]")
        raise typer.Exit(1)
    console.print(f"[green]{action}[/green] {match['name']}")


# ── Voice / image / coding / workflows / themes / agents ──────────────────

@app.command("voice")
def voice_cmd(action: str = typer.Argument("status")):
    """Voice status; actions: status | on | off | voices | test."""
    svc = get_services()
    if action in ("on", "off"):
        cfg = svc.voice.update_config({"enabled": action == "on"})
        console.print(f"Voice mode: {'on' if cfg['enabled'] else 'off'}")
        return
    if action == "voices":
        try:
            for v in asyncio.run(svc.voice.voices()):
                console.print(f"{v['voice_id']}  {v['name']}")
        except Exception as exc:  # noqa: BLE001
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        return
    if action == "test":
        console.print_json(data=asyncio.run(svc.voice.test()))
        return
    cfg = svc.voice.get_config()
    console.print(f"ElevenLabs key: {'set' if cfg['has_key'] else 'not set'} · mode: {'on' if cfg['enabled'] else 'off'}")
    console.print(f"Voice: {cfg['voice_name']} ({cfg['voice_id']}) · model: {cfg['model_id']}")
    console.print("[dim]Set the API key in GUI → Voice. Then `loop voice on`.[/dim]")


@app.command("image")
def image_cmd(prompt: str = typer.Argument("", help="Prompt (empty lists history)"), ratio: str = typer.Option("1:1", "--ratio")):
    """Generate an image with the configured image provider."""
    svc = get_services()
    if not prompt:
        table = Table(title="Recent images")
        for col in ("ID", "Prompt", "Ratio", "Status", "File"):
            table.add_column(col)
        for i in svc.images.history(20):
            table.add_row(i["id"][:8], i["prompt"][:60], i["aspect_ratio"], i["status"], i["image_path"])
        console.print(table)
        return
    try:
        result = asyncio.run(svc.images.generate(prompt, ratio=ratio))
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]Image generation failed:[/red] {exc}")
        raise typer.Exit(1)
    for item in result.get("images", []):
        console.print(f"[green]{item['image_path']}[/green]")


@app.command("code")
def code_cmd(
    action: str = typer.Argument(..., help="analyze | plan | preview | apply | run | git"),
    target: str = typer.Argument("", help="Workspace root, plan id or command"),
    instruction: str = typer.Option("", "--instruction", "-i", help="Instruction for `plan`"),
    approve: bool = typer.Option(False, "--approve", help="Approve applying files or running a command"),
):
    """Coding agent: analyze a repo, plan changes, preview diffs, apply, run tests."""
    svc = get_services()
    try:
        if action == "analyze":
            info = svc.coding.analyze(target)
            console.print_json(data=info)
        elif action == "plan":
            if not instruction:
                console.print("[red]--instruction is required for plan.[/red]")
                raise typer.Exit(1)
            plan = asyncio.run(svc.coding.plan(instruction, target))
            console.print(Panel(plan.get("summary", ""), title=f"Plan {plan['id'][:8]}"))
            for f in plan.get("files", []):
                console.print(f"  {f['action']:6} {f['path']}")
            console.print(f"\nApply with: loop code apply {plan['id'][:8]} --approve")
        elif action == "preview":
            for item in svc.coding.preview(target):
                console.print(Panel(item["diff"] or item["path"], title=item["path"]))
        elif action == "apply":
            result = asyncio.run(svc.coding.apply(target, approved=approve))
            console.print(f"Applied. Backup: {result.get('backup_dir')}")
        elif action == "run":
            result = svc.coding.run(target, instruction or "pytest -q", approved=approve)
            console.print(result.get("stdout") or result.get("error") or "")
        elif action == "git":
            console.print_json(data=svc.coding.git(target))
        else:
            console.print("[red]Unknown action.[/red]")
            raise typer.Exit(1)
    except PermissionError as exc:
        console.print(f"[yellow]Approval required:[/yellow] {exc}")
        raise typer.Exit(1)
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1)


@app.command("workflows")
def workflows_cmd(action: str = typer.Argument("list"), workflow_id: str = typer.Argument(""), approve: bool = typer.Option(False, "--approve")):
    """List or run workflows: list | run <id> [--approve] | runs."""
    svc = get_services()
    if action == "list":
        for w in svc.workflows.list():
            console.print(f"{w['id'][:8]}  {w['name']}  ({len(w['steps'])} steps, trigger {w['trigger'].get('type', 'manual')})")
        return
    if action == "runs":
        console.print_json(data=svc.workflows.runs(workflow_id or None))
        return
    if action == "run":
        flows = svc.workflows.list()
        match = next((w for w in flows if w["id"] == workflow_id or w["id"].startswith(workflow_id)), None)
        if not match:
            console.print(f"[red]Workflow not found:[/red] {workflow_id}")
            raise typer.Exit(1)
        run = svc.workflows.run(match["id"], "cli", approve)
        console.print_json(data=run)
        return
    console.print("[red]Use list | run <id> | runs.[/red]")


@app.command("themes")
def themes_cmd(action: str = typer.Argument("list"), theme_id: str = typer.Argument("")):
    """List or activate a theme: list | set <id>."""
    svc = get_services()
    if action == "set":
        theme = svc.themes.set_active(theme_id)
        console.print(f"Theme → {theme['id']} ({theme['name']})")
        return
    for t in svc.themes.list():
        console.print(f"{'●' if t['active'] else '○'} {t['id']:12} {t['name']}{'' if t['builtin'] else ' (custom)'}")


@app.command("agents")
def agents_cmd(action: str = typer.Argument("list"), name: str = typer.Argument("")):
    """List agents or create one: list | create <name>."""
    svc = get_services()
    if action == "create":
        agent = svc.agent_manager.create(name=name, description="Custom agent", instructions=f"You are {name}.")
        console.print(f"[green]Created[/green] {agent['id']}")
        return
    table = Table(title="Agents")
    for col in ("ID", "Name", "Enabled", "Tools", "Description"):
        table.add_column(col)
    for a in svc.agent_manager.list():
        table.add_row(a["id"], a["name"], "yes" if a["enabled"] else "no", str(len(a["tools"]) or "all"), a["description"][:60])
    console.print(table)


@app.command("computer")
def computer_cmd(
    action: str = typer.Argument("status", help="status | on | off | stop | screenshot | windows | open | plan | run"),
    target: str = typer.Argument("", help="URL, application name or instruction"),
    approve: bool = typer.Option(False, "--approve", help="Approve opening a target or executing a browser plan"),
):
    """Local computer use: permissions, screenshots, windows and browser runs."""
    from backend.commands import execute_command

    parts = [action] + ([target] if target else []) + (["--approve"] if approve else [])
    result = asyncio.run(execute_command(get_services(), "/computer " + " ".join(parts), surface="cli"))
    console.print(result.get("output") or "")
    if not result.get("ok"):
        raise typer.Exit(1)


@app.command("stt")
def stt_cmd(audio_file: str = typer.Argument(..., help="Audio file to transcribe")):
    """Transcribe an audio file with the configured speech provider."""
    from backend.commands import execute_command

    result = asyncio.run(execute_command(get_services(), f"/stt \"{audio_file}\"", surface="cli"))
    console.print(result.get("output") or "")
    if not result.get("ok"):
        raise typer.Exit(1)


@app.command("mic")
def mic_cmd(
    seconds: float = typer.Argument(5.0, help="Recording length in seconds"),
    send: bool = typer.Option(False, "--send", help="Send the transcript to the agent"),
):
    """Record from the microphone, transcribe it and optionally ask the agent."""
    from backend.commands import execute_command

    text = f"/mic {seconds}" + (" --send" if send else "")
    result = asyncio.run(execute_command(get_services(), text, surface="cli"))
    console.print(result.get("output") or "")
    if not result.get("ok"):
        raise typer.Exit(1)


@app.command("call")
def call_cmd(
    number: str = typer.Argument(..., help="Destination phone number in E.164 form"),
    message: str = typer.Option("", "--message", "-m", help="First message the agent says"),
    yes: bool = typer.Option(False, "--yes", help="Confirm the outbound call"),
):
    """Start an outbound phone call through ElevenLabs (needs --yes)."""
    from backend.commands import execute_command

    text = f"/call {number}" + (f" :: {message}" if message else "") + (" --yes" if yes else "")
    result = asyncio.run(execute_command(get_services(), text, surface="cli"))
    console.print(result.get("output") or "")
    if not result.get("ok"):
        raise typer.Exit(1)


# ── -----------------------------------------------------------------------

if __name__ == "__main__":
    app()
