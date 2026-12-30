//! The LOOP desktop GUI in egui/eframe.

use eframe::egui;
use loop_providers::{Client, ProviderConfig};
use loop_storage::{ProviderRow, Store};
use loop_tui::commands;
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::sync::mpsc::{Receiver, Sender};

#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub enum Tab {
    #[default]
    Chat,
    History,
    Agents,
    Manager,
    Files,
    Security,
    Connectors,
    Models,
    Email,
    Computer,
    Operator,
    Scheduler,
    Voice,
    Coding,
    Images,
    Icons,
    Workflows,
    Automation,
    Tasks,
    Theme,
    Settings,
    Setup,
    Skills,
}

/// Rows for each data screen: (table key, rows of cells).
pub type TableRows = Vec<(String, Vec<Vec<String>>)>;

/// The built-in theme names from `backend/themes/service.py`.
const THEME_PRESETS: &[(&str, &str)] = &[
    ("dark", "Dark"),
    ("light", "Light"),
    ("midnight", "Midnight"),
    ("dracula", "Dracula"),
    ("nord", "Nord"),
    ("monokai", "Monokai"),
    ("cyberpunk", "Cyberpunk"),
    ("matrix", "Matrix"),
    ("minimal", "Minimal"),
    ("amoled", "AMOLED"),
];

#[derive(Clone, Debug)]
pub enum Update {
    Token(String),
    Done,
    Failed(String),
    Note(String),
}

/// A message sent from the screen to the worker thread.
#[derive(Clone, Debug)]
pub enum Command {
    Prompt(String),
    SetModel(String),
    ClearHistory,
    ResumeConversation(String),
}

#[derive(Default)]
pub struct App {
    pub tab: Tab,
    pub sessions: Vec<String>,
    pub conversations: Vec<(String, String)>,
    pub providers: Vec<loop_core::Provider>,
    pub selected: usize,
    pub lines: Vec<(String, String)>,
    pub input: String,
    pub model: String,
    pub status: String,
    pub selected_conversation: Option<String>,
    pub conversation_messages: Vec<(String, String)>,
    pub messages_rx: Option<Receiver<Vec<(String, String)>>>,
    pub loading_messages: bool,
    pub settings: Vec<(String, String)>,
    pub settings_rx: Option<Receiver<Result<(), String>>>,
    pub setting_key: String,
    pub setting_value: String,
    pub engines: Vec<String>,
    pub missing_engines: Vec<String>,
    pub scan_path: String,
    pub scan_result: String,
    pub scan_rx: Option<Receiver<String>>,
    pub rename_title: String,
    pub rename_rx: Option<Receiver<Result<(), String>>>,
    pub delete_rx: Option<Receiver<Result<(), String>>>,
    pub history_filter: String,
    pub message_filter: String,
    pub db_path: Option<PathBuf>,
    pub connected: bool,
    pub sending: bool,
    pub answer: String,
    pub command_tx: Option<Sender<Command>>,
    pub update_rx: Option<Receiver<Update>>,
    pub palette_index: usize,
    /// Small window mode: chat only, no tabs and no sessions sidebar.
    pub compact: bool,
    /// Text rows for the data screens, keyed by table name.
    pub tables: BTreeMap<String, Vec<Vec<String>>>,
    pub refresh_rx: Option<Receiver<TableRows>>,
    pub theme: String,
    pub theme_rx: Option<Receiver<(String, Result<(), String>)>>,
    pub files_dir: String,
    pub files_entries: Vec<(String, bool)>,
    pub files_note: String,
}

impl eframe::App for App {
    fn ui(&mut self, ui: &mut egui::Ui, _frame: &mut eframe::Frame) {
        self.drain_updates();
        self.drain_messages();
        self.drain_settings();
        self.drain_scan();
        self.drain_rename();
        self.drain_delete();
        self.drain_refresh();
        self.drain_theme();
        self.handle_palette_keys(ui);

        egui::Panel::top("header").show(ui, |ui| {
            ui.horizontal(|ui| {
                if self.compact {
                    ui.heading("Loop-Dive");
                    ui.label(format!("model: {}", self.model));
                    return;
                }
                ui.heading("LOOP");
                ui.label(format!("model: {}", self.model));
            });
            ui.separator();
            egui::ScrollArea::horizontal().show(ui, |ui| {
                ui.horizontal(|ui| {
                    for (label, tab) in [
                        ("Chat", Tab::Chat),
                        ("History", Tab::History),
                        ("Agents", Tab::Agents),
                        ("Manager", Tab::Manager),
                        ("Files", Tab::Files),
                        ("Security", Tab::Security),
                        ("Connectors", Tab::Connectors),
                        ("Models", Tab::Models),
                        ("Email", Tab::Email),
                        ("Computer", Tab::Computer),
                        ("Operator", Tab::Operator),
                        ("Scheduler", Tab::Scheduler),
                        ("Voice", Tab::Voice),
                        ("Coding", Tab::Coding),
                        ("Images", Tab::Images),
                        ("Icons", Tab::Icons),
                        ("Workflows", Tab::Workflows),
                        ("Automation", Tab::Automation),
                        ("Tasks", Tab::Tasks),
                        ("Theme", Tab::Theme),
                        ("Settings", Tab::Settings),
                        ("Setup", Tab::Setup),
                        ("Skills", Tab::Skills),
                    ] {
                        if ui.selectable_label(self.tab == tab, label).clicked() {
                            self.tab = tab;
                        }
                    }
                });
            });
        });

        if self.compact {
            self.draw_chat(ui);
            return;
        }
        match self.tab {
            Tab::Chat => self.draw_chat(ui),
            Tab::History => self.draw_history(ui),
            Tab::Agents => self.draw_table_tab(
                ui,
                "agents",
                "Agents",
                &["name", "on", "model", "description"],
                "Saved agent profiles. Chat with them from the terminal.",
            ),
            Tab::Manager => self.draw_table_tab(
                ui,
                "manager",
                "Agent manager",
                &["id", "name", "on", "model", "provider", "kind"],
                "Create, edit and enable agents from the terminal for now.",
            ),
            Tab::Files => self.draw_files(ui),
            Tab::Security => self.draw_security(ui),
            Tab::Connectors => self.draw_connectors(ui),
            Tab::Models => self.draw_models(ui),
            Tab::Email => self.draw_table_tab(
                ui,
                "email",
                "Email",
                &["to", "subject", "status", "error", "created"],
                "Email accounts and sending are not ported to Rust yet. Saved drafts are shown here.",
            ),
            Tab::Computer => self.draw_computer(ui),
            Tab::Operator => self.draw_operator(ui),
            Tab::Scheduler => self.draw_scheduler(ui),
            Tab::Voice => self.draw_table_tab(
                ui,
                "voice",
                "Voice",
                &["setting", "value"],
                "Voice synthesis and speech input are not ported to Rust yet. Saved voice settings are shown here; no keys are shown.",
            ),
            Tab::Coding => self.draw_table_tab(
                ui,
                "coding",
                "Coding",
                &["id", "kind", "name", "status", "progress", "created"],
                "The coding agent (analyze, plan, apply, run) is not ported to Rust yet. Saved coding tasks are shown here.",
            ),
            Tab::Images => self.draw_table_tab(
                ui,
                "images",
                "Images",
                &["id", "prompt", "provider", "model", "ratio", "status", "created"],
                "Image generation is not ported to Rust yet. Saved image records are shown here.",
            ),
            Tab::Icons => self.draw_table_tab(
                ui,
                "icons",
                "Icons",
                &["entity", "icon"],
                "The built-in icon registry is not ported to Rust yet. Saved icon overrides are shown here.",
            ),
            Tab::Workflows => self.draw_workflows(ui),
            Tab::Automation => self.draw_automation(ui),
            Tab::Tasks => self.draw_tasks(ui),
            Tab::Theme => self.draw_theme(ui),
            Tab::Settings => self.draw_settings(ui),
            Tab::Setup => self.draw_setup(ui),
            Tab::Skills => self.draw_table_tab(
                ui,
                "skills",
                "Skills",
                &["id", "name", "category", "on", "kind", "version", "description"],
                "Saved skills. Editing and import are not ported to Rust yet.",
            ),
        }
    }
}

