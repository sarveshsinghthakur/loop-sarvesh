//! The state of the chat screen, and the keys it answers.

use crate::commands;
use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};

/// One session in the sidebar.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SessionRow {
    pub id: String,
    pub title: String,
    pub when: String,
    pub agent: String,
}

/// One turn in the chat pane.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Line {
    /// `you`, `loop` or `note`.
    pub who: String,
    pub text: String,
}

/// What the screen shows.
pub struct App {
    pub sessions: Vec<SessionRow>,
    pub selected: usize,
    pub lines: Vec<Line>,
    pub input: String,
    /// The command in the palette that Enter would complete.
    pub palette_index: usize,
    pub status: String,
    /// The model name for the status bar.
    pub model: String,
    pub quit: bool,
    /// The height of the chat pane on the last draw. A test can read it.
    pub last_height: u16,
}

impl App {
    pub fn new() -> Self {
        Self {
            sessions: Vec::new(),
            selected: 0,
            lines: Vec::new(),
            input: String::new(),
            palette_index: 0,
            status: "Ready. Enter does not send yet; use `loop-rs chat` to talk to a model."
                .to_string(),
            model: "-".to_string(),
            quit: false,
            last_height: 0,
        }
    }

    pub fn with_sessions(mut self, sessions: Vec<SessionRow>) -> Self {
        self.sessions = sessions;
        self
    }

    pub fn with_line(mut self, who: &str, text: &str) -> Self {
        self.lines.push(Line {
            who: who.to_string(),
            text: text.to_string(),
        });
        self
    }

    /// True when the input line shows the command palette.
    pub fn palette_open(&self) -> bool {
        self.input.starts_with('/')
    }

    /// The commands the palette shows now.
    pub fn palette_hits(&self) -> Vec<&'static commands::Command> {
        if !self.palette_open() {
            return Vec::new();
        }
        let query = self.input.trim_start_matches('/');
        // `/model mistral` means the first word is the command.
        let query = query.split_whitespace().next().unwrap_or("");
        commands::filter(query)
    }

    /// The command the palette points at.
    pub fn palette_selected(&self) -> Option<&'static commands::Command> {
        self.palette_hits().get(self.palette_index).copied()
    }

    pub fn open_session(&mut self, index: usize) {
        if index < self.sessions.len() {
            self.selected = index;
            self.status = format!("session {} is open", self.sessions[index].id);
        }
    }

    /// True when the key was used, so the caller can redraw.
    pub fn on_key(&mut self, key: KeyEvent) -> bool {
        match key.code {
            KeyCode::Esc => {
                if self.palette_open() {
                    self.input.clear();
                } else {
                    self.quit = true;
                }
            }
            KeyCode::Char('c') if key.modifiers.contains(KeyModifiers::CONTROL) => {
                self.quit = true;
            }
            KeyCode::Char(ch) => {
                self.input.push(ch);
                self.palette_index = 0;
            }
            KeyCode::Backspace => {
                self.input.pop();
                self.palette_index = 0;
            }
            KeyCode::Tab => {
                if self.palette_open() {
                    if let Some(command) = self.palette_selected() {
                        self.input = format!("/{}", command.name);
                        self.palette_index = 0;
                    }
                } else if !self.sessions.is_empty() {
                    let next = (self.selected + 1) % self.sessions.len();
                    self.open_session(next);
                }
            }
            KeyCode::Up => {
                if self.palette_open() {
                    self.palette_index = self.palette_index.saturating_sub(1);
                } else if !self.sessions.is_empty() {
                    let next = self.selected.saturating_sub(1);
                    self.open_session(next);
                }
            }
            KeyCode::Down => {
                if self.palette_open() {
                    let hits = self.palette_hits().len();
                    if hits > 0 {
                        self.palette_index = (self.palette_index + 1).min(hits - 1);
                    }
                } else if !self.sessions.is_empty() {
                    let next = (self.selected + 1).min(self.sessions.len() - 1);
                    self.open_session(next);
                }
            }
            KeyCode::Enter => {
                if self.input.trim().is_empty() {
                    return false;
                }
                if self.palette_open() {
                    // Complete the command. Running it is the CLI's job.
                    if let Some(command) = self.palette_selected() {
                        self.input = format!("/{} ", command.name);
                        self.status = format!("{} — {}", command.signature(), command.description);
                    }
                } else {
                    let text = std::mem::take(&mut self.input);
                    self.lines.push(Line {
                        who: "you".into(),
                        text,
                    });
                    self.status = "The screen shell does not send to a model yet.".into();
                }
            }
            _ => return false,
        }
        true
    }
}

impl Default for App {
    fn default() -> Self {
        Self::new()
    }
}
