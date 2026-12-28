"""Agent manager.

Each agent has its own instructions, tool list, permissions, model and history.
Built-in agents are seeded once; custom agents are user-defined and can be
edited or removed. The agent engine reads these profiles on every turn.
"""
from __future__ import annotations

from sqlalchemy import select

from backend.database.db import Database
from backend.database.models import AgentProfile

ALL_PERMISSIONS = [
    "filesystem.read", "filesystem.write", "shell.exec",
    "scanner.read", "scanner.run",
    "provider.read", "connector.read", "connector.write",
    "memory.read", "memory.write", "email.send",
    "schedule.write", "image.generate", "workflow.run", "voice.use",
]

BUILTIN_AGENTS = [
    {
        "id": "assistant",
        "name": "General Assistant",
        "description": "General-purpose assistant with the full workspace toolset.",
        "instructions": "Be concise, accurate and honest about uncertainty. Use tools when they help.",
        "tools": [],
        "permissions": ["filesystem.read", "filesystem.write", "scanner.read", "scanner.run", "provider.read", "connector.read", "memory.read", "memory.write", "shell.exec", "schedule.write"],
    },
    {
        "id": "coding",
        "name": "Coding Agent",
        "description": "Generates, edits, debugs and explains complete projects.",
        "instructions": (
            "You are a senior software engineer. Inspect the repository before you change it. "
            "Prefer small, reviewable edits and explain every change. Show diffs for edits. "
            "Never overwrite a file without approval. Write tests for new logic and run the smallest check that proves the change."
        ),
        "tools": ["list_directory", "glob_files", "grep_files", "read_file", "write_file", "edit_file", "create_directory", "delete_path", "run_command", "workspace_info"],
        "permissions": ["filesystem.read", "filesystem.write", "shell.exec", "memory.read", "memory.write"],
    },
    {
        "id": "research",
        "name": "Research Agent",
        "description": "Summarizes sources, compares options and cites what it used.",
        "instructions": (
            "You are a careful research analyst. Separate facts from inference, give sources for claims, "
            "and state clearly when you could not verify something. Use connector tools to read the user's data."
        ),
        "tools": [],
        "permissions": ["filesystem.read", "connector.read", "memory.read", "memory.write"],
    },
    {
        "id": "security",
        "name": "Security Agent",
        "description": "Scans files, explains findings and proposes safe remediation.",
        "instructions": (
            "You are a defensive security analyst. Use the scanner tools, never claim a file is safe just because "
            "no scanner flagged it, and propose remediation instead of applying it."
        ),
        "tools": ["scan_file", "list_scans", "get_scan", "security_dashboard", "list_scanners", "quarantine_file", "propose_remediation", "apply_remediation", "read_file", "list_directory"],
        "permissions": ["filesystem.read", "filesystem.write", "scanner.read", "scanner.run", "memory.read", "memory.write"],
    },
    {
        "id": "scheduling",
        "name": "Scheduling Agent",
        "description": "Runs scheduled reminders, reports and checks.",
        "instructions": (
            "You execute a scheduled task. Keep the output short and factual. If the task needs approval for a "
            "sensitive action, say so instead of acting."
        ),
        "tools": ["list_tasks", "security_dashboard", "list_scans", "memory_search"],
        "permissions": ["filesystem.read", "scanner.read", "memory.read"],
    },
    {
        "id": "voice",
        "name": "Voice Agent",
        "description": "Talks with the user by voice: short, spoken-style replies.",
        "instructions": (
            "You are in a live voice conversation. Answer in short spoken sentences. Do not use markdown, lists, "
            "code blocks or long URLs. Ask one question at a time. Confirm before any sensitive action."
        ),
        "tools": [],
        "permissions": ["filesystem.read", "scanner.read", "memory.read", "memory.write"],
    },
    {
        "id": "image",
        "name": "Image Agent",
        "description": "Turns ideas into image prompts and uses the image tools.",
        "instructions": (
            "You help craft image prompts. Describe subject, style, lighting, colors and composition. "
            "Use the image generation tool only when the user asks for an image."
        ),
        "tools": ["generate_image", "list_images"],
        "permissions": ["filesystem.read", "image.generate", "memory.read"],
    },
    {
        "id": "email",
        "name": "Email Agent",
        "description": "Reads, summarizes and drafts email; never sends without approval.",
        "instructions": (
            "You are an email assistant. Summaries are short and factual. Drafts are ready to review. "
            "Never send a message without explicit approval."
        ),
        "tools": ["list_email_drafts", "create_email_draft", "send_email_draft", "run_connector_action", "list_connectors", "read_latest_email", "mcp_list_tools", "mcp_call_tool"],
        "permissions": ["connector.read", "email.send", "memory.read", "memory.write"],
    },
    {
        "id": "files",
        "name": "File Management Agent",
        "description": "Finds, reads, organizes and cleans workspace files.",
        "instructions": (
            "You manage files inside the authorized workspace. List before you change anything, and describe "
            "exactly which files will be affected before you ask for approval."
        ),
        "tools": ["list_directory", "glob_files", "grep_files", "read_file", "write_file", "edit_file", "create_directory", "delete_path", "workspace_info"],
        "permissions": ["filesystem.read", "filesystem.write", "shell.exec"],
    },
    {
        "id": "browser",
        "name": "Browser Agent",
        "description": "Plans and runs authorized browser tasks.",
        "instructions": (
            "You control a headless browser through explicit, reviewable steps. Plan first, then ask for approval. "
            "Never enter credentials or make a purchase without explicit confirmation."
        ),
        "tools": ["computer_plan", "computer_execute", "list_connectors", "run_connector_action", "mcp_list_tools", "mcp_call_tool"],
        "permissions": ["connector.read", "filesystem.write", "memory.read"],
    },
    # Kept for backward compatibility with existing conversations.
    {
        "id": "computer",
        "name": "Computer Agent",
        "description": "Authorized browser/desktop automation.",
        "instructions": "Plan each browser task as reviewable actions and wait for approval.",
        "tools": ["computer_plan", "computer_execute", "read_latest_email", "mcp_list_tools", "mcp_call_tool"],
        "permissions": ["connector.read", "filesystem.write"],
    },
]


