"""Files router: upload, list allowed dirs, authorize directories."""
from __future__ import annotations

import shutil
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from pydantic import BaseModel

from backend.api.deps import require_token
from backend.core.paths import add_allowed_dir, iter_files, remove_allowed_dir

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


@router.get("/allowed-dirs")
def list_allowed_dirs():
    return {"allowed_dirs": svc().settings.allowed_dirs}


class PathBody(BaseModel):
    path: str


@router.post("/allowed-dirs")
def add_dir(body: PathBody):
    try:
        p = svc().authorize_dir(body.path)
        return {"ok": True, "path": p}
    except NotADirectoryError as exc:
        raise HTTPException(400, str(exc))


@router.delete("/allowed-dirs")
def remove_dir(path: str):
    return {"ok": svc().revoke_dir(path)}


@router.get("/list")
def list_files(path: str, recursive: bool = False):
    try:
        from backend.core.paths import resolve_safe_path

        root = resolve_safe_path(path, svc().settings)
        files = [str(p) for p in iter_files(root, recursive, svc().settings)]
        return {"files": files}
    except PermissionError as exc:
        raise HTTPException(403, str(exc))


@router.post("/upload")
async def upload(file: UploadFile = File(...)):
    settings = svc().settings
    if file.size and file.size > settings.max_file_size_mb * 1024 * 1024:
        raise HTTPException(413, "File too large")
    dest = settings.uploads_dir / f"{uuid.uuid4().hex}_{file.filename}"
    with open(dest, "wb") as out:
        shutil.copyfileobj(file.file, out)
    return {"path": str(dest), "name": file.filename, "size": dest.stat().st_size}


@router.post("/upload-batch")
async def upload_batch(files: list[UploadFile] = File(...)):
    settings = svc().settings
    out: list[dict] = []
    for f in files:
        dest = settings.uploads_dir / f"{uuid.uuid4().hex}_{f.filename}"
        with open(dest, "wb") as o:
            shutil.copyfileobj(f.file, o)
        out.append({"path": str(dest), "name": f.filename, "size": dest.stat().st_size})
    return {"files": out}