"""Remediation tests."""
from __future__ import annotations

from pathlib import Path

from backend.remediation.engine import RemediationEngine


def test_remediates_secret(fixtures_dir, services):
    f = fixtures_dir / "leak.py"
    f.write_text('AWS_KEY = "AKIAIOSFODNN7EXAMPLE"\npassword = "hunter2secret"\n')
    services.authorize_dir(str(fixtures_dir))
    out_dir = fixtures_dir / "out"
    out_dir.mkdir()
    services.authorize_dir(str(out_dir))
    # scan to get findings
    scan_id = services.scanner.create_scan(str(fixtures_dir), False)
    services.scanner.scan_path(str(fixtures_dir), False, scan_id=scan_id)
    scan = services.scanner.get_scan(scan_id)
    file_findings = [x for x in scan["findings"] if x["file_name"] == "leak.py" and "secret" in x["threat_category"]]
    assert file_findings
    proposal = services.remediation.propose_combined(file_findings, str(out_dir))
    assert proposal.automatable
    result = services.remediation.apply(proposal)
    assert result.status in ("applied", "verified")
    cleaned = Path(result.output_path).read_text(encoding="utf-8")
    assert "AKIAIOSFODNN7EXAMPLE" not in cleaned
    assert "hunter2secret" not in cleaned
    assert "***REMOVED-BY-LOOP***" in cleaned


def test_binary_not_automatable(fixtures_dir, services):
    f = fixtures_dir / "blob.exe"
    f.write_bytes(b"\x00\x01\x02MZ")
    services.authorize_dir(str(fixtures_dir))
    out_dir = fixtures_dir / "out"
    out_dir.mkdir()
    services.authorize_dir(str(out_dir))
    finding = {"id": "1", "file_path": str(f), "evidence": [], "threat_category": "test"}
    proposal = services.remediation.propose_for_finding(finding, str(out_dir))
    assert not proposal.automatable
    assert "not safely auto-remediable" in proposal.reason


def test_original_preserved(fixtures_dir, services):
    f = fixtures_dir / "orig.py"
    f.write_text('password = "secret123"\n')
    services.authorize_dir(str(fixtures_dir))
    out_dir = fixtures_dir / "out"
    out_dir.mkdir()
    services.authorize_dir(str(out_dir))
    finding = {"id": "1", "file_path": str(f), "evidence": [{"location": "line 1"}], "threat_category": "Exposed secret"}
    proposal = services.remediation.propose_for_finding(finding, str(out_dir))
    result = services.remediation.apply(proposal)
    # original untouched
    assert "secret123" in f.read_text(encoding="utf-8")
    # cleaned copy has placeholder
    assert "secret123" not in Path(result.output_path).read_text(encoding="utf-8")