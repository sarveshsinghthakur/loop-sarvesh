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

/// One step of an answer that comes back from the model.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Update {
    /// More text of the answer.
    Token(String),
    /// The answer is complete.
    Done,
    /// The ask failed. The text says why.
    Failed(String),
    /// A short note from a slash command.
    Note(String),
}

/// The way to a model: the screen sends prompts, and reads the answer back.
/// A message sent from the screen to the worker thread.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Command {
    Prompt(String),
    SetModel(String),
    ClearHistory,
}

pub struct Bridge {
    pub commands: std::sync::mpsc::Sender<Command>,
    pub updates: std::sync::mpsc::Receiver<Update>,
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
    /// True between a prompt and the end of the answer.
    pub sending: bool,
    /// The answer as it arrives.
    pub answer: String,
    /// True when a model is connected, so Enter can send.
    pub connected: bool,
    /// Show the sessions sidebar in the TUI.
    pub show_sidebar: bool,
    /// Compact layout (less spacing).
    pub compact: bool,
    /// Theme name.
    pub theme: String,
    /// Work loop enabled.
    pub work_loop: bool,
}

impl App {
    pub fn new() -> Self {
        Self {
            sessions: Vec::new(),
            selected: 0,
            lines: Vec::new(),
            input: String::new(),
            palette_index: 0,
            status: "Ready. No model is connected; use `loop-rs chat` to talk to one.".to_string(),
            model: "-".to_string(),
            quit: false,
            last_height: 0,
            sending: false,
            answer: String::new(),
            connected: false,
            show_sidebar: true,
            compact: false,
            theme: "dark".to_string(),
            work_loop: false,
        }
    }

    /// Tell the screen that a model is ready for prompts.
    pub fn connect(&mut self) {
        self.connected = true;
        self.status = "Ready. Enter sends to the model.".to_string();
    }

    /// True when Enter should send the current input.
    pub fn ready_to_send(&self) -> bool {
        if self.input.trim().is_empty() || self.sending {
            return false;
        }
        if !self.palette_open() {
            return true;
        }
        // A completed command (with a space after the name) can run.
        self.input.trim_end().ends_with(' ') || self.input.contains(' ')
    }

    /// Send the input line to the model, or run a slash command. Returns true when handled.
    pub fn submit(&mut self, bridge: Option<&Bridge>) -> bool {
        let text = self.input.trim().to_string();
        if text.is_empty() || self.sending {
            return false;
        }
        if text.starts_with('/') {
            return self.run_slash(&text, bridge);
        }
        let Some(bridge) = bridge else {
            self.status = "No model is connected. Use `loop-rs chat` to talk to one.".to_string();
            return false;
        };
        if bridge.commands.send(Command::Prompt(text.clone())).is_err() {
            self.status = "The model worker is not there anymore.".to_string();
            return false;
        }
        self.input.clear();
        self.answer.clear();
        self.sending = true;
        self.lines.push(Line {
            who: "you".into(),
            text,
        });
        self.lines.push(Line {
            who: "loop".into(),
            text: String::new(),
        });
        self.status = "Waiting for the model...".to_string();
        true
    }

