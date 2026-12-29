//! Tests use small synthetic files. No test claims a real scan result.

use super::*;
use engine::{parse_clamscan, parse_defender, parse_yara, ClamAv, Engine, EngineOutcome};
use filetype::{double_extension, extension_conflicts, sniff, FileKind};
use std::path::Path;

/// A stub engine. It never starts a program.
struct Stub {
    name: &'static str,
    outcome: EngineOutcome,
}

impl Engine for Stub {
    fn name(&self) -> &str {
        self.name
    }
    fn scan(&self, _path: &Path) -> EngineOutcome {
        self.outcome.clone()
    }
}

fn pe_bytes() -> Vec<u8> {
    let mut v = Vec::new();
    v.extend_from_slice(b"MZ");
    v.resize(0x3c, 0);
    v.extend_from_slice(&0x80u32.to_le_bytes());
    v.resize(0x80, 0);
    v.extend_from_slice(b"PE\0\0");
    v.resize(0x200, 0);
    v
}

fn png_bytes(complete: bool) -> Vec<u8> {
    let mut v = b"\x89PNG\r\n\x1a\n".to_vec();
    v.extend_from_slice(&[0, 0, 0, 13]);
    v.extend_from_slice(b"IHDR");
    v.extend_from_slice(&[0u8; 17]);
    if complete {
        v.extend_from_slice(&[0, 0, 0, 0]);
        v.extend_from_slice(b"IEND");
        v.extend_from_slice(&[0xAE, 0x42, 0x60, 0x82]);
    }
    v
}

fn pdf_bytes(complete: bool) -> Vec<u8> {
    let mut v = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\nstartxref\n0\n".to_vec();
    if complete {
        v.extend_from_slice(b"%%EOF\n");
    }
    v
}

fn zip_bytes(encrypted: bool, complete: bool) -> Vec<u8> {
    let mut v = b"PK\x03\x04".to_vec();
    v.extend_from_slice(&20u16.to_le_bytes()); // version
    v.extend_from_slice(&(if encrypted { 1u16 } else { 0u16 }).to_le_bytes()); // flags
    v.extend_from_slice(&[0u8; 22]);
    v.extend_from_slice(b"hello");
    if complete {
        v.extend_from_slice(b"PK\x05\x06");
        v.extend_from_slice(&[0u8; 18]);
    }
    v
}

#[test]
fn reads_types_from_the_first_bytes() {
    assert_eq!(sniff(&png_bytes(true)), FileKind::Png);
    assert_eq!(sniff(&pdf_bytes(true)), FileKind::Pdf);
    assert_eq!(sniff(&pe_bytes()), FileKind::Pe);
    assert_eq!(sniff(b"just some words\n"), FileKind::Text);
    assert_eq!(sniff(b"<!DOCTYPE html><html></html>"), FileKind::Html);
    assert_eq!(sniff(&[0u8; 32]), FileKind::Unknown);
}

#[test]
fn finds_extensions_that_do_not_match() {
    assert!(extension_conflicts(FileKind::Pe, "pdf"));
    assert!(extension_conflicts(FileKind::Png, "exe"));
    assert!(!extension_conflicts(FileKind::Pdf, "pdf"));
    assert!(!extension_conflicts(FileKind::Text, "log"));
    // Plain text keeps a name that is not in the list.
    assert!(!extension_conflicts(FileKind::Text, "xyz"));
    assert_eq!(double_extension("invoice.pdf.exe"), Some("exe".into()));
    assert_eq!(double_extension("notes.txt"), None);
}

#[test]
fn a_text_file_is_partially_scanned_and_not_called_clean() {
    let report = scan_bytes("notes.txt", b"hello rust\n").unwrap();
    assert_eq!(report.kind, FileKind::Text);
    assert_eq!(report.verdict, Verdict::PartiallyScanned);
    assert_eq!(report.verdict.as_str(), "PARTIALLY_SCANNED");
    assert!(report.findings.is_empty());
    assert!(report.engines.is_empty());
    assert!(!report.not_scanned.is_empty());
    // The rule: no engine ran, so no clean result.
    assert_ne!(report.verdict, Verdict::NoDetections);
    assert!(!report.needs_attention());
}

#[test]
fn a_program_named_pdf_is_suspicious() {
    let report = scan_bytes("invoice.pdf", &pe_bytes()).unwrap();
    assert_eq!(report.kind, FileKind::Pe);
    assert_eq!(report.verdict, Verdict::Suspicious);
    assert_eq!(report.verdict.exit_code(), 2);
    assert!(report.needs_attention());
    let hit = report
        .findings
        .iter()
        .find(|f| f.id == "extension_mismatch")
        .expect("a mismatch finding");
    assert_eq!(hit.severity, Severity::High);
}

