"""Scanner plugin interface.

Every scanner implements `scan(path, ctx) -> list[Finding]`. Scanners must be
pure static analysis — never execute the target file. `available()` reports
honestly whether the underlying engine is installed/reachable.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

SEVERITIES = ("Critical", "High", "Medium", "Low", "Informational")


@dataclass
class Finding:
    scanner: str
    file_path: str
    file_name: str
    file_type: str = ""
    file_size: int = 0
    sha256: str = ""
    detection_status: str = "suspicious"  # suspicious|confirmed|vulnerability|info
    threat_category: str = ""
    severity: str = "Low"
    confidence: str = "medium"
    evidence: list[dict] = field(default_factory=list)
    explanation: str = ""
    remediation: str = ""
    auto_remediable: bool = False

    def to_dict(self) -> dict:
        return {
            "scanner": self.scanner,
            "file_path": self.file_path,
            "file_name": self.file_name,
            "file_type": self.file_type,
            "file_size": self.file_size,
            "sha256": self.sha256,
            "detection_status": self.detection_status,
            "threat_category": self.threat_category,
            "severity": self.severity,
            "confidence": self.confidence,
            "evidence": self.evidence,
            "explanation": self.explanation,
            "remediation": self.remediation,
            "auto_remediable": self.auto_remediable,
        }


@dataclass
class ScanContext:
    """Shared per-file context computed once by the engine."""

    path: Path
    size: int
    sha256: str
    file_type: str
    is_text: bool
    text: str | None = None  # decoded text for text files (bounded)
    raw_head: bytes = b""


def sha256_file(path: Path, chunk: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


class BaseScanner:
    name: str = "base"
    description: str = ""

    def available(self) -> tuple[bool, str]:
        """Return (is_available, reason_if_not)."""
        return True, ""

    def scan(self, path: Path, ctx: ScanContext) -> list[Finding]:
        raise NotImplementedError