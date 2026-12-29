//! Scan a file and report what it is, in plain terms.
//!
//! The scanner reads the first and last bytes of the file and checks its
//! structure. It also runs the malware engines that are installed, when there
//! are some. A report says `NO_DETECTIONS` only when an engine really ran and
//! found nothing. Without an engine the verdict is `PARTIALLY_SCANNED`.
//!
//! The scanner never changes the file it reads.

pub mod engine;
pub mod filetype;
pub mod quarantine;

use chrono::Utc;
use engine::{Engine, EngineOutcome};
use filetype::{EndCheck, FileKind};
use serde::Serialize;
use sha2::{Digest, Sha256};
use std::fs::File;
use std::io::Read;
use std::path::Path;

pub use filetype::{HEAD_LEN, TAIL_LEN};

/// How sure the report is. `PARTIALLY_SCANNED` is the honest answer today.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum Verdict {
    /// An engine looked for malware and found none.
    NoDetections,
    /// A check found known malware.
    MaliciousDetected,
    /// A check found something that needs a person to look at it.
    Suspicious,
    /// The file is cut off, empty or damaged.
    CorruptOrMalformed,
    /// The content is locked, so it cannot be read.
    EncryptedOrUnscannable,
    /// The bytes match no type that the scanner knows.
    UnsupportedFormat,
    /// The structural checks ran, but no malware engine ran.
    PartiallyScanned,
    /// The scan itself failed.
    ScanError,
    /// The scan ran but could not decide.
    Indeterminate,
}

