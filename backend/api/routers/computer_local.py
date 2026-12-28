"""Local computer runtime router (desktop observation and launching)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from backend.api.deps import require_token
from backend.core.errors import ApprovalRequired, LoopError, NotConfigured

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


class PermissionsBody(BaseModel):
    enabled: bool | None = None
    apps: list[str] | None = None
    folders: list[str] | None = None
    urls: list[str] | None = None
    allow_screenshots: bool | None = None


class OpenBody(BaseModel):
    target: str
    approved: bool = False


@router.get("/local")
def local_status():
    return svc().local_computer.status()


@router.put("/local/permissions")
def update_permissions(body: PermissionsBody):
    updated = svc().local_computer.update_permissions(body.model_dump(exclude_none=True))
    svc().computer.sync_permissions(updated)
    return updated


@router.post("/local/screenshot")
def screenshot():
    try:
        return svc().local_computer.screenshot()
    except ApprovalRequired as exc:
        raise HTTPException(202, str(exc))
    except NotConfigured as exc:
        raise HTTPException(409, str(exc))
    except LoopError as exc:
        raise HTTPException(exc.status or 400, str(exc))


@router.get("/local/screenshot/file")
def screenshot_file(path: str):
    from pathlib import Path

    folder = svc().local_computer._screenshots_dir()
    target = (folder / Path(path).name).resolve()
    if not target.is_relative_to(folder) or not target.is_file():
        raise HTTPException(404, "Screenshot not found")
    return FileResponse(target, media_type="image/png")


@router.get("/local/windows")
def windows():
    try:
        rows = svc().local_computer.windows()
    except NotConfigured as exc:
        raise HTTPException(409, str(exc))
    except LoopError as exc:
        raise HTTPException(exc.status or 400, str(exc))
    return {"windows": rows}


@router.post("/local/open")
def open_target(body: OpenBody):
    try:
        return svc().local_computer.open_target(body.target, approved=body.approved)
    except ApprovalRequired as exc:
        raise HTTPException(202, str(exc))
    except NotConfigured as exc:
        raise HTTPException(409, str(exc))
    except LoopError as exc:
        raise HTTPException(exc.status or 400, str(exc))