class AgentManager:
    def __init__(self, db: Database):
        self.db = db
        self.ensure_builtins()

    def ensure_builtins(self) -> None:
        with self.db.session() as s:
            rows = {row.id: row for row in s.execute(select(AgentProfile)).scalars().all()}
            for spec in BUILTIN_AGENTS:
                row = rows.get(spec["id"])
                if row is None:
                    s.add(AgentProfile(
                        id=spec["id"], name=spec["name"], description=spec["description"],
                        instructions=spec["instructions"], tools=spec["tools"],
                        permissions=spec["permissions"], builtin=True, enabled=True,
                    ))
                    continue
                # Built-in agents may gain tools in a later release. Add the new
                # defaults to existing rows; never remove tools the user added.
                if spec["tools"]:
                    current = list(row.tools or [])
                    merged = current + [t for t in spec["tools"] if t not in current]
                    if merged != current:
                        row.tools = merged

    @staticmethod
    def _serialize(row: AgentProfile) -> dict:
        return {
            "id": row.id,
            "name": row.name,
            "description": row.description,
            "instructions": row.instructions,
            "tools": row.tools or [],
            "permissions": row.permissions or [],
            "provider_id": row.provider_id,
            "model": row.model,
            "enabled": row.enabled,
            "builtin": row.builtin,
        }

    def list(self) -> list[dict]:
        with self.db.session() as s:
            rows = s.execute(select(AgentProfile).order_by(AgentProfile.builtin.desc(), AgentProfile.name)).scalars().all()
            return [self._serialize(r) for r in rows]

    def get(self, agent_id: str) -> dict | None:
        with self.db.session() as s:
            row = s.get(AgentProfile, agent_id)
            return self._serialize(row) if row else None

    def create(self, *, name: str, description: str = "", instructions: str = "", tools: list | None = None, permissions: list | None = None, provider_id: str | None = None, model: str = "") -> dict:
        import re
        import uuid

        agent_id = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-") or f"agent-{uuid.uuid4().hex[:6]}"
        if self.get(agent_id):
            agent_id = f"{agent_id}-{uuid.uuid4().hex[:4]}"
        bad = [p for p in (permissions or []) if p not in ALL_PERMISSIONS]
        if bad:
            raise ValueError(f"Unknown permissions: {bad}")
        with self.db.session() as s:
            row = AgentProfile(
                id=agent_id, name=name or agent_id, description=description,
                instructions=instructions, tools=tools or [], permissions=permissions or [],
                provider_id=provider_id, model=model, builtin=False, enabled=True,
            )
            s.add(row)
            s.flush()
            return self._serialize(row)

    def update(self, agent_id: str, values: dict) -> dict:
        with self.db.session() as s:
            row = s.get(AgentProfile, agent_id)
            if not row:
                raise ValueError("Agent not found")
            for key in ("name", "description", "instructions", "tools", "permissions", "provider_id", "model", "enabled"):
                if key in values and values[key] is not None:
                    setattr(row, key, values[key])
            return self._serialize(row)

    def set_enabled(self, agent_id: str, enabled: bool) -> dict:
        return self.update(agent_id, {"enabled": enabled})

    def delete(self, agent_id: str) -> bool:
        with self.db.session() as s:
            row = s.get(AgentProfile, agent_id)
            if not row or row.builtin:
                return False
            s.delete(row)
            return True

    def profile_for(self, agent_id: str | None) -> dict | None:
        if not agent_id:
            return self.get("assistant")
        return self.get(agent_id)
