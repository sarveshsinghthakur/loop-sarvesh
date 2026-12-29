//! Filesystem tools. Every path stays inside the workspace root.

use crate::diff::diff_lines;
use crate::permissions::{ApprovalRequest, Policy, Risk};
use crate::{ToolError, ToolResult};
use loop_core::Result;
use std::fs;
use std::path::{Component, Path, PathBuf};
use std::sync::Arc;

const READ_LIMIT: u64 = 4 * 1024 * 1024;
const SEARCH_FILE_LIMIT: u64 = 2 * 1024 * 1024;
const SEARCH_MAX_HITS: usize = 200;
const SEARCH_MAX_DEPTH: usize = 12;

/// Join a user path with the root and keep the result inside the root.
pub fn resolve(root: &Path, input: &str) -> Result<PathBuf> {
    if input.trim().is_empty() {
        return Err(ToolError::Invalid("path is empty".into()).into());
    }
    let raw = Path::new(input);
    let joined = if raw.is_absolute() {
        raw.to_path_buf()
    } else {
        root.join(raw)
    };
    let mut clean = PathBuf::new();
    for part in joined.components() {
        match part {
            Component::CurDir => {}
            Component::ParentDir => {
                clean.pop();
            }
            other => clean.push(other.as_os_str()),
        }
    }
    if !clean.starts_with(root) {
        return Err(ToolError::Denied(format!(
            "{} is outside the workspace {}",
            input,
            root.display()
        ))
        .into());
    }
    Ok(clean)
}

fn rel(root: &Path, path: &Path) -> String {
    path.strip_prefix(root)
        .unwrap_or(path)
        .to_string_lossy()
        .replace('\\', "/")
}

fn preview(text: &str, limit: usize) -> String {
    if text.len() <= limit {
        text.to_string()
    } else {
        let mut end = limit;
        while !text.is_char_boundary(end) {
            end -= 1;
        }
        format!("{}\n… ({} more bytes)", &text[..end], text.len() - end)
    }
}

pub struct Files {
    root: PathBuf,
    policy: Arc<Policy>,
}

impl Files {
    pub fn new(root: impl Into<PathBuf>, policy: Arc<Policy>) -> Self {
        Self {
            root: root.into(),
            policy,
        }
    }

    pub fn root(&self) -> &Path {
        &self.root
    }

    fn allow(&self, tool: &str, risk: Risk, detail: String, preview: Option<String>) -> Result<()> {
        self.policy
            .check(&ApprovalRequest {
                tool: tool.into(),
                risk,
                detail,
                preview,
            })
            .map_err(ToolError::Denied)?;
        Ok(())
    }

    pub fn read_file(&self, path: &str, max_bytes: Option<u64>) -> Result<ToolResult> {
        let target = resolve(&self.root, path)?;
        let meta = fs::metadata(&target)
            .map_err(|e| ToolError::Io(format!("{}: {e}", rel(&self.root, &target))))?;
        if meta.is_dir() {
            return Err(ToolError::Invalid(format!("{} is a folder", path)).into());
        }
        let limit = max_bytes.unwrap_or(READ_LIMIT).min(READ_LIMIT);
        let bytes = fs::read(&target)
            .map_err(|e| ToolError::Io(format!("{}: {e}", rel(&self.root, &target))))?;
        let cut = bytes.len() as u64 > limit;
        let slice = &bytes[..(bytes.len() as u64).min(limit) as usize];
        let text = String::from_utf8_lossy(slice).to_string();
        Ok(ToolResult {
            tool: "read_file".into(),
            summary: format!("{} ({} bytes)", rel(&self.root, &target), bytes.len()),
            output: preview(&text, 64 * 1024),
            truncated: cut,
            approved: false,
        })
    }

    pub fn write_file(&self, path: &str, content: &str) -> Result<ToolResult> {
        let target = resolve(&self.root, path)?;
        let exists = target.exists();
        if exists && !target.is_file() {
            return Err(ToolError::Invalid(format!("{path} is not a file")).into());
        }
        let old = if exists {
            fs::read_to_string(&target).unwrap_or_default()
        } else {
            String::new()
        };
        let diff = diff_lines(&old, content);
        let risk = if exists {
            Risk::Destructive
        } else {
            Risk::Write
        };
        self.allow(
            if exists { "edit_file" } else { "write_file" },
            risk,
            format!(
                "{} {} ({} bytes)",
                if exists { "overwrite" } else { "create" },
                rel(&self.root, &target),
                content.len()
            ),
            Some(diff.clone()),
        )?;
        if let Some(parent) = target.parent() {
            fs::create_dir_all(parent)
                .map_err(|e| ToolError::Io(format!("create {}: {e}", parent.display())))?;
        }
        fs::write(&target, content)
            .map_err(|e| ToolError::Io(format!("{}: {e}", rel(&self.root, &target))))?;
        Ok(ToolResult {
            tool: "write_file".into(),
            summary: format!(
                "{} {} ({} bytes)",
                if exists { "updated" } else { "created" },
                rel(&self.root, &target),
                content.len()
            ),
            output: diff,
            truncated: false,
            approved: true,
        })
    }

