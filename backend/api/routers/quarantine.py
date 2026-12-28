"""Quarantine router."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.api.deps import require_token

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


class QuarantineBody(BaseModel):
    path: str
    reason: str = "suspicious"
    move_original: bool = False


@router.get("")
def list_items():
    return svc().quarantine.list_items()


@router.post("")
def quarantine(body: QuarantineBody):
    try:
        return svc().quarantine.quarantine(body.path, body.reason, move_original=body.move_original)
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(400, str(exc))


class RestoreBody(BaseModel):
    dest_dir: str | None = None


@router.post("/{item_id}/restore")
def restore(item_id: str, body: RestoreBody):
    try:
        return svc().quarantine.restore(item_id, body.dest_dir)
    except (ValueError, FileNotFoundError, FileExistsError) as exc:
        raise HTTPException(400, str(exc))


@router.delete("/{item_id}")
def delete(item_id: str):
    return {"ok": svc().quarantine.delete_item(item_id)}