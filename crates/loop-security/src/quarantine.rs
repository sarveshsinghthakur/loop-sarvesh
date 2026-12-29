//! Move a file into quarantine and keep a record of it.
//!
//! The file is moved, never changed: the bytes stay the same, and the record
//! holds the original path, the size, the SHA-256 and the verdict. The new
//! name is random and ends with `.quarantine`, so the file cannot run by
//! accident. Every move appends one line to `manifest.jsonl` in the folder.

use chrono::Utc;
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};

/// One line of the manifest: where a file came from, and where it went.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ManifestEntry {
    /// The name inside the quarantine folder.
    pub quarantined_name: String,
    /// The full path the file had before the move.
    pub original_path: String,
    pub size: u64,
    pub sha256: String,
    /// The verdict of the scan that caused the move.
    pub verdict: String,
    /// Why the file was moved.
    pub reason: String,
    pub moved_at: String,
}

impl ManifestEntry {
    pub fn to_json(&self) -> String {
        serde_json::to_string(self).unwrap_or_else(|e| format!("{{\"error\":\"{e}\"}}"))
    }
}

#[derive(Debug, thiserror::Error)]
pub enum QuarantineError {
    #[error("cannot move {path}: {reason}")]
    Move { path: String, reason: String },
    #[error("cannot write the manifest {path}: {reason}")]
    Manifest { path: String, reason: String },
    #[error("{0}")]
    Refused(String),
}

/// The manifest file inside the quarantine folder.
pub fn manifest_path(dir: &Path) -> PathBuf {
    dir.join("manifest.jsonl")
}

/// Move `source` into `dir` and add one line to the manifest.
///
/// `reason` says why the file is moved. The caller decides that.
pub fn remediate(
    source: &Path,
    dir: &Path,
    sha256: &str,
    size: u64,
    verdict: &str,
    reason: &str,
) -> Result<ManifestEntry, QuarantineError> {
    let original = source.canonicalize().map_err(|e| QuarantineError::Move {
        path: source.display().to_string(),
        reason: e.to_string(),
    })?;
    std::fs::create_dir_all(dir).map_err(|e| QuarantineError::Manifest {
        path: dir.display().to_string(),
        reason: e.to_string(),
    })?;
    let dir = dir.canonicalize().unwrap_or_else(|_| dir.to_path_buf());
    // A file that is already in the quarantine folder stays where it is.
    if original.starts_with(&dir) {
        return Err(QuarantineError::Refused(format!(
            "{} is already in the quarantine folder",
            original.display()
        )));
    }

    let name = quarantine_name(sha256, &original);
    let mut target = dir.join(&name);
    let mut count = 1u32;
    while target.exists() {
        count += 1;
        target = dir.join(format!("{count}-{name}"));
    }
    // A rename keeps the bytes and the time. Across disks, copy then remove.
    if std::fs::rename(&original, &target).is_err() {
        std::fs::copy(&original, &target).map_err(|e| QuarantineError::Move {
            path: original.display().to_string(),
            reason: e.to_string(),
        })?;
        std::fs::remove_file(&original).map_err(|e| QuarantineError::Move {
            path: original.display().to_string(),
            reason: e.to_string(),
        })?;
    }

    let entry = ManifestEntry {
        quarantined_name: target
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or(&name)
            .to_string(),
        original_path: display_path(&original),
        size,
        sha256: sha256.to_string(),
        verdict: verdict.to_string(),
        reason: reason.to_string(),
        moved_at: Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, true),
    };
    append(&manifest_path(&dir), &entry)?;
    Ok(entry)
}

/// The manifest lines that are already in the folder.
pub fn read_manifest(dir: &Path) -> Result<Vec<ManifestEntry>, QuarantineError> {
    let path = manifest_path(dir);
    let text = match std::fs::read_to_string(&path) {
        Ok(text) => text,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(Vec::new()),
        Err(e) => {
            return Err(QuarantineError::Manifest {
                path: path.display().to_string(),
                reason: e.to_string(),
            })
        }
    };
    let mut out = Vec::new();
    for line in text.lines().filter(|l| !l.trim().is_empty()) {
        match serde_json::from_str(line) {
            Ok(entry) => out.push(entry),
            // A cut line stays in the file, but it does not stop the list.
            Err(_) => continue,
        }
    }
    Ok(out)
}

