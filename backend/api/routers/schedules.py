"""Scheduled tasks router (natural-language scheduling agent)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.api.deps import require_token

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


class CreateBody(BaseModel):
    text: str
    timezone: str = "UTC"
    confirm: bool = False
    kind: str | None = None
    name: str | None = None
    params: dict | None = None
    enabled: bool = True
    retries: int = 2
    retry_delay_s: int = 60


class ParseBody(BaseModel):
    text: str
    timezone: str = "UTC"


class UpdateBody(BaseModel):
    name: str | None = None
    kind: str | None = None
    prompt: str | None = None
    schedule: dict | None = None
    params: dict | None = None
    timezone: str | None = None
    retries: int | None = None
    retry_delay_s: int | None = None
    enabled: bool | None = None


@router.get("")
def list_tasks():
    return svc().schedules.list()


@router.post("/parse")
def parse_task(body: ParseBody):
    return svc().schedules.parse(body.text, body.timezone)


@router.post("")
def create_task(body: CreateBody):
    try:
        return svc().schedules.create(
            body.text, timezone_name=body.timezone, confirm=body.confirm,
            kind=body.kind, name=body.name, params=body.params, enabled=body.enabled,
            retries=body.retries, retry_delay_s=body.retry_delay_s,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc))


@router.get("/history")
def history(task_id: str | None = None, limit: int = 50):
    return svc().schedules.history(task_id, limit)


@router.get("/{task_id}")
def get_task(task_id: str):
    task = svc().schedules.get(task_id)
    if not task:
        raise HTTPException(404, "Scheduled task not found")
    return task


@router.patch("/{task_id}")
def update_task(task_id: str, body: UpdateBody):
    fields = body.model_dump(exclude_none=True)
    enabled = fields.pop("enabled", None)
    try:
        if fields:
            svc().schedules.update(task_id, **fields)
        if enabled is True:
            return svc().schedules.resume(task_id)
        if enabled is False:
            return svc().schedules.pause(task_id)
        return svc().schedules.get(task_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    except PermissionError as exc:
        raise HTTPException(403, str(exc))


@router.post("/{task_id}/pause")
def pause_task(task_id: str):
    try:
        return svc().schedules.pause(task_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc))


@router.post("/{task_id}/resume")
def resume_task(task_id: str):
    try:
        return svc().schedules.resume(task_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc))
    except PermissionError as exc:
        raise HTTPException(403, str(exc))


@router.post("/{task_id}/approve")
def approve_task(task_id: str, approved: bool = True):
    try:
        return svc().schedules.approve(task_id, approved)
    except ValueError as exc:
        raise HTTPException(404, str(exc))


@router.post("/{task_id}/run")
async def run_task(task_id: str):
    result = await svc().schedules.run_now(task_id)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error") or "Task failed")
    return result


@router.delete("/{task_id}")
def delete_task(task_id: str):
    return {"ok": svc().schedules.delete(task_id)}
