"""Scheduler router."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.api.deps import require_token

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


class JobBody(BaseModel):
    name: str
    kind: str
    schedule: dict
    params: dict
    enabled: bool = False


@router.get("")
def list_jobs():
    return svc().scheduler.list_jobs()


@router.post("")
def create_job(body: JobBody):
    return svc().scheduler.create_job(body.name, body.kind, body.schedule, body.params, body.enabled)


@router.patch("/{job_id}")
def toggle_job(job_id: str, enabled: bool):
    return svc().scheduler.toggle_job(job_id, enabled)


@router.delete("/{job_id}")
def delete_job(job_id: str):
    return {"ok": svc().scheduler.delete_job(job_id)}