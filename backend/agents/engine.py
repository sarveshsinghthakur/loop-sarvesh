"""Agent engine: LLM reasoning + registered tools (ReAct/tool-calling loop).

The agent can ONLY act through registered tools. Read-only tools run
automatically; tools that modify external data require explicit approval,
returned to the user as a proposal. The agent never executes arbitrary code.
"""
from __future__ import annotations

import json
import re
from typing import Any, AsyncIterator

from sqlalchemy import select, or_

from backend.agents.graph_agent import RunContext, run_agent_graph
from backend.agents.registry import ToolRegistry
from backend.core.errors import LoopError
from backend.core.logging import get_logger
from backend.core.media import attachment_meta, collect_images, format_model_content
from backend.database.db import Database
from backend.database.models import Conversation, Message, ToolInvocation, MemoryItem
from backend.providers.manager import ProviderManager

log = get_logger("agent")

SYSTEM_PROMPT = """You are LOOP, an autonomous AI agent platform focused on cybersecurity analysis.
You help users analyze files, detect malicious content and vulnerabilities, and generate sanitized copies.
You act ONLY through the tools provided to you. Never claim a file is safe just because no scanner detected a threat.
When a user asks to scan a path, use the scan_file tool. When they ask about scans, use list_scans or get_scan.
For remediation, propose changes and require explicit user approval before applying.

You also work like a coding agent inside the user's workspace folder:
- Use list_directory / glob_files / grep_files to explore, read_file to inspect (images come back as vision input you can actually see),
  write_file / edit_file / create_directory / delete_path to change the workspace, and run_command to execute real terminal commands.
- Prefer workspace-relative paths. Every path is guarded to the workspace folder and authorized directories.
- Writes, deletes and shell commands need explicit user approval — when a tool says it needs approval, the user will be asked once and the action resumed automatically.
- Be concise, accurate, and honest about uncertainty. Use markdown for formatting."""

AGENT_PERSONAS = {
    "assistant": "General-purpose assistant.",
    "coding": "LOOP Coding Agent — analyzes repositories, writes code, fixes errors and shows diffs.",
    "research": "LOOP Research Agent — finds, compares and summarizes information.",
    "security": "LOOP Security Agent — analyzes files, detects threats and vulnerabilities, generates sanitized copies.",
    "scheduling": "LOOP Scheduling Agent — runs scheduled reminders, reports and checks.",
    "voice": "LOOP Voice Agent — short spoken replies for live voice conversations.",
    "image": "LOOP Image Agent — turns ideas into image prompts and images.",
    "email": "LOOP Email Agent — reads, summarizes, drafts and sends approved emails.",
    "files": "LOOP File Agent — finds, reads and organizes workspace files.",
    "browser": "LOOP Browser Agent — plans and runs authorized browser tasks.",
    "computer": "LOOP Computer Agent — performs authorized browser/desktop automation tasks.",
}

_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\b(?:api[_-]?key|secret|access[_-]?token|password|passwd|bearer)\s*[:=]\s*['\"]?[A-Za-z0-9._~+/=-]{12,}", re.IGNORECASE),
)


def looks_like_secret(text: str) -> bool:
    """Return True if text appears to contain a credential, API key, or private key."""
    if not text:
        return False
    return any(pat.search(text) for pat in _SECRET_PATTERNS)


