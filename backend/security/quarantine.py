"""Quarantine manager.

Quarantine = copy the file into LOOP's protected quarantine store and record
it. Originals are NEVER deleted or overwritten by default. Moving the original
out of its location requires an explicit `move_original=True` authorization.
Restore copies the quarantined file back (never overwrites an existing file).
"""
from __future__ import annotations

import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from backend.core.config import Settings
from backend.core.logging import get_logger
from backend.core.paths import resolve_safe_path
from backend.database.db import Database
from backend.database.models import QuarantineItem
from backend.scanner.base import sha256_file

log = get_logger("quarantine")


class QuarantineManager:
    def __init__(self, db: Database, settings: Settings):
        self.db = db
        self.settings = settings

    def quarantine(self, raw_path: str, reason: str, *, move_original: bool = False) -> dict:
        src = resolve_safe_path(raw_path, self.settings)
        if not src.is_file():
            raise ValueError("Quarantine target must be a file")
        qid = uuid.uuid4().hex
        dest = self.settings.quarantine_dir / f"{qid}_{src.name}"
        shutil.copy2(src, dest)
        digest = sha256_file(dest)
        moved = False
        if move_original:
            # explicit authorization: remove original only after verified copy
            if sha256_file(src) == digest:
                src.unlink()
                moved = True
        with self.db.session() as s:
            item = QuarantineItem(original_path=str(src), quarantine_path=str(dest), sha256=digest, reason=reason)
            s.add(item)
            s.flush()
            out = {"id": item.id, "original_path": str(src), "quarantine_path": str(dest), "sha256": digest, "reason": reason, "moved_original": moved, "created_at": item.created_at.isoformat()}
        log.info("quarantined %s (moved_original=%s)", src.name, moved)
        return out

    def list_items(self) -> list[dict]:
        with self.db.session() as s:
            rows = s.execute(select(QuarantineItem).order_by(QuarantineItem.created_at.desc())).scalars().all()
            return [
                {"id": r.id, "original_path": r.original_path, "quarantine_path": r.quarantine_path, "sha256": r.sha256,
                 "reason": r.reason, "restored": r.restored, "created_at": r.created_at.isoformat() if r.created_at else ""}
                for r in rows
            ]

    def restore(self, item_id: str, dest_dir: str | None = None) -> dict:
        with self.db.session() as s:
            item = s.get(QuarantineItem, item_id)
            if not item:
                raise ValueError("Quarantine item not found")
            qpath = Path(item.quarantine_path)
            if not qpath.exists():
                raise FileNotFoundError("Quarantined copy is missing")
            target_dir = Path(dest_dir) if dest_dir else Path(item.original_path).parent
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / Path(item.original_path).name
            if target.exists():
                raise FileExistsError(f"Restore target already exists: {target}. Choose another destination.")
            shutil.copy2(qpath, target)
            item.restored = True
            return {"id": item.id, "restored_to": str(target)}

    def delete_item(self, item_id: str) -> bool:
        """Delete the quarantined COPY only (explicit user action)."""
        with self.db.session() as s:
            item = s.get(QuarantineItem, item_id)
            if not item:
                return False
            qpath = Path(item.quarantine_path)
            if qpath.exists() and qpath.parent == self.settings.quarantine_dir:
                qpath.unlink()
            s.delete(item)
            return True