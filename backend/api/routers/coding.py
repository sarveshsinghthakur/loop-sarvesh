"""Coding workspace router: analysis, plans, diffs, apply and approved commands."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.api.deps import require_token

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


class RootBody(BaseModel):
    root: str


class TreeBody(BaseModel):
    root: str
    depth: int = 2


class PlanBody(BaseModel):
    instruction: str
    root: str
    provider_id: str | None = None
    model: str | None = None


class ApplyBody(BaseModel):
    approved: bool = False
    backup: bool = True


class RunBody(BaseModel):
    root: str
    command: str
    approved: bool = False
    timeout_s: int = 120


@router.post("/analyze")
def analyze(body: RootBody):
    try:
        return svc().coding.analyze(body.root)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc))


@router.post("/tree")
def tree(body: TreeBody):
    try:
        return svc().coding.tree(body.root, body.depth)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc))


@router.post("/plan")
async def plan(body: PlanBody):
    try:
        return await svc().coding.plan(body.instruction, body.root, provider_id=body.provider_id, model=body.model)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc))


@router.get("/plan/{plan_id}/preview")
def preview(plan_id: str):
    try:
        return svc().coding.preview(plan_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc))


@router.post("/plan/{plan_id}/apply")
async def apply_plan(plan_id: str, body: ApplyBody):
    try:
        return await svc().coding.apply(plan_id, approved=body.approved, backup=body.backup)
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    except ValueError as exc:
        raise HTTPException(404, str(exc))


@router.post("/run")
def run(body: RunBody):
    try:
        return svc().coding.run(body.root, body.command, approved=body.approved, timeout_s=body.timeout_s)
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc))


@router.get("/git")
def git(root: str, action: str = "status"):
    try:
        return svc().coding.git(root, action)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc))