    fn run_slash(&mut self, line: &str, bridge: Option<&Bridge>) -> bool {
        use crate::commands;
        let Some((cmd, args)) = commands::parse(line) else {
            let head = line.split_whitespace().next().unwrap_or(line);
            self.lines.push(Line {
                who: "note".into(),
                text: format!("Unknown command {head}.",),
            });
            self.input.clear();
            return true;
        };
        if cmd.state == commands::State::NotPorted {
            self.lines.push(Line {
                who: "note".into(),
                text: format!(
                    "/{} is not ported to the Rust CLI yet. It works in the Python app.",
                    cmd.name
                ),
            });
            self.input.clear();
            return true;
        }
        self.input.clear();
        match cmd.name {
            "help" => {
                self.lines.push(Line {
                    who: "note".into(),
                    text: "Type /help for the list; ready commands run here, others need loop-rs chat.".into(),
                });
            }
            "model" => {
                if args.is_empty() {
                    self.lines.push(Line {
                        who: "note".into(),
                        text: format!("model  {}", self.model),
                    });
                } else if let Some(bridge) = bridge {
                    if bridge
                        .commands
                        .send(Command::SetModel(args.clone()))
                        .is_ok()
                    {
                        self.sending = true;
                        self.status = "Switching model...".to_string();
                    } else {
                        self.lines.push(Line {
                            who: "note".into(),
                            text: "The model worker is gone.".into(),
                        });
                    }
                } else {
                    self.model = args.clone();
                    self.lines.push(Line {
                        who: "note".into(),
                        text: format!("model  {args}"),
                    });
                }
            }
            "clear" => {
                self.lines.clear();
                if let Some(bridge) = bridge {
                    let _ = bridge.commands.send(Command::ClearHistory);
                }
                self.lines.push(Line {
                    who: "note".into(),
                    text: "screen cleared".into(),
                });
            }
            "sidebar" => {
                let arg = args.trim().to_ascii_lowercase();
                if arg == "off" {
                    self.show_sidebar = false;
                } else if arg == "on" {
                    self.show_sidebar = true;
                } else {
                    self.show_sidebar = !self.show_sidebar;
                }
                self.lines.push(Line {
                    who: "note".into(),
                    text: format!("sidebar  {}", if self.show_sidebar { "on" } else { "off" }),
                });
            }
            "compact" => {
                self.compact = !self.compact;
                self.lines.push(Line {
                    who: "note".into(),
                    text: format!("compact  {}", if self.compact { "on" } else { "off" }),
                });
            }
            "theme" => {
                let arg = args.trim().to_ascii_lowercase();
                if arg == "light" || arg == "dark" {
                    self.theme = arg;
                } else {
                    self.theme = if self.theme == "dark" {
                        "light".into()
                    } else {
                        "dark".into()
                    };
                }
                self.lines.push(Line {
                    who: "note".into(),
                    text: format!("theme  {}", self.theme),
                });
            }
            "stop" => {
                self.sending = false;
                self.lines.push(Line {
                    who: "note".into(),
                    text: "stopped".into(),
                });
            }
            "copy" => {
                self.lines.push(Line {
                    who: "note".into(),
                    text: "Copy the last answer from the GUI, or select it in the terminal.".into(),
                });
            }
            "permissions" => {
                self.lines.push(Line {
                    who: "note".into(),
                    text: "Tools stay inside the workspace root; sensitive tools ask first.".into(),
                });
            }
            "settings" => {
                self.lines.push(Line {
                    who: "note".into(),
                    text: "/settings needs the terminal. Run it with `loop-rs chat`.".into(),
                });
            }
            "doctor" => {
                self.lines.push(Line {
                    who: "note".into(),
                    text: format!("rust  {}  model  {}", env!("CARGO_PKG_VERSION"), self.model),
                });
            }
            "loop" => {
                self.work_loop = !self.work_loop;
                self.lines.push(Line {
                    who: "note".into(),
                    text: format!("work loop  {}", if self.work_loop { "on" } else { "off" }),
                });
            }
            "exit" => {
                self.quit = true;
            }
            "status" => {
                self.lines.push(Line {
                    who: "note".into(),
                    text: format!("model  {}  turns  {}", self.model, self.lines.len()),
                });
            }
            "scan" => {
                self.lines.push(Line {
                    who: "note".into(),
                    text: "/scan needs the terminal. Run it with `loop-rs chat`.".into(),
                });
            }
            "provider" | "agent" | "connectors" | "tasks" | "workflows" | "workflow"
            | "reports" | "notifications" | "plugins" | "mcp" | "code" | "voice" | "image"
            | "macro" | "record" | "schedule" | "computer" | "plan" => {
                self.lines.push(Line {
                    who: "note".into(),
                    text: format!(
                        "/{} needs the terminal. Run it with `loop-rs chat`.",
                        cmd.name
                    ),
                });
            }
            "new" | "history" | "run" | "export" => {
                self.lines.push(Line {
                    who: "note".into(),
                    text: format!(
                        "/{} needs the terminal. Run it with `loop-rs chat`.",
                        cmd.name
                    ),
                });
            }
            other => {
                self.lines.push(Line {
                    who: "note".into(),
                    text: format!("/{other} is not handled in the TUI yet."),
                });
            }
        }
        true
    }

    /// Take one step of the answer from the model.
    pub fn apply(&mut self, update: Update) {
        match update {
            Update::Token(text) => {
                self.answer.push_str(&text);
                if let Some(last) = self.lines.last_mut() {
                    if last.who == "loop" {
                        last.text = self.answer.clone();
                        return;
                    }
                }
                let answer = self.answer.clone();
                self.lines.push(Line {
                    who: "loop".into(),
                    text: answer,
                });
            }
            Update::Done => {
                self.sending = false;
                self.answer.clear();
                self.status = "Answer complete. Enter sends another message.".to_string();
            }
            Update::Failed(reason) => {
                self.sending = false;
                self.answer.clear();
                if let Some(last) = self.lines.last_mut() {
                    if last.who == "loop" && last.text.is_empty() {
                        last.who = "note".into();
                        last.text = format!("error: {reason}");
                        self.status = "The ask failed. Press Esc to quit.".to_string();
                        return;
                    }
                }
                self.lines.push(Line {
                    who: "note".into(),
                    text: format!("error: {reason}"),
                });
                self.status = "The ask failed. Press Esc to quit.".to_string();
            }
            Update::Note(text) => {
                self.sending = false;
                self.lines.push(Line {
                    who: "note".into(),
                    text,
                });
                self.status = "Ready. Enter sends to the model.".to_string();
            }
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
                if self.palette_open() && !self.ready_to_send() {
                    // Complete the command name.
                    if let Some(command) = self.palette_selected() {
                        self.input = format!("/{} ", command.name);
                        self.status = format!("{} — {}", command.signature(), command.description);
                    }
                } else {
                    // Sending needs the model, so the caller does it.
                    return false;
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