class AgentEngine:
    def __init__(self, db: Database, providers: ProviderManager, tools: ToolRegistry, settings):
        self.db = db
        self.providers = providers
        self.tools = tools
        self.settings = settings
        # The plan -> act -> verify loop lives in backend.agents.graph_agent.
        self.max_iterations = int(getattr(settings, "max_agent_iterations", 0) or 12)
        self.max_rechecks = int(getattr(settings, "max_agent_rechecks", 0) or 3)
        self.max_history_messages = int(getattr(settings, "max_history_messages", 0) or 40)
        self.max_history_chars = int(getattr(settings, "max_history_chars", 0) or 48_000)

    # ------------------------------------------------------------ persistence
    def _load_history(self, conversation_id: str) -> list[dict]:
        with self.db.session() as s:
            conv = s.get(Conversation, conversation_id)
            if not conv:
                return []
            msgs = s.execute(
                select(Message)
                .where(Message.conversation_id == conversation_id)
                .order_by(Message.created_at)
            ).scalars().all()
            history: list[dict] = []
            for m in msgs:
                if m.role not in ("user", "assistant"):
                    continue
                history.append({"role": m.role, "content": m.content or ""})
            return self._trim_history(history)

    def _trim_history(self, history: list[dict]) -> list[dict]:
        """Keep the most recent conversation window within message and char budgets."""
        if not history:
            return []
        recent = history[-self.max_history_messages :] if self.max_history_messages > 0 else history
        if self.max_history_chars <= 0:
            return recent
        kept: list[dict] = []
        total = 0
        for entry in reversed(recent):
            size = len(str(entry.get("content") or ""))
            if kept and total + size > self.max_history_chars:
                break
            kept.append(entry)
            total += size
        kept.reverse()
        return kept

    @staticmethod
    def _vision_images(tool_result: Any) -> list[dict]:
        """Extract inline image blocks from a read_file tool result."""
        if not isinstance(tool_result, dict):
            return []
        if not tool_result.get("__vision__"):
            return []
        data = tool_result.get("image_base64")
        if not data:
            return []
        return [{"mime": tool_result.get("mime") or "image/png", "data": data, "name": tool_result.get("name", "")}]

    def _strip_tool_block(self, tool_result: Any) -> Any:
        """Remove the (potentially huge) base64 payload before sending text back to the model."""
        if not isinstance(tool_result, dict) or not tool_result.get("__vision__"):
            return tool_result
        return {k: v for k, v in tool_result.items() if k != "image_base64"}

    def _ensure_conversation(self, conversation_id: str | None, title: str, agent: str, provider_id: str | None, model: str) -> tuple[str, bool]:
        if conversation_id:
            with self.db.session() as s:
                conv = s.get(Conversation, conversation_id)
                if conv:
                    return conv.id, False
        with self.db.session() as s:
            conv = Conversation(title=(title[:60] or "New chat"), agent=agent, provider_id=provider_id, model=model)
            s.add(conv)
            s.flush()
            return conv.id, True

    def _save_message(self, conversation_id: str, role: str, content: str, model: str = "", agent: str = "", tool_calls: list | None = None, attachments: list[dict] | None = None) -> str:
        with self.db.session() as s:
            m = Message(conversation_id=conversation_id, role=role, content=content, model=model, agent=agent, tool_calls=tool_calls or [], attachments=attachments or [])
            s.add(m)
            s.flush()
            return m.id

    # ------------------------------------------------------------ permissions
    def _profile(self, agent: str) -> dict | None:
        """Look up the agent profile (instructions, tools, permissions)."""
        try:
            from backend.database.models import AgentProfile

            with self.db.session() as s:
                row = s.get(AgentProfile, agent)
                if not row or not row.enabled:
                    return None
                return {
                    "id": row.id, "instructions": row.instructions or "",
                    "tools": list(row.tools or []), "permissions": list(row.permissions or []),
                    "provider_id": row.provider_id, "model": row.model or "",
                }
        except Exception:  # noqa: BLE001 - profile lookup must never break chat
            log.warning("agent profile lookup failed", exc_info=True)
            return None

    def _granted(self, profile: dict | None = None) -> set[str]:
        profile = profile or getattr(self, "_current_profile", None)
        granted = {
            "filesystem.read", "filesystem.write", "scanner.run", "scanner.read",
            "provider.read", "connector.read", "memory.read", "memory.write", "shell.exec",
        }
        if profile and profile.get("permissions"):
            granted |= set(profile["permissions"])
        if self.settings.autonomous_mode:
            granted |= {"connector.write", "email.send"}
        return granted

    def _memory_store(self, key: str, content: str, tags: list[str] | None = None, source_thread: str | None = None) -> None:
        """Store a memory item accessible across threads/chats."""
        if looks_like_secret(content) or looks_like_secret(key):
            raise ValueError("Refusing to store secrets or credentials in long-term memory.")
        from backend.services import memory_store

        memory_store.store(self.db, key, content, tags=tags, source_thread=source_thread, source="agent")

    def _memory_search(self, query: str, limit: int = 5) -> list[dict]:
        """Search memories by keyword matching against key and content."""
        from backend.services import memory_store

        return memory_store.search(self.db, query, limit=limit)

    def _memory_clear_thread(self, thread_id: str) -> int:
        """Clear all memories tagged with a specific source_thread. Returns count deleted."""
        from backend.services import memory_store

        return memory_store.clear_thread(self.db, thread_id)

    def _services_block(self) -> str:
        """Live list of connector accounts and MCP servers for the system prompt.

        Without this the model cannot tell a missing service from an unused one,
        and it answers "no Gmail connector" while one is connected.
        """
        try:
            from backend.services.container import get_services

            svc = get_services()
            accounts = svc.connectors.list_accounts()
            servers = svc.mcp.list_servers()
        except Exception:  # noqa: BLE001 - prompt building must never break chat
            log.warning("connected services block failed", exc_info=True)
            return ""
        parts: list[str] = []
        if accounts:
            rows = []
            for a in accounts[:12]:
                spec = svc.connectors.get_spec(a.get("connector_id", "")) or {}
                acts = ", ".join(str(x.get("id")) for x in (spec.get("actions") or [])[:8])
                rows.append(
                    f"  - {a.get('name')} (connector_id={a.get('connector_id')}, account_id={a.get('id')}, "
                    f"status={a.get('status')}, enabled={a.get('enabled')}"
                    + (f", actions: {acts}" if acts else "")
                    + ")"
                )
            parts.append("Connector accounts:\n" + "\n".join(rows))
        if servers:
            rows = [
                f"  - {s.get('name')} (transport={s.get('transport')}, status={s.get('last_status', 'unknown')}, "
                f"tools={s.get('tool_count', 0)}, enabled={s.get('enabled', True)})"
                for s in servers[:12]
            ]
            parts.append("MCP servers:\n" + "\n".join(rows))
        if not parts:
            return (
                "Connected services: none yet. If the user asks for email, cloud files or chat apps, "
                "tell them to open Connectors and press “Sign in & connect” (browser login, no keys)."
            )
        return (
            "Connected services (live):\n"
            + "\n".join(parts)
            + "\n\nHow to use them:\n"
            "- Gmail through a connector account: call read_latest_email. Never ask the user for Gmail credentials.\n"
            "- Any MCP server: call mcp_list_tools with its name to read tool names and input schemas, then mcp_call_tool.\n"
            "- Composio: call mcp_list_tools on server \"composio\", then run COMPOSIO_SEARCH_TOOLS, "
            "COMPOSIO_GET_TOOL_SCHEMAS and COMPOSIO_MULTI_EXECUTE_TOOL with tools:[{tool_slug, arguments}].\n"
            "- A service is never \"not configured\" before you checked this list and mcp_list_tools.\n"
        )

    def _tool_list(self, profile: dict | None = None) -> list[dict] | None:
        profile = profile or getattr(self, "_current_profile", None)
        names = [t.name for t in self.tools.list()]
        if profile and profile.get("tools"):
            # Keep requested tools plus read-only workspace basics; a profile can
            # only narrow the global toolset, never add unregistered tools.
            allowed = set(profile["tools"]) | {"workspace_info"}
            names = [n for n in names if n in allowed]
        return self.tools.openai_tools(names) if names else None

    # ------------------------------------------------------------ streaming turn
    async def _stream_turn(self, provider_id: str | None, model: str | None, messages: list[dict], on_token, tools: list[dict] | None = None) -> tuple[str, list[dict]]:
        """Stream one assistant turn, aggregating OpenAI-style tool-call deltas.

        Returns (text, complete_tool_calls). Only providers using the OpenAI
        wire format are streamed with tools; others fall back to non-streaming.
        """
        api_format = self.providers.provider_format(provider_id)
        if api_format != "openai":
            result = await self.providers.chat(provider_id, model, messages, tools=tools)
            if result.text and on_token:
                on_token(result.text)
            return result.text, list(result.tool_calls or [])

        text_parts: list[str] = []
        acc: dict[int, dict] = {}

        async for chunk in self.providers.stream_chat(provider_id, model, messages, tools=tools):
            if chunk.text:
                text_parts.append(chunk.text)
                if on_token:
                    on_token(chunk.text)
            for delta in (chunk.tool_calls or []):
                idx = delta.get("index", len(acc))
                slot = acc.setdefault(idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                if delta.get("id"):
                    slot["id"] = delta["id"]
                fn = delta.get("function") or {}
                if fn.get("name"):
                    slot["function"]["name"] += fn["name"]
                if fn.get("arguments"):
                    slot["function"]["arguments"] += fn["arguments"]

        return "".join(text_parts), list(acc.values())

    # ------------------------------------------------------------ main entry
    async def run(
        self,
        *,
        conversation_id: str | None = None,
        message: str,
        agent: str = "assistant",
        provider_id: str | None = None,
        model: str | None = None,
        approved_actions: list[dict] | None = None,
        resume: bool = False,
        attachments: list[dict] | None = None,
        on_token=None,
        on_tool_event=None,
        loop: bool | None = None,
    ) -> dict:
        """Run one agent turn through the LangGraph plan → act → verify loop.

        Returns final content + metadata. If a tool needs approval, returns
        {status: 'awaiting_approval', proposal: [...]}. ``resume=True`` replays
        an approval without storing the user message again. Attachments may be
        image blocks (``{"type": "image", "mime", "data"}``), path references
        (``{"path": "..."}``) or text blocks; images are sent as native
        multimodal content to vision-capable providers.

        ``loop`` controls the completion re-check: when on (default from
        ``settings.work_loop``), any run that executed tools gets re-checked by
        a judge and the agent keeps working until the task is actually done or
        the iteration limits are reached. Failed tool calls are always retried.
        """
        # Shared active selection (persisted by /model, /provider and the GUI):
        # when callers omit provider/model (CLI, background agents) use the same
        # active provider+model the GUI shows.
        from backend.services.selection import resolve_selection

        selection = resolve_selection(self.db, self.providers)
        if not provider_id:
            provider_id = selection.get("provider_id")
        if not model:
            model = selection.get("model") if selection.get("provider_id") == provider_id else ""
        # Per-agent settings: instructions, tools, permissions and optional model.
        # Keep profile local to this run so concurrent requests never race.
        profile = self._profile(agent)
        if profile:
            if not provider_id and profile.get("provider_id"):
                provider_id = profile["provider_id"]
            if not model and profile.get("model"):
                model = profile["model"]
        used_model = model or ""

        conv_id, created = self._ensure_conversation(conversation_id, title=message[:60], agent=agent, provider_id=provider_id, model=used_model)
        if resume and approved_actions:
            self._save_message(conv_id, "user", "\n\n".join(f"[APPROVED] {a.get('tool')} {json.dumps(a.get('args', {}))}" for a in approved_actions))
        else:
            self._save_message(conv_id, "user", message, attachments=attachment_meta(attachments))

        # Deterministically remember obvious facts ("remember ...", "my name is ...")
        # in addition to the model's own memory_store tool calls.
        from backend.services import memory_store

        if not (resume and approved_actions) and not looks_like_secret(message):
            try:
                memory_store.auto_capture(self.db, message, conv_id)
            except Exception:  # noqa: BLE001 - memory capture must never break chat
                log.warning("auto memory capture failed", exc_info=True)

        history = self._load_history(conv_id)
        system_content = SYSTEM_PROMPT + "\n\nAgent persona: " + AGENT_PERSONAS.get(agent, agent)
        services_block = self._services_block()
        if services_block:
            system_content += "\n\n" + services_block
        if profile and profile.get("instructions"):
            system_content += "\n\nAgent instructions:\n" + profile["instructions"]
        try:
            from backend.skills import SkillService

            skills_block = SkillService(self.db).prompt_block(agent)
            if skills_block:
                system_content += "\n\n" + skills_block
        except Exception:  # noqa: BLE001 - skills must never break chat
            log.warning("skill prompt injection failed", exc_info=True)
        try:
            system_content += memory_store.prompt_block(self.db)
        except Exception:  # noqa: BLE001
            log.warning("memory prompt injection failed", exc_info=True)
        messages: list[dict] = [{"role": "system", "content": system_content}] + history

        # Multimodal: turn attachments into native image content for the current turn.
        api_format = self.providers.provider_format(provider_id)
        turn_text = message
        images: list[dict] = []
        if attachments:
            try:
                images, extra_text = collect_images(attachments)
            except Exception as exc:  # noqa: BLE001 - malformed attachment must not kill the turn
                log.warning("attachment decoding failed: %s", exc)
                images, extra_text = [], f"(one or more attachments could not be read: {exc})"
            if extra_text:
                turn_text = f"{message}\n\n{extra_text}" if message else extra_text
        if images:
            # Replace the freshly saved plain user message (history's last entry) with multimodal content.
            multimodal = format_model_content(turn_text, images, api_format)
            for i in range(len(messages) - 1, -1, -1):
                if messages[i].get("role") == "user":
                    messages[i]["content"] = multimodal
                    break
            log.info("sending %d image(s) to %s (%s)", len(images), provider_id or "active provider", api_format)

        approved_set = {(a.get("tool"), json.dumps(a.get("args", {}), sort_keys=True)) for a in (approved_actions or [])}
        granted = self._granted(profile)
        openai_tools = self._tool_list(profile)
        loop_mode = bool(getattr(self.settings, "work_loop", True)) if loop is None else bool(loop)

        ctx = RunContext(
            engine=self,
            conv_id=conv_id,
            agent=agent,
            provider_id=provider_id,
            model=model,
            used_model=used_model,
            api_format=api_format,
            approved_set=approved_set,
            granted=granted,
            openai_tools=openai_tools,
            on_token=on_token,
            on_tool_event=on_tool_event,
            loop_mode=loop_mode,
            max_iterations=self.max_iterations,
            max_rechecks=self.max_rechecks,
            user_request=message,
        )
        state = await run_agent_graph(ctx, messages)
        status = state.get("status") or "done"
        result = {
            "conversation_id": conv_id,
            "content": state.get("final") or "",
            "status": status,
            "created": created,
            "model": used_model,
        }
        if status == "awaiting_approval":
            result["proposal"] = state.get("proposal") or []
        return result

    # ------------------------------------------------------------ compatibility
    async def stream(self, *, conversation_id: str | None = None, message: str, agent: str = "assistant", provider_id: str | None = None, model: str | None = None, on_token=None) -> dict:
        """Alias of run() that streams tokens from the first LLM turn."""
        return await self.run(conversation_id=conversation_id, message=message, agent=agent, provider_id=provider_id, model=model, on_token=on_token)