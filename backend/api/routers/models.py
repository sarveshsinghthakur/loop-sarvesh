"""Model assignments + defaults router."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from backend.api.deps import require_token

router = APIRouter(dependencies=[Depends(require_token)])


class ModelAssignment(BaseModel):
    task: str  # chat|security_summary|email_draft|computer_plan
    provider_id: str
    model: str


def svc():
    from backend.services.container import get_services

    return get_services()


@router.get("/assignments")
def get_assignments():
    with svc().db.session() as s:
        from backend.database.models import Setting

        row = s.get(Setting, "model_assignments")
        return row.value or {} if row else {}


@router.post("/assignments")
def set_assignment(body: ModelAssignment):
    with svc().db.session() as s:
        from backend.database.models import Setting

        row = s.get(Setting, "model_assignments")
        current = (row.value or {}) if row else {}
        current[body.task] = {"provider_id": body.provider_id, "model": body.model}
        if row:
            row.value = current
        else:
            s.add(Setting(key="model_assignments", value=current))
    return {"ok": True}