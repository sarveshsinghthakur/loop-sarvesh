"""Theme router shared by the GUI and the CLI."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.api.deps import require_token

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


class SaveBody(BaseModel):
    name: str
    tokens: dict
    id: str | None = None


class ImportBody(BaseModel):
    theme: dict
    activate: bool = False


@router.get("")
def list_themes():
    service = svc().themes
    return {"active": service.active(), "themes": service.list()}


@router.get("/active")
def active():
    service = svc().themes
    theme = service.get(service.active())
    return {**theme, "css": service.css_vars(theme)}


@router.post("")
def save_theme(body: SaveBody):
    try:
        return svc().themes.save(body.name, body.tokens, body.id)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/import")
def import_theme(body: ImportBody):
    try:
        return svc().themes.import_json(body.theme, activate=body.activate)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, str(exc))


@router.get("/{theme_id}")
def get_theme(theme_id: str):
    try:
        service = svc().themes
        theme = service.get(theme_id)
        return {**theme, "css": service.css_vars(theme), "rich": service.rich_colors(theme)}
    except KeyError as exc:
        raise HTTPException(404, str(exc))


@router.post("/{theme_id}/activate")
def activate(theme_id: str):
    try:
        return svc().themes.set_active(theme_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc))


@router.get("/{theme_id}/export")
def export(theme_id: str):
    try:
        return svc().themes.export(theme_id)
    except KeyError as exc:
        raise HTTPException(404, str(exc))


@router.delete("/{theme_id}")
def delete(theme_id: str):
    return {"ok": svc().themes.delete(theme_id)}
