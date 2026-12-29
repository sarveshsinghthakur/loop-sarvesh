//! Tools that an agent may use: files and programs, behind one approval gate.
//!
//! The registry is shared by the CLI and the GUI. A tool declares its risk.
//! `permissions::Policy` enforces the approval before the tool runs.

pub mod diff;
pub mod fs;
pub mod permissions;
pub mod shell;

use loop_core::Result;
use permissions::{Policy, Risk};

#[derive(Debug, thiserror::Error)]
pub enum ToolError {
    #[error("{0}")]
    Invalid(String),
    #[error("{0}")]
    Denied(String),
    #[error("{0}")]
    Io(String),
    #[error("{0}")]
    Timeout(String),
}

impl From<ToolError> for loop_core::LoopError {
    fn from(e: ToolError) -> Self {
        match e {
            ToolError::Invalid(m) => loop_core::LoopError::Invalid(m),
            ToolError::Denied(m) => loop_core::LoopError::PermissionDenied(m),
            ToolError::Io(m) => loop_core::LoopError::Tool(m),
            ToolError::Timeout(m) => loop_core::LoopError::Timeout(m),
        }
    }
}

#[derive(Debug, Clone)]
pub struct ToolResult {
    pub tool: String,
    pub summary: String,
    pub output: String,
    pub truncated: bool,
    /// True when a human approved this call.
    pub approved: bool,
}

#[derive(Debug, Clone)]
pub struct ToolSpec {
    pub id: &'static str,
    pub description: &'static str,
    pub risk: Risk,
    pub input_schema: &'static str,
}

pub const TOOLS: &[ToolSpec] = &[
    ToolSpec {
        id: "read_file",
        description: "Read a text file inside the workspace.",
        risk: Risk::Read,
        input_schema: r#"{"path":"string","max_bytes":"number?"}"#,
    },
    ToolSpec {
        id: "write_file",
        description: "Create or replace a file. Replacing asks for approval and shows a diff.",
        risk: Risk::Write,
        input_schema: r#"{"path":"string","content":"string"}"#,
    },
    ToolSpec {
        id: "edit_file",
        description: "Replace one exact piece of text in a file.",
        risk: Risk::Write,
        input_schema: r#"{"path":"string","old":"string","new":"string"}"#,
    },
    ToolSpec {
        id: "list_dir",
        description: "List a folder.",
        risk: Risk::Read,
        input_schema: r#"{"path":"string"}"#,
    },
    ToolSpec {
        id: "create_dir",
        description: "Create a folder. Parent folders are made too.",
        risk: Risk::Write,
        input_schema: r#"{"path":"string"}"#,
    },
    ToolSpec {
        id: "copy_path",
        description: "Copy a file or folder.",
        risk: Risk::Write,
        input_schema: r#"{"from":"string","to":"string","overwrite":"bool?"}"#,
    },
    ToolSpec {
        id: "move_path",
        description: "Move or rename a file or folder.",
        risk: Risk::Destructive,
        input_schema: r#"{"from":"string","to":"string"}"#,
    },
    ToolSpec {
        id: "delete_path",
        description: "Delete a file or folder. Always asks for approval.",
        risk: Risk::Destructive,
        input_schema: r#"{"path":"string"}"#,
    },
    ToolSpec {
        id: "search",
        description: "Search text files under a folder.",
        risk: Risk::Read,
        input_schema: r#"{"pattern":"string","path":"string"}"#,
    },
    ToolSpec {
        id: "run_command",
        description: "Run one program with an argument list, inside the workspace.",
        risk: Risk::Execute,
        input_schema: r#"{"program":"string","args":["string"],"cwd":"string?","timeout_s":"number?"}"#,
    },
];

/// One place that holds the files and the shell for a workspace root.
pub struct Tools {
    files: fs::Files,
    shell: shell::Shell,
}

impl Tools {
    pub fn new(root: impl Into<std::path::PathBuf>, policy: Policy) -> Self {
        let root = root.into();
        let policy = std::sync::Arc::new(policy);
        Self {
            files: fs::Files::new(root.clone(), policy.clone()),
            shell: shell::Shell::new(root, policy),
        }
    }

    /// Tools inside a folder. Sensitive tools must be approved.
    pub fn guarded(root: impl Into<std::path::PathBuf>) -> Self {
        Self::new(root, Policy::deny_all())
    }

    /// Tools with no approval, for `--yes`.
    pub fn unguarded(root: impl Into<std::path::PathBuf>) -> Self {
        Self::new(root, Policy::allow_all())
    }

    pub fn files(&self) -> &fs::Files {
        &self.files
    }

    pub fn shell(&self) -> &shell::Shell {
        &self.shell
    }

    pub fn root(&self) -> &std::path::Path {
        self.files.root()
    }

    /// Run a tool by id with JSON input, so the agent can use one entry point.
    pub async fn invoke(&self, id: &str, input: &serde_json::Value) -> Result<ToolResult> {
        let text = |key: &str| -> Result<String> {
            input
                .get(key)
                .and_then(|v| v.as_str())
                .map(str::to_string)
                .ok_or_else(|| {
                    ToolError::Invalid(format!("{id}: missing string field {key}")).into()
                })
        };
        match id {
            "read_file" => self.files.read_file(
                &text("path")?,
                input.get("max_bytes").and_then(|v| v.as_u64()),
            ),
            "write_file" => self.files.write_file(&text("path")?, &text("content")?),
            "edit_file" => self
                .files
                .edit_file(&text("path")?, &text("old")?, &text("new")?),
            "list_dir" => self.files.list_dir(&text("path")?),
            "create_dir" => self.files.create_dir(&text("path")?),
            "copy_path" => self.files.copy_path(
                &text("from")?,
                &text("to")?,
                input
                    .get("overwrite")
                    .and_then(|v| v.as_bool())
                    .unwrap_or(false),
            ),
            "move_path" => self.files.move_path(&text("from")?, &text("to")?),
            "delete_path" => self.files.delete_path(&text("path")?),
            "search" => self.files.search(&text("pattern")?, &text("path")?),
            "run_command" => {
                let args = input
                    .get("args")
                    .and_then(|v| v.as_array())
                    .map(|list| {
                        list.iter()
                            .filter_map(|v| v.as_str().map(str::to_string))
                            .collect()
                    })
                    .unwrap_or_default();
                let mut spec = shell::CommandSpec::new(text("program")?, args);
                spec.cwd = input
                    .get("cwd")
                    .and_then(|v| v.as_str())
                    .map(str::to_string);
                if let Some(timeout) = input.get("timeout_s").and_then(|v| v.as_u64()) {
                    spec.timeout_s = timeout;
                }
                self.shell.run(&spec).await
            }
            other => Err(ToolError::Invalid(format!("unknown tool {other}")).into()),
        }
    }
}

#[cfg(test)]
mod tests;
