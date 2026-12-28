"""Storage router: choose the local SQLite file or a Neon/PostgreSQL database."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.api.deps import require_token
from backend.database import storage

router = APIRouter(dependencies=[Depends(require_token)])


class StorageUrl(BaseModel):
    url: str


class StorageApply(StorageUrl):
    copy_local: bool = False


@router.get("")
def storage_status():
    return storage.status()


@router.post("/test")
def storage_test(body: StorageUrl):
    return storage.test_connection(body.url)


@router.post("/apply")
def storage_apply(body: StorageApply):
    result = storage.apply_choice(body.url, copy_local=body.copy_local)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error") or "Could not use that database.")
    return result


@router.post("/local")
def storage_local():
    result = storage.use_local()
    if not result.get("ok"):
        raise HTTPException(400, result.get("error") or "Could not switch to the local file.")
    return result
