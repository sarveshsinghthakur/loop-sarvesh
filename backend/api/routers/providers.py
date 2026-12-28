"""Providers + models router."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from backend.api.deps import require_token
from backend.schemas import GenericResponse, ProviderCreate, ProviderUpdate

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


@router.get("")
def list_providers():
    return svc().providers.list_providers()


@router.post("")
def create_provider(body: ProviderCreate):
    return svc().providers.create_provider(body)


@router.get("/{provider_id}")
def get_provider(provider_id: str):
    p = svc().providers.get_provider(provider_id)
    if not p:
        raise HTTPException(404, "Provider not found")
    return p


@router.patch("/{provider_id}")
def update_provider(provider_id: str, body: ProviderUpdate):
    return svc().providers.update_provider(provider_id, body)


@router.delete("/{provider_id}")
def delete_provider(provider_id: str):
    return {"ok": svc().providers.delete_provider(provider_id)}


@router.post("/{provider_id}/test")
async def test_provider(provider_id: str):
    return await svc().providers.test_connection(provider_id)


@router.get("/{provider_id}/models")
async def list_provider_models(provider_id: str):
    try:
        return {"models": await svc().providers.list_models(provider_id)}
    except Exception as exc:
        raise HTTPException(502, str(exc))


@router.get("/catalog/all")
def catalog():
    return svc().providers.catalog()