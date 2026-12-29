//! Core domain types. Field names match the existing SQLite schema so that
//! data written by the Python app can be read by the Rust app and the reverse.

use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Role {
    System,
    User,
    Assistant,
    Tool,
}

impl Role {
    pub fn as_str(&self) -> &'static str {
        match self {
            Role::System => "system",
            Role::User => "user",
            Role::Assistant => "assistant",
            Role::Tool => "tool",
        }
    }

    pub fn parse(value: &str) -> Role {
        match value {
            "system" => Role::System,
            "user" => Role::User,
            "tool" => Role::Tool,
            _ => Role::Assistant,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Conversation {
    pub id: String,
    pub title: Option<String>,
    pub agent: Option<String>,
    pub model: Option<String>,
    pub archived: bool,
    pub updated_at: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Message {
    pub id: String,
    pub conversation_id: String,
    pub role: Role,
    pub content: String,
    pub model: Option<String>,
    pub created_at: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Provider {
    pub id: String,
    pub name: String,
    pub kind: String,
    pub default_model: Option<String>,
    pub enabled: bool,
    pub is_local: bool,
    pub last_status: Option<String>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "UPPERCASE")]
pub enum TaskStatus {
    Pending,
    InProgress,
    Passed,
    Failed,
    Blocked,
    RequiresApproval,
}

impl TaskStatus {
    pub fn as_str(&self) -> &'static str {
        match self {
            TaskStatus::Pending => "PENDING",
            TaskStatus::InProgress => "IN_PROGRESS",
            TaskStatus::Passed => "PASSED",
            TaskStatus::Failed => "FAILED",
            TaskStatus::Blocked => "BLOCKED",
            TaskStatus::RequiresApproval => "REQUIRES_APPROVAL",
        }
    }
}

pub type CriterionStatus = TaskStatus;

/// One requirement taken from the user request, with its proof.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AcceptanceCriterion {
    pub id: String,
    pub requirement: String,
    pub expected: String,
    /// How the claim is checked, for example "cargo test".
    pub method: String,
    pub actual: Option<String>,
    /// Command output, file path or screenshot that proves the result.
    pub evidence: Option<String>,
    pub status: CriterionStatus,
}

impl AcceptanceCriterion {
    pub fn new(
        id: impl Into<String>,
        requirement: impl Into<String>,
        method: impl Into<String>,
    ) -> Self {
        Self {
            id: id.into(),
            requirement: requirement.into(),
            expected: String::new(),
            method: method.into(),
            actual: None,
            evidence: None,
            status: CriterionStatus::Pending,
        }
    }

    pub fn is_verified(&self) -> bool {
        self.status == CriterionStatus::Passed && self.evidence.is_some()
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TaskRecord {
    pub id: String,
    pub kind: String,
    pub name: Option<String>,
    pub status: TaskStatus,
    pub progress: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct VerificationReport {
    pub task_id: String,
    pub rounds: u32,
    pub status: VerificationStatus,
    pub criteria: Vec<AcceptanceCriterion>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum VerificationStatus {
    Running,
    Passed,
    Failed,
    Blocked,
    Cancelled,
    BudgetExhausted,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn criterion_needs_evidence_to_be_verified() {
        let mut criterion = AcceptanceCriterion::new("c1", "tests pass", "cargo test");
        criterion.status = CriterionStatus::Passed;
        assert!(!criterion.is_verified());
        criterion.evidence = Some("test result: ok. 12 passed".into());
        assert!(criterion.is_verified());
    }

    #[test]
    fn role_round_trip() {
        assert_eq!(Role::parse("user"), Role::User);
        assert_eq!(Role::Tool.as_str(), "tool");
    }
}