impl App {
    fn draw_chat(&mut self, ui: &mut egui::Ui) {
        if !self.compact {
            egui::Panel::left("sessions").show(ui, |ui| {
                ui.heading("Sessions");
                for (i, title) in self.sessions.iter().enumerate() {
                    if ui.selectable_label(i == self.selected, title).clicked() {
                        self.selected = i;
                    }
                }
            });
        }

        egui::CentralPanel::default_margins().show(ui, |ui| {
            egui::ScrollArea::vertical().show(ui, |ui| {
                for (who, text) in &self.lines {
                    ui.label(format!("{who}> {text}"));
                }
            });
            if self.palette_open() {
                ui.separator();
                ui.label("commands");
                for (i, cmd) in self.palette_hits().iter().enumerate() {
                    let mark = if i == self.palette_index { ">" } else { " " };
                    ui.label(format!("{mark} {}  {}", cmd.signature(), cmd.description));
                }
            }
        });

        egui::Panel::bottom("input").show(ui, |ui| {
            ui.horizontal(|ui| {
                let response = ui.text_edit_singleline(&mut self.input);
                let enter = response.lost_focus() && ui.input(|i| i.key_pressed(egui::Key::Enter));
                if enter && !self.input.trim().is_empty() {
                    self.submit();
                }
                if ui.button("Copy").clicked() {
                    if let Some((_, text)) = self.lines.iter().rev().find(|(who, _)| who == "loop")
                    {
                        ui.ctx().copy_text(text.clone());
                        self.status = "Copied last answer.".to_string();
                    } else {
                        self.status = "Nothing to copy.".to_string();
                    }
                }
                if ui.button("New").clicked() && self.command_tx.is_some() {
                    self.lines.clear();
                    self.answer.clear();
                    self.conversation_messages.clear();
                    self.selected_conversation = None;
                    if let Some(tx) = &self.command_tx {
                        let _ = tx.send(Command::ClearHistory);
                    }
                    self.status = "New session started.".to_string();
                }
                ui.label(&self.status);
            });
        });
    }

    fn handle_palette_keys(&mut self, ui: &mut egui::Ui) {
        if !self.palette_open() {
            return;
        }
        if ui.input_mut(|i| i.consume_key(egui::Modifiers::NONE, egui::Key::Tab)) {
            if let Some(cmd) = self.palette_selected() {
                self.input = format!("/{} ", cmd.name);
                self.palette_index = 0;
            }
        }
        if ui.input_mut(|i| i.consume_key(egui::Modifiers::NONE, egui::Key::ArrowUp)) {
            self.palette_index = self.palette_index.saturating_sub(1);
        }
        if ui.input_mut(|i| i.consume_key(egui::Modifiers::NONE, egui::Key::ArrowDown)) {
            let hits = self.palette_hits().len();
            if hits > 0 {
                self.palette_index = (self.palette_index + 1).min(hits - 1);
            }
        }
    }

    fn submit(&mut self) {
        let text = self.input.trim().to_string();
        if text.is_empty() || self.sending {
            return;
        }
        if self.palette_open() {
            // Complete the command instead of sending it.
            if let Some(cmd) = self.palette_selected() {
                self.input = format!("/{} ", cmd.name);
                self.status = format!("{} — {}", cmd.signature(), cmd.description);
            }
            return;
        }
        if text.starts_with('/') {
            self.run_slash(&text);
            return;
        }
        let Some(tx) = &self.command_tx else {
            self.status = "No model is connected. Use `loop-rs chat` to talk to one.".to_string();
            return;
        };
        if tx.send(Command::Prompt(text.clone())).is_err() {
            self.status = "The model worker is not there anymore.".to_string();
            return;
        }
        self.input.clear();
        self.answer.clear();
        self.sending = true;
        self.lines.push(("you".to_string(), text));
        self.lines.push(("loop".to_string(), String::new()));
        self.status = "Waiting for the model...".to_string();
    }

