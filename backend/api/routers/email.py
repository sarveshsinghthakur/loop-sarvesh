"""Email router."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.api.deps import require_token
from backend.core.errors import ApprovalRequired, NotConfigured

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


@router.get("/messages")
async def list_messages(query: str = "", max_results: int = 25):
    try:
        return await svc().email.list_messages(query, max_results)
    except NotConfigured as exc:
        raise HTTPException(409, str(exc))


@router.get("/messages/{message_id}")
async def get_message(message_id: str):
    try:
        return await svc().email.get_message(message_id)
    except NotConfigured as exc:
        raise HTTPException(409, str(exc))


@router.get("/messages/{message_id}/summary")
async def summarize(message_id: str):
    try:
        return await svc().email.summarize(message_id)
    except NotConfigured as exc:
        raise HTTPException(409, str(exc))


class DraftBody(BaseModel):
    to: str
    subject: str
    body: str
    cc: str = ""


@router.post("/drafts")
async def create_draft(body: DraftBody):
    try:
        return await svc().email.draft(body.to, body.subject, body.body, body.cc)
    except NotConfigured as exc:
        raise HTTPException(409, str(exc))


class DraftWithLLMBody(BaseModel):
    instruction: str


@router.post("/drafts/llm")
async def draft_with_llm(body: DraftWithLLMBody):
    try:
        return await svc().email.draft_with_llm(body.instruction)
    except NotConfigured as exc:
        raise HTTPException(409, str(exc))


@router.get("/drafts")
def list_drafts():
    return svc().email.list_drafts()


@router.delete("/drafts/{draft_id}")
def delete_draft(draft_id: str):
    with svc().db.session() as s:
        from backend.database.models import EmailDraft

        d = s.get(EmailDraft, draft_id)
        if not d:
            raise HTTPException(404, "Draft not found")
        s.delete(d)
    return {"ok": True}


@router.get("/drafts/{draft_id}")
def get_draft(draft_id: str):
    d = svc().email.get_draft(draft_id)
    if not d:
        raise HTTPException(404, "Draft not found")
    return d


@router.post("/drafts/{draft_id}/send")
async def send_draft(draft_id: str):
    try:
        return await svc().email.send(draft_id, approved=True)
    except ApprovalRequired as exc:
        raise HTTPException(202, str(exc))
    except NotConfigured as exc:
        raise HTTPException(409, str(exc))