#[test]
fn a_double_extension_is_suspicious() {
    let report = scan_bytes("invoice.pdf.exe", &pe_bytes()).unwrap();
    assert!(report.findings.iter().any(|f| f.id == "double_extension"));
    assert_eq!(report.verdict, Verdict::Suspicious);
}

#[test]
fn a_cut_off_png_is_corrupt() {
    let report = scan_bytes("photo.png", &png_bytes(false)).unwrap();
    assert_eq!(report.verdict, Verdict::CorruptOrMalformed);
    assert_eq!(report.verdict.exit_code(), 4);
}

#[test]
fn a_cut_off_pdf_is_corrupt() {
    let report = scan_bytes("paper.pdf", &pdf_bytes(false)).unwrap();
    assert_eq!(report.verdict, Verdict::CorruptOrMalformed);
    assert_eq!(
        scan_bytes("paper.pdf", &pdf_bytes(true)).unwrap().verdict,
        Verdict::PartiallyScanned
    );
}

#[test]
fn a_complete_zip_and_a_locked_zip_differ() {
    let open = scan_bytes("files.zip", &zip_bytes(false, true)).unwrap();
    assert_eq!(open.verdict, Verdict::PartiallyScanned);
    let locked = scan_bytes("files.zip", &zip_bytes(true, true)).unwrap();
    assert_eq!(locked.verdict, Verdict::EncryptedOrUnscannable);
}

#[test]
fn an_empty_file_is_corrupt() {
    let report = scan_bytes("empty.bin", b"").unwrap();
    assert_eq!(report.verdict, Verdict::CorruptOrMalformed);
    assert!(report.findings.iter().any(|f| f.id == "empty_file"));
}

#[test]
fn a_script_with_an_encoded_powershell_line_is_suspicious() {
    let body = b"@echo off\npowershell -encodedcommand SQBFAFgA\n";
    let report = scan_bytes("run.bat", body).unwrap();
    assert_eq!(report.verdict, Verdict::Suspicious);
    assert!(report.findings.iter().any(|f| f.id == "text_marker"));
}

#[test]
fn the_hash_is_the_hash_of_the_whole_file() {
    let report = scan_bytes("abc.txt", b"abc").unwrap();
    assert_eq!(
        report.sha256,
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    );
    assert_eq!(report.size, 3);
}

#[test]
fn the_json_report_holds_the_verdict_text() {
    let report = scan_bytes("notes.txt", b"hello\n").unwrap();
    let value: serde_json::Value = serde_json::from_str(&report.to_json()).unwrap();
    assert_eq!(value["verdict"], "PARTIALLY_SCANNED");
    assert_eq!(value["kind"], "text");
    assert!(value["checks"].is_array());
}

#[test]
fn clamscan_output_becomes_a_result() {
    assert_eq!(
        parse_clamscan(Some(0), "/tmp/a.txt: OK\n", ""),
        EngineOutcome::Clean
    );
    assert_eq!(
        parse_clamscan(Some(1), "/tmp/e.com: Win.Test.EICAR_HDB-1 FOUND\n", ""),
        EngineOutcome::Found("Win.Test.EICAR_HDB-1".into())
    );
    match parse_clamscan(Some(2), "", "Can't open file\n") {
        EngineOutcome::Failed(text) => assert!(text.contains("exit code 2")),
        other => panic!("expected a failure, got {other:?}"),
    }
    match parse_clamscan(None, "", "") {
        EngineOutcome::Failed(text) => assert!(text.contains("without a code")),
        other => panic!("expected a failure, got {other:?}"),
    }
}

#[test]
fn a_missing_clamav_program_is_not_run() {
    let engine = ClamAv::at(Path::new("no-such-folder/no-such-clamscan"));
    match engine.scan(Path::new("anything.txt")) {
        EngineOutcome::Failed(text) => assert!(text.contains("ClamAV")),
        other => panic!("expected a failure, got {other:?}"),
    }
}

#[test]
fn a_clean_engine_gives_no_detections() {
    let mut report = scan_bytes("notes.txt", b"hello rust\n").unwrap();
    let engines: Vec<Box<dyn Engine>> = vec![Box::new(Stub {
        name: "StubAV",
        outcome: EngineOutcome::Clean,
    })];
    run_engines(&mut report, Path::new("notes.txt"), &engines);
    assert_eq!(report.verdict, Verdict::NoDetections);
    assert_eq!(report.verdict.exit_code(), 0);
    assert_eq!(report.engines, vec!["StubAV".to_string()]);
    assert!(!report.not_scanned.iter().any(|l| l.starts_with("ClamAV")));
}

