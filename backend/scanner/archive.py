"""Safe archive inspection with zip-bomb / traversal protection.

Archives are NEVER extracted wholesale. Entries are inspected by name and,
for small text entries, read in-memory under strict size/ratio limits.
"""
from __future__ import annotations

import tarfile
import zipfile
from pathlib import Path

from backend.core.config import Settings
from backend.scanner.base import BaseScanner, Finding, ScanContext

ARCHIVE_EXTS = {".zip", ".jar", ".war", ".tar", ".gz", ".tgz", ".bz2", ".xz"}
EXEC_ENTRY_EXTS = {".exe", ".dll", ".scr", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".jse", ".hta", ".sh"}


class ArchiveScanner(BaseScanner):
    name = "archive"
    description = "Safe archive inspection: traversal entries, executables, expansion limits."

    def __init__(self, settings: Settings):
        self.settings = settings

    def _supports(self, path: Path) -> bool:
        suf = path.suffix.lower()
        return suf in ARCHIVE_EXTS or path.name.lower().endswith((".tar.gz", ".tar.bz2", ".tar.xz"))

    def scan(self, path: Path, ctx: ScanContext) -> list[Finding]:
        if not self._supports(path):
            return []
        findings: list[Finding] = []
        s = self.settings
        max_entries = s.max_archive_entries
        max_total = s.max_archive_total_mb * 1024 * 1024
        max_ratio = s.max_archive_ratio

        def mk(**kw) -> Finding:
            base = dict(scanner=self.name, file_path=str(path), file_name=path.name,
                        file_type=ctx.file_type, file_size=ctx.size, sha256=ctx.sha256)
            base.update(kw)
            return Finding(**base)

        try:
            if zipfile.is_zipfile(path):
                with zipfile.ZipFile(path) as zf:
                    infos = zf.infolist()
                    if len(infos) > max_entries:
                        findings.append(mk(
                            detection_status="suspicious", threat_category="Archive: excessive entry count",
                            severity="High", confidence="high",
                            evidence=[{"location": "archive", "snippet": f"{len(infos)} entries > limit {max_entries}"}],
                            explanation="Archive contains more entries than the configured limit (possible zip bomb).",
                            remediation="Do not extract. Inspect manually in a sandbox.",
                        ))
                        return findings
                    total = sum(i.file_size for i in infos)
                    if ctx.size > 0 and total / max(ctx.size, 1) > max_ratio:
                        findings.append(mk(
                            detection_status="suspicious", threat_category="Archive: high expansion ratio",
                            severity="High", confidence="high",
                            evidence=[{"location": "archive", "snippet": f"ratio {total / max(ctx.size,1):.0f}:1"}],
                            explanation="Archive expands far beyond its compressed size (possible zip bomb).",
                            remediation="Do not extract. Inspect manually in a sandbox.",
                        ))
                    if total > max_total:
                        findings.append(mk(
                            detection_status="suspicious", threat_category="Archive: exceeds total size limit",
                            severity="Medium", confidence="high",
                            evidence=[{"location": "archive", "snippet": f"{total} bytes uncompressed"}],
                            explanation="Uncompressed content exceeds the configured total-size limit.",
                            remediation="Do not extract fully; inspect individual entries.",
                        ))
                    for info in infos:
                        name = info.filename
                        if name.startswith("/") or ".." in Path(name).parts or (len(name) > 1 and name[1] == ":"):
                            findings.append(mk(
                                detection_status="suspicious", threat_category="Archive: path traversal entry",
                                severity="High", confidence="high",
                                evidence=[{"location": "entry", "snippet": name}],
                                explanation="Archive entry would escape the extraction directory (Zip Slip).",
                                remediation="Never extract this archive without sanitizing entry paths.",
                            ))
                        ext = Path(name).suffix.lower()
                        if ext in EXEC_ENTRY_EXTS:
                            findings.append(mk(
                                detection_status="info", threat_category="Archive: executable entry",
                                severity="Low", confidence="high",
                                evidence=[{"location": "entry", "snippet": name}],
                                explanation="Archive contains an executable/script entry.",
                                remediation="Scan the entry separately before running anything.",
                            ))
            elif tarfile.is_tarfile(path):
                with tarfile.open(path) as tf:
                    members = tf.getmembers()
                    if len(members) > max_entries:
                        findings.append(mk(
                            detection_status="suspicious", threat_category="Archive: excessive entry count",
                            severity="High", confidence="high",
                            evidence=[{"location": "archive", "snippet": f"{len(members)} entries"}],
                            explanation="Tar archive exceeds the entry-count limit.",
                            remediation="Do not extract. Inspect manually.",
                        ))
                        return findings
                    total = sum(m.size for m in members)
                    if ctx.size > 0 and total / max(ctx.size, 1) > max_ratio:
                        findings.append(mk(
                            detection_status="suspicious", threat_category="Archive: high expansion ratio",
                            severity="High", confidence="high",
                            evidence=[{"location": "archive", "snippet": f"ratio {total / max(ctx.size,1):.0f}:1"}],
                            explanation="Tar archive expands far beyond its compressed size.",
                            remediation="Do not extract. Inspect manually.",
                        ))
                    for m in members:
                        if m.name.startswith("/") or ".." in Path(m.name).parts:
                            findings.append(mk(
                                detection_status="suspicious", threat_category="Archive: path traversal entry",
                                severity="High", confidence="high",
                                evidence=[{"location": "entry", "snippet": m.name}],
                                explanation="Tar entry path escapes the extraction directory.",
                                remediation="Never extract without sanitizing entry paths.",
                            ))
                        if m.issym() or m.islnk():
                            findings.append(mk(
                                detection_status="suspicious", threat_category="Archive: link entry",
                                severity="Medium", confidence="high",
                                evidence=[{"location": "entry", "snippet": f"{m.name} -> {m.linkname}"}],
                                explanation="Archive contains a symlink/hardlink that could redirect writes.",
                                remediation="Inspect link targets before extraction.",
                            ))
        except (zipfile.BadZipFile, tarfile.TarError, OSError) as exc:
            findings.append(mk(
                detection_status="info", threat_category="Archive: unreadable/corrupt",
                severity="Informational", confidence="high",
                evidence=[{"location": "archive", "snippet": str(exc)[:120]}],
                explanation="Archive could not be parsed; it may be corrupt or malformed.",
                remediation="Verify the file's origin and integrity.",
            ))
        return findings