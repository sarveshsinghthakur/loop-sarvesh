//! The LOOP desktop GUI in egui/eframe.

use eframe::egui;
use loop_core::Provider;
use loop_storage::Store;
use std::path::PathBuf;

#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub enum Tab {
    #[default]
    Chat,
    History,
    Models,
    Settings,
}

#[derive(Default)]
pub struct App {
    pub tab: Tab,
    pub sessions: Vec<String>,
    pub conversations: Vec<(String, String)>, // (id, title)
    pub providers: Vec<Provider>,
    pub selected: usize,
    pub lines: Vec<(String, String)>,
    pub input: String,
    pub model: String,
    pub status: String,
    pub db_path: Option<PathBuf>,
}

impl eframe::App for App {
    fn ui(&mut self, ui: &mut egui::Ui, _frame: &mut eframe::Frame) {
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
                if response.lost_focus()
                    && ui.input(|i| i.key_pressed(egui::Key::Enter))
                    && !self.input.trim().is_empty()
                {
                    self.lines
                        .push(("you".to_string(), self.input.clone()));
                    self.input.clear();
                }
                ui.label(&self.status);
            });
        });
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

pub fn run(app: App) -> eframe::Result<()> {
    let options = eframe::NativeOptions::default();
    eframe::run_native("LOOP", options, Box::new(|_cc| Ok(Box::new(app))))
}