fn append(path: &Path, entry: &ManifestEntry) -> Result<(), QuarantineError> {
    use std::io::Write;
    let mut line = entry.to_json();
    line.push('\n');
    let mut file = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
        .map_err(|e| QuarantineError::Manifest {
            path: path.display().to_string(),
            reason: e.to_string(),
        })?;
    file.write_all(line.as_bytes())
        .map_err(|e| QuarantineError::Manifest {
            path: path.display().to_string(),
            reason: e.to_string(),
        })
}

/// A path for the record, without the Windows `\\?\` prefix.
fn display_path(path: &Path) -> String {
    let text = path.display().to_string();
    text.strip_prefix(r"\\?\").unwrap_or(&text).to_string()
}

/// A new name: part of the hash, the old extension, and `.quarantine`.
fn quarantine_name(sha256: &str, source: &Path) -> String {
    let short: String = sha256.chars().take(16).collect();
    let short = if short.is_empty() {
        "file".to_string()
    } else {
        short
    };
    let ext = source
        .extension()
        .and_then(|e| e.to_str())
        .map(|e| e.to_ascii_lowercase())
        .filter(|e| !e.is_empty() && e.chars().all(|c| c.is_ascii_alphanumeric()))
        .unwrap_or_else(|| "bin".to_string());
    format!("{short}.{ext}.quarantine")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(tag: &str) -> PathBuf {
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let dir = std::env::temp_dir().join(format!("loop-quarantine-{tag}-{nanos}"));
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn a_move_keeps_the_bytes_and_writes_one_line() {
        let root = temp_dir("move");
        let original = root.join("invoice.pdf.exe");
        std::fs::write(&original, b"MZ fake bytes").unwrap();
        let before = original.canonicalize().unwrap();
        let quarantine = root.join("quarantine");

        let entry = remediate(
            &original,
            &quarantine,
            "abcdef0123456789abcdef",
            13,
            "SUSPICIOUS",
            "the name says PDF but the bytes are a program",
        )
        .unwrap();

        assert!(!original.exists(), "the original file is gone");
        let moved = quarantine.join(&entry.quarantined_name);
        assert_eq!(std::fs::read(&moved).unwrap(), b"MZ fake bytes");
        assert!(entry.quarantined_name.ends_with(".exe.quarantine"));
        assert!(
            entry.original_path.ends_with("invoice.pdf.exe"),
            "the record keeps the name the user knows: {}",
            entry.original_path
        );
        assert!(!entry.original_path.starts_with(r"\\?\"));
        assert!(!before.exists());

        let listed = read_manifest(&quarantine).unwrap();
        assert_eq!(listed.len(), 1);
        assert_eq!(listed[0].sha256, "abcdef0123456789abcdef");
        assert_eq!(listed[0].verdict, "SUSPICIOUS");

        std::fs::remove_dir_all(&root).ok();
    }

    #[test]
    fn two_moves_of_the_same_name_get_different_files() {
        let root = temp_dir("twice");
        let quarantine = root.join("quarantine");
        let first = root.join("a.bin");
        let second = root.join("b.bin");
        std::fs::write(&first, b"one").unwrap();
        std::fs::write(&second, b"two").unwrap();

        let a = remediate(
            &first,
            &quarantine,
            "samehash00000000",
            3,
            "SUSPICIOUS",
            "test",
        )
        .unwrap();
        let b = remediate(
            &second,
            &quarantine,
            "samehash00000000",
            3,
            "SUSPICIOUS",
            "test",
        )
        .unwrap();

        assert_ne!(a.quarantined_name, b.quarantined_name);
        assert!(quarantine.join(&b.quarantined_name).exists());
        assert_eq!(read_manifest(&quarantine).unwrap().len(), 2);

        std::fs::remove_dir_all(&root).ok();
    }

    #[test]
    fn a_file_inside_the_folder_is_not_moved_again() {
        let root = temp_dir("inside");
        let quarantine = root.join("quarantine");
        std::fs::create_dir_all(&quarantine).unwrap();
        let file = quarantine.join("already.quarantine");
        std::fs::write(&file, b"x").unwrap();

        match remediate(&file, &quarantine, "hash", 1, "SUSPICIOUS", "test") {
            Err(QuarantineError::Refused(text)) => assert!(text.contains("already")),
            other => panic!("expected a refusal, got {other:?}"),
        }
        std::fs::remove_dir_all(&root).ok();
    }
}
