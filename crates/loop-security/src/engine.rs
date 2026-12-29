//! Malware engines. An engine looks at the file bytes for known viruses.
//!
//! Three adapters: ClamAV (`clamscan`), YARA (`yara` with a rules file) and
//! Windows Defender (`MpCmdRun.exe`). An adapter finds its program, runs it on
//! the file and reads the result. If the program is missing, the report says
//! so. It never says "clean".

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

/// The names of the engines that this build knows.
pub const ENGINE_NAMES: &[&str] = &["ClamAV", "YARA", "Windows Defender"];

/// The engines that are not ready on this computer, and the reason.
/// The scan puts these lines in the report, so it never hides a missing check.
pub fn missing_engines() -> Vec<String> {
    let mut lines = Vec::new();
    if ClamAv::detect().is_none() {
        lines.push("ClamAV: not found (install clamscan or set LOOP_CLAMAV)".to_string());
    }
    if Yara::detect().is_none() {
        lines.push("YARA: not found (install yara or set LOOP_YARA, LOOP_YARA_RULES)".to_string());
    }
    if Defender::detect().is_none() {
        lines.push(if cfg!(windows) {
            "Windows Defender: MpCmdRun.exe not found (set LOOP_MPCMDRUN)".to_string()
        } else {
            "Windows Defender: this engine runs on Windows only".to_string()
        });
    }
    lines
}

/// YARA, through the `yara` program and a rules file.
///
/// The rules file comes from `LOOP_YARA_RULES`. YARA needs rules, so a scan
/// without them is a failure, not a clean result.
#[derive(Debug, Clone)]
pub struct Yara {
    program: PathBuf,
    rules: Option<PathBuf>,
}

impl Yara {
    pub fn at(program: impl Into<PathBuf>, rules: impl Into<PathBuf>) -> Self {
        Self {
            program: program.into(),
            rules: Some(rules.into()),
        }
    }

    /// Find the engine: `LOOP_YARA` first, then `yara` on the PATH.
    pub fn detect() -> Option<Self> {
        let program = env_path("LOOP_YARA").or_else(|| {
            let exe = if cfg!(windows) { "yara64.exe" } else { "yara" };
            which(exe).or_else(|| which("yara"))
        })?;
        Some(Self {
            program,
            rules: env_path("LOOP_YARA_RULES"),
        })
    }
}

impl Engine for Yara {
    fn name(&self) -> &str {
        "YARA"
    }

    fn scan(&self, path: &Path) -> EngineOutcome {
        let rules = match &self.rules {
            Some(rules) => rules,
            None => {
                return EngineOutcome::Failed(
                    "YARA: no rules (set LOOP_YARA_RULES to a .yar file)".into(),
                )
            }
        };
        if !self.program.is_file() {
            return EngineOutcome::Failed(format!(
                "YARA: the program {} is not there",
                self.program.display()
            ));
        }
        if !rules.is_file() {
            return EngineOutcome::Failed(format!(
                "YARA: the rules {} are not there",
                rules.display()
            ));
        }
        let output = Command::new(&self.program)
            .arg("--no-warnings")
            .arg(rules)
            .arg(path)
            .output();
        let output = match output {
            Ok(output) => output,
            Err(e) => {
                return EngineOutcome::Failed(format!(
                    "YARA: cannot run {}: {e}",
                    self.program.display()
                ))
            }
        };
        parse_yara(
            output.status.code(),
            &String::from_utf8_lossy(&output.stdout),
            &String::from_utf8_lossy(&output.stderr),
        )
    }

    fn program(&self) -> Option<&Path> {
        Some(&self.program)
    }
}

/// Read the result of `yara`: a match prints `rule_name file`.
pub fn parse_yara(exit: Option<i32>, stdout: &str, stderr: &str) -> EngineOutcome {
    if let Some(line) = stdout.lines().map(str::trim).find(|l| !l.is_empty()) {
        let name = line.split_whitespace().next().unwrap_or(line);
        return EngineOutcome::Found(name.to_string());
    }
    match exit {
        Some(0) => EngineOutcome::Clean,
        Some(code) => {
            let text = first_line(stderr).or_else(|| first_line(stdout));
            EngineOutcome::Failed(format!(
                "YARA: exit code {code}{}",
                text.map(|t| format!(": {t}")).unwrap_or_default()
            ))
        }
        None => EngineOutcome::Failed("YARA: the program stopped without a code".into()),
    }
}

/// Windows Defender, through `MpCmdRun.exe`.
///
/// The scan runs with `-DisableRemediation`, so Defender never changes or
/// removes the file. It only reports.
#[derive(Debug, Clone)]
pub struct Defender {
    program: PathBuf,
}

impl Defender {
    pub fn at(program: impl Into<PathBuf>) -> Self {
        Self {
            program: program.into(),
        }
    }

