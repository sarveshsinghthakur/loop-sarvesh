"""LOOP Email Agent: drafts, approvals, sending via Gmail, LLM summaries.

Sending always requires explicit approval. Drafts are persisted; nothing is
sent silently.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from sqlalchemy import select

from backend.agents.engine import AgentEngine
from backend.connectors.manager import ConnectorManager
from backend.core.errors import ApprovalRequired, NotConfigured
from backend.core.logging import get_logger
from backend.database.db import Database
from backend.database.models import EmailDraft

log = get_logger("email")


class EmailService:
    def __init__(self, db: Database, connectors: ConnectorManager, agent: AgentEngine):
        self.db = db
        self.connectors = connectors
        self.agent = agent

    def _gmail_account(self) -> str:
        """ID of a Gmail account that really finished the Google sign-in.

        A half-set-up connector (created but never authorized) must not win over
        the working Composio path, so only `connected` accounts count.
        """
        with self.db.session() as s:
            from backend.database.models import ConnectorAccount

            rows = s.execute(
                select(ConnectorAccount)
                .where(ConnectorAccount.connector_id == "gmail")
                .where(ConnectorAccount.enabled.is_(True))
                .where(ConnectorAccount.status == "connected")
            ).scalars().all()
            for acc in rows:
                if self.connectors.vault.get(f"gmail:{acc.id}:tokens"):
                    return acc.id
            raise NotConfigured("No Gmail account connected. Connect Gmail under Connectors first.")

    async def latest(self, query: str = "", max_results: int = 5, account: str = "") -> dict:
        """Newest messages with headers and a short body.

        Uses the Gmail connector account when one is connected. Otherwise it uses
        the Composio MCP server, so a Composio sign-in also reads the mailbox.
        ``account`` selects a Composio Gmail account when several are connected.
        """
        limit = max(1, min(int(max_results or 5), 20))
        aid = ""
        try:
            aid = self._gmail_account()
        except NotConfigured:
            aid = ""
        if not aid:
            return await self._composio_latest(query, limit, account)
        listed = await self.connectors.execute(aid, "list_messages", {"query": query, "max_results": limit})
        messages: list[dict] = []
        for row in (listed.get("messages") or [])[:limit]:
            try:
                msg = await self.connectors.execute(aid, "get_message", {"message_id": row.get("id")})
            except Exception as exc:  # noqa: BLE001 - one bad message must not hide the rest
                log.warning("gmail get_message failed for %s: %s", row.get("id"), exc)
                continue
            body = msg.get("body") or ""
            messages.append({**msg, "body": body[:4000]})
        return {"source": "gmail", "count": len(messages), "messages": messages}

    @staticmethod
    def _text(value) -> str:
        if isinstance(value, dict):
            return str(value.get("body") or value.get("text") or value.get("snippet") or "")
        return str(value or "")

    @staticmethod
    def _extract_messages(result: dict) -> list[dict]:
        """Flatten a Composio tool response into message rows.

        Composio wraps the payload differently per version, so this walks the
        response and takes the first non-empty ``messages`` list it finds.
        """

        def walk(node, depth: int = 0):
            if depth > 8:
                return None
            if isinstance(node, dict):
                for key in ("messages", "data"):
                    if key == "messages" and isinstance(node.get(key), list) and node[key]:
                        return node[key]
                for value in node.values():
                    found = walk(value, depth + 1)
                    if found:
                        return found
            elif isinstance(node, list):
                for value in node:
                    found = walk(value, depth + 1)
                    if found:
                        return found
            return None

        rows = walk(result) or []
        messages: list[dict] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            sender = row.get("sender") or row.get("from") or ""
            if isinstance(sender, dict):
                sender = sender.get("email") or sender.get("name") or ""
            messages.append(
                {
                    "id": row.get("messageId") or row.get("id") or "",
                    "thread_id": row.get("threadId") or row.get("thread_id") or "",
                    "subject": row.get("subject") or "",
                    "from": sender,
                    "to": row.get("to") or "",
                    "date": row.get("messageTimestamp") or row.get("date") or row.get("internalDate") or "",
                    "snippet": EmailService._text(row.get("preview") or row.get("snippet") or ""),
                    "body": (row.get("messageText") or row.get("body") or "")[:4000],
                    "label_ids": row.get("labelIds") or row.get("label_ids") or [],
                }
            )
        return messages

    async def _composio_fetch(self, registry, server: dict, query: str, max_results: int, account: str) -> tuple[dict | None, str]:
        """Run GMAIL_FETCH_EMAILS once. Returns (result, error text)."""
        item: dict = {
            "tool_slug": "GMAIL_FETCH_EMAILS",
            "arguments": {
                "user_id": "me",
                "query": query or "",
                "max_results": max_results,
                "verbose": True,
                "include_payload": False,
            },
        }
        if account:
            # Composio wants the account on the tool item, not inside arguments.
            item["account"] = account
        args = {
            "tools": [item],
            "thought": "Read the newest Gmail messages for the user.",
            "current_step": "FETCHING_EMAILS",
            "sync_response_to_workbench": False,
        }
        try:
            result = await registry.call_tool(server["id"], "COMPOSIO_MULTI_EXECUTE_TOOL", args)
        except Exception as exc:  # noqa: BLE001 - report the real reason to the user
            return None, str(exc)
        return (result if isinstance(result, dict) else {"result": result}), ""

    @staticmethod
    def _accounts_in(text: str) -> list[str]:
        return re.findall(r'"(gmail_[^"]+)"', text or "")

    def _multiple_accounts_error(self, names: list[str], detail: str) -> NotConfigured:
        listing = "\n".join(f"- `{n}`" for n in names) if names else detail
        return NotConfigured(
            "Composio has more than one Gmail account connected. Pick one with "
            "`account:<name>` (for /mail) or the `account` argument, then try again:\n"
            f"{listing}"
        )

    async def _composio_latest(self, query: str, max_results: int, account: str = "") -> dict:
        from backend.mcp import McpRegistry

        registry = McpRegistry(self.db)
        server = next((s for s in registry.list_servers() if "composio" in (s.get("url") or "")), None)
        if not server:
            raise NotConfigured(
                "No Gmail account is connected. Open Connectors and press “Sign in & connect”, then choose Gmail."
            )
        used = account
        result, error = await self._composio_fetch(registry, server, query, max_results, used)
        payload = self._unwrap(result) if result is not None else {}
        messages = self._extract_messages(payload)
        problem = ""
        if not messages:
            problem = error or self._payload_error(payload)
            names = self._accounts_in(problem)
            # Easy path: with no account chosen, use the first connected mailbox
            # instead of stopping the user with an "ambiguous account" error.
            if names and not used:
                used = names[0]
                result, error = await self._composio_fetch(registry, server, query, max_results, used)
                payload = self._unwrap(result) if result is not None else {}
                messages = self._extract_messages(payload)
                problem = "" if messages else (error or self._payload_error(payload))
            if not messages and problem:
                if "multiple gmail accounts" in problem.lower():
                    raise self._multiple_accounts_error(names or self._accounts_in(problem), problem)
                low = problem.lower()
                if "no active connection" in low or "connection" in low and "gmail" in low:
                    raise NotConfigured(
                        "Composio is signed in, but Gmail is not connected to it yet. "
                        "Open Connectors → Composio and press “Connect Gmail”, then try again. "
                        f"Composio said: {problem}"
                    )
                raise NotConfigured(f"Composio could not read Gmail: {problem}")
        out = {
            "source": "composio",
            "server": server.get("name"),
            "query": query,
            "account": used,
            "count": len(messages),
            "messages": messages,
            "result": result,
        }
        if used and not account:
            out["note"] = f"Read `{used}` (first connected Gmail account). Add account:<name> to choose another."
        return out

    @staticmethod
    def _unwrap(result) -> dict:
        """Return the payload dict, parsing the JSON text an MCP result carries."""
        if not isinstance(result, dict):
            return {"result": result}
        if "content" in result and "is_error" in result:
            for part in result.get("content") or []:
                text = part.get("text") if isinstance(part, dict) else None
                if not text:
                    continue
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError:
                    return {"error": text}
                if isinstance(parsed, dict):
                    return parsed
        return result

    @classmethod
    def _payload_error(cls, payload: dict) -> str:
        """Find the reason a Composio payload reports failure."""
        if not isinstance(payload, dict):
            return ""
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        for row in data.get("results") or []:
            if isinstance(row, dict) and row.get("error"):
                return str(row["error"])
        return str(payload.get("error") or "") if not payload.get("successful", True) else ""

    async def list_messages(self, query: str = "", max_results: int = 25) -> dict:
        aid = self._gmail_account()
        return await self.connectors.execute(aid, "list_messages", {"query": query, "max_results": max_results})

    async def get_message(self, message_id: str) -> dict:
        aid = self._gmail_account()
        return await self.connectors.execute(aid, "get_message", {"message_id": message_id})

    async def summarize(self, message_id: str) -> dict:
        msg = await self.get_message(message_id)
        prompt = f"Summarize this email concisely.\n\nFrom: {msg.get('from')}\nSubject: {msg.get('subject')}\n\n{msg.get('body','')[:4000]}"
        res = await self.agent.run(message=prompt, agent="email")
        return {"summary": res["content"], "message": msg}

    async def draft(self, to: str, subject: str, body: str, cc: str = "") -> dict:
        aid = self._gmail_account()
        with self.db.session() as s:
            d = EmailDraft(account_id=aid, to=to, cc=cc, subject=subject, body=body, status="draft")
            s.add(d)
            s.flush()
            return {"id": d.id, "status": "draft", "to": to, "subject": subject}

    async def draft_with_llm(self, instruction: str) -> dict:
        res = await self.agent.run(message=instruction, agent="email")
        # The LLM produces a draft; we persist it as a draft for review.
        text = res["content"] or ""
        to = ""
        cc = ""
        subject = ""
        body_lines: list[str] = []
        in_headers = True
        for line in text.splitlines():
            low = line.strip().lower()
            if in_headers and low.startswith("to:"):
                to = line.split(":", 1)[1].strip()
            elif in_headers and low.startswith("cc:"):
                cc = line.split(":", 1)[1].strip()
            elif in_headers and low.startswith("subject:"):
                subject = line.split(":", 1)[1].strip()
            elif in_headers and low.startswith("body:"):
                in_headers = False
                rest = line.split(":", 1)[1].strip()
                if rest:
                    body_lines.append(rest)
            elif in_headers and not low:
                if to or cc or subject:
                    in_headers = False
            else:
                in_headers = False
                body_lines.append(line)
        body = "\n".join(body_lines).strip() if body_lines else text.strip()
        aid = self._gmail_account()
        with self.db.session() as s:
            d = EmailDraft(account_id=aid, to=to, cc=cc, subject=subject, body=body, status="draft")
            s.add(d)
            s.flush()
            return {"id": d.id, "status": "draft", "to": to, "cc": cc, "subject": subject, "body": body, "conversation_id": res.get("conversation_id")}

    async def send(self, draft_id: str, *, approved: bool = False) -> dict:
        if not approved:
            raise ApprovalRequired("Sending email requires explicit approval.")
        with self.db.session() as s:
            d = s.get(EmailDraft, draft_id)
            if not d:
                raise NotConfigured("Draft not found")
            if d.status == "sent":
                raise NotConfigured("Draft already sent")
            payload = {"to": d.to, "subject": d.subject, "body": d.body, "cc": d.cc}
            aid = d.account_id
        try:
            res = await self.connectors.execute(aid, "send_message", payload, approved=True)
        except Exception as exc:
            with self.db.session() as s:
                d = s.get(EmailDraft, draft_id)
                if d:
                    d.error = str(exc)[:500]
            raise
        with self.db.session() as s:
            d = s.get(EmailDraft, draft_id)
            d.status = "sent"
            d.error = ""
            d.provider_message_id = res.get("id", "")
            d.sent_at = datetime.now(timezone.utc)
        return {"id": draft_id, "status": "sent", "message_id": res.get("id")}

    def list_drafts(self) -> list[dict]:
        with self.db.session() as s:
            rows = s.execute(select(EmailDraft).order_by(EmailDraft.created_at.desc())).scalars().all()
            return [
                {"id": r.id, "account_id": r.account_id, "to": r.to, "cc": r.cc, "subject": r.subject,
                 "body": r.body, "status": r.status, "error": r.error,
                 "created_at": r.created_at.isoformat() if r.created_at else "",
                 "sent_at": r.sent_at.isoformat() if r.sent_at else ""}
                for r in rows
            ]

    def get_draft(self, draft_id: str) -> dict | None:
        with self.db.session() as s:
            d = s.get(EmailDraft, draft_id)
            if not d:
                return None
            return {"id": d.id, "account_id": d.account_id, "to": d.to, "cc": d.cc, "subject": d.subject,
                    "body": d.body, "status": d.status, "error": d.error,
                    "created_at": d.created_at.isoformat() if d.created_at else "",
                    "sent_at": d.sent_at.isoformat() if d.sent_at else ""}