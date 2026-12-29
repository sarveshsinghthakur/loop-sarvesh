//! Check the acceptance criteria of a task against real evidence.
//!
//! A criterion passes only when a check ran and saw the expected result. The
//! check writes what it saw into the criterion, so the report can be read
//! again later. A method that this crate does not understand gives `BLOCKED`,
//! never `PASSED`.
//!
//! Supported methods:
//! - `file <path>` — the file is there.
//! - `text <path> contains <text>` — the file holds that text.
//! - `hash <path> is <sha256>` — the file has that SHA-256.
//!
//! Every path stays inside the workspace root. A path that leaves it is
//! blocked before anything is read.

use loop_core::{AcceptanceCriterion, CriterionStatus, VerificationReport, VerificationStatus};
use sha2::{Digest, Sha256};
use std::path::{Path, PathBuf};

/// What a criterion asks for.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Check {
    /// The file is there.
    FileExists(PathBuf),
    /// The file holds this text.
    TextContains { path: PathBuf, needle: String },
    /// The file has this SHA-256.
    Hash { path: PathBuf, sha256: String },
    /// This crate cannot check the method.
    Unsupported(String),
}

/// Read the method text of a criterion.
pub fn parse_method(method: &str) -> Check {
    let method = method.trim();
    let lower = method.to_ascii_lowercase();
    if let Some(rest) = lower
        .strip_prefix("text ")
        .and_then(|_| method.get(5..))
        .map(str::trim)
    {
        if let Some((path, needle)) = split_once_ignore_case(rest, " contains ") {
            if !path.is_empty() && !needle.is_empty() {
                return Check::TextContains {
                    path: PathBuf::from(path),
                    needle: needle.to_string(),
                };
            }
        }
        return Check::Unsupported(method.to_string());
    }
    if let Some(rest) = method
        .get(5..)
        .map(str::trim)
        .filter(|_| lower.starts_with("hash "))
    {
        if let Some((path, expected)) = split_once_ignore_case(rest, " is ") {
            let expected = expected.trim().to_ascii_lowercase();
            if !path.is_empty() && !expected.is_empty() {
                return Check::Hash {
                    path: PathBuf::from(path),
                    sha256: expected,
                };
            }
        }
        return Check::Unsupported(method.to_string());
    }
    if lower.starts_with("file ") {
        let path = method[5..].trim();
        if !path.is_empty() {
            return Check::FileExists(PathBuf::from(path));
        }
        return Check::Unsupported(method.to_string());
    }
    Check::Unsupported(method.to_string())
}

fn split_once_ignore_case<'a>(text: &'a str, needle: &str) -> Option<(&'a str, &'a str)> {
    let lower = text.to_ascii_lowercase();
    let at = lower.find(needle)?;
    let after = at + needle.len();
    Some((text[..at].trim(), text[after..].trim()))
}

/// Resolve a path inside the root, or explain why the path is refused.
fn inside(root: &Path, path: &Path) -> Result<PathBuf, String> {
    let joined = if path.is_absolute() {
        path.to_path_buf()
    } else {
        root.join(path)
    };
    if joined
        .components()
        .any(|c| c == std::path::Component::ParentDir)
    {
        return Err(format!(
            "the path {} goes up a folder, so it leaves the workspace",
            path.display()
        ));
    }
    // An outside root is refused even when the file is there.
    if !joined.starts_with(root) {
        return Err(format!(
            "the path {} is outside the workspace {}",
            joined.display(),
            root.display()
        ));
    }
    Ok(joined)
}

