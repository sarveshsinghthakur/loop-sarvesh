use loop_agent::Chat;
use loop_core::LoopPaths;
use loop_gui::{Command, Update};

#[tokio::main]
async fn main() -> eframe::Result<()> {
    let paths = LoopPaths::discover();
    let db_path = paths.database();
    let mut app = loop_gui::load(db_path.clone()).await;

    // Try to connect a model. If it fails, the window still opens.
    if let Ok(client) = loop_gui::build_client(&db_path).await {
        let model = client.config().model_or(None);
        let model = if model.is_empty() {
            app.model.clone()
        } else {
            model
        };
        let mut chat = Chat::new(
            client,
            if model.is_empty() {
                None
            } else {
                Some(model.clone())
            },
            "You are LOOP, a careful coding assistant. Answer briefly.",
        );
        let (command_tx, command_rx) = std::sync::mpsc::channel::<Command>();
        let (update_tx, update_rx) = std::sync::mpsc::channel::<Update>();
        std::thread::spawn(move || {
            let runtime = match tokio::runtime::Builder::new_current_thread()
                .enable_all()
                .build()
            {
                Ok(runtime) => runtime,
                Err(e) => {
                    let _ = update_tx.send(Update::Failed(e.to_string()));
                    return;
                }
            };
            runtime.block_on(async move {
                while let Ok(cmd) = command_rx.recv() {
                    match cmd {
                        Command::Prompt(prompt) => {
                            let answer = chat
                                .send(&prompt, |token| {
                                    let _ = update_tx.send(Update::Token(token.to_string()));
                                })
                                .await;
                            match answer {
                                Ok(_) => {
                                    let _ = update_tx.send(Update::Done);
                                }
                                Err(e) => {
                                    let _ = update_tx.send(Update::Failed(e.to_string()));
                                }
                            }
                        }
                        Command::SetModel(name) => {
                            chat.set_model(&name);
                            let _ = update_tx.send(Update::Note(format!("model  {name}")));
                        }
                        Command::ClearHistory => {
                            chat.clear_history();
                            let _ = update_tx.send(Update::Note("history cleared".to_string()));
                        }
                    }
                }
            });
        });
        app.model = model;
        app.attach_bridge(command_tx, update_rx);
    } else {
        app.status = "No model is connected. Use `loop-rs chat` to talk to one.".to_string();
    }

    loop_gui::run(app)
}