    fn run_slash(&mut self, line: &str) {
        let Some((cmd, args)) = commands::parse(line) else {
            let head = line.split_whitespace().next().unwrap_or(line);
            self.lines
                .push(("note".to_string(), format!("Unknown command {head}.")));
            self.input.clear();
            return;
        };
        if cmd.state == commands::State::NotPorted {
            self.lines.push((
                "note".to_string(),
                format!(
                    "/{} is not ported to the GUI yet. It works in the Python app.",
                    cmd.name
                ),
            ));
            self.input.clear();
            return;
        }
        self.input.clear();
        match cmd.name {
            "help" => {
                let names: Vec<String> = commands::COMMANDS
                    .iter()
                    .filter(|c| c.state == commands::State::Ready)
                    .map(|c| format!("/{}", c.name))
                    .collect();
                self.lines
                    .push(("note".to_string(), format!("ready: {}", names.join("  "))));
            }
            "model" => {
                if args.is_empty() {
                    self.lines
                        .push(("note".to_string(), format!("model  {}", self.model)));
                } else {
                    if let Some(tx) = &self.command_tx {
                        if tx.send(Command::SetModel(args.clone())).is_ok() {
                            self.sending = true;
                            self.status = "Switching model...".to_string();
                        } else {
                            self.lines.push((
                                "note".to_string(),
                                "The model worker is gone.".to_string(),
                            ));
                        }
                    } else {
                        self.model = args.clone();
                        self.lines
                            .push(("note".to_string(), format!("model  {args}")));
                    }
                }
            }
            "clear" => {
                self.lines.clear();
                self.lines
                    .push(("note".to_string(), "screen cleared".to_string()));
            }
            "exit" => {
                self.lines
                    .push(("note".to_string(), "Close the window to quit.".to_string()));
            }
            "status" => {
                self.lines.push((
                    "note".to_string(),
                    format!("model  {}  turns  {}", self.model, self.lines.len()),
                ));
            }
            "doctor" => {
                self.lines.push((
                    "note".to_string(),
                    format!(
                        "loop-gui  {}  model  {}",
                        env!("CARGO_PKG_VERSION"),
                        self.model
                    ),
                ));
            }
            "new" => {
                self.lines.clear();
                self.answer.clear();
                self.conversation_messages.clear();
                self.selected_conversation = None;
                if let Some(tx) = &self.command_tx {
                    let _ = tx.send(Command::ClearHistory);
                }
                self.status = "New session started.".to_string();
            }
            "settings" => {
                self.tab = Tab::Settings;
                self.lines
                    .push(("note".to_string(), "Opened the Settings tab.".to_string()));
            }
            "history" => {
                self.tab = Tab::History;
                self.lines
                    .push(("note".to_string(), "Opened the History tab.".to_string()));
            }
            "provider" => {
                self.tab = Tab::Models;
                self.lines
                    .push(("note".to_string(), "Opened the Models tab.".to_string()));
            }
            "agent" => {
                self.tab = Tab::Agents;
                self.lines
                    .push(("note".to_string(), "Opened the Agents tab.".to_string()));
            }
            "connectors" => {
                self.tab = Tab::Connectors;
                self.lines
                    .push(("note".to_string(), "Opened the Connectors tab.".to_string()));
            }
            "tasks" => {
                self.tab = Tab::Tasks;
                self.lines
                    .push(("note".to_string(), "Opened the Tasks tab.".to_string()));
            }
            "workflows" | "workflow" => {
                self.tab = Tab::Workflows;
                self.lines
                    .push(("note".to_string(), "Opened the Workflows tab.".to_string()));
            }
            "notifications" | "reports" => {
                self.tab = Tab::Operator;
                self.lines.push((
                    "note".to_string(),
                    "Opened the Operator tab. Full output for this command is in `loop-rs chat`."
                        .to_string(),
                ));
            }
            "theme" => {
                self.tab = Tab::Theme;
                self.lines
                    .push(("note".to_string(), "Opened the Theme tab.".to_string()));
            }
            "plugins" => {
                self.lines.push((
                    "note".to_string(),
                    "/plugins needs the terminal. Run it with `loop-rs chat`.".to_string(),
                ));
            }
            "scan" | "run" | "export" | "mcp" | "code" | "voice" | "image" | "macro" | "record"
            | "schedule" | "computer" | "plan" => {
                self.lines.push((
                    "note".to_string(),
                    format!(
                        "/{} needs the terminal. Run it with `loop-rs chat`.",
                        cmd.name
                    ),
                ));
            }
            other => {
                self.lines.push((
                    "note".to_string(),
                    format!("/{other} is not handled in the GUI yet."),
                ));
            }
        }
    }

    fn palette_open(&self) -> bool {
        self.input.starts_with('/')
    }

