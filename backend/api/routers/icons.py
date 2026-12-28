"""Icon registry and cached SVG delivery."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel

from backend.api.deps import require_token
from backend.services import icons as icon_service

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


@router.get("/registry")
def registry():
    return icon_service.registry(svc().db)


@router.get("/resolve")
def resolve(name: str, category: str = ""):
    return icon_service.resolve(name, category, svc().db)


@router.get("/search")
def search(q: str = Query("", min_length=0), limit: int = 32):
    return icon_service.search_icons(svc().settings, q, min(max(limit, 1), 64))


@router.get("/svg")
def svg(key: str):
    try:
        content, source = icon_service.get_svg(svc().settings, key)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return Response(content=content, media_type="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=86400", "X-Icon-Source": source})


class OverrideBody(BaseModel):
    entity: str
    icon: str = ""


@router.post("/override")
def set_override(body: OverrideBody):
    if not body.entity.strip():
        raise HTTPException(400, "An entity name is required")
    return {"overrides": icon_service.save_override(svc().db, body.entity.strip(), body.icon.strip())}


class UploadBody(BaseModel):
    name: str
    svg: str
    entity: str = ""


@router.post("/upload")
def upload(body: UploadBody):
    try:
        return icon_service.store_custom(svc().settings, svc().db, body.name, body.svg, body.entity)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
