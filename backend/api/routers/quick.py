"""Quick-connect router: base URL + key -> connector, MCP server or AI model."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.api.deps import require_token
from backend.services.quick import connect_model, connect_url, presets_payload

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


class QuickConnectRequest(BaseModel):
    url: str
    key: str = ""
    name: str = ""
    header: str = ""
    transport: str = ""


class QuickModelRequest(BaseModel):
    base_url: str
    key: str = ""
    name: str = ""
    model: str = ""
    api_format: str = ""
    kind: str = ""


@router.get("/presets")
def presets():
    return presets_payload()


@router.post("/connect")
async def quick_connect(body: QuickConnectRequest):
    try:
        return await connect_url(
            svc(),
            body.url,
            body.key,
            name=body.name,
            header=body.header,
            transport=body.transport,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/model")
async def quick_model(body: QuickModelRequest):
    try:
        return await connect_model(
            svc(),
            body.base_url,
            body.key,
            name=body.name,
            model=body.model,
            api_format=body.api_format,
            kind=body.kind,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
