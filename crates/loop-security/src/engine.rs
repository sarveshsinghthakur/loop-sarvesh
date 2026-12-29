//! Malware engines. An engine looks at the file bytes for known viruses.
//!
//! Today there is one adapter: ClamAV, through the `clamscan` program.
//! The adapter finds the program, runs it on the file and reads its result.
//! If the program is missing, the report says so. It never says "clean".

use std::path::{Path, PathBuf};
use std::process::Command;

/// What one engine said about one file.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum EngineOutcome {
    /// The engine read the file and found no known malware.
    Clean,
    /// The engine found known malware. The text is the signature name.
    Found(String),
    /// The engine did not finish. The text says why.
    Failed(String),
}

/// One malware engine. A new engine is a new type that implements this.
pub trait Engine: Send + Sync {
    fn name(&self) -> &str;
    fn scan(&self, path: &Path) -> EngineOutcome;
    /// The name of the program on disk, when that makes sense.
    fn program(&self) -> Option<&Path> {
        None
    }
}

/// ClamAV, through the `clamscan` program.
#[derive(Debug, Clone)]
pub struct ClamAv {
    program: PathBuf,
}

impl ClamAv {
    /// Use this program.
    pub fn at(program: impl Into<PathBuf>) -> Self {
        Self {
            program: program.into(),
        }
    }

    /// Find the engine: `LOOP_CLAMAV` first, then `clamscan` on the PATH.
    pub fn detect() -> Option<Self> {
        if let Ok(value) = std::env::var("LOOP_CLAMAV") {
            let value = value.trim();
            if !value.is_empty() {
                return Some(Self::at(value));
            }
        }
        let exe = if cfg!(windows) {
            "clamscan.exe"
        } else {
            "clamscan"
        };
        which(exe).map(Self::at)
    }
}

impl Engine for ClamAv {
    fn name(&self) -> &str {
        "ClamAV"
    }

    fn scan(&self, path: &Path) -> EngineOutcome {
        if !self.program.is_file() {
            return EngineOutcome::Failed(format!(
                "ClamAV: the program {} is not there",
                self.program.display()
            ));
        }
        let output = Command::new(&self.program)
            .arg("--no-summary")
            .arg("--stdout")
            .arg(path)
            .output();
        let output = match output {
            Ok(output) => output,
            Err(e) => {
                return EngineOutcome::Failed(format!(
                    "ClamAV: cannot run {}: {e}",
                    self.program.display()
                ))
            }
        };
        parse_clamscan(
            output.status.code(),
            &String::from_utf8_lossy(&output.stdout),
            &String::from_utf8_lossy(&output.stderr),
        )
    }

    fn program(&self) -> Option<&Path> {
        Some(&self.program)
    }
}

/// Read the result of `clamscan`: 0 means clean, 1 means found, else an error.
pub fn parse_clamscan(exit: Option<i32>, stdout: &str, stderr: &str) -> EngineOutcome {
    match exit {
        Some(0) => EngineOutcome::Clean,
        Some(1) => match signature(stdout) {
            Some(name) => EngineOutcome::Found(name),
            None => EngineOutcome::Found("unknown signature".into()),
        },
        Some(code) => {
            let text = first_line(stderr).or_else(|| first_line(stdout));
            EngineOutcome::Failed(format!(
                "ClamAV: exit code {code}{}",
                text.map(|t| format!(": {t}")).unwrap_or_default()
            ))
        }
        None => EngineOutcome::Failed("ClamAV: the program stopped without a code".into()),
    }
}

/// The signature name on a line like `file: Win.Test.EICAR_HDB-1 FOUND`.
fn signature(stdout: &str) -> Option<String> {
    for line in stdout.lines().rev() {
        let line = line.trim();
        if let Some(head) = line.strip_suffix("FOUND") {
            let head = head.trim_end();
            if let Some(at) = head.rfind(": ") {
                let name = head[at + 2..].trim();
                if !name.is_empty() {
                    return Some(name.to_string());
                }
            }
        }
    }
    None
}

fn first_line(text: &str) -> Option<String> {
    text.lines()
        .map(str::trim)
        .find(|line| !line.is_empty())
        .map(|line| line.chars().take(200).collect())
}

/// Find a program on the PATH without an extra crate.
fn which(exe: &str) -> Option<PathBuf> {
    let path = std::env::var_os("PATH")?;
    for dir in std::env::split_paths(&path) {
        let candidate = dir.join(exe);
        if candidate.is_file() {
            return Some(candidate);
        }
    }
    None
}
