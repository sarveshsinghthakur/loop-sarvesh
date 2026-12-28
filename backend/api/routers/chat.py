"""Chat + conversations router."""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select

from backend.api.deps import require_token
from backend.database.models import Conversation
from backend.schemas import ChatRequest

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


def _conv_out(c: Conversation, with_messages: bool = False) -> dict:
    data = {
        "id": c.id, "title": c.title, "agent": c.agent, "provider_id": c.provider_id,
        "model": c.model, "archived": c.archived,
        "created_at": c.created_at.isoformat() if c.created_at else "",
        "updated_at": c.updated_at.isoformat() if c.updated_at else "",
    }
    if with_messages:
        data["messages"] = [
            {"id": m.id, "role": m.role, "content": m.content, "model": m.model, "agent": m.agent,
             "tool_calls": m.tool_calls or [], "attachments": m.attachments or [],
             "created_at": m.created_at.isoformat() if m.created_at else ""}
            for m in c.messages
        ]
    return data


@router.get("/conversations")
def list_conversations(q: str | None = None, archived: bool = False):
    with svc().db.session() as s:
        stmt = select(Conversation).where(Conversation.archived.is_(archived)).order_by(Conversation.updated_at.desc())
        if q:
            stmt = stmt.where(Conversation.title.ilike(f"%{q}%"))
        rows = s.execute(stmt).scalars().all()
        return [_conv_out(c) for c in rows]


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: str):
    with svc().db.session() as s:
        c = s.get(Conversation, conversation_id)
        if not c:
            raise HTTPException(404, "Conversation not found")
        return _conv_out(c, with_messages=True)


class ConversationUpdate(BaseModel):
    title: str | None = None
    archived: bool | None = None


@router.patch("/conversations/{conversation_id}")
def update_conversation(conversation_id: str, body: ConversationUpdate):
    with svc().db.session() as s:
        c = s.get(Conversation, conversation_id)
        if not c:
            raise HTTPException(404, "Conversation not found")
        if body.title is not None:
            c.title = body.title
        if body.archived is not None:
            c.archived = body.archived
        return {"ok": True}


@router.delete("/conversations/{conversation_id}")
def delete_conversation(conversation_id: str):
    with svc().db.session() as s:
        c = s.get(Conversation, conversation_id)
        if not c:
            raise HTTPException(404, "Conversation not found")
        s.delete(c)
    return {"ok": True}


class BranchRequest(BaseModel):
    keep: int | None = None  # copy the first N stored messages; None = all
    title: str | None = None


@router.post("/conversations/{conversation_id}/branch")
def branch_conversation(conversation_id: str, body: BranchRequest | None = None):
    """Copy a conversation (or its first N messages) into a new chat."""
    from backend.database.models import Message

    body = body or BranchRequest()
    with svc().db.session() as s:
        c = s.get(Conversation, conversation_id)
        if not c:
            raise HTTPException(404, "Conversation not found")
        source = list(c.messages)
        keep = len(source) if body.keep is None else max(0, min(body.keep, len(source)))
        title = (body.title or c.title or "New chat")[:300]
        new = Conversation(title=title, agent=c.agent, provider_id=c.provider_id, model=c.model)
        s.add(new)
        s.flush()
        for m in source[:keep]:
            s.add(
                Message(
                    conversation_id=new.id, role=m.role, content=m.content, model=m.model,
                    agent=m.agent, tool_calls=m.tool_calls or [], attachments=m.attachments or [],
                )
            )
        s.flush()
        s.refresh(new)
        return _conv_out(new, with_messages=True)


class TrimRequest(BaseModel):
    keep: int  # number of stored messages to keep from the start


@router.post("/conversations/{conversation_id}/trim")
def trim_conversation(conversation_id: str, body: TrimRequest):
    """Delete stored messages from position `keep` onward (used by regenerate and edit)."""
    with svc().db.session() as s:
        c = s.get(Conversation, conversation_id)
        if not c:
            raise HTTPException(404, "Conversation not found")
        source = list(c.messages)
        keep = max(0, min(body.keep, len(source)))
        removed = 0
        for m in source[keep:]:
            s.delete(m)
            removed += 1
        return {"ok": True, "removed": removed, "kept": keep}


class RunRequest(ChatRequest):
    approvals: list[dict] | None = None
    resume: bool = False


@router.post("")
async def chat(body: ChatRequest):
    """Non-streaming agent run (kept for compatibility)."""
    result = await svc().agent.run(
        conversation_id=body.conversation_id, message=body.message,
        agent=body.agent, provider_id=body.provider_id, model=body.model,
    )
    return result


@router.post("/run")
async def chat_run(body: RunRequest):
    """Non-streaming agent run with full tool loop and approval replay."""
    result = await svc().agent.run(
        conversation_id=body.conversation_id, message=body.message,
        agent=body.agent, provider_id=body.provider_id, model=body.model,
        approved_actions=body.approvals, resume=body.resume,
    )
    return result


@router.post("/stream")
async def chat_stream(body: RunRequest):
    """SSE stream: token deltas, tool activity events, and a final result."""
    agent = svc().agent
    queue: asyncio.Queue = asyncio.Queue()

    def put(evt: dict) -> None:
        queue.put_nowait(evt)

    task = asyncio.create_task(agent.run(
        conversation_id=body.conversation_id, message=body.message,
        agent=body.agent, provider_id=body.provider_id, model=body.model,
        approved_actions=body.approvals, resume=body.resume,
        on_token=lambda t: put({"token": t}),
        on_tool_event=lambda e: put({"tool": e}),
    ))

    async def gen():
        while not task.done():
            try:
                evt = await asyncio.wait_for(queue.get(), timeout=0.08)
                yield f"data: {json.dumps(evt, default=str)}\n\n"
            except asyncio.TimeoutError:
                pass
        while not queue.empty():
            yield f"data: {json.dumps(queue.get_nowait(), default=str)}\n\n"
        try:
            result = task.result()
            yield f"data: {json.dumps({'done': True, 'result': result}, default=str)}\n\n"
        except Exception as exc:
            yield f"data: {json.dumps({'done': True, 'result': {'status': 'error', 'content': f'Agent error: {exc}', 'conversation_id': body.conversation_id}})}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")
