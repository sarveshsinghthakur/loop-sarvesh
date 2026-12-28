"""Memory API router - cross-thread memory store and search.

All endpoints operate on the same persistent ``MemoryItem`` table the agent
engine injects into every conversation, so facts saved through the API/CLI/GUI
are recalled by the model in any thread.

Endpoints:
  GET  /api/memory                 - list stored memories
  POST /api/memory/store           - save/update a durable note/fact
  POST /api/memory/search          - search saved memories
  DELETE /api/memory/{key}         - forget a memory by key or id
  POST /api/memory/clear_thread    - clear all memories from a thread
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.api.deps import require_token
from backend.core.logging import get_logger
from backend.services import memory_store
from backend.services.container import get_services

log = get_logger("memory")

router = APIRouter(dependencies=[Depends(require_token)])


class MemoryStore(BaseModel):
    key: str
    content: str
    tags: list[str] | None = None
    source_thread: str | None = None
    source: str = "user"


class MemorySearch(BaseModel):
    query: str = ""
    limit: int = 20


class MemoryClearThread(BaseModel):
    source_thread: str


@router.get("")
def memory_list(limit: int = 100):
    """List saved memories (newest first)."""
    return {"items": memory_store.list_items(get_services().db, limit=limit)}


@router.post("/store")
def memory_store_item(body: MemoryStore):
    """Save a durable note/fact for the user (memory). Tags and source_thread are optional."""
    try:
        item = memory_store.store(
            get_services().db,
            body.key,
            body.content,
            tags=body.tags,
            source_thread=body.source_thread,
            source=body.source or "user",
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "key": item["key"], "item": item}


@router.post("/search")
def memory_search(body: MemorySearch):
    """Search saved memories by keyword across keys and content."""
    results = memory_store.search(get_services().db, body.query, limit=body.limit)
    return {"results": results}


@router.delete("/{ref}")
def memory_delete(ref: str):
    """Forget a memory by key or id."""
    ok = memory_store.delete(get_services().db, ref)
    if not ok:
        raise HTTPException(404, "Memory not found")
    return {"ok": True, "deleted": ref}


@router.post("/clear_thread")
def memory_clear_thread(body: MemoryClearThread):
    """Clear all memories that originated from a specific thread conversation."""
    deleted = memory_store.clear_thread(get_services().db, body.source_thread)
    return {"deleted": deleted}