impl Verdict {
    pub fn as_str(self) -> &'static str {
        match self {
            Verdict::NoDetections => "NO_DETECTIONS",
            Verdict::MaliciousDetected => "MALICIOUS_DETECTED",
            Verdict::Suspicious => "SUSPICIOUS",
            Verdict::CorruptOrMalformed => "CORRUPT_OR_MALFORMED",
            Verdict::EncryptedOrUnscannable => "ENCRYPTED_OR_UNSCANNABLE",
            Verdict::UnsupportedFormat => "UNSUPPORTED_FORMAT",
            Verdict::PartiallyScanned => "PARTIALLY_SCANNED",
            Verdict::ScanError => "SCAN_ERROR",
            Verdict::Indeterminate => "INDETERMINATE",
        }
    }

    /// The process exit code for this verdict.
    pub fn exit_code(self) -> i32 {
        match self {
            Verdict::NoDetections => 0,
            Verdict::PartiallyScanned => 0,
            Verdict::ScanError => 1,
            Verdict::Suspicious => 2,
            Verdict::MaliciousDetected => 3,
            Verdict::CorruptOrMalformed => 4,
            Verdict::EncryptedOrUnscannable => 4,
            Verdict::UnsupportedFormat => 5,
            Verdict::Indeterminate => 6,
        }
    }

    pub fn sentence(self) -> &'static str {
        match self {
            Verdict::NoDetections => "The checks and the malware engines found nothing.",
            Verdict::MaliciousDetected => "A check found known malware.",
            Verdict::Suspicious => "A check found something that needs a person to look at it.",
            Verdict::CorruptOrMalformed => "The file is cut off, empty or damaged.",
            Verdict::EncryptedOrUnscannable => "The content is locked, so it cannot be read.",
            Verdict::UnsupportedFormat => "The bytes match no type that the scanner knows.",
            Verdict::PartiallyScanned => {
                "The structural checks ran. No malware engine ran, so this is not a clean result."
            }
            Verdict::ScanError => "The scan failed.",
            Verdict::Indeterminate => "The scan finished but could not decide.",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Severity {
    Info,
    Low,
    Medium,
    High,
    Critical,
}

impl Severity {
    pub fn as_str(self) -> &'static str {
        match self {
            Severity::Info => "INFO",
            Severity::Low => "LOW",
            Severity::Medium => "MEDIUM",
            Severity::High => "HIGH",
            Severity::Critical => "CRITICAL",
        }
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct Finding {
    pub id: String,
    pub severity: Severity,
    pub title: String,
    pub detail: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum CheckState {
    Pass,
    Fail,
    Note,
    Skipped,
}

#[derive(Debug, Clone, Serialize)]
pub struct Check {
    pub name: String,
    pub state: CheckState,
    pub detail: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct Report {
    /// The file that was read.
    pub path: String,
    /// The name the user calls the file.
    pub name: String,
    pub size: u64,
    pub sha256: String,
    pub kind: FileKind,
    pub kind_name: String,
    pub mime: String,
    /// The extension of `name`, if it has one.
    pub claimed_extension: Option<String>,
    pub verdict: Verdict,
    pub findings: Vec<Finding>,
    pub checks: Vec<Check>,
    /// The engines that looked for malware. Empty means none ran.
    pub engines: Vec<String>,
    /// The engines that did not run, and the reason.
    pub not_scanned: Vec<String>,
    pub source_url: Option<String>,
    pub final_url: Option<String>,
    pub scanned_at: String,
}

impl Report {
    pub fn to_json(&self) -> String {
        serde_json::to_string_pretty(self).unwrap_or_else(|e| format!("{{\"error\":\"{e}\"}}"))
    }

    /// Add where the file came from.
    pub fn from_source(mut self, source_url: &str, final_url: &str) -> Self {
        self.source_url = Some(source_url.to_string());
        self.final_url = Some(final_url.to_string());
        self
    }

    /// True when the user must look at the file before they use it.
    pub fn needs_attention(&self) -> bool {
        !matches!(
            self.verdict,
            Verdict::NoDetections | Verdict::PartiallyScanned
        )
    }
}

#[derive(Debug, thiserror::Error)]
pub enum ScanError {
    #[error("cannot read {path}: {reason}")]
    Read { path: String, reason: String },
}

/// Scan one file on disk.
pub fn scan_file(path: &Path) -> Result<Report, ScanError> {
    let name = path
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("file")
        .to_string();
    scan_file_as(path, &name)
}

/// Scan one file on disk, and check the name `name` instead of the file name.
pub fn scan_file_as(path: &Path, name: &str) -> Result<Report, ScanError> {
    let file = File::open(path).map_err(|e| ScanError::Read {
        path: path.display().to_string(),
        reason: e.to_string(),
    })?;
    let sample = sample(file).map_err(|e| ScanError::Read {
        path: path.display().to_string(),
        reason: e.to_string(),
    })?;
    Ok(analyse(
        path.display().to_string(),
        name.to_string(),
        sample,
    ))
}

/// Scan one file with every engine that is installed on this computer.
pub fn scan_file_auto(path: &Path) -> Result<Report, ScanError> {
    let name = path
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("file")
        .to_string();
    scan_file_with(path, &name, &detected_engines())
}

/// The engines that are installed on this computer. Empty means none.
pub fn detected_engines() -> Vec<Box<dyn Engine>> {
    let mut list: Vec<Box<dyn Engine>> = Vec::new();
    if let Some(clam) = engine::ClamAv::detect() {
        list.push(Box::new(clam));
    }
    if let Some(yara) = engine::Yara::detect() {
        list.push(Box::new(yara));
    }
    if let Some(defender) = engine::Defender::detect() {
        list.push(Box::new(defender));
    }
    list
}

/// Scan one file with the engines in `engines`, and check the name `name`.
pub fn scan_file_with(
    path: &Path,
    name: &str,
    engines: &[Box<dyn Engine>],
) -> Result<Report, ScanError> {
    let mut report = scan_file_as(path, name)?;
    run_engines(&mut report, path, engines);
    Ok(report)
}

/// Run the engines and fold their results into the report.
fn run_engines(report: &mut Report, path: &Path, engines: &[Box<dyn Engine>]) {
    if engines.is_empty() {
        // No engine is installed, so the report keeps its honest note.
        return;
    }
    // Every engine that ran reports for itself, so drop the lines that say
    // that an engine was missing.
    report.not_scanned.retain(|line| {
        !engine::ENGINE_NAMES
            .iter()
            .any(|name| line.starts_with(name))
    });
    for item in engines {
        let engine_name = item.name().to_string();
        let check_name = format!("engine {engine_name}");
        match item.scan(path) {
            EngineOutcome::Clean => {
                report.engines.push(engine_name);
                report
                    .checks
                    .push(check(&check_name, CheckState::Pass, "no known malware"));
            }
            EngineOutcome::Found(signature) => {
                report.engines.push(engine_name.clone());
                report.findings.push(finding(
                    "engine_detection",
                    Severity::Critical,
                    "a malware engine found known malware",
                    format!("{engine_name} found \"{signature}\" in this file."),
                ));
                report.checks.push(check(
                    &check_name,
                    CheckState::Fail,
                    format!("found {signature}"),
                ));
            }
            EngineOutcome::Failed(reason) => {
                report.not_scanned.push(reason.clone());
                report
                    .checks
                    .push(check(&check_name, CheckState::Skipped, reason));
            }
        }
    }

    if let Some(summary) = report
        .checks
        .iter_mut()
        .find(|c| c.name == "malware engines")
    {
        summary.state = if report.engines.is_empty() {
            CheckState::Note
        } else {
            CheckState::Pass
        };
        summary.detail = if report.engines.is_empty() {
            "no engine ran".to_string()
        } else {
            format!("{} engine(s) ran", report.engines.len())
        };
    }

    report.verdict = final_verdict(report);
}

/// An engine can only make the verdict better or worse, never weaker.
fn final_verdict(report: &Report) -> Verdict {
    if report
        .findings
        .iter()
        .any(|f| f.severity == Severity::Critical)
    {
        Verdict::MaliciousDetected
    } else if report.verdict == Verdict::PartiallyScanned && !report.engines.is_empty() {
        Verdict::NoDetections
    } else {
        report.verdict
    }
}

/// Scan bytes that are already in memory. Used by tests and the GUI.
pub fn scan_bytes(name: &str, bytes: &[u8]) -> Result<Report, ScanError> {
    let sample = sample(std::io::Cursor::new(bytes)).map_err(|e| ScanError::Read {
        path: name.to_string(),
        reason: e.to_string(),
    })?;
    Ok(analyse(name.to_string(), name.to_string(), sample))
}

struct Sample {
    size: u64,
    sha256: String,
    head: Vec<u8>,
    tail: Vec<u8>,
}

/// Read the file once: hash every byte, keep the first and the last bytes.
fn sample(mut reader: impl Read) -> std::io::Result<Sample> {
    let mut hasher = Sha256::new();
    let mut buffer = vec![0u8; 64 * 1024];
    let mut head: Vec<u8> = Vec::new();
    let mut tail: Vec<u8> = Vec::new();
    let mut size: u64 = 0;

    loop {
        let read = reader.read(&mut buffer)?;
        if read == 0 {
            break;
        }
        let chunk = &buffer[..read];
        size += read as u64;
        hasher.update(chunk);
        if head.len() < HEAD_LEN {
            let take = (HEAD_LEN - head.len()).min(read);
            head.extend_from_slice(&chunk[..take]);
        }
        tail.extend_from_slice(chunk);
        if tail.len() > TAIL_LEN {
            let cut = tail.len() - TAIL_LEN;
            tail.drain(..cut);
        }
    }

    Ok(Sample {
        size,
        sha256: hex(&hasher.finalize()),
        head,
        tail,
    })
}

fn analyse(path: String, name: String, sample: Sample) -> Report {
    let kind = filetype::sniff(&sample.head);
    let extension = extension_of(&name);
    let mut findings: Vec<Finding> = Vec::new();
    let mut checks: Vec<Check> = Vec::new();
    let mut corrupt = false;
    let mut locked = false;

    // 1. Size.
    if sample.size == 0 {
        corrupt = true;
        checks.push(check("size", CheckState::Fail, "0 bytes"));
        findings.push(finding(
            "empty_file",
            Severity::High,
            "the file is empty",
            "The file has no bytes. It cannot be read or checked.",
        ));
    } else {
        checks.push(check(
            "size",
            CheckState::Pass,
            format!("{} bytes", sample.size),
        ));
    }

    // 2. The real type, from the bytes.
    checks.push(check(
        "type from bytes",
        CheckState::Note,
        format!("{} ({})", kind.name(), kind.mime()),
    ));

    // 3. The name against the bytes.
    let ext_label = extension.clone().unwrap_or_else(|| "no extension".into());
    if filetype::extension_conflicts(kind, extension.as_deref().unwrap_or("")) {
        let dangerous = kind.is_executable()
            || extension
                .as_deref()
                .map(filetype::extension_is_program)
                .unwrap_or(false);
        findings.push(finding(
            "extension_mismatch",
            if dangerous {
                Severity::High
            } else {
                Severity::Medium
            },
            "the name does not match the bytes",
            format!(
                "The name says \"{ext_label}\", but the bytes are {}.",
                kind.name()
            ),
        ));
        checks.push(check(
            "name matches bytes",
            CheckState::Fail,
            format!("\"{ext_label}\" vs {}", kind.name()),
        ));
    } else {
        checks.push(check(
            "name matches bytes",
            CheckState::Pass,
            ext_label.clone(),
        ));
    }

    // 4. Two extensions, the last one a program.
    if let Some(last) = filetype::double_extension(&name) {
        findings.push(finding(
            "double_extension",
            Severity::High,
            "the name has two extensions",
            format!(
                "The name ends with \".{last}\", which is a program type. The part before it looks like a document name."
            ),
        ));
    }

    // 5. The end of the file.
    match filetype::check_end(kind, &sample.head, &sample.tail, sample.size) {
        EndCheck::Complete => checks.push(check(
            "file end",
            CheckState::Pass,
            "the end marker is in place",
        )),
        EndCheck::Broken(reason) => {
            corrupt = true;
            checks.push(check("file end", CheckState::Fail, reason.clone()));
            findings.push(finding(
                "truncated",
                Severity::High,
                "the file looks cut off",
                format!("{reason}. The file may be only partly downloaded, or damaged."),
            ));
        }
        EndCheck::NotApplicable => checks.push(check(
            "file end",
            CheckState::Skipped,
            "this type has no end marker",
        )),
    }

    // 6. Header notes for program files.
    if kind == FileKind::Pe {
        match filetype::pe_note(&sample.head, sample.size) {
            Some(note) => checks.push(check("PE header", CheckState::Note, note)),
            None => checks.push(check(
                "PE header",
                CheckState::Pass,
                "the header is in place",
            )),
        }
    }
    if kind == FileKind::Elf {
        match filetype::elf_note(&sample.head) {
            Some(note) => checks.push(check("ELF header", CheckState::Note, note)),
            None => checks.push(check(
                "ELF header",
                CheckState::Pass,
                "the header is in place",
            )),
        }
    }

    // 7. Locked archives.
    if kind == FileKind::Zip {
        if filetype::zip_encrypted(&sample.head) {
            locked = true;
            checks.push(check(
                "archive content",
                CheckState::Fail,
                "an encrypted entry is present",
            ));
            findings.push(finding(
                "encrypted_entries",
                Severity::Medium,
                "the archive is locked",
                "An entry in the archive asks for a password, so its content cannot be read or checked.",
            ));
        } else {
            checks.push(check(
                "archive content",
                CheckState::Pass,
                "no encrypted entry in the first 64 KiB",
            ));
        }
    }

    // 8. Text hints. These are hints only, never proof.
    if kind.is_textual() {
        let text = String::from_utf8_lossy(&sample.head).to_ascii_lowercase();
        let mut hits = 0;
        for (needle, title) in TEXT_MARKERS {
            if hits >= 5 {
                break;
            }
            if text.contains(needle) {
                hits += 1;
                findings.push(finding(
                    "text_marker",
                    Severity::Medium,
                    title,
                    format!(
                        "The text contains \"{needle}\". This is a hint, not proof. Read the file before you use it."
                    ),
                ));
            }
        }
        checks.push(check(
            "text markers",
            if hits == 0 {
                CheckState::Pass
            } else {
                CheckState::Fail
            },
            format!("{hits} hit(s)"),
        ));
    }

    // 9. Malware engines. Without an engine the report says so.
    let engines: Vec<String> = Vec::new();
    let not_scanned: Vec<String> = engine::missing_engines();
    checks.push(check(
        "malware engines",
        if engines.is_empty() {
            CheckState::Note
        } else {
            CheckState::Pass
        },
        if engines.is_empty() {
            "no engine is configured".to_string()
        } else {
            format!("{} engine(s) ran", engines.len())
        },
    ));

    let unknown = kind == FileKind::Unknown;
    if unknown {
        findings.push(finding(
            "unknown_type",
            Severity::Low,
            "the file type is unknown",
            "The first bytes match no known type, so only a part of the checks can run.",
        ));
    }

    let verdict = if findings.iter().any(|f| f.severity == Severity::Critical) {
        Verdict::MaliciousDetected
    } else if corrupt {
        Verdict::CorruptOrMalformed
    } else if locked {
        Verdict::EncryptedOrUnscannable
    } else if findings
        .iter()
        .any(|f| matches!(f.severity, Severity::High | Severity::Medium))
    {
        Verdict::Suspicious
    } else if unknown {
        Verdict::UnsupportedFormat
    } else if engines.is_empty() {
        // No engine ran, so this is not a clean result.
        Verdict::PartiallyScanned
    } else {
        Verdict::NoDetections
    };

    Report {
        path,
        name,
        size: sample.size,
        sha256: sample.sha256,
        kind,
        kind_name: kind.name().to_string(),
        mime: kind.mime().to_string(),
        claimed_extension: extension,
        verdict,
        findings,
        checks,
        engines,
        not_scanned,
        source_url: None,
        final_url: None,
        scanned_at: Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, true),
    }
}

const TEXT_MARKERS: &[(&str, &str)] = &[
    ("-encodedcommand", "PowerShell runs an encoded command"),
    ("-enc ", "PowerShell runs an encoded command"),
    ("frombase64string", "PowerShell decodes a hidden blob"),
    ("invoke-expression", "PowerShell runs a string as code"),
    ("iex(", "PowerShell runs a string as code"),
    (
        "downloadstring",
        "the text downloads and runs a remote script",
    ),
    ("certutil -urlcache", "certutil is used to fetch a file"),
    ("bitsadmin /transfer", "bitsadmin is used to fetch a file"),
    ("mshta ", "mshta runs remote content"),
    ("wscript.shell", "the script starts a shell"),
    ("/c del ", "the text deletes files"),
];

fn extension_of(name: &str) -> Option<String> {
    Path::new(name)
        .extension()
        .and_then(|e| e.to_str())
        .map(|e| e.to_ascii_lowercase())
        .filter(|e| !e.is_empty())
}

fn check(name: &str, state: CheckState, detail: impl Into<String>) -> Check {
    Check {
        name: name.to_string(),
        state,
        detail: detail.into(),
    }
}

fn finding(id: &str, severity: Severity, title: &str, detail: impl Into<String>) -> Finding {
    Finding {
        id: id.to_string(),
        severity,
        title: title.to_string(),
        detail: detail.into(),
    }
}

fn hex(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        out.push_str(&format!("{byte:02x}"));
    }
    out
}

#[cfg(test)]
mod tests;
