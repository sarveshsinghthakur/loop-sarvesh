//! Run a program with an argument list. No shell string is ever built from
//! text, so a quote or `&` in a model answer cannot start a second command.

use crate::fs::resolve;
use crate::permissions::{ApprovalRequest, Policy, Risk};
use crate::{ToolError, ToolResult};
use loop_core::Result;
use std::path::PathBuf;
use std::process::Stdio;
use std::sync::Arc;
use std::time::Duration;
use tokio::process::Command;

const OUTPUT_CAP: usize = 64 * 1024;

pub struct Shell {
    root: PathBuf,
    policy: Arc<Policy>,
}

#[derive(Debug, Clone)]
pub struct CommandSpec {
    pub program: String,
    pub args: Vec<String>,
    pub cwd: Option<String>,
    pub timeout_s: u64,
}

impl CommandSpec {
    pub fn new(program: impl Into<String>, args: Vec<String>) -> Self {
        Self {
            program: program.into(),
            args,
            cwd: None,
            timeout_s: 120,
        }
    }

    pub fn display(&self) -> String {
        let mut out = self.program.clone();
        for arg in &self.args {
            out.push(' ');
            if arg.contains(' ') {
                out.push('"');
                out.push_str(arg);
                out.push('"');
            } else {
                out.push_str(arg);
            }
        }
        out
    }
}

impl Shell {
    pub fn new(root: impl Into<PathBuf>, policy: Arc<Policy>) -> Self {
        Self {
            root: root.into(),
            policy,
        }
    }

    pub async fn run(&self, spec: &CommandSpec) -> Result<ToolResult> {
        if spec.program.trim().is_empty() {
            return Err(ToolError::Invalid("no program given".into()).into());
        }
        if spec.program.contains('\0') || spec.args.iter().any(|a| a.contains('\0')) {
            return Err(ToolError::Invalid("a command part contains a null byte".into()).into());
        }
        let cwd = match &spec.cwd {
            Some(dir) => resolve(&self.root, dir)?,
            None => self.root.clone(),
        };
        if !cwd.is_dir() {
            return Err(ToolError::Invalid(format!(
                "working folder {} does not exist",
                cwd.display()
            ))
            .into());
        }
        self.policy
            .check(&ApprovalRequest {
                tool: "run_command".into(),
                risk: Risk::Execute,
                detail: format!("run: {}", spec.display()),
                preview: Some(format!("folder: {}", cwd.display())),
            })
            .map_err(ToolError::Denied)?;

        let timeout = Duration::from_secs(spec.timeout_s.clamp(1, 3600));
        let mut command = Command::new(&spec.program);
        command
            .args(&spec.args)
            .current_dir(&cwd)
            .kill_on_drop(true)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        let child = command.output();
        let output = match tokio::time::timeout(timeout, child).await {
            Ok(result) => result.map_err(|e| ToolError::Io(format!("{}: {e}", spec.program)))?,
            Err(_) => {
                return Err(ToolError::Timeout(format!(
                    "{} stopped after {} s",
                    spec.program, spec.timeout_s
                ))
                .into())
            }
        };

        let mut text = String::new();
        text.push_str(&String::from_utf8_lossy(&output.stdout));
        let mut truncated = false;
        if !output.stderr.is_empty() {
            if !text.is_empty() {
                text.push('\n');
            }
            text.push_str("--- stderr ---\n");
            text.push_str(&String::from_utf8_lossy(&output.stderr));
        }
        if text.len() > OUTPUT_CAP {
            let mut end = OUTPUT_CAP;
            while !text.is_char_boundary(end) {
                end -= 1;
            }
            text.truncate(end);
            text.push_str("\n… output cut");
            truncated = true;
        }

        let code = output.status.code();
        Ok(ToolResult {
            tool: "run_command".into(),
            summary: match code {
                Some(code) => format!("{} exited {code}", spec.display()),
                None => format!("{} ended by a signal", spec.display()),
            },
            output: text,
            truncated,
            approved: true,
        })
    }
}
