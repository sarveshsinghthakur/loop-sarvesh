"""History / audit router."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import select

from backend.api.deps import require_token

router = APIRouter(dependencies=[Depends(require_token)])


@router.get("/audit")
def audit(limit: int = 200):
    from backend.database.models import AuditLog
    from backend.services.container import get_services

    svc = get_services()
    with svc.db.session() as s:
        rows = s.execute(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit)).scalars().all()
        return [
            {"id": r.id, "actor": r.actor, "action": r.action, "detail": r.detail,
             "created_at": r.created_at.isoformat() if r.created_at else ""}
            for r in rows
        ]


@router.get("/tool-invocations")
def tool_invocations(limit: int = 200):
    from backend.database.models import ToolInvocation
    from backend.services.container import get_services

    svc = get_services()
    with svc.db.session() as s:
        rows = s.execute(select(ToolInvocation).order_by(ToolInvocation.started_at.desc()).limit(limit)).scalars().all()
        return [
            {"id": r.id, "conversation_id": r.conversation_id, "tool": r.tool, "args": r.args,
             "result": r.result, "status": r.status, "error": r.error,
             "started_at": r.started_at.isoformat() if r.started_at else "",
             "finished_at": r.finished_at.isoformat() if r.finished_at else ""}
            for r in rows
        ]