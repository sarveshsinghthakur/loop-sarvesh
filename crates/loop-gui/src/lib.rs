//! The LOOP desktop GUI in egui/eframe.

use eframe::egui;
use loop_providers::{Client, ProviderConfig};
use loop_storage::{ProviderRow, Store};
use loop_tui::commands;
use std::path::{Path, PathBuf};
use std::sync::mpsc::{Receiver, Sender};

#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub enum Tab {
    #[default]
    Chat,
    History,
    Models,
    Settings,
    Security,
}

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
}

impl eframe::App for App {
    fn ui(&mut self, ui: &mut egui::Ui, _frame: &mut eframe::Frame) {
        self.drain_updates();
        self.drain_messages();
        self.drain_settings();
        self.drain_scan();
        self.drain_rename();
        self.drain_delete();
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
                ui.separator();
                for (label, tab) in [
                    ("Chat", Tab::Chat),
                    ("History", Tab::History),
                    ("Models", Tab::Models),
                    ("Settings", Tab::Settings),
                    ("Security", Tab::Security),
                ] {
                    if ui.selectable_label(self.tab == tab, label).clicked() {
                        self.tab = tab;
                    }
                }
            });
        });

        if self.compact {
            self.draw_chat(ui);
            return;
        }
        match self.tab {
            Tab::Chat => self.draw_chat(ui),
            Tab::History => self.draw_history(ui),
            Tab::Models => self.draw_models(ui),
            Tab::Settings => self.draw_settings(ui),
            Tab::Security => self.draw_security(ui),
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
            "scan" | "run" | "export" => {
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
            if ui.button("Scan").clicked()
                && !self.scan_path.trim().is_empty()
                && self.scan_rx.is_none()
            {
                let path = self.scan_path.trim().to_string();
                let (tx, rx) = std::sync::mpsc::channel();
                self.scan_rx = Some(rx);
                self.scan_result = "Scanning...".to_string();
                std::thread::spawn(move || {
                    let res = (|| -> String {
                        let report =
                            match loop_security::scan_file_auto(std::path::Path::new(&path)) {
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
                                out.push_str(&format!(
                                    "  [{:<8}] {}\n",
                                    f.severity.as_str(),
                                    f.title
                                ));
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
            ui.separator();
            egui::ScrollArea::vertical().show(ui, |ui| {
                ui.label(&self.scan_result);
            });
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
    }
    app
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
