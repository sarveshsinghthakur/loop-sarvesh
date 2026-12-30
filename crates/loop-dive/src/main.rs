use loop_agent::Chat;
use loop_core::LoopPaths;
use loop_gui::{Command, Update};

#[tokio::main]
async fn main() -> eframe::Result<()> {
    let paths = LoopPaths::discover();
    let db_path = paths.database();
    let mut app = loop_gui::load(db_path.clone()).await;
    app.compact = true;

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
        let db_for_worker = db_path.clone();
        let model_for_worker = model.clone();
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
                let store = loop_storage::Store::open_rw(&db_for_worker).await.ok();
                let mut conversation_id: Option<String> = None;
                while let Ok(cmd) = command_rx.recv() {
                    match cmd {
                        Command::Prompt(prompt) => {
                            if let (Some(store), None) = (&store, conversation_id.as_ref()) {
                                if let Ok(id) = store
                                    .create_conversation(
                                        "Loop-Dive",
                                        "assistant",
                                        &model_for_worker,
                                        None,
                                    )
                                    .await
                                {
                                    conversation_id = Some(id);
                                }
                            }
                            if let (Some(store), Some(id)) = (&store, conversation_id.as_deref()) {
                                let _ = store
                                    .append_message(
                                        id,
                                        loop_core::Role::User,
                                        &prompt,
                                        Some(&model_for_worker),
                                    )
                                    .await;
                            }
                            let answer = chat
                                .send(&prompt, |token| {
                                    let _ = update_tx.send(Update::Token(token.to_string()));
                                })
                                .await;
                            match answer {
                                Ok(text) => {
                                    if let (Some(store), Some(id)) =
                                        (&store, conversation_id.as_deref())
                                    {
                                        let _ = store
                                            .append_message(
                                                id,
                                                loop_core::Role::Assistant,
                                                &text,
                                                Some(&model_for_worker),
                                            )
                                            .await;
                                    }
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
                            conversation_id = None;
                            let _ = update_tx.send(Update::Note("history cleared".to_string()));
                        }
                        Command::ResumeConversation(id) => {
                            chat.clear_history();
                            if let Some(store) = &store {
                                if let Ok(msgs) = store.list_messages(&id).await {
                                    for m in &msgs {
                                        chat.seed(m.role, m.content.clone());
                                    }
                                }
                            }
                            conversation_id = Some(id);
                            let _ = update_tx.send(Update::Note("resumed".to_string()));
                        }
                    }
                }
            });
        });
        app.model = model;
        app.attach_bridge(command_tx, update_rx);
    } else {
        app.status = "No model is connected.".to_string();
    }

    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_inner_size([420.0, 520.0])
            .with_always_on_top()
            .with_title("Loop-Dive"),
        ..Default::default()
    };
    eframe::run_native("Loop-Dive", options, Box::new(|_cc| Ok(Box::new(app))))
}