    fn palette_hits(&self) -> Vec<&'static commands::Command> {
        if !self.palette_open() {
            return Vec::new();
        }
        let query = self
            .input
            .trim_start_matches('/')
            .split_whitespace()
            .next()
            .unwrap_or("");
        commands::filter(query)
    }

    fn palette_selected(&self) -> Option<&'static commands::Command> {
        self.palette_hits().get(self.palette_index).copied()
    }

    fn drain_updates(&mut self) {
        let mut updates = Vec::new();
        if let Some(rx) = &self.update_rx {
            while let Ok(u) = rx.try_recv() {
                updates.push(u);
            }
        }
        for u in updates {
            self.apply(u);
        }
    }

    fn drain_delete(&mut self) {
        if let Some(rx) = &self.delete_rx {
            if let Ok(res) = rx.try_recv() {
                match res {
                    Ok(()) => {
                        self.status = "Deleted.".to_string();
                        if let Some(id) = self.selected_conversation.take() {
                            let removed = self
                                .conversations
                                .iter()
                                .find(|(cid, _)| cid == &id)
                                .map(|(_, title)| title.clone());
                            self.conversations.retain(|(cid, _)| cid != &id);
                            if let Some(title) = removed {
                                if let Some(pos) = self.sessions.iter().position(|s| s == &title) {
                                    self.sessions.remove(pos);
                                }
                            }
                            self.conversation_messages.clear();
                        }
                    }
                    Err(e) => self.status = format!("delete failed: {e}"),
                }
                self.delete_rx = None;
            }
        }
    }

    fn drain_rename(&mut self) {
        if let Some(rx) = &self.rename_rx {
            if let Ok(res) = rx.try_recv() {
                match res {
                    Ok(()) => {
                        self.status = "Renamed.".to_string();
                        if let Some(id) = &self.selected_conversation {
                            let mut old_title = None;
                            for (cid, title) in &mut self.conversations {
                                if cid == id {
                                    old_title = Some(title.clone());
                                    *title = self.rename_title.clone();
                                }
                            }
                            if let Some(old) = old_title {
                                if let Some(pos) = self.sessions.iter().position(|s| s == &old) {
                                    self.sessions[pos] = self.rename_title.clone();
                                }
                            }
                        }
                    }
                    Err(e) => self.status = format!("rename failed: {e}"),
                }
                self.rename_rx = None;
            }
        }
    }

    fn drain_scan(&mut self) {
        if let Some(rx) = &self.scan_rx {
            if let Ok(res) = rx.try_recv() {
                self.scan_result = res;
                self.scan_rx = None;
            }
        }
    }

    fn drain_settings(&mut self) {
        if let Some(rx) = &self.settings_rx {
            if let Ok(res) = rx.try_recv() {
                match res {
                    Ok(()) => {
                        self.status = "Setting saved.".to_string();
                        // Update local list.
                        if let Some(pos) = self
                            .settings
                            .iter()
                            .position(|(k, _)| k == &self.setting_key)
                        {
                            self.settings[pos].1 = self.setting_value.clone();
                        } else {
                            self.settings
                                .push((self.setting_key.clone(), self.setting_value.clone()));
                            self.settings.sort();
                        }
                    }
                    Err(e) => self.status = format!("save failed: {e}"),
                }
                self.settings_rx = None;
            }
        }
    }

    fn drain_messages(&mut self) {
        if let Some(rx) = &self.messages_rx {
            if let Ok(msgs) = rx.try_recv() {
                self.conversation_messages = msgs;
                self.loading_messages = false;
                self.messages_rx = None;
            }
        }
    }

    fn load_conversation_messages(&mut self, id: String) {
        if let Some((_, title)) = self.conversations.iter().find(|(cid, _)| cid == &id) {
            self.rename_title = title.clone();
        }
        self.selected_conversation = Some(id.clone());
        self.conversation_messages.clear();
        self.loading_messages = true;
        let db_path = self.db_path.clone();
        let (tx, rx) = std::sync::mpsc::channel();
        self.messages_rx = Some(rx);
        std::thread::spawn(move || {
            let result = (|| -> Result<Vec<(String, String)>, String> {
                let rt = tokio::runtime::Builder::new_current_thread()
                    .enable_all()
                    .build()
                    .map_err(|e| e.to_string())?;
                rt.block_on(async {
                    let store = Store::open(db_path.as_ref().unwrap())
                        .await
                        .map_err(|e| e.to_string())?;
                    let msgs = store.list_messages(&id).await.map_err(|e| e.to_string())?;
                    Ok(msgs
                        .into_iter()
                        .map(|m| (m.role.as_str().to_string(), m.content))
                        .collect())
                })
            })();
            let _ = tx.send(result.unwrap_or_default());
        });
    }

    fn apply(&mut self, update: Update) {
        match update {
            Update::Token(text) => {
                self.answer.push_str(&text);
                if let Some(last) = self.lines.last_mut() {
                    if last.0 == "loop" {
                        last.1 = self.answer.clone();
                        return;
                    }
                }
                let answer = self.answer.clone();
                self.lines.push(("loop".to_string(), answer));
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
                    if last.0 == "loop" && last.1.is_empty() {
                        *last = ("note".to_string(), format!("error: {reason}"));
                        self.status = "The ask failed.".to_string();
                        return;
                    }
                }
                self.lines
                    .push(("note".to_string(), format!("error: {reason}")));
                self.status = "The ask failed.".to_string();
            }
            Update::Note(text) => {
                self.sending = false;
                self.lines.push(("note".to_string(), text));
                self.status = "Ready. Enter sends to the model.".to_string();
            }
        }
    }

    fn draw_history(&mut self, ui: &mut egui::Ui) {
        egui::Panel::left("history_list").show(ui, |ui| {
            ui.heading("Sessions");
            ui.text_edit_singleline(&mut self.history_filter);
            let filter = self.history_filter.to_ascii_lowercase();
            let mut clicked = None;
            for (id, title) in &self.conversations {
                if !filter.is_empty() && !title.to_ascii_lowercase().contains(&filter) {
                    continue;
                }
                let selected = self.selected_conversation.as_deref() == Some(id.as_str());
                if ui.selectable_label(selected, title).clicked() {
                    clicked = Some(id.clone());
                }
            }
            if let Some(id) = clicked {
                self.load_conversation_messages(id);
            }
            if self.conversations.is_empty() {
                ui.label("No conversations.");
            }
            if let Some(id) = self.selected_conversation.clone() {
                ui.separator();
                ui.label("rename selected");
                ui.text_edit_singleline(&mut self.rename_title);
                if ui.button("Rename").clicked()
                    && !self.rename_title.trim().is_empty()
                    && self.rename_rx.is_none()
                {
                    let title = self.rename_title.trim().to_string();
                    let id = id.clone();
                    let db = self.db_path.clone();
                    let (tx, rx) = std::sync::mpsc::channel();
                    self.rename_rx = Some(rx);
                    std::thread::spawn(move || {
                        let res = (|| -> Result<(), String> {
                            let rt = tokio::runtime::Builder::new_current_thread()
                                .enable_all()
                                .build()
                                .map_err(|e| e.to_string())?;
                            rt.block_on(async {
                                let store = Store::open_rw(db.as_ref().unwrap())
                                    .await
                                    .map_err(|e| e.to_string())?;
                                store
                                    .set_conversation_title(&id, &title)
                                    .await
                                    .map_err(|e| e.to_string())
                            })
                        })();
                        let _ = tx.send(res);
                    });
                    self.status = "Renaming...".to_string();
                }
                if ui.button("Delete").clicked() && self.delete_rx.is_none() {
                    let id = id.clone();
                    let db = self.db_path.clone();
                    let (tx, rx) = std::sync::mpsc::channel();
                    self.delete_rx = Some(rx);
                    std::thread::spawn(move || {
                        let res = (|| -> Result<(), String> {
                            let rt = tokio::runtime::Builder::new_current_thread()
                                .enable_all()
                                .build()
                                .map_err(|e| e.to_string())?;
                            rt.block_on(async {
                                let store = Store::open_rw(db.as_ref().unwrap())
                                    .await
                                    .map_err(|e| e.to_string())?;
                                store
                                    .delete_conversation(&id)
                                    .await
                                    .map_err(|e| e.to_string())
                            })
                        })();
                        let _ = tx.send(res);
                    });
                    self.status = "Deleting...".to_string();
                }
            }
        });

        egui::CentralPanel::default_margins().show(ui, |ui| {
            ui.heading("Messages");
            if let Some(id) = self.selected_conversation.clone() {
                if ui.button("Open in chat").clicked() {
                    // Load the messages into the chat tab.
                    let mut lines = Vec::new();
                    for (who, text) in &self.conversation_messages {
                        let label = match who.as_str() {
                            "user" => "you",
                            "assistant" => "loop",
                            _ => "note",
                        };
                        lines.push((label.to_string(), text.clone()));
                    }
                    self.lines = lines;
                    self.answer.clear();
                    self.tab = Tab::Chat;
                    if let Some(tx) = &self.command_tx {
                        let _ = tx.send(Command::ResumeConversation(id));
                    }
                    self.status = "Resumed conversation in chat.".to_string();
                }
            }
            ui.text_edit_singleline(&mut self.message_filter);
            let filter = self.message_filter.to_ascii_lowercase();
            if self.loading_messages {
                ui.label("Loading...");
            } else if self.conversation_messages.is_empty() {
                ui.label("Select a session to read its messages.");
            } else {
                egui::ScrollArea::vertical().show(ui, |ui| {
                    for (who, text) in &self.conversation_messages {
                        if !filter.is_empty()
                            && !text.to_ascii_lowercase().contains(&filter)
                            && !who.to_ascii_lowercase().contains(&filter)
                        {
                            continue;
                        }
                        ui.label(format!("{who}> {text}"));
                    }
                });
            }
        });
    }

    fn draw_models(&mut self, ui: &mut egui::Ui) {
        egui::CentralPanel::default_margins().show(ui, |ui| {
            ui.heading("Models");
            ui.label("Click a provider to make it the active model.");
            let mut chosen: Option<String> = None;
            for p in &self.providers {
                let model = p.default_model.clone().unwrap_or_else(|| "-".to_string());
                let label = format!(
                    "{}  {}  {}  {}",
                    if p.enabled { "on" } else { "off" },
                    p.name,
                    p.kind,
                    model
                );
                if ui.selectable_label(false, label).clicked() {
                    chosen = p.default_model.clone();
                }
            }
            if let Some(m) = chosen {
                if !m.is_empty() {
                    if let Some(tx) = &self.command_tx {
                        let _ = tx.send(Command::SetModel(m.clone()));
                        self.sending = true;
                        self.status = "Switching model...".to_string();
                    } else {
                        self.model = m.clone();
                        self.status = format!("model  {m}");
                    }
                }
            }
            if self.providers.is_empty() {
                ui.label("No providers.");
            }
        });
    }

    fn draw_settings(&mut self, ui: &mut egui::Ui) {
        egui::CentralPanel::default_margins().show(ui, |ui| {
            ui.heading("Settings");
            ui.label(format!(
                "db: {}",
                self.db_path.clone().unwrap_or_default().display()
            ));
            ui.label(format!("model: {}", self.model));
            ui.label(format!("sessions: {}", self.conversations.len()));
            ui.label(format!("providers: {}", self.providers.len()));
            ui.separator();
            ui.label("engines");
            if self.engines.is_empty() {
                ui.label("none");
            } else {
                ui.label(self.engines.join(", "));
            }
            for line in &self.missing_engines {
                ui.label(format!("not run: {line}"));
            }
            ui.separator();
            ui.label("stored settings");
            egui::ScrollArea::vertical()
                .max_height(120.0)
                .show(ui, |ui| {
                    for (k, v) in &self.settings {
                        ui.label(format!("{k} = {v}"));
                    }
                    if self.settings.is_empty() {
                        ui.label("(none)");
                    }
                });
            ui.separator();
            ui.label("save a setting");
            ui.horizontal(|ui| {
                ui.label("key");
                ui.text_edit_singleline(&mut self.setting_key);
            });
            ui.horizontal(|ui| {
                ui.label("value");
                ui.text_edit_singleline(&mut self.setting_value);
            });
            if ui.button("Save").clicked()
                && !self.setting_key.trim().is_empty()
                && self.settings_rx.is_none()
            {
                let key = self.setting_key.trim().to_string();
                let value = self.setting_value.clone();
                let db_path = self.db_path.clone();
                let (tx, rx) = std::sync::mpsc::channel();
                self.settings_rx = Some(rx);
                std::thread::spawn(move || {
                    let res = (|| -> Result<(), String> {
                        let rt = tokio::runtime::Builder::new_current_thread()
                            .enable_all()
                            .build()
                            .map_err(|e| e.to_string())?;
                        rt.block_on(async {
                            let store = Store::open(db_path.as_ref().unwrap())
                                .await
                                .map_err(|e| e.to_string())?;
                            store
                                .set_setting(&key, &value)
                                .await
                                .map_err(|e| e.to_string())
                        })
                    })();
                    let _ = tx.send(res);
                });
                self.status = "Saving...".to_string();
            }
            ui.label(&self.status);
        });
    }

    fn draw_security(&mut self, ui: &mut egui::Ui) {
        egui::CentralPanel::default_margins().show(ui, |ui| {
            ui.heading("Security scan");
            ui.label("Scan one file on disk. Nothing is changed by the scan.");
            ui.horizontal(|ui| {
                ui.label("file");
                ui.text_edit_singleline(&mut self.scan_path);
            });
            if ui.button("Scan").clicked() && !self.scan_path.trim().is_empty() {
                self.start_scan(self.scan_path.trim().to_string());
            }
            ui.separator();
            egui::ScrollArea::vertical().show(ui, |ui| {
                ui.label(&self.scan_result);
            });
        });
    }

    fn start_scan(&mut self, path: String) {
        if self.scan_rx.is_some() {
            self.status = "A scan is already running.".to_string();
            return;
        }
        let (tx, rx) = std::sync::mpsc::channel();
        self.scan_rx = Some(rx);
        self.scan_result = format!("Scanning {path}...");
        std::thread::spawn(move || {
            let res = (|| -> String {
                let report = match loop_security::scan_file_auto(std::path::Path::new(&path)) {
                    Ok(r) => r,
                    Err(e) => return format!("error: {e}"),
                };
                let mut out = String::new();
                out.push_str(&format!("name     {}\n", report.name));
                out.push_str(&format!("sha256   {}\n", report.sha256));
                out.push_str(&format!(
                    "kind     {} ({})\n",
                    report.kind_name, report.mime
                ));
                out.push_str(&format!("verdict  {}\n", report.verdict.as_str()));
                out.push_str(&format!("         {}\n", report.verdict.sentence()));
                if !report.findings.is_empty() {
                    out.push_str("\nfindings\n");
                    for f in &report.findings {
                        out.push_str(&format!("  [{:<8}] {}\n", f.severity.as_str(), f.title));
                    }
                }
                out.push_str(&format!("\nengines  {}\n", report.engines.join(", ")));
                if report.engines.is_empty() {
                    out.push_str("No virus engine ran. This file is NOT virus-scanned.\n");
                }
                out
            })();
            let _ = tx.send(res);
        });
    }

    fn start_refresh(&mut self) {
        if self.refresh_rx.is_some() {
            return;
        }
        let Some(db) = self.db_path.clone() else {
            return;
        };
        let (tx, rx) = std::sync::mpsc::channel();
        self.refresh_rx = Some(rx);
        std::thread::spawn(move || {
            let rows = (|| -> TableRows {
                let rt = match tokio::runtime::Builder::new_current_thread()
                    .enable_all()
                    .build()
                {
                    Ok(rt) => rt,
                    Err(_) => return Vec::new(),
                };
                rt.block_on(async {
                    match Store::open(&db).await {
                        Ok(store) => collect_tables(&store).await,
                        Err(_) => Vec::new(),
                    }
                })
            })();
            let _ = tx.send(rows);
        });
    }

    fn drain_refresh(&mut self) {
        if let Some(rx) = &self.refresh_rx {
            if let Ok(rows) = rx.try_recv() {
                for (key, value) in rows {
                    self.tables.insert(key, value);
                }
                self.refresh_rx = None;
                self.status = "Refreshed.".to_string();
            }
        }
    }

    fn drain_theme(&mut self) {
        if let Some(rx) = &self.theme_rx {
            if let Ok((id, res)) = rx.try_recv() {
                match res {
                    Ok(()) => {
                        self.status = format!("Theme set to {id}.");
                        self.theme = id;
                    }
                    Err(e) => self.status = format!("theme failed: {e}"),
                }
                self.theme_rx = None;
            }
        }
    }

    fn draw_table(&self, ui: &mut egui::Ui, key: &str, columns: &[&str], note: &str) {
        if !note.is_empty() {
            ui.label(note);
        }
        match self.tables.get(key) {
            Some(rows) if !rows.is_empty() => {
                egui::ScrollArea::vertical()
                    .id_salt(key)
                    .max_height(320.0)
                    .show(ui, |ui| {
                        egui::Grid::new(key).striped(true).show(ui, |ui| {
                            for c in columns {
                                ui.strong(*c);
                            }
                            ui.end_row();
                            for row in rows {
                                for i in 0..columns.len() {
                                    let text = row.get(i).map(String::as_str).unwrap_or("");
                                    ui.label(text);
                                }
                                ui.end_row();
                            }
                        });
                    });
            }
            _ => {
                ui.label("No records.");
            }
        }
    }

    fn draw_table_tab(
        &mut self,
        ui: &mut egui::Ui,
        key: &'static str,
        heading: &str,
        columns: &[&str],
        note: &str,
    ) {
        egui::CentralPanel::default_margins().show(ui, |ui| {
            ui.horizontal(|ui| {
                ui.heading(heading);
                if ui.button("Refresh").clicked() {
                    self.start_refresh();
                }
            });
            self.draw_table(ui, key, columns, note);
        });
    }

    fn draw_connectors(&mut self, ui: &mut egui::Ui) {
        egui::CentralPanel::default_margins().show(ui, |ui| {
            ui.horizontal(|ui| {
                ui.heading("Connectors");
                if ui.button("Refresh").clicked() {
                    self.start_refresh();
                }
            });
            ui.label("Connecting new accounts is not ported to Rust yet. Saved accounts and MCP servers are shown here.");
            self.draw_table(
                ui,
                "connectors",
                &["name", "connector", "status", "on", "last error"],
                "",
            );
            ui.separator();
            ui.strong("MCP servers");
            self.draw_table(
                ui,
                "mcp",
                &["name", "transport", "on", "target", "status"],
                "",
            );
            ui.separator();
            ui.strong("Account audit");
            self.draw_table(
                ui,
                "connector_audit",
                &["connector", "action", "ok", "detail", "time"],
                "",
            );
        });
    }

    fn draw_computer(&mut self, ui: &mut egui::Ui) {
        egui::CentralPanel::default_margins().show(ui, |ui| {
            ui.horizontal(|ui| {
                ui.heading("Computer");
                if ui.button("Refresh").clicked() {
                    self.start_refresh();
                }
            });
            ui.label("Saved profiles and permissions are shown here. Local computer commands (windows, open, screenshot, profiles) run in the terminal with `loop-rs chat`. Browser control is not ported to Rust yet.");
            ui.strong("Permissions");
            self.draw_table(ui, "computer_permissions", &["setting", "value"], "");
            ui.separator();
            ui.strong("Profiles");
            self.draw_table(ui, "profiles", &["name", "kind", "browser", "updated"], "");
        });
    }

    fn draw_operator(&mut self, ui: &mut egui::Ui) {
        egui::CentralPanel::default_margins().show(ui, |ui| {
            ui.horizontal(|ui| {
                ui.heading("Operator");
                if ui.button("Refresh").clicked() {
                    self.start_refresh();
                }
            });
            ui.label("Running operator tasks and macros is not ported to Rust yet. Saved records are shown here.");
            ui.strong("Tasks");
            self.draw_table(
                ui,
                "op_tasks",
                &["id", "name", "status", "step", "retries", "error"],
                "",
            );
            ui.separator();
            ui.strong("Notifications");
            self.draw_table(
                ui,
                "op_notifications",
                &["kind", "title", "level", "state", "time"],
                "",
            );
            ui.separator();
            ui.strong("Macros");
            self.draw_table(ui, "op_macros", &["name", "description", "updated"], "");
            ui.separator();
            ui.strong("Recordings");
            self.draw_table(
                ui,
                "op_recordings",
                &["name", "status", "workflow", "updated"],
                "",
            );
            ui.separator();
            ui.strong("Transfers");
            self.draw_table(
                ui,
                "op_transfers",
                &["direction", "from", "to", "status", "time"],
                "",
            );
        });
    }

    fn draw_scheduler(&mut self, ui: &mut egui::Ui) {
        egui::CentralPanel::default_margins().show(ui, |ui| {
            ui.horizontal(|ui| {
                ui.heading("Scheduler");
                if ui.button("Refresh").clicked() {
                    self.start_refresh();
                }
            });
            ui.label("The scheduler is not ported to Rust yet. Saved schedules, jobs and runs are shown here.");
            ui.strong("Scheduled tasks");
            self.draw_table(
                ui,
                "schedule_tasks",
                &["id", "name", "kind", "when", "on", "paused", "next", "last", "status"],
                "",
            );
            ui.separator();
            ui.strong("Jobs");
            self.draw_table(
                ui,
                "scheduled_jobs",
                &["id", "name", "kind", "when", "on", "next", "last result"],
                "",
            );
            ui.separator();
            ui.strong("Runs");
            self.draw_table(ui, "schedule_runs", &["task", "status", "attempt", "started"], "");
        });
    }

    fn draw_workflows(&mut self, ui: &mut egui::Ui) {
        egui::CentralPanel::default_margins().show(ui, |ui| {
            ui.horizontal(|ui| {
                ui.heading("Workflows");
                if ui.button("Refresh").clicked() {
                    self.start_refresh();
                }
            });
            ui.label("The workflow engine is not ported to Rust yet. Saved workflows and runs are shown here.");
            self.draw_table(
                ui,
                "workflows",
                &["id", "name", "description", "on", "trigger", "updated"],
                "",
            );
            ui.separator();
            ui.strong("Runs");
            self.draw_table(
                ui,
                "workflow_runs",
                &["workflow", "status", "trigger", "started"],
                "",
            );
        });
    }

    fn draw_automation(&mut self, ui: &mut egui::Ui) {
        egui::CentralPanel::default_margins().show(ui, |ui| {
            ui.horizontal(|ui| {
                ui.heading("Automation");
                if ui.button("Refresh").clicked() {
                    self.start_refresh();
                }
            });
            ui.label("Running automation jobs is not ported to Rust yet. Saved jobs and workflow runs are shown here.");
            ui.strong("Jobs");
            self.draw_table(
                ui,
                "scheduled_jobs",
                &["id", "name", "kind", "when", "on", "next", "last result"],
                "",
            );
            ui.separator();
            ui.strong("Workflow runs");
            self.draw_table(
                ui,
                "workflow_runs",
                &["workflow", "status", "trigger", "started"],
                "",
            );
        });
    }

    fn draw_tasks(&mut self, ui: &mut egui::Ui) {
        egui::CentralPanel::default_margins().show(ui, |ui| {
            ui.horizontal(|ui| {
                ui.heading("Tasks");
                if ui.button("Refresh").clicked() {
                    self.start_refresh();
                }
            });
            ui.strong("Recent tasks");
            self.draw_table(
                ui,
                "tasks",
                &["id", "kind", "name", "status", "progress", "created"],
                "",
            );
            ui.separator();
            ui.strong("Operator tasks");
            self.draw_table(
                ui,
                "op_tasks",
                &["id", "name", "status", "step", "retries", "error"],
                "",
            );
        });
    }

    fn draw_theme(&mut self, ui: &mut egui::Ui) {
        egui::CentralPanel::default_margins().show(ui, |ui| {
            ui.heading("Theme");
            ui.label(format!("active theme: {}", self.theme));
            ui.label("Click a theme to save it as the active theme.");
            let mut chosen: Option<&'static str> = None;
            ui.horizontal_wrapped(|ui| {
                for (id, label) in THEME_PRESETS {
                    let selected = self.theme == *id;
                    if ui.selectable_label(selected, *label).clicked() {
                        chosen = Some(id);
                    }
                }
            });
            if let Some(id) = chosen {
                if self.theme_rx.is_none() {
                    self.set_theme(id);
                }
            }
            ui.separator();
            ui.strong("Custom themes");
            self.draw_table(ui, "custom_themes", &["id", "name"], "");
            ui.label(&self.status);
        });
    }

    fn set_theme(&mut self, id: &str) {
        let Some(db) = self.db_path.clone() else {
            return;
        };
        let value = serde_json::Value::String(id.to_string()).to_string();
        let id_owned = id.to_string();
        let (tx, rx) = std::sync::mpsc::channel();
        self.theme_rx = Some(rx);
        self.status = "Saving theme...".to_string();
        std::thread::spawn(move || {
            let res = (|| -> Result<(), String> {
                let rt = tokio::runtime::Builder::new_current_thread()
                    .enable_all()
                    .build()
                    .map_err(|e| e.to_string())?;
                rt.block_on(async {
                    let store = Store::open_rw(&db).await.map_err(|e| e.to_string())?;
                    store
                        .set_setting("active_theme", &value)
                        .await
                        .map_err(|e| e.to_string())
                })
            })();
            let _ = tx.send((id_owned, res));
        });
    }

    fn draw_setup(&mut self, ui: &mut egui::Ui) {
        egui::CentralPanel::default_margins().show(ui, |ui| {
            ui.horizontal(|ui| {
                ui.heading("Setup");
                if ui.button("Refresh").clicked() {
                    self.start_refresh();
                }
            });
            ui.label(format!("loop-gui {}", env!("CARGO_PKG_VERSION")));
            ui.label(format!(
                "database  {}",
                self.db_path.clone().unwrap_or_default().display()
            ));
            ui.label(format!("model     {}", self.model));
            ui.label(format!("providers {}", self.providers.len()));
            ui.label(format!(
                "engines   {}",
                if self.engines.is_empty() {
                    "none".to_string()
                } else {
                    self.engines.join(", ")
                }
            ));
            for line in &self.missing_engines {
                ui.label(format!("not run: {line}"));
            }
            ui.separator();
            self.draw_table(ui, "counts", &["table", "rows"], "");
        });
    }

    fn load_files(&mut self) {
        self.files_entries.clear();
        self.files_note.clear();
        let dir = PathBuf::from(self.files_dir.trim());
        match std::fs::read_dir(&dir) {
            Ok(read) => {
                let mut entries: Vec<(String, bool)> = read
                    .filter_map(|e| e.ok())
                    .map(|e| {
                        let is_dir = e.file_type().map(|t| t.is_dir()).unwrap_or(false);
                        (e.file_name().to_string_lossy().to_string(), is_dir)
                    })
                    .collect();
                entries.sort_by(|a, b| {
                    b.1.cmp(&a.1)
                        .then_with(|| a.0.to_lowercase().cmp(&b.0.to_lowercase()))
                });
                self.files_entries = entries;
            }
            Err(e) => self.files_note = format!("Cannot read folder: {e}"),
        }
    }

    fn draw_files(&mut self, ui: &mut egui::Ui) {
        egui::CentralPanel::default_margins().show(ui, |ui| {
            ui.heading("Files");
            if self.files_dir.is_empty() {
                self.files_dir = std::env::current_dir()
                    .map(|p| p.display().to_string())
                    .unwrap_or_default();
                self.load_files();
            }
            ui.horizontal(|ui| {
                ui.label("folder");
                ui.text_edit_singleline(&mut self.files_dir);
                if ui.button("Open").clicked() {
                    self.load_files();
                }
                if ui.button("Up").clicked() {
                    if let Some(parent) = Path::new(&self.files_dir)
                        .parent()
                        .map(|p| p.display().to_string())
                    {
                        self.files_dir = parent;
                        self.load_files();
                    }
                }
            });
            if !self.files_note.is_empty() {
                ui.label(&self.files_note);
            }
            ui.label("Click a folder to open it. Click Scan to scan a file on disk.");
            let mut open_dir: Option<String> = None;
            let mut scan_file: Option<String> = None;
            let files_dir = self.files_dir.clone();
            egui::ScrollArea::vertical()
                .max_height(240.0)
                .show(ui, |ui| {
                    for (name, is_dir) in &self.files_entries {
                        ui.horizontal(|ui| {
                            if *is_dir {
                                if ui.button(format!("[dir] {name}")).clicked() {
                                    open_dir = Some(
                                        Path::new(&files_dir).join(name).display().to_string(),
                                    );
                                }
                            } else {
                                ui.label(name);
                                if ui.button("Scan").clicked() {
                                    scan_file = Some(
                                        Path::new(&files_dir).join(name).display().to_string(),
                                    );
                                }
                            }
                        });
                    }
                });
            if let Some(dir) = open_dir {
                self.files_dir = dir;
                self.load_files();
            }
            if let Some(path) = scan_file {
                self.start_scan(path);
            }
            if !self.scan_result.is_empty() {
                ui.separator();
                egui::ScrollArea::vertical()
                    .max_height(160.0)
                    .show(ui, |ui| {
                        ui.label(&self.scan_result);
                    });
            }
        });
    }

    pub fn attach_bridge(&mut self, commands: Sender<Command>, updates: Receiver<Update>) {
        self.command_tx = Some(commands);
        self.update_rx = Some(updates);
        self.connected = true;
        self.status = "Ready. Enter sends to the model.".to_string();
    }
}

