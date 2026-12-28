"""Service container: single source of truth for all services.

Both the API and the CLI call get_services() — no second implementation.
"""
from __future__ import annotations

import threading

from backend.agent_manager.service import AgentManager
from backend.agents.engine import AgentEngine
from backend.agents.registry import ToolRegistry
from backend.automation.jobs import JobManager
from backend.automation.scheduler import Scheduler
from backend.coding.service import CodingService
from backend.images.service import ImageService
from backend.scheduling.service import ScheduleService
from backend.themes.service import ThemeService
from backend.voice.service import VoiceService
from backend.workflows.service import WorkflowService
from backend.computer.adapter import get_adapter
from backend.computer.local_runtime import get_local_runtime
from backend.computer.session import SessionManager
from backend.connectors.manager import ConnectorManager
from backend.core.config import Settings, get_settings
from backend.core.events import get_bus
from backend.core.secrets import SecretVault, get_vault
from backend.database.db import Database
from backend.email.service import EmailService
from backend.mcp import McpRegistry, register_mcp_tools
from backend.providers.manager import ProviderManager
from backend.remediation.engine import RemediationEngine
from backend.scanner.engine import ScanEngine
from backend.security.quarantine import QuarantineManager


class Services:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()
        self.settings.ensure_dirs()
        self.db = Database(self.settings.db_url)
        self.db.create_all()
        from backend.services.settings_store import load_persisted

        load_persisted(self.db, self.settings)
        self.vault: SecretVault = get_vault()
        self.bus = get_bus()
        self.providers = ProviderManager(self.db, self.vault)
        self.tools = ToolRegistry()
        self.agent = AgentEngine(self.db, self.providers, self.tools, self.settings)
        self.scanner = ScanEngine(self.db, self.settings)
        self.remediation = RemediationEngine(self.db, self.settings, self.scanner)
        self.quarantine = QuarantineManager(self.db, self.settings)
        self.connectors = ConnectorManager(self.db, self.vault)
        self.email = EmailService(self.db, self.connectors, self.agent)
        self.jobs = JobManager(self.db)
        self.scheduler = Scheduler(self.db, self.jobs)
        self.sessions = SessionManager(self.settings, self.bus)
        self.computer = get_adapter(self.db, self.settings, sessions=self.sessions)
        self.local_computer = get_local_runtime(self.db, self.settings)
        self.mcp = McpRegistry(self.db)
        # New modules (all share this container and the existing agent engine).
        self.agent_manager = AgentManager(self.db)
        self.themes = ThemeService(self.db)
        self.schedules = ScheduleService(self.db, self)
        self.workflows = WorkflowService(self.db, self)
        self.voice = VoiceService(self.db, self)
        self.images = ImageService(self.db, self)
        self.coding = CodingService(self.db, self)
        from backend.skills import SkillService

        self.skills = SkillService(self.db)
        self.skills.ensure_builtins()
        from backend.operator.service import OperatorService

        self.operator = OperatorService(self)
        self.scheduler.task_service = self.schedules
        _register_builtin_tools(self.tools, self)
        register_mcp_tools(self.tools, self)

    def authorize_dir(self, path: str) -> str:
        from backend.core.paths import add_allowed_dir
        from backend.services.settings_store import persist_allowed_dirs

        p = add_allowed_dir(path, self.settings)
        persist_allowed_dirs(self.db, self.settings.allowed_dirs)
        return str(p)

    def revoke_dir(self, path: str) -> bool:
        from backend.core.paths import remove_allowed_dir
        from backend.services.settings_store import persist_allowed_dirs

        ok = remove_allowed_dir(path, self.settings)
        persist_allowed_dirs(self.db, self.settings.allowed_dirs)
        return ok

    def save_flags(self) -> None:
        from backend.services.settings_store import persist_flags

        persist_flags(self.db, self.settings)


_services: Services | None = None
_lock = threading.Lock()


def get_services() -> Services:
    global _services
    with _lock:
        if _services is None:
            _services = Services()
        return _services


def reset_services_for_tests(services: Services | None) -> None:
    global _services
    _services = services


