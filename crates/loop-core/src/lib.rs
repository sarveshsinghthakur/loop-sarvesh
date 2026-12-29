//! Shared types for LOOP. The GUI and the CLI both use this crate.

pub mod error;
pub mod model;
pub mod paths;

pub use error::{LoopError, Result};
pub use model::{
    AcceptanceCriterion, Conversation, CriterionStatus, Message, Provider, Role, TaskRecord,
    TaskStatus, VerificationReport, VerificationStatus,
};
pub use paths::LoopPaths;
