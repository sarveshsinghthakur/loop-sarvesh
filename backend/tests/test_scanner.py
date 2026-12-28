"""Scanner tests: heuristics, archive safety, file-type detection."""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from backend.scanner.archive import ArchiveScanner
from backend.scanner.base import ScanContext, sha256_file
from backend.scanner.engine import ScanEngine
from backend.scanner.filetype import detect_type, is_text_file
from backend.scanner.heuristics import HeuristicScanner


def ctx(path: Path) -> ScanContext:
    with open(path, "rb") as f:
        head = f.read(4096)
    return ScanContext(
        path=path, size=path.stat().st_size, sha256=sha256_file(path),
        file_type=detect_type(path, head), is_text=is_text_file(path, head),
        text=path.read_text(encoding="utf-8", errors="replace") if is_text_file(path, head) else None,
        raw_head=head,
    )


def test_detects_aws_key(fixtures_dir):
    f = fixtures_dir / "leak.py"
    f.write_text('AWS_KEY = "AKIAIOSFODNN7EXAMPLE"\n')
    findings = HeuristicScanner().scan(f, ctx(f))
    cats = [x.threat_category for x in findings]
    assert any("AWS Access Key" in c for c in cats)


def test_detects_double_extension(fixtures_dir):
    f = fixtures_dir / "invoice.pdf.exe"
    f.write_bytes(b"MZ\x00\x00")
    findings = HeuristicScanner().scan(f, ctx(f))
    assert any("double extension" in x.threat_category for x in findings)


def test_detects_base64_eval(fixtures_dir):
    f = fixtures_dir / "obf.py"
    f.write_text("eval(base64.b64decode(payload))\n")
    findings = HeuristicScanner().scan(f, ctx(f))
    assert any("Base64 eval" in x.threat_category for x in findings)


def test_no_false_positive_on_clean_file(fixtures_dir):
    f = fixtures_dir / "clean.py"
    f.write_text("def add(a, b):\n    return a + b\n")
    findings = HeuristicScanner().scan(f, ctx(f))
    # only informational executable-type finding expected
    assert all(x.severity == "Informational" for x in findings)


def test_archive_zip_bomb_detected(settings, fixtures_dir):
    # create a zip with many small entries
    z = fixtures_dir / "bomb.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for i in range(10):
            zf.writestr(f"f{i}.txt", "A" * 1000)
    settings.max_archive_entries = 5
    scanner = ArchiveScanner(settings)
    findings = scanner.scan(z, ctx(z))
    assert any("excessive entry count" in x.threat_category for x in findings)


def test_archive_traversal_detected(settings, fixtures_dir):
    z = fixtures_dir / "evil.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("../escape.txt", "payload")
    scanner = ArchiveScanner(settings)
    findings = scanner.scan(z, ctx(z))
    assert any("path traversal" in x.threat_category for x in findings)


def test_engine_scans_directory(services, fixtures_dir):
    (fixtures_dir / "a.py").write_text('key = "AKIAIOSFODNN7EXAMPLE"\n')
    (fixtures_dir / "b.txt").write_text("clean")
    services.authorize_dir(str(fixtures_dir))
    scan_id = services.scanner.create_scan(str(fixtures_dir), True)
    stats = services.scanner.scan_path(str(fixtures_dir), True, scan_id=scan_id)
    assert stats["scanned"] == 2
    assert stats["findings"] >= 1


def test_external_scanners_toggle(services):
    """external_scanners=False keeps only heuristics + archive (fast)."""
    names = [s.name for s in services.scanner.scanners]
    assert names == ["archive", "heuristics"]
    # The default settings enable all external adapters.
    from backend.core.config import Settings

    assert Settings().external_scanners is True


def test_scanner_status_reports_unavailable(services):
    from backend.scanner import external

    status = services.scanner.scanner_status()
    names = [s["name"] for s in status]
    assert "heuristics" in names

    if all(s["available"] for s in status):
        # Every external engine is installed on this machine. The honesty
        # contract still holds: simulate one missing engine and confirm the
        # status reports it as unavailable with a human-readable reason.
        from backend.core.config import Settings

        full = ScanEngine(services.db, Settings(data_dir=services.settings.data_dir, external_scanners=True))
        orig = external._which
        try:
            external._which = lambda name: None if name in ("bandit", "pip-audit", "semgrep", "pysemgrep") else orig(name)
            fresh = ScanEngine(services.db, Settings(data_dir=services.settings.data_dir, external_scanners=True))
            missing = {s["name"]: s for s in fresh.scanner_status() if not s["available"]}
            assert "bandit" in missing and "pip-audit" in missing and "semgrep" in missing
            assert all(m["reason"] for m in missing.values())
        finally:
            external._which = orig
    else:
        unavailable = [s for s in status if not s["available"]]
        assert len(unavailable) >= 1
        assert all(s["reason"] for s in unavailable)