pub async fn load(db_path: PathBuf) -> App {
    let mut app = App {
        db_path: Some(db_path.clone()),
        status: "Ready.".to_string(),
        tab: Tab::Chat,
        ..Default::default()
    };
    if let Ok(store) = Store::open(&db_path).await {
        if let Ok(provider) = store.default_provider().await {
            app.model = if provider.default_model.is_empty() {
                provider.fallback_model
            } else {
                provider.default_model
            };
        }
        if let Ok(chats) = store.list_conversations(50).await {
            for chat in chats {
                let title = chat.title.unwrap_or_else(|| "(untitled)".into());
                app.sessions.push(title.clone());
                app.conversations.push((chat.id, title));
            }
        }
        if let Ok(providers) = store.list_providers().await {
            app.providers = providers;
        }
        if let Ok(settings) = store.list_settings().await {
            app.settings = settings;
        }
        app.engines = loop_security::detected_engines()
            .iter()
            .map(|e| e.name().to_string())
            .collect();
        app.missing_engines = loop_security::engine::missing_engines();
        if let Ok(Some(raw)) = store.get_setting("active_theme").await {
            app.theme = serde_json::from_str::<String>(&raw)
                .unwrap_or_else(|_| raw.trim_matches('"').to_string());
        }
        if app.theme.is_empty() {
            app.theme = "dark".to_string();
        }
        app.tables = collect_tables(&store).await.into_iter().collect();
    }
    app
}