/// Check one criterion, and write what the check saw into it.
pub fn verify_one(root: &Path, criterion: &mut AcceptanceCriterion) -> CriterionStatus {
    let check = parse_method(&criterion.method);
    let (status, actual, evidence) = match check {
        Check::Unsupported(method) => (
            CriterionStatus::Blocked,
            format!("no check for this method: {method}"),
            None,
        ),
        Check::FileExists(path) => match inside(root, &path) {
            Err(reason) => (CriterionStatus::Blocked, reason, None),
            Ok(full) => match std::fs::metadata(&full) {
                Ok(meta) if meta.is_file() => (
                    CriterionStatus::Passed,
                    format!("{} exists, {} bytes", path.display(), meta.len()),
                    Some(format!("file {} ({} bytes)", path.display(), meta.len())),
                ),
                Ok(_) => (
                    CriterionStatus::Failed,
                    format!("{} exists, but it is not a file", path.display()),
                    Some(format!("path {} is not a file", path.display())),
                ),
                Err(e) => (
                    CriterionStatus::Failed,
                    format!("{}: {e}", path.display()),
                    Some(format!("cannot read {}: {e}", path.display())),
                ),
            },
        },
        Check::TextContains { path, needle } => match inside(root, &path) {
            Err(reason) => (CriterionStatus::Blocked, reason, None),
            Ok(full) => match std::fs::read(&full) {
                Ok(bytes) => {
                    let text = String::from_utf8_lossy(&bytes);
                    match text.find(&needle) {
                        Some(at) => (
                            CriterionStatus::Passed,
                            format!("\"{needle}\" is in {} at byte {at}", path.display()),
                            Some(format!(
                                "{} holds \"{needle}\" at byte {at}",
                                path.display()
                            )),
                        ),
                        None => (
                            CriterionStatus::Failed,
                            format!("\"{needle}\" is not in {}", path.display()),
                            Some(format!(
                                "read {} bytes of {}, no \"{needle}\"",
                                bytes.len(),
                                path.display()
                            )),
                        ),
                    }
                }
                Err(e) => (
                    CriterionStatus::Failed,
                    format!("{}: {e}", path.display()),
                    Some(format!("cannot read {}: {e}", path.display())),
                ),
            },
        },
        Check::Hash { path, sha256 } => match inside(root, &path) {
            Err(reason) => (CriterionStatus::Blocked, reason, None),
            Ok(full) => match std::fs::read(&full) {
                Ok(bytes) => {
                    let found = hex(&Sha256::digest(&bytes));
                    if found == sha256 {
                        (
                            CriterionStatus::Passed,
                            format!("{} has the hash {found}", path.display()),
                            Some(format!("sha256 {found} for {}", path.display())),
                        )
                    } else {
                        (
                            CriterionStatus::Failed,
                            format!("{} has the hash {found}, not {sha256}", path.display()),
                            Some(format!("sha256 {found} for {}", path.display())),
                        )
                    }
                }
                Err(e) => (
                    CriterionStatus::Failed,
                    format!("{}: {e}", path.display()),
                    Some(format!("cannot read {}: {e}", path.display())),
                ),
            },
        },
    };
    criterion.status = status;
    criterion.actual = Some(actual);
    criterion.evidence = evidence;
    status
}

/// Check every criterion. The returned status is the worst one.
pub fn verify(root: &Path, criteria: &mut [AcceptanceCriterion]) -> VerificationStatus {
    let mut any_blocked = false;
    let mut any_failed = false;
    for criterion in criteria.iter_mut() {
        match verify_one(root, criterion) {
            CriterionStatus::Failed => any_failed = true,
            CriterionStatus::Blocked => any_blocked = true,
            _ => {}
        }
    }
    overall(any_failed, any_blocked, criteria.len())
}

fn overall(any_failed: bool, any_blocked: bool, count: usize) -> VerificationStatus {
    if count == 0 {
        return VerificationStatus::Blocked;
    }
    if any_failed {
        VerificationStatus::Failed
    } else if any_blocked {
        VerificationStatus::Blocked
    } else {
        VerificationStatus::Passed
    }
}

/// Check the criteria and return the report that the caller can save.
pub fn report(
    task_id: &str,
    rounds: u32,
    root: &Path,
    mut criteria: Vec<AcceptanceCriterion>,
) -> VerificationReport {
    let status = verify(root, &mut criteria);
    VerificationReport {
        task_id: task_id.to_string(),
        rounds,
        status,
        criteria,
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
