//! The LOOP desktop GUI in egui/eframe.

use eframe::egui;
use loop_providers::{Client, ProviderConfig};
use loop_storage::{ProviderRow, Store};
use std::path::{Path, PathBuf};
use std::sync::mpsc::{Receiver, Sender};

#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub enum Tab {
    #[default]
    Chat,
    History,
    Models,
    Settings,
}

#[derive(Clone, Debug)]
pub enum Update {
    Token(String),
    Done,
    Failed(String),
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
    pub db_path: Option<PathBuf>,
    pub connected: bool,
    pub sending: bool,
    pub answer: String,
    pub prompt_tx: Option<Sender<String>>,
    pub update_rx: Option<Receiver<Update>>,
}

impl eframe::App for App {
    fn ui(&mut self, ui: &mut egui::Ui, _frame: &mut eframe::Frame) {
        self.drain_updates();

        egui::Panel::top("header").show(ui, |ui| {
            ui.horizontal(|ui| {
                ui.heading("LOOP");
                ui.label(format!("model: {}", self.model));
                ui.separator();
                for (label, tab) in [
                    ("Chat", Tab::Chat),
                    ("History", Tab::History),
                    ("Models", Tab::Models),
                    ("Settings", Tab::Settings),
                ] {
                    if ui.selectable_label(self.tab == tab, label).clicked() {
                        self.tab = tab;
                    }
                }
            });
        });

        match self.tab {
            Tab::Chat => self.draw_chat(ui),
            Tab::History => self.draw_history(ui),
            Tab::Models => self.draw_models(ui),
            Tab::Settings => self.draw_settings(ui),
        }
    }
}

impl App {
    fn draw_chat(&mut self, ui: &mut egui::Ui) {
        egui::Panel::left("sessions").show(ui, |ui| {
            ui.heading("Sessions");
            for (i, title) in self.sessions.iter().enumerate() {
                if ui.selectable_label(i == self.selected, title).clicked() {
                    self.selected = i;
                }
            }
        });

        egui::CentralPanel::default_margins().show(ui, |ui| {
            egui::ScrollArea::vertical().show(ui, |ui| {
                for (who, text) in &self.lines {
                    ui.label(format!("{who}> {text}"));
                }
            });
        });

        egui::Panel::bottom("input").show(ui, |ui| {
            ui.horizontal(|ui| {
                let response = ui.text_edit_singleline(&mut self.input);
                let enter = response.lost_focus() && ui.input(|i| i.key_pressed(egui::Key::Enter));
                if enter && !self.input.trim().is_empty() {
                    self.submit();
                }
                ui.label(&self.status);
            });
        });
    }

    fn submit(&mut self) {
        let text = self.input.trim().to_string();
        if text.is_empty() || self.sending {
            return;
        }
        let Some(tx) = &self.prompt_tx else {
            self.status = "No model is connected. Use `loop-rs chat` to talk to one.".to_string();
            return;
        };
        if tx.send(text.clone()).is_err() {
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

    fn drain_updates(&mut self) {
        // Collect first to avoid borrow issues.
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
        }
    }

    fn draw_history(&mut self, ui: &mut egui::Ui) {
        egui::CentralPanel::default_margins().show(ui, |ui| {
            ui.heading("History");
            for (id, title) in &self.conversations {
                ui.label(format!("{id}  {title}"));
            }
            if self.conversations.is_empty() {
                ui.label("No conversations.");
            }
        });
    }

    fn draw_models(&mut self, ui: &mut egui::Ui) {
        egui::CentralPanel::default_margins().show(ui, |ui| {
            ui.heading("Models");
            for p in &self.providers {
                ui.label(format!(
                    "{}  {}  {}  {}",
                    if p.enabled { "on" } else { "off" },
                    p.name,
                    p.kind,
                    p.default_model.clone().unwrap_or_else(|| "-".to_string())
                ));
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
            ui.label(&self.status);
        });
    }

    pub fn attach_bridge(&mut self, prompts: Sender<String>, updates: Receiver<Update>) {
        self.prompt_tx = Some(prompts);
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