    /// Replace one exact piece of text. Fails when the old text is not there
    /// exactly once, so a wrong edit cannot land in the wrong place.
    pub fn edit_file(&self, path: &str, old: &str, new: &str) -> Result<ToolResult> {
        let target = resolve(&self.root, path)?;
        let current = fs::read_to_string(&target)
            .map_err(|e| ToolError::Io(format!("{}: {e}", rel(&self.root, &target))))?;
        let hits = current.matches(old).count();
        if hits != 1 {
            return Err(ToolError::Invalid(format!(
                "old text found {hits} times in {path}: it must appear exactly once"
            ))
            .into());
        }
        let updated = current.replacen(old, new, 1);
        let diff = diff_lines(&current, &updated);
        self.allow(
            "edit_file",
            Risk::Write,
            format!("edit {}", rel(&self.root, &target)),
            Some(diff.clone()),
        )?;
        fs::write(&target, updated)
            .map_err(|e| ToolError::Io(format!("{}: {e}", rel(&self.root, &target))))?;
        Ok(ToolResult {
            tool: "edit_file".into(),
            summary: format!("edited {}", rel(&self.root, &target)),
            output: diff,
            truncated: false,
            approved: true,
        })
    }

    pub fn list_dir(&self, path: &str) -> Result<ToolResult> {
        let target = resolve(&self.root, path)?;
        let mut rows = Vec::new();
        for entry in fs::read_dir(&target)
            .map_err(|e| ToolError::Io(format!("{}: {e}", rel(&self.root, &target))))?
        {
            let entry = entry.map_err(|e| ToolError::Io(e.to_string()))?;
            let meta = entry.metadata().ok();
            let kind = if meta.as_ref().is_some_and(|m| m.is_dir()) {
                "dir "
            } else {
                "file"
            };
            let size = meta.map(|m| m.len()).unwrap_or(0);
            rows.push((
                kind.to_string(),
                size,
                entry.file_name().to_string_lossy().to_string(),
            ));
        }
        rows.sort_by(|a, b| a.2.cmp(&b.2));
        let text = rows
            .iter()
            .map(|(kind, size, name)| {
                if kind.trim() == "dir" {
                    format!("{kind}  {name}/")
                } else {
                    format!("{kind}  {size:>9}  {name}")
                }
            })
            .collect::<Vec<_>>()
            .join("\n");
        Ok(ToolResult {
            tool: "list_dir".into(),
            summary: format!("{} entries in {}", rows.len(), rel(&self.root, &target)),
            output: if text.is_empty() {
                "(empty)".into()
            } else {
                text
            },
            truncated: false,
            approved: false,
        })
    }

    pub fn create_dir(&self, path: &str) -> Result<ToolResult> {
        let target = resolve(&self.root, path)?;
        self.allow(
            "create_dir",
            Risk::Write,
            format!("create folder {}", rel(&self.root, &target)),
            None,
        )?;
        fs::create_dir_all(&target)
            .map_err(|e| ToolError::Io(format!("{}: {e}", rel(&self.root, &target))))?;
        Ok(ToolResult {
            tool: "create_dir".into(),
            summary: format!("created {}", rel(&self.root, &target)),
            output: String::new(),
            truncated: false,
            approved: true,
        })
    }

    pub fn copy_path(&self, from: &str, to: &str, overwrite: bool) -> Result<ToolResult> {
        let source = resolve(&self.root, from)?;
        let target = resolve(&self.root, to)?;
        if target.exists() && !overwrite {
            return Err(ToolError::Invalid(format!("{to} already exists")).into());
        }
        self.allow(
            "copy_path",
            if target.exists() {
                Risk::Destructive
            } else {
                Risk::Write
            },
            format!(
                "copy {} to {}",
                rel(&self.root, &source),
                rel(&self.root, &target)
            ),
            None,
        )?;
        if source.is_dir() {
            copy_dir(&source, &target)?;
        } else {
            if let Some(parent) = target.parent() {
                fs::create_dir_all(parent).map_err(|e| ToolError::Io(e.to_string()))?;
            }
            fs::copy(&source, &target).map_err(|e| ToolError::Io(e.to_string()))?;
        }
        Ok(ToolResult {
            tool: "copy_path".into(),
            summary: format!(
                "copied {} to {}",
                rel(&self.root, &source),
                rel(&self.root, &target)
            ),
            output: String::new(),
            truncated: false,
            approved: true,
        })
    }

