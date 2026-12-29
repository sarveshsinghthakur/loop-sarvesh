//! Data directory of LOOP, shared by every tool.
//!
//! Order: `LOOP_DATA_DIR`, then the OS app-data folder:
//! - Windows: `%LOCALAPPDATA%\loop`
//! - macOS: `~/Library/Application Support/loop`
//! - Linux: `~/.local/share/loop`

use std::path::{Path, PathBuf};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct LoopPaths {
    pub root: PathBuf,
}

impl LoopPaths {
    pub fn discover() -> Self {
        if let Some(dir) = std::env::var_os("LOOP_DATA_DIR") {
            if !dir.is_empty() {
                return Self {
                    root: PathBuf::from(dir),
                };
            }
        }
        Self {
            root: default_root(),
        }
    }

    pub fn at(root: impl Into<PathBuf>) -> Self {
        Self { root: root.into() }
    }

    pub fn database(&self) -> PathBuf {
        self.root.join("loop.db")
    }

    pub fn logs(&self) -> PathBuf {
        self.root.join("logs")
    }

    pub fn sessions(&self) -> PathBuf {
        self.root.join("sessions")
    }

    pub fn exists(&self) -> bool {
        self.root.exists()
    }

    pub fn database_exists(&self) -> bool {
        self.database().exists()
    }

    pub fn display_root(&self) -> String {
        self.root.display().to_string()
    }

    pub fn as_str(root: &Path) -> String {
        root.display().to_string()
    }
}

fn default_root() -> PathBuf {
    if let Some(base) = dirs::data_local_dir() {
        return base.join("loop");
    }
    PathBuf::from(".loop")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn env_override_wins() {
        std::env::set_var("LOOP_DATA_DIR", "/tmp/loop-test");
        let paths = LoopPaths::discover();
        assert_eq!(paths.root, PathBuf::from("/tmp/loop-test"));
        assert!(paths.database().ends_with("loop.db"));
        std::env::remove_var("LOOP_DATA_DIR");
    }

    #[test]
    fn explicit_root_is_kept() {
        let paths = LoopPaths::at("C:/data/loop");
        assert_eq!(paths.database(), PathBuf::from("C:/data/loop/loop.db"));
    }
}