    /// Find the engine: `LOOP_MPCMDRUN` first, then the known Windows folder,
    /// then the PATH.
    pub fn detect() -> Option<Self> {
        if let Some(program) = env_path("LOOP_MPCMDRUN") {
            return Some(Self::at(program));
        }
        if !cfg!(windows) {
            return None;
        }
        if let Some(program) = env_path("ProgramFiles") {
            let candidate = program.join("Windows Defender").join("MpCmdRun.exe");
            if candidate.is_file() {
                return Some(Self::at(candidate));
            }
        }
        which("MpCmdRun.exe").map(Self::at)
    }
}

impl Engine for Defender {
    fn name(&self) -> &str {
        "Windows Defender"
    }

    fn scan(&self, path: &Path) -> EngineOutcome {
        if !self.program.is_file() {
            return EngineOutcome::Failed(format!(
                "Windows Defender: the program {} is not there",
                self.program.display()
            ));
        }
        // ScanType 3 is a custom scan of one file. `-DisableRemediation` keeps
        // the file as it is, because the scanner never changes a file.
        let output = Command::new(&self.program)
            .arg("-Scan")
            .arg("-ScanType")
            .arg("3")
            .arg("-File")
            .arg(path)
            .arg("-DisableRemediation")
            .arg("-NoHistory")
            .output();
        let output = match output {
            Ok(output) => output,
            Err(e) => {
                return EngineOutcome::Failed(format!(
                    "Windows Defender: cannot run {}: {e}",
                    self.program.display()
                ))
            }
        };
        parse_defender(
            output.status.code(),
            &String::from_utf8_lossy(&output.stdout),
            &String::from_utf8_lossy(&output.stderr),
        )
    }

    fn program(&self) -> Option<&Path> {
        Some(&self.program)
    }
}

/// Read the result of `MpCmdRun`.
///
/// The exit code alone is not proof of a detection: on a machine where the
/// scan cannot start, `MpCmdRun` also exits with 2. So a detection needs a
/// threat name, or a line that says the scan found threats, in the output.
/// Exit 2 without either is a failed scan, not a clean result.
pub fn parse_defender(exit: Option<i32>, stdout: &str, stderr: &str) -> EngineOutcome {
    if let Some(name) = defender_threat(stdout) {
        return EngineOutcome::Found(name);
    }
    if defender_reports_threats(stdout) {
        return EngineOutcome::Found("Defender detection".into());
    }
    match exit {
        Some(0) => EngineOutcome::Clean,
        Some(code) => {
            let text = failure_line(stderr).or_else(|| failure_line(stdout));
            EngineOutcome::Failed(format!(
                "Windows Defender: the scan did not finish (exit code {code}){}",
                text.map(|t| format!(": {t}")).unwrap_or_default()
            ))
        }
        None => {
            EngineOutcome::Failed("Windows Defender: the program stopped without a code".into())
        }
    }
}

/// The first line that looks like an error, else the first line.
fn failure_line(text: &str) -> Option<String> {
    let lower = text.to_ascii_lowercase();
    text.lines()
        .zip(lower.lines())
        .find(|(_, line)| {
            line.contains("failed") || line.contains("error") || line.contains("cannot")
        })
        .map(|(line, _)| line.trim().chars().take(200).collect())
        .or_else(|| first_line(text))
}

/// True when the output says that the scan found one or more threats.
fn defender_reports_threats(stdout: &str) -> bool {
    for line in stdout.to_ascii_lowercase().lines() {
        // Examples: `found 1 threats`, `threats found: 1`.
        if !line.contains("threat") || !line.contains("found") {
            continue;
        }
        if line
            .split(|c: char| !c.is_ascii_digit())
            .filter(|part| !part.is_empty())
            .any(|part| part.parse::<u32>().map(|n| n > 0).unwrap_or(false))
        {
            return true;
        }
    }
    false
}

/// The threat name on a line like `Name: EICAR_Test_File` inside the block
/// that starts with `Threat information:`.
fn defender_threat(stdout: &str) -> Option<String> {
    let mut in_block = false;
    for line in stdout.lines() {
        let line = line.trim();
        if line.to_ascii_lowercase().starts_with("threat information") {
            in_block = true;
            continue;
        }
        if !in_block {
            continue;
        }
        if line.to_ascii_lowercase().starts_with("name:") && line.len() >= 5 {
            let name: String = line[5..].trim().chars().take(120).collect();
            if !name.is_empty() {
                return Some(name);
            }
        }
    }
    None
}

fn env_path(name: &str) -> Option<PathBuf> {
    let value = std::env::var(name).ok()?;
    let value = value.trim();
    if value.is_empty() {
        return None;
    }
    Some(PathBuf::from(value))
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
