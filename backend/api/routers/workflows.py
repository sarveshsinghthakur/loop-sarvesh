"""Workflow automation router."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.api.deps import require_token

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


class CreateBody(BaseModel):
    name: str
    description: str = ""
    trigger: dict | None = None
    steps: list[dict]
    enabled: bool = True


class UpdateBody(BaseModel):
    name: str | None = None
    description: str | None = None
    trigger: dict | None = None
    steps: list[dict] | None = None
    enabled: bool | None = None


def _run(workflow_id: str, trigger: str, approved: bool):
    try:
        return svc().workflows.run(workflow_id, trigger, approved)
    except ValueError as exc:
        raise HTTPException(404, str(exc))


@router.get("")
def list_workflows():
    return svc().workflows.list()


@router.post("")
def create_workflow(body: CreateBody):
    try:
        return svc().workflows.create(**body.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/runs")
def runs(workflow_id: str | None = None, limit: int = 30):
    return svc().workflows.runs(workflow_id, limit)


@router.post("/runs/{run_id}/resume")
def resume_run(run_id: str, approved: bool = True):
    try:
        return svc().workflows.resume(run_id, approved)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/{workflow_id}")
def get_workflow(workflow_id: str):
    workflow = svc().workflows.get(workflow_id)
    if not workflow:
        raise HTTPException(404, "Workflow not found")
    return workflow


@router.patch("/{workflow_id}")
def update_workflow(workflow_id: str, body: UpdateBody):
    try:
        return svc().workflows.update(workflow_id, body.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/{workflow_id}/run")
def run_workflow(workflow_id: str, approved: bool = False, trigger: str = "manual"):
    return _run(workflow_id, trigger, approved)


@router.delete("/{workflow_id}")
def delete_workflow(workflow_id: str):
    return {"ok": svc().workflows.delete(workflow_id)}