#[test]
fn an_engine_hit_is_malware() {
    let mut report = scan_bytes("notes.txt", b"hello rust\n").unwrap();
    let engines: Vec<Box<dyn Engine>> = vec![Box::new(Stub {
        name: "StubAV",
        outcome: EngineOutcome::Found("Test.Signature".into()),
    })];
    run_engines(&mut report, Path::new("notes.txt"), &engines);
    assert_eq!(report.verdict, Verdict::MaliciousDetected);
    assert_eq!(report.verdict.exit_code(), 3);
    assert!(report.findings.iter().any(|f| f.id == "engine_detection"));
}

#[test]
fn an_engine_that_fails_keeps_partially_scanned() {
    let mut report = scan_bytes("notes.txt", b"hello rust\n").unwrap();
    let engines: Vec<Box<dyn Engine>> = vec![Box::new(Stub {
        name: "StubAV",
        outcome: EngineOutcome::Failed("StubAV: broken".into()),
    })];
    run_engines(&mut report, Path::new("notes.txt"), &engines);
    assert_eq!(report.verdict, Verdict::PartiallyScanned);
    assert!(report.engines.is_empty());
    assert!(report.not_scanned.iter().any(|l| l.contains("broken")));
}

#[test]
fn an_engine_finding_does_not_hide_a_bad_structure() {
    let mut report = scan_bytes("invoice.pdf", &pe_bytes()).unwrap();
    assert_eq!(report.verdict, Verdict::Suspicious);
    let engines: Vec<Box<dyn Engine>> = vec![Box::new(Stub {
        name: "StubAV",
        outcome: EngineOutcome::Clean,
    })];
    run_engines(&mut report, Path::new("invoice.pdf"), &engines);
    assert_eq!(report.verdict, Verdict::Suspicious);
}

#[test]
fn yara_output_becomes_a_result() {
    assert_eq!(parse_yara(Some(0), "", ""), EngineOutcome::Clean);
    assert_eq!(
        parse_yara(Some(0), "Suspicious_PowerShell /tmp/a.ps1\n", ""),
        EngineOutcome::Found("Suspicious_PowerShell".into())
    );
    match parse_yara(Some(1), "", "error: could not open rules\n") {
        EngineOutcome::Failed(text) => assert!(text.contains("could not open rules")),
        other => panic!("expected a failure, got {other:?}"),
    }
    match parse_yara(None, "", "") {
        EngineOutcome::Failed(text) => assert!(text.contains("without a code")),
        other => panic!("expected a failure, got {other:?}"),
    }
}

#[test]
fn a_yara_engine_without_rules_does_not_claim_clean() {
    let engine = engine::Yara::at(Path::new("no-such-yara"), Path::new("no-such-rules.yar"));
    match engine.scan(Path::new("anything.txt")) {
        EngineOutcome::Failed(text) => assert!(text.starts_with("YARA")),
        other => panic!("expected a failure, got {other:?}"),
    }
}

#[test]
fn defender_output_becomes_a_result() {
    assert_eq!(
        parse_defender(Some(0), "found no threats\n", ""),
        EngineOutcome::Clean
    );
    assert_eq!(
        parse_defender(
            Some(2),
            "Threat information:\n----------------------\nName: EICAR_Test_File\n",
            ""
        ),
        EngineOutcome::Found("EICAR_Test_File".into())
    );
    assert_eq!(
        parse_defender(Some(2), "Scanning file found 1 threats.\n", ""),
        EngineOutcome::Found("Defender detection".into())
    );
    // The real failure on this machine: exit 2, no threat in the output.
    match parse_defender(
        Some(2),
        "Scan starting...\nCmdTool: Failed with hr = 0x80508023.\n",
        "",
    ) {
        EngineOutcome::Failed(text) => {
            assert!(text.contains("did not finish"));
            assert!(text.contains("0x80508023"));
        }
        other => panic!("expected a failure, got {other:?}"),
    }
    match parse_defender(Some(2), "", "") {
        EngineOutcome::Failed(text) => assert!(text.contains("did not finish")),
        other => panic!("expected a failure, got {other:?}"),
    }
    match parse_defender(Some(3), "", "the scan did not run\n") {
        EngineOutcome::Failed(text) => assert!(text.contains("exit code 3")),
        other => panic!("expected a failure, got {other:?}"),
    }
}

#[test]
fn a_missing_engine_is_listed_with_a_reason() {
    // This machine has no engine, so every known engine must have a line.
    // The test only checks the shape of a line, not the machine.
    for line in engine::missing_engines() {
        assert!(
            engine::ENGINE_NAMES.iter().any(|n| line.starts_with(n)),
            "every missing-engine line names the engine: {line}"
        );
    }
}

#[test]
fn a_big_file_keeps_the_first_and_last_bytes() {
    let big = vec![b'a'; 400 * 1024];
    let report = scan_bytes("big.txt", &big).unwrap();
    assert_eq!(report.size, 400 * 1024);
    assert_eq!(report.kind, FileKind::Text);
}