    pub fn move_path(&self, from: &str, to: &str) -> Result<ToolResult> {
        let source = resolve(&self.root, from)?;
        let target = resolve(&self.root, to)?;
        if target.exists() {
            return Err(ToolError::Invalid(format!("{to} already exists")).into());
        }
        self.allow(
            "move_path",
            Risk::Destructive,
            format!(
                "move {} to {}",
                rel(&self.root, &source),
                rel(&self.root, &target)
            ),
            None,
        )?;
        if let Some(parent) = target.parent() {
            fs::create_dir_all(parent).map_err(|e| ToolError::Io(e.to_string()))?;
        }
        fs::rename(&source, &target).map_err(|e| ToolError::Io(e.to_string()))?;
        Ok(ToolResult {
            tool: "move_path".into(),
            summary: format!(
                "moved {} to {}",
                rel(&self.root, &source),
                rel(&self.root, &target)
            ),
            output: String::new(),
            truncated: false,
            approved: true,
        })
    }

    pub fn delete_path(&self, path: &str) -> Result<ToolResult> {
        let target = resolve(&self.root, path)?;
        if target == self.root {
            return Err(ToolError::Denied("the workspace root cannot be deleted".into()).into());
        }
        let is_dir = target.is_dir();
        self.allow(
            "delete_path",
            Risk::Destructive,
            format!(
                "delete {} {}",
                if is_dir { "folder" } else { "file" },
                rel(&self.root, &target)
            ),
            None,
        )?;
        if is_dir {
            fs::remove_dir_all(&target).map_err(|e| ToolError::Io(e.to_string()))?;
        } else {
            fs::remove_file(&target).map_err(|e| ToolError::Io(e.to_string()))?;
        }
        Ok(ToolResult {
            tool: "delete_path".into(),
            summary: format!("deleted {}", rel(&self.root, &target)),
            output: String::new(),
            truncated: false,
            approved: true,
        })
    }

    /// Plain text search. Skips folders that hold no user text.
    pub fn search(&self, pattern: &str, path: &str) -> Result<ToolResult> {
        if pattern.is_empty() {
            return Err(ToolError::Invalid("pattern is empty".into()).into());
        }
        let start = resolve(&self.root, path)?;
        let mut hits = Vec::new();
        walk(&start, &self.root, pattern, 0, &mut hits)?;
        let cut = hits.len() >= SEARCH_MAX_HITS;
        let mut text = hits
            .iter()
            .map(|(file, line, body)| format!("{file}:{line}: {}", body.trim_end()))
            .collect::<Vec<_>>()
            .join("\n");
        if text.is_empty() {
            text = "no matches".into();
        }
        Ok(ToolResult {
            tool: "search".into(),
            summary: format!("{} matches for {pattern}", hits.len()),
            output: text,
            truncated: cut,
            approved: false,
        })
    }
}

fn skip_dir(name: &str) -> bool {
    matches!(
        name,
        ".git" | "target" | "node_modules" | ".venv" | "__pycache__"
    )
}

fn walk(
    dir: &Path,
    root: &Path,
    pattern: &str,
    depth: usize,
    hits: &mut Vec<(String, usize, String)>,
) -> Result<()> {
    if depth > SEARCH_MAX_DEPTH || hits.len() >= SEARCH_MAX_HITS {
        return Ok(());
    }
    let entries = match fs::read_dir(dir) {
        Ok(e) => e,
        Err(_) => return Ok(()),
    };
    for entry in entries.flatten() {
        if hits.len() >= SEARCH_MAX_HITS {
            return Ok(());
        }
        let path = entry.path();
        let name = entry.file_name().to_string_lossy().to_string();
        let Ok(meta) = entry.metadata() else { continue };
        if meta.is_dir() {
            if !skip_dir(&name) {
                walk(&path, root, pattern, depth + 1, hits)?;
            }
            continue;
        }
        if !meta.is_file() || meta.len() > SEARCH_FILE_LIMIT {
            continue;
        }
        let Ok(bytes) = fs::read(&path) else { continue };
        if bytes[..bytes.len().min(1024)].contains(&0) {
            continue;
        }
        let text = String::from_utf8_lossy(&bytes);
        for (index, line) in text.lines().enumerate() {
            if line.contains(pattern) {
                hits.push((rel(root, &path), index + 1, line.to_string()));
                if hits.len() >= SEARCH_MAX_HITS {
                    return Ok(());
                }
            }
        }
    }
    Ok(())
}

fn copy_dir(from: &Path, to: &Path) -> Result<()> {
    fs::create_dir_all(to).map_err(|e| ToolError::Io(e.to_string()))?;
    for entry in fs::read_dir(from)
        .map_err(|e| ToolError::Io(e.to_string()))?
        .flatten()
    {
        let path = entry.path();
        let target = to.join(entry.file_name());
        if path.is_dir() {
            copy_dir(&path, &target)?;
        } else {
            fs::copy(&path, &target).map_err(|e| ToolError::Io(e.to_string()))?;
        }
    }
    Ok(())
}
