"""Security router: scans, dashboard, scanner status."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.api.deps import require_token
from backend.schemas import ScanRequest

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


@router.get("/scanners")
def scanner_status():
    return svc().scanner.scanner_status()


@router.get("/scans")
def list_scans():
    return svc().scanner.list_scans()


@router.get("/scans/{scan_id}")
def get_scan(scan_id: str):
    s = svc().scanner.get_scan(scan_id)
    if not s:
        raise HTTPException(404, "Scan not found")
    return s


class ScanBody(BaseModel):
    path: str
    recursive: bool = True
    source: str = "local"


@router.post("/scans")
def create_scan(body: ScanBody):
    s = svc()
    scan_id = s.scanner.create_scan(body.path, body.recursive, body.source)
    task_id = s.jobs.submit_sync("scan", f"Scan {body.path}", s.scanner.scan_path, body.path, body.recursive, scan_id=scan_id)
    return {"scan_id": scan_id, "task_id": task_id}


@router.get("/dashboard")
def dashboard():
    return svc().scanner.dashboard()