/// Read the saved rows of every data screen. A missing table gives an empty
/// list; it never stops the other screens.
pub async fn collect_tables(store: &Store) -> TableRows {
    let mut out: TableRows = Vec::new();
    let queries: &[(&str, &str)] = &[
        ("agents", "select name, case when enabled then 'on' else 'off' end, coalesce(model,''), description from agent_profiles order by name"),
        ("manager", "select substr(id,1,8), name, case when enabled then 'on' else 'off' end, coalesce(model,''), coalesce(provider_id,''), case when builtin then 'builtin' else 'custom' end from agent_profiles order by name"),
        ("connectors", "select name, connector_id, status, case when enabled then 'on' else 'off' end, coalesce(last_error,'') from connector_accounts order by name"),
        ("connector_audit", "select connector_id, action, case when ok then 'ok' else 'failed' end, coalesce(detail,''), created_at from connector_audit order by created_at desc limit 50"),
        ("email", "select \"to\", subject, status, coalesce(error,''), created_at from email_drafts order by created_at desc limit 100"),
        ("profiles", "select name, kind, browser, updated_at from operator_profiles order by updated_at desc"),
        ("op_tasks", "select substr(id,1,8), name, status, current_step, retries, coalesce(error,'') from operator_tasks order by created_at desc limit 50"),
        ("op_notifications", "select kind, title, level, case when read then 'read' else 'unread' end, created_at from operator_notifications order by created_at desc limit 50"),
        ("op_macros", "select name, description, updated_at from operator_macros order by name"),
        ("op_recordings", "select name, status, coalesce(workflow_id,''), updated_at from operator_recordings order by updated_at desc limit 50"),
        ("op_transfers", "select direction, source, destination, status, created_at from operator_transfers order by created_at desc limit 50"),
        ("schedule_tasks", "select substr(id,1,8), name, kind, schedule, case when enabled then 'on' else 'off' end, case when paused then 'paused' else '' end, coalesce(next_run,''), coalesce(last_run,''), coalesce(last_status,'') from schedule_tasks order by name"),
        ("scheduled_jobs", "select substr(id,1,8), name, kind, schedule, case when enabled then 'on' else 'off' end, coalesce(next_run,''), coalesce(last_result,'') from scheduled_jobs order by name"),
        ("schedule_runs", "select substr(task_id,1,8), status, attempt, started_at from schedule_runs order by started_at desc limit 50"),
        ("coding", "select substr(id,1,8), kind, name, status, progress, created_at from tasks where kind like '%cod%' order by created_at desc limit 100"),
        ("images", "select substr(id,1,8), prompt, provider, model, aspect_ratio, status, created_at from image_generations order by created_at desc limit 50"),
        ("workflows", "select substr(id,1,8), name, description, case when enabled then 'on' else 'off' end, coalesce(trigger,''), updated_at from workflows order by updated_at desc"),
        ("workflow_runs", "select substr(workflow_id,1,8), status, coalesce(trigger,''), started_at from workflow_runs order by started_at desc limit 50"),
        ("tasks", "select substr(id,1,8), kind, name, status, progress, created_at from tasks order by created_at desc limit 100"),
        ("skills", "select substr(id,1,8), name, category, case when enabled then 'on' else 'off' end, case when builtin then 'builtin' else 'custom' end, version, description from skills order by name"),
    ];
    for (key, sql) in queries {
        out.push((
            (*key).to_string(),
            store.query_text(sql).await.unwrap_or_default(),
        ));
    }

    // MCP servers live in the `mcp_servers` setting as a JSON list.
    let mut mcp = Vec::new();
    if let Ok(Some(raw)) = store.get_setting("mcp_servers").await {
        if let Ok(list) = serde_json::from_str::<Vec<serde_json::Value>>(&raw) {
            for s in list {
                let text = |k: &str| s.get(k).and_then(|v| v.as_str()).unwrap_or("").to_string();
                let on = if s.get("enabled").and_then(|v| v.as_bool()).unwrap_or(true) {
                    "on"
                } else {
                    "off"
                };
                let url = text("url");
                let target = if url.is_empty() { text("command") } else { url };
                let status = s
                    .get("last_status")
                    .and_then(|v| v.as_str())
                    .filter(|v| !v.is_empty())
                    .unwrap_or("unknown")
                    .to_string();
                mcp.push(vec![
                    text("name"),
                    text("transport"),
                    on.to_string(),
                    target,
                    status,
                ]);
            }
        }
    }
    out.push(("mcp".to_string(), mcp));

    // Icon overrides: entity -> icon key.
    let mut icons = Vec::new();
    if let Ok(Some(raw)) = store.get_setting("icon_overrides").await {
        if let Ok(map) = serde_json::from_str::<BTreeMap<String, String>>(&raw) {
            for (entity, icon) in map {
                icons.push(vec![entity, icon]);
            }
        }
    }
    out.push(("icons".to_string(), icons));

    // Voice settings: show safe fields only, never a key or token.
    let mut voice = Vec::new();
    if let Ok(Some(raw)) = store.get_setting("voice_config").await {
        if let Ok(cfg) = serde_json::from_str::<serde_json::Value>(&raw) {
            for key in [
                "provider",
                "enabled",
                "voice_name",
                "voice_id",
                "model_id",
                "stt_model",
            ] {
                if let Some(v) = cfg.get(key) {
                    let text = match v {
                        serde_json::Value::String(s) => s.clone(),
                        other => other.to_string(),
                    };
                    voice.push(vec![key.to_string(), text]);
                }
            }
            let has_key = cfg
                .as_object()
                .map(|o| {
                    o.iter().any(|(k, v)| {
                        k.to_ascii_lowercase().contains("key")
                            && v.as_str().map(|s| !s.is_empty()).unwrap_or(false)
                    })
                })
                .unwrap_or(false);
            voice.push(vec![
                "api key".to_string(),
                if has_key { "set" } else { "not set" }.to_string(),
            ]);
        }
    }
    out.push(("voice".to_string(), voice));

    // Computer permissions: flags and counts only.
    let mut perms = Vec::new();
    if let Ok(Some(raw)) = store.get_setting("computer_permissions").await {
        if let Ok(cfg) = serde_json::from_str::<serde_json::Value>(&raw) {
            for key in ["enabled", "allow_screenshots"] {
                if let Some(v) = cfg.get(key) {
                    perms.push(vec![key.to_string(), v.to_string()]);
                }
            }
            for key in ["apps", "folders", "urls"] {
                if let Some(v) = cfg.get(key).and_then(|v| v.as_array()) {
                    perms.push(vec![key.to_string(), format!("{} saved", v.len())]);
                }
            }
        }
    }
    out.push(("computer_permissions".to_string(), perms));

    // Custom themes from the `custom_themes` setting.
    let mut custom = Vec::new();
    if let Ok(Some(raw)) = store.get_setting("custom_themes").await {
        if let Ok(list) = serde_json::from_str::<Vec<serde_json::Value>>(&raw) {
            for t in list {
                let id = t.get("id").and_then(|v| v.as_str()).unwrap_or("");
                let name = t.get("name").and_then(|v| v.as_str()).unwrap_or("");
                custom.push(vec![id.to_string(), name.to_string()]);
            }
        }
    }
    out.push(("custom_themes".to_string(), custom));

    // Row counts for the setup screen.
    let counts = store.counts().await.unwrap_or((0, 0, 0));
    out.push((
        "counts".to_string(),
        vec![
            vec!["conversations".to_string(), counts.0.to_string()],
            vec!["messages".to_string(), counts.1.to_string()],
            vec!["providers".to_string(), counts.2.to_string()],
        ],
    ));

    out
}

