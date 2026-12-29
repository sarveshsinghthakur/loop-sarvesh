use loop_agent::Chat;
use loop_core::LoopPaths;
use loop_gui::Update;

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
        let (prompt_tx, prompt_rx) = std::sync::mpsc::channel::<String>();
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
                while let Ok(prompt) = prompt_rx.recv() {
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
            });
        });
        app.model = model;
        app.attach_bridge(prompt_tx, update_rx);
    } else {
        app.status = "No model is connected. Use `loop-rs chat` to talk to one.".to_string();
    }

    loop_gui::run(app)
}
