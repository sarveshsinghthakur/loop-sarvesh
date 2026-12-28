"""Safe remediation engine.

For supported source files it proposes precise, verifiable edits:
- secrets: replace the secret value with a placeholder
- appended payload blocks (base64-exec etc.): remove the offending lines

It generates a real unified diff, writes a sanitized COPY (never overwrites the
original), and re-scans the output to verify the finding is gone. Binary
files, archives and documents are never rewritten — they are reported as
"not automatable" and routed to quarantine instead.
"""
from __future__ import annotations

import difflib
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from backend.core.config import Settings
from backend.core.errors import RemediationError
from backend.core.logging import get_logger
from backend.core.paths import resolve_safe_path
from backend.database.db import Database
from backend.database.models import RemediationRecord
from backend.scanner.filetype import TEXT_EXTS

log = get_logger("remediation")

# Patterns whose matched line can be safely rewritten by replacing the secret.
SECRET_LINE_PATTERNS = [
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{36}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"),
    re.compile(r"(?i)(api[_-]?key|apikey|secret[_-]?key|access[_-]?token|password|passwd|pwd)\s*[:=]\s*['\"][^'\"]{6,}['\"]"),
    re.compile(r"\b(sk|rk)_(live|test)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),
]
SECRET_PLACEHOLDER = "***REMOVED-BY-LOOP***"

# Patterns whose whole line is removed (appended payload constructs).
REMOVE_LINE_PATTERNS = [
    re.compile(r"(?i)(eval|exec|execute)\s*\(\s*(base64|atob|b64decode|FromBase64String)"),
    re.compile(r"(?i)powershell(\.exe)?\s+.{0,80}-(enc|encodedcommand)\s+[A-Za-z0-9+/=]{40,}"),
    re.compile(r"(?i)(IEX|Invoke-Expression).{0,120}(DownloadString|Net\.WebClient|Invoke-WebRequest)"),
]


@dataclass
class Proposal:
    finding_id: str
    source_path: str
    output_path: str
    patch: str
    changes: list[dict] = field(default_factory=list)
    automatable: bool = True
    reason: str = ""


@dataclass
class RemediationResult:
    finding_id: str
    source_path: str
    output_path: str
    patch: str
    status: str  # applied|verified|failed|not_possible
    report: dict = field(default_factory=dict)


class RemediationEngine:
    def __init__(self, db: Database, settings: Settings, scan_engine=None):
        self.db = db
        self.settings = settings
        self.scan_engine = scan_engine  # used to re-verify sanitized output

    # -- proposal ------------------------------------------------------------
    def propose_for_finding(self, finding: dict, output_dir: str) -> Proposal:
        return self.propose_combined([finding], output_dir)

    def propose_combined(self, findings: list[dict], output_dir: str) -> Proposal:
        """Combine all remediable changes for one file into a single proposal."""
        if not findings:
            raise ValueError("No findings provided")
        src = resolve_safe_path(findings[0]["file_path"], self.settings, must_exist=False)
        out_dir = resolve_safe_path(output_dir, self.settings, must_exist=False)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{src.stem}_cleaned{src.suffix}"

        if src.suffix.lower() not in TEXT_EXTS or not src.is_file():
            return Proposal(
                finding_id=",".join(f.get("id", "") for f in findings), source_path=str(src), output_path="",
                patch="", automatable=False,
                reason="Binary/document/archive files are not safely auto-remediable. Quarantine and investigate manually.",
            )

        try:
            lines = src.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
        except OSError as exc:
            raise RemediationError(f"Cannot read {src}: {exc}") from exc

        changes: list[dict] = []
        new_lines = list(lines)
        touched = False

        for finding in findings:
            locs = [e.get("location", "") for e in finding.get("evidence", [])]
            line_nums = sorted({int(m.group(1)) for loc in locs if (m := re.match(r"line (\d+)", str(loc)))})
            for ln in line_nums:
                idx = ln - 1
                if not (0 <= idx < len(new_lines)) or new_lines[idx] is None:
                    continue
                line = new_lines[idx]
                if any(p.search(line) for p in REMOVE_LINE_PATTERNS):
                    changes.append({"line": ln, "action": "remove_line", "snippet": line.strip()[:160]})
                    new_lines[idx] = None
                    touched = True
                elif any(p.search(line) for p in SECRET_LINE_PATTERNS):
                    redacted = line
                    for p in SECRET_LINE_PATTERNS:
                        redacted = p.sub(SECRET_PLACEHOLDER, redacted)
                    if redacted != line:
                        changes.append({"line": ln, "action": "replace_secret", "snippet": line.strip()[:160]})
                        new_lines[idx] = redacted
                        touched = True

        if not touched:
            return Proposal(
                finding_id=",".join(f.get("id", "") for f in findings), source_path=str(src), output_path="",
                patch="", automatable=False,
                reason="No reliable automated transformation for these findings. Manual review required.",
            )

        cleaned = [l for l in new_lines if l is not None]
        patch = "".join(difflib.unified_diff(
            lines, cleaned, fromfile=f"a/{src.name}", tofile=f"b/{out_path.name}", lineterm="\n",
        ))
        return Proposal(
            finding_id=",".join(f.get("id", "") for f in findings), source_path=str(src), output_path=str(out_path),
            patch=patch, changes=changes, automatable=True,
            reason="Verified line-level transformation.",
        )

    # -- apply -----------------------------------------------------------------
    def apply(self, proposal: Proposal, *, verify: bool = True) -> RemediationResult:
        if not proposal.automatable:
            return RemediationResult(proposal.finding_id, proposal.source_path, "", "", "not_possible", {"reason": proposal.reason})
        src = Path(proposal.source_path)
        out = Path(proposal.output_path)
        try:
            lines = src.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
            new_lines = list(lines)
            for ch in proposal.changes:
                idx = ch["line"] - 1
                if not (0 <= idx < len(new_lines)):
                    continue
                if ch["action"] == "remove_line":
                    new_lines[idx] = None
                elif ch["action"] == "replace_secret":
                    redacted = new_lines[idx]
                    for p in SECRET_LINE_PATTERNS:
                        redacted = p.sub(SECRET_PLACEHOLDER, redacted)
                    new_lines[idx] = redacted
            cleaned = "".join(l for l in new_lines if l is not None)
            out.write_text(cleaned, encoding="utf-8")
        except OSError as exc:
            return RemediationResult(proposal.finding_id, str(src), str(out), proposal.patch, "failed", {"error": str(exc)})

        report: dict = {"changes": proposal.changes, "original_preserved": True}
        status = "applied"
        if verify and self.scan_engine is not None:
            recheck = self.scan_engine.scan_file(out)
            still = [f for f in recheck if f.file_path == str(out) and f.threat_category]
            report["rescan_findings"] = len(still)
            report["rescan"] = [f.to_dict() for f in still[:10]]
            status = "verified" if not still else "applied"
        return RemediationResult(proposal.finding_id, str(src), str(out), proposal.patch, status, report)

    # -- persistence -------------------------------------------------------------
    def record(self, scan_id: str | None, result: RemediationResult) -> str:
        with self.db.session() as s:
            rec = RemediationRecord(
                scan_id=scan_id, source_path=result.source_path, output_path=result.output_path,
                patch=result.patch, status=result.status, report=result.report,
            )
            s.add(rec)
            s.flush()
            return rec.id

    def list_records(self) -> list[dict]:
        with self.db.session() as s:
            from sqlalchemy import select

            rows = s.execute(select(RemediationRecord).order_by(RemediationRecord.created_at.desc())).scalars().all()
            return [
                {"id": r.id, "scan_id": r.scan_id, "source_path": r.source_path, "output_path": r.output_path,
                 "patch": r.patch, "status": r.status, "report": r.report,
                 "created_at": r.created_at.isoformat() if r.created_at else ""}
                for r in rows
            ]

    def now_iso(self) -> str:
        return datetime.now(timezone.utc).isoformat()