/// Build a provider client from the database, like the CLI does.
pub async fn build_client(db_path: &Path) -> Result<Client, String> {
    let store = Store::open(db_path).await.map_err(|e| e.to_string())?;
    let row = store.default_provider().await.map_err(|e| e.to_string())?;
    let cfg = from_row(&row);
    let key = std::env::var("LOOP_API_KEY").unwrap_or_default();
    Client::new(cfg, key).map_err(|e| e.to_string())
}

fn from_row(row: &ProviderRow) -> ProviderConfig {
    ProviderConfig {
        id: row.id.clone(),
        name: row.name.clone(),
        kind: row.kind.clone(),
        base_url: row.base_url.clone(),
        api_format: loop_providers::ApiFormat::parse(&row.api_format),
        auth_method: row.auth_method.clone(),
        auth_header: row.auth_header.clone(),
        default_model: if row.default_model.is_empty() {
            row.fallback_model.clone()
        } else {
            row.default_model.clone()
        },
        headers: row.headers.clone(),
        timeout_s: row.timeout_s.clamp(5, 600) as u64,
        temperature: row.temperature as f32,
        max_tokens: row.max_tokens.clamp(1, 200_000) as u32,
        is_local: row.is_local,
    }
}

pub fn run(app: App) -> eframe::Result<()> {
    let options = eframe::NativeOptions::default();
    eframe::run_native("LOOP", options, Box::new(|_cc| Ok(Box::new(app))))
}
