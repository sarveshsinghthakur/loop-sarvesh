"""Controlled file transfer between approved local locations.

Every transfer is proposed first, checked against the authorized roots and a
size limit, then copied only after explicit approval. The full filesystem is
never exposed.
"""
from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

from sqlalchemy import select

from backend.core.errors import ApprovalRequired
from backend.core.paths import resolve_safe_path
from backend.database.db import Database
from backend.database.models import AuditLog, OperatorTransfer

DEFAULT_LIMIT_MB = 25


class SharingService:
    def __init__(self, db: Database, settings):
        self.db = db
        self.settings = settings

    def _limit(self) -> int:
        return int(getattr(self.settings, "operator_transfer_max_mb", DEFAULT_LIMIT_MB) or DEFAULT_LIMIT_MB) * 1024 * 1024

    @staticmethod
    def _one(row: OperatorTransfer) -> dict:
        return {
            "id": row.id, "direction": row.direction, "source": row.source,
            "destination": row.destination, "size": row.size, "sha256": row.sha256,
            "status": row.status, "approved": row.approved, "error": row.error,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "finished_at": row.finished_at.isoformat() if row.finished_at else None,
        }

    def propose(self, *, source: str, destination: str, direction: str = "upload") -> dict:
        if direction not in ("upload", "download"):
            raise ValueError("direction must be upload or download")
        src = resolve_safe_path(source, self.settings)
        dest_dir = resolve_safe_path(Path(destination).expanduser(), self.settings)
        if not dest_dir.is_dir():
            raise ValueError("Destination must be an existing approved folder")
        if src.is_dir():
            raise ValueError("Only single files can be transferred")
        size = src.stat().st_size
        limit = self._limit()
        if size > limit:
            raise ValueError(f"File is too large ({size} bytes). Limit: {limit // (1024 * 1024)} MB.")
        target = dest_dir / src.name
        if target.exists():
            raise ValueError(f"Destination already has a file named {src.name}")
        with self.db.session() as s:
            row = OperatorTransfer(
                direction=direction, source=str(src), destination=str(target),
                size=size, status="proposed", approved=False,
            )
            s.add(row)
            s.flush()
            s.add(AuditLog(actor="operator", action="operator.transfer.propose", detail={"id": row.id, "source": str(src), "target": str(target)}))
            return self._one(row)

    def approve(self, transfer_id: str, *, approved: bool = True) -> dict:
        if not approved:
            raise ApprovalRequired("A file transfer needs explicit approval.")
        with self.db.session() as s:
            row = s.get(OperatorTransfer, transfer_id)
            if not row:
                raise ValueError("Transfer not found")
            if row.status != "proposed":
                raise ValueError(f"Transfer is already {row.status}")
            source, target = Path(row.source), Path(row.destination)
            if not source.is_file():
                row.status, row.error = "error", "Source file is gone"
                return self._one(row)
            if target.exists():
                row.status, row.error = "error", "Destination file appeared"
                return self._one(row)
            if source.stat().st_size > self._limit():
                row.status, row.error = "error", "File grew beyond the size limit"
                return self._one(row)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            digest = hashlib.sha256(target.read_bytes()).hexdigest()
            source_digest = hashlib.sha256(source.read_bytes()).hexdigest()
            row.sha256 = digest
            row.approved = True
            if digest != source_digest:
                row.status, row.error = "error", "Hash mismatch after copy"
            else:
                row.status = "done"
            row.finished_at = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
            s.add(AuditLog(actor="operator", action="operator.transfer.done", detail={"id": row.id, "status": row.status}))
            return self._one(row)

    def deny(self, transfer_id: str) -> dict:
        with self.db.session() as s:
            row = s.get(OperatorTransfer, transfer_id)
            if not row:
                raise ValueError("Transfer not found")
            row.status = "denied"
            return self._one(row)

    def list(self, limit: int = 50) -> list[dict]:
        with self.db.session() as s:
            rows = s.execute(select(OperatorTransfer).order_by(OperatorTransfer.created_at.desc()).limit(limit)).scalars().all()
            return [self._one(r) for r in rows]

    def get(self, transfer_id: str) -> dict | None:
        with self.db.session() as s:
            row = s.get(OperatorTransfer, transfer_id)
            return self._one(row) if row else None
