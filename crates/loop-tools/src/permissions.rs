//! Who may run what.
//!
//! A tool has a risk level. A read needs no approval. Every other level asks
//! the approver first. The check lives here, not in the GUI, so the GUI and
//! the CLI cannot skip it.

use std::collections::HashSet;
use std::sync::Mutex;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Risk {
    /// Reads a file or lists a folder.
    Read,
    /// Creates or changes a file inside the workspace.
    Write,
    /// Runs a program.
    Execute,
    /// Removes or replaces something that already exists.
    Destructive,
}

impl Risk {
    pub fn needs_approval(self) -> bool {
        self != Risk::Read
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Risk::Read => "read",
            Risk::Write => "write",
            Risk::Execute => "execute",
            Risk::Destructive => "destructive",
        }
    }
}

/// What the approver says.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Decision {
    Allow,
    Deny,
    /// Allow this tool for the rest of the session.
    AllowForSession,
}

/// The question a human must answer.
#[derive(Debug, Clone)]
pub struct ApprovalRequest {
    pub tool: String,
    pub risk: Risk,
    /// Short, readable description, for example `write notes.md (412 bytes)`.
    pub detail: String,
    /// Optional diff or preview the user can review before they decide.
    pub preview: Option<String>,
}

pub trait Approver: Send + Sync {
    fn approve(&self, request: &ApprovalRequest) -> Decision;
}

/// Says no to everything. This is the default, so a forgotten flag is safe.
pub struct DenyAll;

impl Approver for DenyAll {
    fn approve(&self, _request: &ApprovalRequest) -> Decision {
        Decision::Deny
    }
}

/// Says yes to everything. Only for `--yes` on the command line.
pub struct AllowAll;

impl Approver for AllowAll {
    fn approve(&self, _request: &ApprovalRequest) -> Decision {
        Decision::Allow
    }
}

pub struct Policy {
    approver: Box<dyn Approver>,
    session: Mutex<HashSet<String>>,
}

impl Policy {
    pub fn new(approver: Box<dyn Approver>) -> Self {
        Self {
            approver,
            session: Mutex::new(HashSet::new()),
        }
    }

    pub fn deny_all() -> Self {
        Self::new(Box::new(DenyAll))
    }

    pub fn allow_all() -> Self {
        Self::new(Box::new(AllowAll))
    }

    /// Ask the approver. The answer is enforced here.
    pub fn check(&self, request: &ApprovalRequest) -> Result<(), String> {
        if !request.risk.needs_approval() {
            return Ok(());
        }
        if let Ok(session) = self.session.lock() {
            if session.contains(&request.tool) {
                return Ok(());
            }
        }
        match self.approver.approve(request) {
            Decision::Allow => Ok(()),
            Decision::AllowForSession => {
                if let Ok(mut session) = self.session.lock() {
                    session.insert(request.tool.clone());
                }
                Ok(())
            }
            Decision::Deny => Err(format!(
                "approval denied for {} ({})",
                request.tool,
                request.risk.as_str()
            )),
        }
    }

    pub fn granted_for_session(&self) -> Vec<String> {
        self.session
            .lock()
            .map(|s| s.iter().cloned().collect())
            .unwrap_or_default()
    }
}
