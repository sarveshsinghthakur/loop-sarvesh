"""Scan engine: orchestrates scanners per file, computes shared context,
records findings, and reports scanner availability honestly.

Long scans run as background tasks via the JobManager; progress is published
to the EventBus for live WebSocket updates.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.core.config import Settings
from backend.core.events import get_bus
from backend.core.logging import get_logger
from backend.core.paths import iter_files, resolve_safe_path
from backend.database.db import Database
from backend.database.models import Finding as FindingRow
from backend.database.models import Scan as ScanRow
from backend.scanner.archive import ArchiveScanner
from backend.scanner.base import Finding, ScanContext, sha256_file
from backend.scanner.external import all_scanners
from backend.scanner.filetype import detect_type, is_text_file, read_text
from backend.scanner.heuristics import HeuristicScanner

log = get_logger("engine")


class ScanEngine:
    def __init__(self, db: Database, settings: Settings):
        self.db = db
        self.settings = settings
        # heuristics + archive always present; external scanners probed at runtime
        if settings.external_scanners:
            self.scanners: list = [ArchiveScanner(settings)] + all_scanners()
        else:
            self.scanners = [ArchiveScanner(settings), HeuristicScanner()]

    def scanner_status(self) -> list[dict]:
        return [{"name": s.name, "description": s.description, "available": s.available()[0], "reason": s.available()[1]} for s in self.scanners]

    def _build_ctx(self, path: Path) -> ScanContext:
        size = path.stat().st_size
        with open(path, "rb") as f:
            head = f.read(4096)
        ftype = detect_type(path, head)
        text_ok = is_text_file(path, head)
        text = read_text(path) if text_ok else None
        return ScanContext(path=path, size=size, sha256=sha256_file(path), file_type=ftype, is_text=text_ok, text=text, raw_head=head)

    def scan_file(self, path: Path) -> list[Finding]:
        ctx = self._build_ctx(path)
        findings: list[Finding] = []
        for scanner in self.scanners:
            ok, reason = scanner.available()
            if not ok:
                continue
            try:
                findings.extend(scanner.scan(path, ctx))
            except Exception as exc:
                log.warning("scanner %s failed on %s: %s", scanner.name, path.name, exc)
        return findings

    def scan_path(self, root: str, recursive: bool, source: str = "local", scan_id: str | None = None) -> dict:
        """Synchronous scan used by the background worker. Returns stats dict."""
        resolved = resolve_safe_path(root, self.settings)
        files = list(iter_files(resolved, recursive, self.settings))
        total = len(files)
        bus = get_bus()
        t0 = time.time()
        stats = {"total_files": total, "scanned": 0, "findings": 0, "by_severity": {}, "scanners_unavailable": {}, "errors": []}
        sev_order = ["Critical", "High", "Medium", "Low", "Informational"]
        for sev in sev_order:
            stats["by_severity"][sev] = 0

        # record unavailable scanners once
        for s in self.scanners:
            ok, reason = s.available()
            if not ok:
                stats["scanners_unavailable"][s.name] = reason

        # Let batch-capable engines (ClamAV CLI) run once for the whole scan
        # instead of paying their startup cost per file.
        for s in self.scanners:
            prepare = getattr(s, "prepare_batch", None)
            if prepare is not None and s.available()[0]:
                try:
                    prepare(files)
                except Exception as exc:
                    log.warning("scanner %s batch prep failed: %s", s.name, exc)

        with self.db.session() as session:
            scan = session.get(ScanRow, scan_id) if scan_id else None
            for i, fp in enumerate(files):
                try:
                    file_findings = self.scan_file(fp)
                except Exception as exc:
                    stats["errors"].append({"file": str(fp), "error": str(exc)})
                    file_findings = []
                for f in file_findings:
                    stats["by_severity"][f.severity] = stats["by_severity"].get(f.severity, 0) + 1
                    stats["findings"] += 1
                    if scan:
                        session.add(self._to_row(f, scan.id))
                stats["scanned"] = i + 1
                progress = (i + 1) / max(total, 1)
                bus.publish("scan.progress", {"scan_id": scan_id, "progress": progress, "scanned": i + 1, "total": total, "current": fp.name, "findings": stats["findings"]})
            if scan:
                scan.stats = stats
                scan.status = "done"
                scan.finished_at = datetime.now(timezone.utc)
        stats["duration_s"] = round(time.time() - t0, 2)
        bus.publish("scan.done", {"scan_id": scan_id, "stats": stats})
        return stats

    @staticmethod
    def _to_row(f: Finding, scan_id: str) -> FindingRow:
        return FindingRow(
            scan_id=scan_id, file_path=f.file_path, file_name=f.file_name,
            file_type=f.file_type, file_size=f.file_size, sha256=f.sha256,
            scanner=f.scanner, detection_status=f.detection_status,
            threat_category=f.threat_category, severity=f.severity, confidence=f.confidence,
            evidence=f.evidence, explanation=f.explanation, remediation=f.remediation,
            auto_remediable=f.auto_remediable,
        )

    def create_scan(self, root: str, recursive: bool, source: str = "local", task_id: str | None = None) -> str:
        with self.db.session() as s:
            scan = ScanRow(root=root, recursive=recursive, source=source, status="running", task_id=task_id)
            s.add(scan)
            s.flush()
            return scan.id

    def list_scans(self) -> list[dict]:
        with self.db.session() as s:
            rows = s.execute(select(ScanRow).order_by(ScanRow.created_at.desc())).scalars().all()
            return [
                {"id": r.id, "root": r.root, "status": r.status, "stats": r.stats or {}, "created_at": r.created_at.isoformat() if r.created_at else "", "finished_at": r.finished_at.isoformat() if r.finished_at else "", "findings_count": len(r.findings)}
                for r in rows
            ]

    def get_scan(self, scan_id: str) -> dict | None:
        with self.db.session() as s:
            r = s.get(ScanRow, scan_id)
            if not r:
                return None
            return {
                "id": r.id, "root": r.root, "recursive": r.recursive, "source": r.source,
                "status": r.status, "stats": r.stats or {}, "created_at": r.created_at.isoformat() if r.created_at else "",
                "finished_at": r.finished_at.isoformat() if r.finished_at else "",
                "findings": [
                    {"id": f.id, "scanner": f.scanner, "file_path": f.file_path, "file_name": f.file_name, "file_type": f.file_type,
                     "file_size": f.file_size, "sha256": f.sha256, "detection_status": f.detection_status, "threat_category": f.threat_category,
                     "severity": f.severity, "confidence": f.confidence, "evidence": f.evidence, "explanation": f.explanation,
                     "remediation": f.remediation, "auto_remediable": f.auto_remediable}
                    for f in r.findings
                ],
            }

    def dashboard(self) -> dict:
        with self.db.session() as s:
            scans = s.execute(select(ScanRow).order_by(ScanRow.created_at.desc())).scalars().all()
            total_scans = len(scans)
            latest = scans[0].created_at.isoformat() if scans else None
            sev_counts = {"Critical": 0, "High": 0, "Medium": 0, "Low": 0, "Informational": 0}
            suspicious = confirmed = vulnerabilities = 0
            files_scanned = 0
            for sc in scans:
                st = sc.stats or {}
                files_scanned += st.get("scanned", 0)
                for k, v in (st.get("by_severity") or {}).items():
                    sev_counts[k] = sev_counts.get(k, 0) + v
            for sc in scans:
                for f in sc.findings:
                    if f.detection_status == "confirmed":
                        confirmed += 1
                    elif f.detection_status == "vulnerability":
                        vulnerabilities += 1
                    elif f.detection_status == "suspicious":
                        suspicious += 1
            from backend.database.models import QuarantineItem, RemediationRecord

            quarantined = s.execute(select(QuarantineItem).where(QuarantineItem.restored.is_(False))).scalars().all()
            remediated = s.execute(select(RemediationRecord).where(RemediationRecord.status.in_(["applied", "verified"]))).scalars().all()
            return {
                "total_files_scanned": files_scanned,
                "total_scans": total_scans,
                "suspicious_files": suspicious,
                "confirmed_detections": confirmed,
                "vulnerabilities": vulnerabilities,
                "files_quarantined": len(quarantined),
                "files_remediated": len(remediated),
                "latest_scan": latest,
                "severity_distribution": sev_counts,
                "scans": [{"id": sc.id, "root": sc.root, "status": sc.status, "created_at": sc.created_at.isoformat() if sc.created_at else "", "findings": len(sc.findings)} for sc in scans[:20]],
            }