def _register_builtin_tools(tools: ToolRegistry, svc: Services) -> None:
    @tools.tool("scan_file", "Scan a local file or directory for threats and vulnerabilities. Returns findings.",
                input_schema={"type": "object", "properties": {"path": {"type": "string"}, "recursive": {"type": "boolean"}}, "required": ["path"]},
                permissions=["scanner.run"], timeout_s=300)
    def scan_file(path: str, recursive: bool = False):
        scan_id = svc.scanner.create_scan(path, recursive)
        stats = svc.scanner.scan_path(path, recursive, scan_id=scan_id)
        return {"scan_id": scan_id, "stats": stats}

    @tools.tool("list_scans", "List recent security scans.", permissions=["scanner.read"])
    def list_scans():
        return svc.scanner.list_scans()

    @tools.tool("get_scan", "Get a scan's findings by id.",
                input_schema={"type": "object", "properties": {"scan_id": {"type": "string"}}, "required": ["scan_id"]},
                permissions=["scanner.read"])
    def get_scan(scan_id: str):
        return svc.scanner.get_scan(scan_id)

    @tools.tool("security_dashboard", "Get security dashboard statistics.", permissions=["scanner.read"])
    def security_dashboard():
        return svc.scanner.dashboard()

    @tools.tool("list_scanners", "List available scanners and their status.", permissions=["scanner.read"])
    def list_scanners():
        return svc.scanner.scanner_status()

    @tools.tool("quarantine_file", "Quarantine a suspicious file (copies it to protected storage; never deletes the original by default).",
                input_schema={"type": "object", "properties": {"path": {"type": "string"}, "reason": {"type": "string"}}, "required": ["path"]},
                permissions=["filesystem.write"], requires_approval=True, modifies_external=True, timeout_s=60)
    def quarantine_file(path: str, reason: str = "suspicious"):
        return svc.quarantine.quarantine(path, reason)

    @tools.tool("list_providers", "List configured AI providers.", permissions=["provider.read"])
    def list_providers():
        return [p.model_dump() for p in svc.providers.list_providers()]

    @tools.tool(
        "list_connectors",
        "List every connected service: connector accounts (with their account_id and actions) and MCP servers "
        "(with status and tool count). Call this before you claim a service is not connected.",
        permissions=["connector.read"],
    )
    def list_connectors():
        mcp_servers = []
        try:
            mcp_servers = [
                {"id": s.get("id"), "name": s.get("name"), "url": s.get("url"), "transport": s.get("transport"),
                 "status": s.get("last_status", "unknown"), "tools": s.get("tool_count", 0), "enabled": s.get("enabled", True)}
                for s in svc.mcp.list_servers()
            ]
        except Exception:  # noqa: BLE001 - connector listing must never fail
            pass
        return {"accounts": svc.connectors.list_accounts(), "mcp_servers": mcp_servers}

    @tools.tool(
        "read_latest_email",
        "Read the newest email, or search the mailbox with a Gmail query (e.g. 'from:boss@acme.com', 'is:unread newer_than:7d'). "
        "Uses the connected Gmail account, or Composio when Gmail is linked there. Read-only.",
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Optional Gmail search query. Empty means the newest mail."},
                "max_results": {"type": "integer", "description": "How many messages, 1 to 20. Default 5."},
                "account": {
                    "type": "string",
                    "description": "Optional Composio Gmail account name (e.g. 'gmail_slice-walt') when several are connected.",
                },
            },
        },
        permissions=["connector.read"], timeout_s=120,
    )
    async def read_latest_email(query: str = "", max_results: int = 5, account: str = ""):
        return await svc.email.latest(query=query, max_results=max_results, account=account)

    @tools.tool(
        "run_connector_action",
        "Run an action on a connected service (e.g. request a URL via a custom API connector). "
        "Modifying actions require explicit approval.",
        input_schema={
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "action": {"type": "string"},
                "params": {"type": "object"},
            },
            "required": ["account_id", "action"],
        },
        permissions=["connector.read"], requires_approval=True, modifies_external=True, timeout_s=60,
    )
    def run_connector_action(account_id: str, action: str, params: dict | None = None):
        import asyncio as _asyncio

        return _asyncio.run(svc.connectors.execute(account_id, action, params or {}, approved=True))

    @tools.tool("list_tasks", "List recent background tasks.", permissions=["scanner.read"])
    def list_tasks():
        return svc.jobs.list_tasks()

    # ---- remediation -----------------------------------------------------
    @tools.tool(
        "propose_remediation",
        "Propose a safe remediation (line-precise edit / sanitized copy) for one finding from a scan. Does not modify the original file.",
        input_schema={"type": "object", "properties": {"finding": {"type": "object"}, "output_dir": {"type": "string"}}, "required": ["finding", "output_dir"]},
        permissions=["scanner.read", "filesystem.read"], timeout_s=60,
    )
    def propose_remediation(finding: dict, output_dir: str):
        prop = svc.remediation.propose_for_finding(finding, output_dir)
        return {
            "automatable": prop.automatable, "reason": prop.reason, "source_path": prop.source_path,
            "output_path": prop.output_path, "patch": prop.patch, "changes": prop.changes,
        }

    @tools.tool(
        "apply_remediation",
        "Apply an approved remediation proposal: writes a SANITIZED COPY to the output path (never overwrites the original) and re-scans it to verify.",
        input_schema={
            "type": "object",
            "properties": {
                "finding_id": {"type": "string"}, "source_path": {"type": "string"},
                "output_path": {"type": "string"}, "patch": {"type": "string"},
                "changes": {"type": "array", "items": {"type": "object"}}, "scan_id": {"type": "string"},
            },
            "required": ["source_path", "output_path", "changes"],
        },
        permissions=["filesystem.write", "scanner.run"], requires_approval=True, modifies_external=True, timeout_s=300,
    )
    def apply_remediation(source_path: str, output_path: str, changes: list, finding_id: str = "", patch: str = "", scan_id: str | None = None):
        from backend.remediation.engine import Proposal

        prop = Proposal(finding_id=finding_id or "", source_path=source_path, output_path=output_path, patch=patch, changes=changes, automatable=True)
        result = svc.remediation.apply(prop, verify=True)
        rec_id = svc.remediation.record(scan_id, result)
        return {"id": rec_id, "status": result.status, "source_path": result.source_path, "output_path": result.output_path, "report": result.report}

    @tools.tool("list_quarantine", "List quarantined files.", permissions=["scanner.read"])
    def list_quarantine():
        return svc.quarantine.list_items()

    # ---- email -----------------------------------------------------------
    @tools.tool("list_email_drafts", "List email drafts (never sends anything).", permissions=["connector.read"])
    def list_email_drafts():
        return svc.email.list_drafts()

    @tools.tool(
        "create_email_draft",
        "Create an email draft for the user to review. Nothing is sent.",
        input_schema={"type": "object", "properties": {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}, "cc": {"type": "string"}}, "required": ["to", "subject", "body"]},
        permissions=["connector.read"], timeout_s=30,
    )
    def create_email_draft(to: str, subject: str, body: str, cc: str = ""):
        import asyncio as _asyncio

        return _asyncio.run(svc.email.draft(to, subject, body, cc))

    @tools.tool(
        "send_email_draft",
        "Send an existing email draft. Requires explicit user approval.",
        input_schema={"type": "object", "properties": {"draft_id": {"type": "string"}}, "required": ["draft_id"]},
        permissions=["email.send"], requires_approval=True, modifies_external=True, timeout_s=60,
    )
    def send_email_draft(draft_id: str):
        import asyncio as _asyncio

        return _asyncio.run(svc.email.send(draft_id, approved=True))

    # ---- computer-use ----------------------------------------------------
    @tools.tool(
        "computer_plan",
        "Plan a browser task as a list of reviewable actions (does not execute anything). Computer-use must be enabled first.",
        input_schema={"type": "object", "properties": {"instruction": {"type": "string"}}, "required": ["instruction"]},
        permissions=["connector.read"], timeout_s=30,
    )
    def computer_plan(instruction: str):
        import asyncio as _asyncio

        actions = _asyncio.run(svc.computer.plan(instruction))
        return {"actions": [a.__dict__ for a in actions]}

    @tools.tool(
        "computer_execute",
        (
            "Execute an approved browser plan (Playwright). Requires explicit user approval and an enabled allowlist. "
            "Each action is {type, target, value, description}: type is navigate|click|type|press|scroll|wait|screenshot, "
            "target is the URL for navigate or the CSS selector for click/type, value is the text to type, key to press, "
            "pixels to scroll or seconds to wait. The aliases url, href, selector, text and key are also accepted."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "actions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string", "enum": ["navigate", "click", "type", "press", "scroll", "wait", "screenshot"]},
                            "target": {"type": "string", "description": "URL for navigate, CSS selector for click/type"},
                            "value": {"type": "string", "description": "Text to type, key to press, pixels to scroll, or seconds to wait"},
                            "description": {"type": "string"},
                        },
                        "required": ["type"],
                    },
                },
                "approved": {"type": "boolean"},
            },
            "required": ["actions"],
        },
        permissions=["filesystem.write"], requires_approval=True, modifies_external=True, timeout_s=300,
    )
    def computer_execute(actions: list, approved: bool = True):
        import asyncio as _asyncio

        from backend.computer.adapter import coerce_action

        objs = [coerce_action(a) for a in actions]
        return {"results": _asyncio.run(svc.computer.execute(objs, approved=approved))}

    @tools.tool(
        "computer_task",
        "Run a real local computer task from natural language (OBSERVE → PLAN → EXECUTE → VERIFY → REPORT). "
        "Opens the actual browser or application and reports verification. Requires computer-use to be enabled.",
        input_schema={"type": "object", "properties": {"instruction": {"type": "string"}, "approved": {"type": "boolean"}}, "required": ["instruction"]},
        permissions=["filesystem.write"], requires_approval=False, modifies_external=True, timeout_s=300,
    )
    def computer_task(instruction: str, approved: bool = False):
        import asyncio as _asyncio

        return _asyncio.run(svc.computer.run_instruction(instruction, approved=approved))

    @tools.tool(
        "computer_screenshot",
        "Capture the user's desktop screen. Needs local computer permissions with allow_screenshots on.",
        input_schema={"type": "object", "properties": {}},
        permissions=["connector.read"], requires_approval=False, timeout_s=60,
    )
    def computer_screenshot():
        return svc.local_computer.screenshot()

    @tools.tool(
        "computer_list_windows",
        "List visible windows (app name and title) on the user's desktop. Needs local computer permissions.",
        input_schema={"type": "object", "properties": {}},
        permissions=["connector.read"], timeout_s=60,
    )
    def computer_list_windows():
        return {"windows": svc.local_computer.windows()}

    @tools.tool(
        "computer_open",
        "Open an allowlisted URL or application. Requires explicit approval and the local allowlists.",
        input_schema={"type": "object", "properties": {"target": {"type": "string"}}, "required": ["target"]},
        permissions=["filesystem.write"], requires_approval=True, modifies_external=True, timeout_s=60,
    )
    def computer_open(target: str):
        return svc.local_computer.open_target(target, approved=True)

    # ---- memory ----------------------------------------------------------
    @tools.tool(
        "memory_store",
        "Save a durable note/fact for the user (memory). Tags and source_thread are optional extras.",
        input_schema={"type": "object", "properties": {"key": {"type": "string"}, "content": {"type": "string"}, "tags": {"type": "array", "items": {"type": "string"}}, "source_thread": {"type": "string"}}, "required": ["key", "content"]},
        permissions=["memory.write"], requires_approval=False, timeout_s=20,
    )
    def memory_store(key: str, content: str, tags: list[str] | None = None, source_thread: str | None = None):
        from backend.services import memory_store as mem

        item = mem.store(
            svc.db, key, content,
            tags=tags,
            source_thread=source_thread,
            source="agent",
        )
        return {"id": item["id"], "key": item["key"]}

    @tools.tool(
        "memory_search",
        "Search saved memory notes. Supports keyword search across keys and content. Memories are shared across all conversations.",
        input_schema={"type": "object", "properties": {"query": {"type": "string"}}, "required": []},
        permissions=["memory.read"], timeout_s=20,
    )
    def memory_search(query: str = ""):
        from backend.services import memory_store as mem

        return mem.search(svc.db, query, limit=20)

    @tools.tool(
        "memory_clear_thread",
        "Clear all memories from a specific thread conversation. Requires memory.write permission.",
        input_schema={"type": "object", "properties": {"source_thread": {"type": "string"}}, "required": ["source_thread"]},
        permissions=["memory.write"], requires_approval=True, timeout_s=20,
    )
    def memory_clear_thread(source_thread: str):
        from backend.services import memory_store as mem

        return {"deleted": mem.clear_thread(svc.db, source_thread)}

    # ---- scheduling / images --------------------------------------------
    @tools.tool(
        "create_schedule",
        "Create a scheduled task from a natural-language request (for example 'remind me every morning at 9'). Ambiguous schedules return a preview instead of being saved.",
        input_schema={"type": "object", "properties": {"text": {"type": "string"}, "timezone": {"type": "string"}, "confirm": {"type": "boolean"}}, "required": ["text"]},
        permissions=["schedule.write"], timeout_s=20,
    )
    def create_schedule(text: str, timezone: str = "UTC", confirm: bool = False):
        return svc.schedules.create(text, timezone_name=timezone, confirm=confirm)

    @tools.tool("list_schedules", "List scheduled tasks and their next run times.", permissions=["schedule.write"])
    def list_schedules():
        return svc.schedules.list()

    @tools.tool(
        "generate_image",
        "Generate an image from a text prompt with the configured image provider. Requires approval.",
        input_schema={"type": "object", "properties": {"prompt": {"type": "string"}, "ratio": {"type": "string"}, "provider": {"type": "string"}}, "required": ["prompt"]},
        permissions=["image.generate"], requires_approval=True, timeout_s=240,
    )
    def generate_image(prompt: str, ratio: str = "1:1", provider: str | None = None):
        import asyncio as _asyncio

        return _asyncio.run(svc.images.generate(prompt, ratio=ratio, provider=provider or None))

    @tools.tool("list_images", "List recent generated images.", permissions=["filesystem.read"])
    def list_images():
        return svc.images.history(20)

    # ---- workspace + terminal (OpenCode-style agency) --------------------
    from backend.agents.tools_workspace import register_workspace_tools
    from backend.operator.tools import register_operator_tools

    register_workspace_tools(tools, svc)
    register_operator_tools(tools, svc)