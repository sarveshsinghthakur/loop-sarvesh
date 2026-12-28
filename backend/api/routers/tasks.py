"""Tasks router."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from backend.api.deps import require_token

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


@router.get("")
def list_tasks(limit: int = 50):
    return svc().jobs.list_tasks(limit)


@router.get("/{task_id}")
def get_task(task_id: str):
    t = svc().jobs.get_task(task_id)
    if not t:
        raise HTTPException(404, "Task not found")
    return t