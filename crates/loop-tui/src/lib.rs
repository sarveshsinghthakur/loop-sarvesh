//! The chat screen shell, in Ratatui.
//!
//! The shell shows the sessions, the turns of the open session, an input line
//! and the command palette. It reads the database through the CLI. It does not
//! send a message to a model yet, and the status line says so.

pub mod commands;
pub mod screen;
pub mod shell;

pub use screen::run;
pub use shell::{App, Bridge, Command, Line, SessionRow, Update};
