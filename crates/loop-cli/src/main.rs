//! `loop-rs` — Rust CLI for LOOP.
//!
//! Commands:
//!   loop-rs doctor
//!   loop-rs history --limit 10
//!   loop-rs models
//!   loop-rs chat "explain this file"
//!   loop-rs agent run "fix the failing test"
//!   loop-rs tool list
//!   loop-rs tool run cargo -- test --workspace
//!   loop-rs download https://example.com/
//!   loop-rs security scan-url https://example.com/
//!   loop-rs commands

use anyhow::{bail, Context, Result};
use clap::{Parser, Subcommand};
use loop_agent::{Chat, Config as AgentConfig, Engine};
use loop_core::{LoopPaths, Role};
use loop_providers::{Client, ProviderConfig};
use loop_storage::{ProviderRow, Store};
use loop_tui::commands;
use std::io::{stdout, Write};
use std::path::{Path, PathBuf};
use tracing_subscriber::EnvFilter;

mod computer;
mod image;
mod mcp;
mod plan;
mod schedule;
mod team;
mod vault;
mod voice;

#[derive(Parser, Debug)]
#[command(name = "loop-rs", version, about = "LOOP — native Rust CLI")]
struct Cli {
    /// Use another database file.
    #[arg(long, global = true)]
    db: Option<PathBuf>,

    #[command(subcommand)]
    command: Option<Command>,
}

#[derive(Subcommand, Debug)]
enum Command {
    /// Check acceptance criteria against real files.
    Verify {
        /// A JSON list of criteria.
        criteria: PathBuf,
        /// Workspace root. Defaults to the current folder.
        #[arg(long)]
        root: Option<PathBuf>,
        /// A name for the report.
        #[arg(long)]
        task: Option<String>,
        /// Print the report as JSON.
        #[arg(long)]
        json: bool,
        /// Run every `command` criterion without a question. Use with care.
        #[arg(long)]
        yes: bool,
    },
    /// Open the chat screen in the terminal.
    Ui,
    /// List the slash commands of the chat screen.
    Commands {
        /// Show only the commands that match this text.
        query: Vec<String>,
    },
    /// Show version, data folder and database state.
    Doctor,
    /// List recent conversations.
    History {
        #[arg(long, default_value_t = 10)]
        limit: i64,
    },
    /// List configured AI providers.
    Models,
    /// Show one provider without its secret.
    Provider {
        /// Provider id. Defaults to the first enabled provider.
        id: Option<String>,
    },
    /// Chat with a provider. Streams the answer to the terminal.
    Chat {
        /// The message. Leave it out to type messages one by one.
        prompt: Vec<String>,
        #[arg(long)]
        provider: Option<String>,
        #[arg(long)]
        model: Option<String>,
        /// Continue an existing conversation and save to it.
        #[arg(long)]
        conversation: Option<String>,
        /// Save the chat in the database.
        #[arg(long)]
        save: bool,
        #[arg(long)]
        api_key: Option<String>,
        /// Use this URL instead of a saved provider.
        #[arg(long)]
        base_url: Option<String>,
        #[arg(long, default_value = "openai")]
        kind: String,
    },
    /// Run a task and re-check it until the judge says DONE.
    Agent {
        #[command(subcommand)]
        action: AgentAction,
    },
    /// Download a file from a link into quarantine and show its hash.
    Download {
        url: String,
        /// Where to put the file. Defaults to the data folder's quarantine.
        #[arg(long)]
        dir: Option<PathBuf>,
        /// Allow private and local addresses. Off by default.
        #[arg(long)]
        allow_private: bool,
        /// Largest file to accept, in megabytes.
        #[arg(long, default_value_t = 512)]
        max_mb: u64,
    },
    /// Check a file or a link and report what it really is.
    Security {
        #[command(subcommand)]
        action: SecurityAction,
    },
    /// Use the file and shell tools by hand.
    Tool {
        /// Workspace root. Defaults to the current folder.
        #[arg(long, global = true)]
        root: Option<PathBuf>,
        /// Approve sensitive tools without a question. Use with care.
        #[arg(long, global = true)]
        yes: bool,
        #[command(subcommand)]
        action: ToolAction,
    },
}

#[derive(Subcommand, Debug)]
enum SecurityAction {
    /// Check one file on disk.
    ScanFile {
        path: PathBuf,
        /// Print the full report as JSON.
        #[arg(long)]
        json: bool,
    },
    /// Download a link into quarantine, then check the file.
    ScanUrl {
        url: String,
        /// Where to put the file. Defaults to the data folder's quarantine.
        #[arg(long)]
        dir: Option<PathBuf>,
        /// Allow private and local addresses. Off by default.
        #[arg(long)]
        allow_private: bool,
        /// Largest file to accept, in megabytes.
        #[arg(long, default_value_t = 512)]
        max_mb: u64,
        /// Print the full report as JSON.
        #[arg(long)]
        json: bool,
    },
    /// Move a file that needs attention into quarantine and record it.
    Remediate {
        path: PathBuf,
        /// Quarantine folder. Defaults to the data folder's quarantine.
        #[arg(long)]
        dir: Option<PathBuf>,
        /// Move the file even when the scan found nothing.
        #[arg(long)]
        force: bool,
    },
    /// List the files in the quarantine manifest.
    Quarantine {
        /// Quarantine folder. Defaults to the data folder's quarantine.
        #[arg(long)]
        dir: Option<PathBuf>,
    },
    /// Show which checks and engines can run.
    Status,
}

#[derive(Subcommand, Debug)]
enum ToolAction {
    /// List every tool, its risk and its input fields.
    List,
    /// Read a file.
    Read {
        path: String,
        #[arg(long, default_value_t = 65536)]
        max_bytes: u64,
    },
    /// Create or replace a file. `--content -` reads standard input.
    Write {
        path: String,
        #[arg(long)]
        content: String,
    },
    /// Replace one exact piece of text.
    Edit {
        path: String,
        #[arg(long)]
        old: String,
        #[arg(long)]
        new: String,
    },
    /// List a folder. Defaults to the workspace root.
    Ls {
        #[arg(default_value = ".")]
        path: String,
    },
    /// Make a folder.
    Mkdir { path: String },
    /// Copy a file or folder.
    Copy {
        from: String,
        to: String,
        #[arg(long)]
        overwrite: bool,
    },
    /// Move or rename.
    Move { from: String, to: String },
    /// Delete a file or folder.
    Rm { path: String },
    /// Search text files.
    Search {
        pattern: String,
        #[arg(default_value = ".")]
        path: String,
    },
    /// Run one program with arguments, for example `tool run cargo -- test`.
    Run {
        program: String,
        #[arg(last = true)]
        args: Vec<String>,
        #[arg(long)]
        cwd: Option<String>,
        #[arg(long, default_value_t = 120)]
        timeout: u64,
    },
}

#[derive(Subcommand, Debug)]
enum AgentAction {
    /// Run the work loop for one task.
    Run {
        task: Vec<String>,
        /// Maximum worker turns.
        #[arg(long, default_value_t = 4)]
        rounds: u32,
        /// Folder the worker may change. Defaults to the current folder.
        #[arg(long)]
        root: Option<PathBuf>,
        /// Approve sensitive tools without a question. Use with care.
        #[arg(long)]
        yes: bool,
        /// Do not give the worker any tools.
        #[arg(long)]
        no_tools: bool,
        #[arg(long)]
        provider: Option<String>,
        #[arg(long)]
        model: Option<String>,
        #[arg(long)]
        api_key: Option<String>,
        #[arg(long)]
        base_url: Option<String>,
        #[arg(long, default_value = "openai")]
        kind: String,
    },
}

#[tokio::main]
async fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(EnvFilter::from_default_env())
        .with_target(false)
        .without_time()
        .init();

    let cli = Cli::parse();
    let paths = LoopPaths::discover();
    let db_path = cli.db.unwrap_or_else(|| paths.database());

    match cli.command.unwrap_or(Command::Doctor) {
        Command::Verify {
            criteria,
            root,
            task,
            json,
            yes,
        } => verify(&criteria, root, task, json, yes)?,
        Command::Ui => ui(&db_path).await?,
        Command::Commands { query } => list_commands(&query.join(" ")),
        Command::Doctor => doctor(&paths, &db_path).await?,
        Command::History { limit } => history(&db_path, limit).await?,
        Command::Models => models(&db_path).await?,
        Command::Provider { id } => provider(&db_path, id.as_deref()).await?,
        Command::Chat {
            prompt,
            provider,
            model,
            conversation,
            save,
            api_key,
            base_url,
            kind,
        } => {
            chat(
                &db_path,
                ChatOptions {
                    prompt: prompt.join(" "),
                    provider,
                    model,
                    conversation,
                    save,
                    api_key,
                    base_url,
                    kind,
                },
            )
            .await?;
        }
        Command::Download {
            url,
            dir,
            allow_private,
            max_mb,
        } => {
            let dir = dir.unwrap_or_else(|| quarantine_dir(&paths));
            download(&url, &dir, allow_private, max_mb).await?
        }
        Command::Security { action } => security(action, &paths).await?,
        Command::Tool { root, yes, action } => tool(root, yes, action).await?,
        Command::Agent { action } => match action {
            AgentAction::Run {
                task,
                rounds,
                root,
                yes,
                no_tools,
                provider,
                model,
                api_key,
                base_url,
                kind,
            } => {
                agent_run(
                    &db_path,
                    AgentOptions {
                        task: task.join(" "),
                        rounds,
                        root,
                        yes,
                        no_tools,
                        provider,
                        model,
                        api_key,
                        base_url,
                        kind,
                    },
                )
                .await?;
            }
        },
    }
    Ok(())
}

async fn doctor(paths: &LoopPaths, db_path: &std::path::Path) -> Result<()> {
    println!("loop-rs {}", env!("CARGO_PKG_VERSION"));
    println!("data folder   {}", paths.display_root());
    println!("database      {}", db_path.display());
    let store = Store::open(db_path)
        .await
        .with_context(|| format!("open {}", db_path.display()))?;
    store.ping().await?;
    let (conversations, messages, providers) = store.counts().await?;
    println!("status        ok");
    println!("conversations {conversations}");
    println!("messages      {messages}");
    println!("providers     {providers}");
    Ok(())
}

async fn history(db_path: &std::path::Path, limit: i64) -> Result<()> {
    let store = Store::open(db_path).await?;
    let chats = store.list_conversations(limit).await?;
    if chats.is_empty() {
        println!("No conversations yet.");
        return Ok(());
    }
    for chat in chats {
        let title = chat.title.unwrap_or_else(|| "(untitled)".into());
        let when = chat.updated_at.unwrap_or_default();
        let agent = chat.agent.unwrap_or_else(|| "-".into());
        println!("{:<32}  {:<10}  {:<20}  {}", chat.id, agent, when, title);
    }
    Ok(())
}

async fn models(db_path: &std::path::Path) -> Result<()> {
    let store = Store::open(db_path).await?;
    let providers = store.list_providers().await?;
    if providers.is_empty() {
        println!("No providers configured. Add one with `loop` (Python app).");
        return Ok(());
    }
    for p in providers {
        let state = if p.enabled { "on " } else { "off" };
        let model = p.default_model.unwrap_or_else(|| "-".into());
        println!("{state}  {:<24}  {:<14}  {}", p.name, p.kind, model);
    }
    Ok(())
}

async fn provider(db_path: &std::path::Path, id: Option<&str>) -> Result<()> {
    let store = Store::open(db_path).await?;
    let row = match id {
        Some(id) => store.get_provider(id).await?,
        None => store.default_provider().await?,
    };
    let cfg = from_row(&row);
    println!("id         {}", cfg.id);
    println!("name       {}", cfg.name);
    println!("kind       {}", cfg.kind);
    println!("format     {}", cfg.api_format.as_str());
    println!("base_url   {}", cfg.base_url);
    println!("auth       {}", cfg.auth_method);
    println!("model      {}", cfg.default_model);
    println!("timeout    {} s", cfg.timeout_s);
    println!("max_tokens {}", cfg.max_tokens);
    println!("key set    {}", std::env::var("LOOP_API_KEY").is_ok());
    Ok(())
}

struct ChatOptions {
    prompt: String,
    provider: Option<String>,
    model: Option<String>,
    conversation: Option<String>,
    save: bool,
    api_key: Option<String>,
    base_url: Option<String>,
    kind: String,
}

async fn chat(db_path: &Path, options: ChatOptions) -> Result<()> {
    let store = if options.save || options.conversation.is_some() {
        Some(Store::open_rw(db_path).await?)
    } else {
        None
    };
    let client = build_client(
        db_path,
        options.provider.as_deref(),
        options.base_url.as_deref(),
        &options.kind,
        options.api_key.as_deref(),
        options.model.as_deref(),
    )
    .await?;
    let model = client.config().model_or(options.model.as_deref());
    if model.is_empty() {
        bail!("no model: set default_model on the provider or pass --model");
    }

    let mut chat = Chat::new(
        client,
        Some(model.clone()),
        "You are LOOP, a careful coding assistant. Answer briefly.",
    );

    let mut conversation_id = options.conversation;
    if let Some(store) = &store {
        if conversation_id.is_none() {
            let id = store
                .create_conversation("Rust chat", "assistant", &model, None)
                .await?;
            conversation_id = Some(id);
        }
    }

    if !options.prompt.trim().is_empty() {
        let prompt = options.prompt;
        if let Some(store) = &store {
            if let Some(id) = &conversation_id {
                store
                    .append_message(id, Role::User, &prompt, Some(&model))
                    .await?;
            }
        }
        let answer = stream_reply(&mut chat, &prompt).await?;
        if let Some(store) = &store {
            if let Some(id) = &conversation_id {
                store
                    .append_message(id, Role::Assistant, &answer, Some(&model))
                    .await?;
            }
        }
    } else {
        repl(&mut chat, store.as_ref(), conversation_id, &model).await?;
        return Ok(());
    }

    if let Some(id) = conversation_id {
        if store.is_some() {
            println!("\n(saved to conversation {id})");
        }
    }
    Ok(())
}

async fn repl(
    chat: &mut Chat,
    store: Option<&Store>,
    mut conversation_id: Option<String>,
    model: &str,
) -> Result<()> {
    println!("Type a message. Type /help for commands, /exit to stop.");
    let mut transcript: Vec<(String, String)> = Vec::new();
    let mut model = model.to_string();
    let mut pending_attach: Option<String> = None;
    loop {
        print!("\nyou> ");
        stdout().flush()?;
        // One line at a time, with no read-ahead, so a tool approval can read
        // the next line from the same terminal.
        let Some(line) = read_line().await else {
            break;
        };
        let line = line.trim().to_string();
        if line.is_empty() {
            continue;
        }
        if line.starts_with('/') {
            let state = slash(
                chat,
                store,
                &mut conversation_id,
                &mut model,
                &mut transcript,
                &mut pending_attach,
                &line,
            )
            .await?;
            if state == Slash::Quit {
                break;
            }
            continue;
        }
        let prompt = if let Some(att) = pending_attach.take() {
            format!("[Attached file]\n{}\n\n{}", att, line)
        } else {
            line.clone()
        };
        if let (Some(store), Some(id)) = (store, conversation_id.as_deref()) {
            store
                .append_message(id, Role::User, &prompt, Some(&model))
                .await?;
        }
        match stream_reply(chat, &prompt).await {
            Ok(answer) => {
                if let (Some(store), Some(id)) = (store, conversation_id.as_deref()) {
                    store
                        .append_message(id, Role::Assistant, &answer, Some(&model))
                        .await?;
                }
                transcript.push((line.clone(), answer));
            }
            Err(e) => println!("\nerror: {e}"),
        }
    }
    if let (Some(_), Some(id)) = (store, conversation_id.as_deref()) {
        println!("\n(saved to conversation {id})");
    }
    Ok(())
}

/// Read one line from the terminal without buffering the lines after it.
async fn read_line() -> Option<String> {
    tokio::task::spawn_blocking(|| {
        use std::io::BufRead;
        let mut line = String::new();
        match std::io::stdin().lock().read_line(&mut line) {
            Ok(0) | Err(_) => None,
            Ok(_) => Some(line),
        }
    })
    .await
    .ok()
    .flatten()
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Slash {
    Keep,
    Quit,
}

/// Run one slash command from the chat screen.
async fn slash(
    chat: &mut Chat,
    store: Option<&Store>,
    conversation_id: &mut Option<String>,
    model: &mut String,
    transcript: &mut Vec<(String, String)>,
    pending_attach: &mut Option<String>,
    line: &str,
) -> Result<Slash> {
    use commands::State;
    let Some((command, args)) = commands::parse(line) else {
        let head = line.split_whitespace().next().unwrap_or(line);
        println!("Unknown command {head}. Type /help for the list.");
        return Ok(Slash::Keep);
    };
    if command.state == State::NotPorted {
        println!(
            "/{} is not ported to the Rust CLI yet. It works in the Python app.",
            command.name
        );
        return Ok(Slash::Keep);
    }

    match command.name {
        "help" => print_help(),
        "model" => {
            if args.is_empty() {
                let shown = chat.model().unwrap_or(model.as_str());
                println!("model    {shown}");
                println!("use /model <name> to change it");
            } else {
                chat.set_model(&args);
                println!("model    {args}");
                *model = args;
            }
        }
        "new" => {
            chat.clear_history();
            transcript.clear();
            *conversation_id = match store {
                Some(store) => {
                    let id = store
                        .create_conversation("Rust chat", "assistant", model, None)
                        .await?;
                    println!("A new session starts. Conversation {id}.");
                    Some(id)
                }
                None => {
                    println!("A new session starts. Nothing is saved (no --save).");
                    None
                }
            };
        }
        "clear" => {
            // The screen only. The model still remembers the turns.
            println!("\n\n\n\n\n\n\n\n");
            println!("The screen is clear. The model still has the turns; /new drops them.");
        }
        "history" => history_command(chat, store, conversation_id, &args).await?,
        "status" => status_command(chat, model),
        "scan" => {
            if args.is_empty() {
                println!("Give a file: /scan <path>");
            } else {
                scan_summary(Path::new(&args));
            }
        }
        "run" => {
            if args.is_empty() {
                println!("Give a program: /run <program> [args]");
            } else {
                run_command(&args).await?;
            }
        }
        "export" => {
            let path = if args.is_empty() {
                default_export_name()
            } else {
                PathBuf::from(&args)
            };
            match write_transcript(&path, transcript) {
                Ok(()) => println!("written  {}", path.display()),
                Err(e) => println!("error: {e}"),
            }
        }
        "settings" => {
            let parts: Vec<&str> = args.split_whitespace().collect();
            let paths = LoopPaths::discover();
            if parts.is_empty() {
                // Read settings.
                let store = Store::open(&paths.database()).await.ok();
                if let Some(store) = store {
                    let rows = store.list_settings().await.unwrap_or_default();
                    if rows.is_empty() {
                        println!("No settings stored.");
                    } else {
                        for (k, v) in rows {
                            println!("{k} = {v}");
                        }
                    }
                } else {
                    println!("Could not open the database.");
                }
            } else if parts.len() == 1 {
                let store = Store::open(&paths.database()).await.ok();
                if let Some(store) = store {
                    match store.get_setting(parts[0]).await {
                        Ok(Some(v)) => println!("{} = {}", parts[0], v),
                        Ok(None) => println!("{} is not set", parts[0]),
                        Err(e) => println!("error: {e}"),
                    }
                }
            } else {
                let key = parts[0];
                let value = parts[1..].join(" ");
                let store = Store::open_rw(&paths.database()).await.ok();
                if let Some(store) = store {
                    match store.set_setting(key, &value).await {
                        Ok(()) => println!("{key} = {value}"),
                        Err(e) => println!("error: {e}"),
                    }
                } else {
                    println!("Could not open the database for writing.");
                }
            }
        }
        "provider" => {
            let Some(store) = read_db().await else {
                println!("Could not open the database.");
                return Ok(Slash::Keep);
            };
            let providers = store.list_providers().await.unwrap_or_default();
            let active = active_provider_id(&store).await;
            let sub = args.trim();
            if sub.is_empty() || sub.eq_ignore_ascii_case("list") {
                if providers.is_empty() {
                    println!("No AI providers configured.");
                } else {
                    println!("AI Providers  {}", providers.len());
                    for p in &providers {
                        let model = p
                            .default_model
                            .clone()
                            .filter(|m| !m.is_empty())
                            .unwrap_or_else(|| "auto".to_string());
                        let mark = if active.as_deref() == Some(p.id.as_str()) {
                            " *"
                        } else {
                            ""
                        };
                        let state = if p.enabled { "on" } else { "off" };
                        let status = p.last_status.clone().unwrap_or_else(|| "unknown".into());
                        println!(
                            "  {state:<3} {:<12} {:<10} id {}  model {model}  status {status}{mark}",
                            p.name,
                            p.kind,
                            &p.id[..p.id.len().min(8)]
                        );
                    }
                }
                println!(
                    "\nUsage: /provider <name|id> to set the active provider (a new chat uses it)."
                );
            } else if sub.eq_ignore_ascii_case("test")
                || sub.to_ascii_lowercase().starts_with("test ")
            {
                let reference = sub[4..].trim();
                let reference = if reference.is_empty() {
                    active.as_deref().unwrap_or("")
                } else {
                    reference
                };
                provider_test(&store, &providers, reference).await;
            } else if let Some(target) = find_provider(&providers, sub) {
                let model = target.default_model.clone().unwrap_or_default();
                let value = serde_json::json!({
                    "provider_id": target.id,
                    "provider_name": target.name,
                    "model": model,
                })
                .to_string();
                match write_db().await {
                    Some(store) => match store.set_setting("active_selection", &value).await {
                        Ok(()) => println!(
                            "Active provider set to `{}` ({}), model `{}`. Start a new chat to use it.",
                            target.name,
                            target.kind,
                            if model.is_empty() { "auto" } else { &model }
                        ),
                        Err(e) => println!("error: {e}"),
                    },
                    None => println!("Could not open the database for writing."),
                }
            } else {
                println!("Provider `{sub}` not found. Run /provider to list providers.");
            }
        }
        "agent" => agent_command(&args).await,
        "theme" => theme_command(&args).await,
        "connectors" => {
            let Some(store) = read_db().await else {
                println!("Could not open the database.");
                return Ok(Slash::Keep);
            };
            let rows = store
                .query_text("select name, connector_id, status, case when enabled then 'on' else 'off' end, coalesce(last_error,'') from connector_accounts order by name")
                .await
                .unwrap_or_default();
            println!("Connector accounts  {}", rows.len());
            print_rows(&rows, &["name", "connector", "status", "on", "last error"]);
            let mcp = store
                .get_setting("mcp_servers")
                .await
                .ok()
                .flatten()
                .and_then(|raw| serde_json::from_str::<Vec<serde_json::Value>>(&raw).ok())
                .unwrap_or_default();
            println!("MCP servers  {}", mcp.len());
            for s in &mcp {
                let name = s.get("name").and_then(|v| v.as_str()).unwrap_or("");
                let transport = s.get("transport").and_then(|v| v.as_str()).unwrap_or("");
                let on = if s.get("enabled").and_then(|v| v.as_bool()).unwrap_or(true) {
                    "on"
                } else {
                    "off"
                };
                println!("  {on:<3} {name}  {transport}");
            }
            println!("\nConnecting new accounts is not ported to Rust yet.");
        }
        "tasks" => {
            let Some(store) = read_db().await else {
                println!("Could not open the database.");
                return Ok(Slash::Keep);
            };
            let parts: Vec<&str> = args.split_whitespace().collect();
            match parts.first().copied().unwrap_or("list") {
                "list" => {
                    let scheduled = store
                        .query_text("select substr(id,1,8), name, kind, schedule, case when paused then 'paused' when enabled then 'on' else 'off' end, coalesce(last_status,'') from schedule_tasks order by name")
                        .await
                        .unwrap_or_default();
                    println!("Scheduled tasks  {}", scheduled.len());
                    print_rows(&scheduled, &["id", "name", "kind", "when", "state", "status"]);
                    let operator = store
                        .query_text("select substr(id,1,8), name, status, current_step, retries, coalesce(error,'') from operator_tasks order by created_at desc limit 25")
                        .await
                        .unwrap_or_default();
                    println!("Operator tasks  {}", operator.len());
                    print_rows(&operator, &["id", "name", "status", "step", "retries", "error"]);
                }
                "history" => {
                    let runs = store
                        .query_text("select substr(task_id,1,8), status, attempt, started_at from schedule_runs order by started_at desc limit 25")
                        .await
                        .unwrap_or_default();
                    println!("Schedule run history  {}", runs.len());
                    print_rows(&runs, &["task", "status", "attempt", "started"]);
                }
                "report" => {
                    let Some(id) = parts.get(1).and_then(|v| safe_id(v)) else {
                        println!("Usage: /tasks report <task-id>");
                        return Ok(Slash::Keep);
                    };
                    let rows = store
                        .query_text(&format!(
                            "select name, objective, status, current_step, retries, coalesce(result,''), coalesce(error,'') from operator_tasks where id like {} limit 1",
                            sql_text(&format!("{id}%"))
                        ))
                        .await
                        .unwrap_or_default();
                    match rows.first() {
                        Some(row) => {
                            println!("name      {}", row.first().cloned().unwrap_or_default());
                            println!("objective {}", row.get(1).cloned().unwrap_or_default());
                            println!("status    {}", row.get(2).cloned().unwrap_or_default());
                            println!("step      {}", row.get(3).cloned().unwrap_or_default());
                            println!("retries   {}", row.get(4).cloned().unwrap_or_default());
                            println!("result    {}", row.get(5).cloned().unwrap_or_default());
                            println!("error     {}", row.get(6).cloned().unwrap_or_default());
                            let events = store
                                .query_text(&format!(
                                    "select seq, kind, status, coalesce(message,''), created_at from operator_task_events where task_id like {} order by seq",
                                    sql_text(&format!("{id}%"))
                                ))
                                .await
                                .unwrap_or_default();
                            println!("events    {}", events.len());
                            print_rows(&events, &["seq", "kind", "status", "message", "time"]);
                        }
                        None => println!("No operator task `{id}`."),
                    }
                }
                "pause" | "resume" | "stop" if parts.len() > 1 => {
                    let action = parts[0];
                    let id = parts[1];
                    let lookup = store
                        .query_text(&format!(
                            "select id, status from operator_tasks where id = {} or id like {} order by created_at desc limit 1",
                            sql_text(id),
                            sql_text(&format!("{id}%"))
                        ))
                        .await
                        .unwrap_or_default();
                    if let Some(row) = lookup.first() {
                        let full_id = row.first().cloned().unwrap_or_default();
                        let current = row.get(1).cloned().unwrap_or_default();
                        let (status, message) = match action {
                            "pause" => ("PAUSED", "Paused by user"),
                            "resume" => ("RUNNING", "Resumed by user"),
                            _ => ("CANCELLED", "Stopped by user"),
                        };
                        if matches!(current.as_str(), "COMPLETED" | "CANCELLED") && action != "stop"
                        {
                            println!(
                                "Task {action} failed: Task {full_id} already finished as {current}"
                            );
                        } else if let Some(store) = write_db().await {
                            team::set_status(
                                &store,
                                &full_id,
                                status,
                                message,
                                serde_json::json!({}),
                            )
                            .await;
                            let short: String = full_id.chars().take(8).collect();
                            println!("Task `{short}` is now {status}.");
                        } else {
                            println!(
                                "Task {action} failed: could not open the database for writing."
                            );
                        }
                    } else if action == "stop" {
                        println!("Usage: /tasks [list | pause|resume|stop <id> | report <id> | delete|run|history <id>]");
                    } else {
                        schedule::schedule_command(&format!("{action} {id}")).await;
                    }
                }
                "delete" | "run" if parts.len() > 1 => {
                    schedule::schedule_command(&format!("{} {}", parts[0], parts[1])).await;
                }
                other => println!(
                    "Unknown /tasks subcommand `{other}`. Try list, history, pause|resume|stop <id>, report <id>, delete|run <id>."
                ),
            }
        }
        "reports" => {
            let Some(store) = read_db().await else {
                println!("Could not open the database.");
                return Ok(Slash::Keep);
            };
            let parts: Vec<&str> = args.split_whitespace().collect();
            match parts.first().copied().unwrap_or("list") {
                "list" => {
                    let scans = store
                        .query_text("select substr(id,1,8), root, status, coalesce(stats,''), created_at from scans order by created_at desc limit 20")
                        .await
                        .unwrap_or_default();
                    println!("Scans  {}", scans.len());
                    print_rows(&scans, &["id", "root", "status", "stats", "time"]);
                    println!("\nUse /reports show <scan-id> to list its findings.");
                }
                "show" => {
                    let Some(id) = parts.get(1).and_then(|v| safe_id(v)) else {
                        println!("Usage: /reports show <scan-id>");
                        return Ok(Slash::Keep);
                    };
                    let scan = store
                        .query_text(&format!(
                            "select id, root, status, coalesce(stats,'') from scans where id like {} order by created_at desc limit 1",
                            sql_text(&format!("{id}%"))
                        ))
                        .await
                        .unwrap_or_default();
                    let Some(scan) = scan.first() else {
                        println!("No scan `{id}`.");
                        return Ok(Slash::Keep);
                    };
                    let full_id = scan.first().cloned().unwrap_or_default();
                    println!("scan     {full_id}");
                    println!("root     {}", scan.get(1).cloned().unwrap_or_default());
                    println!("status   {}", scan.get(2).cloned().unwrap_or_default());
                    println!("stats    {}", scan.get(3).cloned().unwrap_or_default());
                    let findings = store
                        .query_text(&format!(
                            "select file_name, severity, threat_category, scanner, detection_status from findings where scan_id = {} order by severity",
                            sql_text(&full_id)
                        ))
                        .await
                        .unwrap_or_default();
                    println!("findings {}", findings.len());
                    print_rows(
                        &findings,
                        &["file", "severity", "category", "scanner", "status"],
                    );
                }
                other => {
                    println!("Unknown /reports subcommand `{other}`. Try list or show <scan-id>.")
                }
            }
        }
        "notifications" => {
            let Some(store) = read_db().await else {
                println!("Could not open the database.");
                return Ok(Slash::Keep);
            };
            let parts: Vec<&str> = args.split_whitespace().collect();
            match parts.first().copied().unwrap_or("list") {
                "list" | "unread" => {
                    let filter = if parts.first() == Some(&"unread") {
                        "where read = 0 "
                    } else {
                        ""
                    };
                    let rows = store
                        .query_text(&format!(
                            "select substr(id,1,8), kind, title, level, case when read then 'read' else 'unread' end, created_at from operator_notifications {filter}order by created_at desc limit 50"
                        ))
                        .await
                        .unwrap_or_default();
                    println!("Notifications  {}", rows.len());
                    print_rows(&rows, &["id", "kind", "title", "level", "state", "time"]);
                }
                "read" => {
                    let Some(store) = write_db().await else {
                        println!("Could not open the database for writing.");
                        return Ok(Slash::Keep);
                    };
                    let sql = match parts.get(1) {
                        Some(id) => {
                            let Some(id) = safe_id(id) else {
                                println!("That notification id is not valid.");
                                return Ok(Slash::Keep);
                            };
                            format!(
                                "update operator_notifications set read = 1 where id like {}",
                                sql_text(&format!("{id}%"))
                            )
                        }
                        None => {
                            "update operator_notifications set read = 1 where read = 0".to_string()
                        }
                    };
                    match store.execute(&sql).await {
                        Ok(0) => println!("Nothing to mark read."),
                        Ok(n) => println!("Marked {n} notification(s) read."),
                        Err(e) => println!("error: {e}"),
                    }
                }
                other => println!(
                    "Unknown /notifications subcommand `{other}`. Try list, unread or read [id]."
                ),
            }
        }
        "workflows" | "workflow" => {
            let Some(store) = read_db().await else {
                println!("Could not open the database.");
                return Ok(Slash::Keep);
            };
            let parts: Vec<&str> = args.split_whitespace().collect();
            match parts.first().copied().unwrap_or("list") {
                "list" => {
                    let flows = store
                        .query_text("select substr(id,1,8), name, case when enabled then 'on' else 'off' end, coalesce(trigger,''), coalesce(description,''), updated_at from workflows order by updated_at desc")
                        .await
                        .unwrap_or_default();
                    println!("Workflows  {}", flows.len());
                    print_rows(&flows, &["id", "name", "on", "trigger", "description", "updated"]);
                    if flows.is_empty() {
                        println!("Creating workflows is not ported to Rust yet.");
                    }
                }
                "show" => {
                    let Some(id) = parts.get(1).and_then(|v| safe_id(v)) else {
                        println!("Usage: /workflows show <id>");
                        return Ok(Slash::Keep);
                    };
                    let rows = store
                        .query_text(&format!(
                            "select id, name, coalesce(description,''), coalesce(trigger,''), coalesce(steps,''), updated_at from workflows where id like {} order by updated_at desc limit 1",
                            sql_text(&format!("{id}%"))
                        ))
                        .await
                        .unwrap_or_default();
                    match rows.first() {
                        Some(row) => {
                            println!("id          {}", row.first().cloned().unwrap_or_default());
                            println!("name        {}", row.get(1).cloned().unwrap_or_default());
                            println!("description {}", row.get(2).cloned().unwrap_or_default());
                            println!("trigger     {}", row.get(3).cloned().unwrap_or_default());
                            println!("steps       {}", row.get(4).cloned().unwrap_or_default());
                            println!("updated     {}", row.get(5).cloned().unwrap_or_default());
                        }
                        None => println!("No workflow `{id}`."),
                    }
                }
                "runs" => {
                    let runs = store
                        .query_text("select substr(workflow_id,1,8), status, coalesce(trigger,''), started_at from workflow_runs order by started_at desc limit 25")
                        .await
                        .unwrap_or_default();
                    println!("Workflow runs  {}", runs.len());
                    print_rows(&runs, &["workflow", "status", "trigger", "started"]);
                }
                other => println!(
                    "Unknown /workflows subcommand `{other}`. Try list, show <id> or runs. Running a workflow is not ported to Rust yet."
                ),
            }
        }
        "plugins" => plugins_command(&args),
        "mcp" => mcp_command(&args).await,
        "voice" => voice_command(&args).await,
        "stt" => {
            let path = args.trim().trim_matches('"').trim_matches('\'').trim();
            if path.is_empty() {
                println!("Usage: /stt <audio-file>");
            } else {
                let paths = LoopPaths::discover();
                match voice::transcribe_file(&paths, std::path::Path::new(path)).await {
                    Ok(text) => {
                        if text.is_empty() {
                            println!("(no speech detected)");
                        } else {
                            println!("{text}");
                        }
                    }
                    Err(e) => println!("error: {e}"),
                }
            }
        }
        "mic" => {
            let tokens: Vec<&str> = args.split_whitespace().collect();
            let send = tokens.contains(&"--send");
            let rest: Vec<&str> = tokens.iter().copied().filter(|t| *t != "--send").collect();
            let seconds = match rest.first() {
                Some(raw) => match raw.parse::<f64>() {
                    Ok(value) if value.is_finite() => value,
                    _ => {
                        println!("Usage: /mic [seconds] [--send]");
                        return Ok(Slash::Keep);
                    }
                },
                None => 5.0,
            };
            let recorded = match tokio::task::spawn_blocking(move || {
                voice::record_microphone(seconds)
            })
            .await
            {
                Ok(Ok(audio)) => audio,
                Ok(Err(e)) => {
                    println!("error: {e}");
                    return Ok(Slash::Keep);
                }
                Err(e) => {
                    println!("error: recording task failed: {e}");
                    return Ok(Slash::Keep);
                }
            };
            let paths = LoopPaths::discover();
            let text =
                match voice::transcribe_bytes(&paths, &recorded.wav, &recorded.filename).await {
                    Ok(text) => text,
                    Err(e) => {
                        println!("error: {e}");
                        return Ok(Slash::Keep);
                    }
                };
            println!(
                "Heard ({}s): {}",
                recorded.duration,
                if text.is_empty() {
                    "(no speech detected)"
                } else {
                    text.as_str()
                }
            );
            if send && !text.trim().is_empty() {
                match stream_reply(chat, &text).await {
                    Ok(answer) => {
                        transcript.push((text, answer));
                    }
                    Err(e) => println!("\nSending to the agent failed: {e}"),
                }
            } else if !send {
                println!("\nAdd `--send` to pass the transcript to the agent.");
            }
        }
        "team" => team::team_command(&args).await,
        "call" => {
            let raw = args.trim();
            if raw.is_empty() {
                println!("Usage: /call <number> [:: first message] --yes");
                return Ok(Slash::Keep);
            }
            let approved = raw.split_whitespace().any(|t| t == "--yes");
            let clean = raw.replace("--yes", " ");
            let trimmed = clean.trim();
            let (number, message) = match trimmed.split_once("::") {
                Some((left, right)) => (left.trim(), right.trim()),
                None => (trimmed, ""),
            };
            if number.is_empty() {
                println!("Usage: /call <number> [:: first message] --yes");
                return Ok(Slash::Keep);
            }
            if !approved {
                println!(
                    "Approval needed. An outbound call leaves your phone line.\nRun /call {}{} --yes to place it.",
                    number,
                    if message.is_empty() {
                        String::new()
                    } else {
                        format!(" :: {message}")
                    }
                );
                return Ok(Slash::Keep);
            }
            let paths = LoopPaths::discover();
            match voice::outbound_call(&paths, number, message).await {
                Ok(_) => println!("Call started to `{number}`. Check the ElevenLabs dashboard for the live conversation."),
                Err(e) => println!("error: {e}"),
            }
        }
        "image" => image_command(&args).await,
        "macro" => macro_command(&args).await,
        "record" => record_command(&args).await,
        "schedule" => schedule::schedule_command(&args).await,
        "computer" => computer::computer_command(&args).await,
        "plan" => plan::plan_command(&args).await,
        "code" => code_command(&args),
        "doctor" => {
            let paths = LoopPaths::discover();
            println!("loop-rs {}", env!("CARGO_PKG_VERSION"));
            println!("data folder   {}", paths.display_root());
            println!("database      {}", paths.database().display());
            if let Some(store) = store {
                if let Ok((c, m, p)) = store.counts().await {
                    println!("conversations {c}");
                    println!("messages      {m}");
                    println!("providers     {p}");
                }
            }
            let engines = loop_security::detected_engines();
            if engines.is_empty() {
                println!("engines   none");
            } else {
                for e in &engines {
                    let place = e
                        .program()
                        .map(|p| p.display().to_string())
                        .unwrap_or_else(|| "-".into());
                    println!("engines   {} at {place}", e.name());
                }
            }
            for line in loop_security::engine::missing_engines() {
                println!("not run   {line}");
            }
        }
        "permissions" => {
            println!("Tools stay inside the workspace root.");
            println!("Sensitive tools ask before they run.");
            println!("Use --yes to approve every call.");
        }
        "retry" => {
            let Some((question, _)) = transcript.last().cloned() else {
                println!("Nothing to retry yet.");
                return Ok(Slash::Keep);
            };
            transcript.pop();
            match stream_reply(chat, &question).await {
                Ok(answer) => {
                    if let (Some(store), Some(id)) = (store, conversation_id.as_deref()) {
                        let _ = store
                            .append_message(id, Role::Assistant, &answer, Some(model))
                            .await;
                    }
                    transcript.push((question, answer));
                }
                Err(e) => println!("\nerror: {e}"),
            }
        }
        "stop" => {
            println!("Stop is not supported while streaming; use Ctrl+C.");
        }
        "copy" => {
            if let Some((_, answer)) = transcript.last() {
                println!("{answer}");
            } else {
                println!("Nothing to copy yet.");
            }
        }
        "attach" => {
            let path = args.trim();
            if path.is_empty() {
                println!("Usage: /attach <path>");
            } else {
                match std::fs::read_to_string(path) {
                    Ok(content) => {
                        println!("Attached {} ({} bytes).", path, content.len());
                        *pending_attach = Some(content);
                    }
                    Err(e) => println!("Could not read {path}: {e}"),
                }
            }
        }
        "exit" => return Ok(Slash::Quit),
        other => println!("/{other} has no handler in the Rust CLI yet."),
    }
    Ok(Slash::Keep)
}

/// Quote a value for a raw SQL string literal.
pub(crate) fn sql_text(value: &str) -> String {
    format!("'{}'", value.replace('\'', "''"))
}

/// Accept only short id text: letters, digits, dash and underscore.
pub(crate) fn safe_id(value: &str) -> Option<&str> {
    let value = value.trim();
    if value.is_empty() || value.len() > 64 {
        return None;
    }
    if value
        .chars()
        .all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_')
    {
        Some(value)
    } else {
        None
    }
}

pub(crate) async fn read_db() -> Option<Store> {
    let paths = LoopPaths::discover();
    Store::open(&paths.database()).await.ok()
}

pub(crate) async fn write_db() -> Option<Store> {
    let paths = LoopPaths::discover();
    Store::open_rw(&paths.database()).await.ok()
}

fn print_rows(rows: &[Vec<String>], columns: &[&str]) {
    if rows.is_empty() {
        println!("  (none)");
        return;
    }
    println!("  {}", columns.join(" | "));
    for row in rows {
        let cells: Vec<String> = columns
            .iter()
            .enumerate()
            .map(|(i, _)| row.get(i).cloned().unwrap_or_default())
            .collect();
        println!("  {}", cells.join(" | "));
    }
}

fn find_provider<'a>(
    providers: &'a [loop_core::Provider],
    reference: &str,
) -> Option<&'a loop_core::Provider> {
    let needle = reference.trim().to_ascii_lowercase();
    providers
        .iter()
        .find(|p| p.id == reference.trim())
        .or_else(|| {
            providers
                .iter()
                .find(|p| p.name.to_ascii_lowercase() == needle)
        })
        .or_else(|| {
            providers
                .iter()
                .find(|p| p.kind.to_ascii_lowercase() == needle)
        })
        .or_else(|| {
            providers
                .iter()
                .find(|p| p.id.starts_with(reference.trim()))
        })
}

async fn provider_test(store: &Store, providers: &[loop_core::Provider], reference: &str) {
    let target = if reference.trim().is_empty() {
        println!("No provider configured to test.");
        return;
    } else {
        match find_provider(providers, reference) {
            Some(target) => target,
            None => {
                println!("Provider `{reference}` not found.");
                return;
            }
        }
    };
    let row = match store.get_provider(&target.id).await {
        Ok(row) => row,
        Err(e) => {
            println!("`{}` test failed: {e}", target.name);
            return;
        }
    };
    let requires_key =
        !row.is_local && row.kind != "ollama" && !row.auth_method.eq_ignore_ascii_case("none");
    let api_key = vault::Vault::load(&LoopPaths::discover())
        .and_then(|v| v.get(&format!("provider:{}", row.id)))
        .unwrap_or_default();
    let stamp = db_now();
    let setup_error = if requires_key && api_key.is_empty() {
        Some(format!(
            "Missing API key for {}. Add it under Settings → AI Models.",
            row.name
        ))
    } else if row.auth_method.eq_ignore_ascii_case("custom-header")
        && row.auth_header.trim().is_empty()
    {
        Some(format!(
            "auth_header is required for {} when auth_method is 'custom-header'.",
            row.name
        ))
    } else {
        None
    };
    if let Some(error) = setup_error {
        set_provider_test_status(&row.id, "error", &error, &stamp).await;
        println!("`{}` test failed: {error}", row.name);
        return;
    }
    let mut config = from_row(&row);
    config.timeout_s = if row.is_local || row.kind == "ollama" {
        config.timeout_s.min(5)
    } else {
        config.timeout_s.min(30)
    };
    let result = match Client::new(config, &api_key) {
        Ok(client) => client.list_models().await,
        Err(e) => Err(e),
    };
    match result {
        Ok(models) => {
            set_provider_test_status(&row.id, "ok", "", &stamp).await;
            println!(
                "`{}` connected — {} model(s) available.",
                row.name,
                models.len()
            );
        }
        Err(e) => {
            let error = e.to_string();
            set_provider_test_status(&row.id, "error", &error, &stamp).await;
            println!("`{}` test failed: {error}", row.name);
        }
    }
}

async fn set_provider_test_status(id: &str, status: &str, error: &str, stamp: &str) {
    let Some(store) = write_db().await else {
        return;
    };
    let error: String = error.chars().take(500).collect();
    let _ = store
        .execute(&format!(
            "update providers set last_status = {}, last_error = {}, last_checked = {} where id = {}",
            sql_text(status),
            sql_text(&error),
            sql_text(stamp),
            sql_text(id)
        ))
        .await;
}

async fn active_provider_id(store: &Store) -> Option<String> {
    let raw = store.get_setting("active_selection").await.ok().flatten()?;
    let value: serde_json::Value = serde_json::from_str(&raw).ok()?;
    value
        .get("provider_id")
        .and_then(|v| v.as_str())
        .map(str::to_string)
}

async fn agent_command(args: &str) {
    let Some(store) = read_db().await else {
        println!("Could not open the database.");
        return;
    };
    let parts: Vec<&str> = args.split_whitespace().collect();
    match parts.first().copied().unwrap_or("list") {
        "list" => {
            let rows = store
                .query_text("select id, name, case when enabled then 'on' else 'off' end, case when builtin then 'builtin' else 'custom' end, coalesce(description,'') from agent_profiles order by name")
                .await
                .unwrap_or_default();
            println!("Agents  {}", rows.len());
            print_rows(&rows, &["id", "name", "on", "kind", "description"]);
            println!("\nUsage: /agent show <id> · /agent enable|disable <id> · /agent create <name>");
        }
        "show" => {
            let Some(id) = parts.get(1).and_then(|v| safe_id(v)) else {
                println!("Usage: /agent show <id>");
                return;
            };
            let rows = store
                .query_text(&format!(
                    "select id, name, case when enabled then 'on' else 'off' end, coalesce(model,''), coalesce(description,''), coalesce(instructions,''), coalesce(tools,''), coalesce(permissions,'') from agent_profiles where id = {}",
                    sql_text(id)
                ))
                .await
                .unwrap_or_default();
            match rows.first() {
                Some(row) => {
                    println!("id           {}", row.first().cloned().unwrap_or_default());
                    println!("name         {}", row.get(1).cloned().unwrap_or_default());
                    println!("enabled      {}", row.get(2).cloned().unwrap_or_default());
                    println!("model        {}", row.get(3).cloned().unwrap_or_default());
                    println!("description  {}", row.get(4).cloned().unwrap_or_default());
                    println!("instructions {}", row.get(5).cloned().unwrap_or_default());
                    println!("tools        {}", row.get(6).cloned().unwrap_or_default());
                    println!("permissions  {}", row.get(7).cloned().unwrap_or_default());
                }
                None => println!("No agent `{id}`."),
            }
        }
        "enable" | "disable" => {
            let Some(id) = parts.get(1).and_then(|v| safe_id(v)) else {
                println!("Usage: /agent {sub} <id>", sub = parts[0]);
                return;
            };
            let Some(store) = write_db().await else {
                println!("Could not open the database for writing.");
                return;
            };
            let on = if parts[0] == "enable" { 1 } else { 0 };
            match store
                .execute(&format!(
                    "update agent_profiles set enabled = {on} where id = {}",
                    sql_text(id)
                ))
                .await
            {
                Ok(0) => println!("No agent `{id}`."),
                Ok(_) => println!(
                    "`{id}` is now {}.",
                    if on == 1 { "enabled" } else { "disabled" }
                ),
                Err(e) => println!("error: {e}"),
            }
        }
        "create" => {
            let name = args.trim_start_matches("create").trim();
            if name.is_empty() {
                println!("Usage: /agent create <name>");
                return;
            }
            let slug: String = name
                .to_ascii_lowercase()
                .chars()
                .map(|c| if c.is_ascii_alphanumeric() { c } else { '-' })
                .collect();
            let slug = slug.trim_matches('-').to_string();
            let Some(id) = safe_id(&slug) else {
                println!("That name gives no usable agent id. Use letters and digits.");
                return;
            };
            let existing = store
                .query_text(&format!(
                    "select id from agent_profiles where id = {}",
                    sql_text(id)
                ))
                .await
                .unwrap_or_default();
            if !existing.is_empty() {
                println!("Agent `{id}` already exists.");
                return;
            }
            let Some(store) = write_db().await else {
                println!("Could not open the database for writing.");
                return;
            };
            let instructions = format!("You are {name}.");
            match store
                .execute(&format!(
                    "insert into agent_profiles (id, name, description, instructions, tools, permissions, model, enabled, builtin, created_at) values ({}, {}, 'Custom agent', {}, '[]', '[]', '', 1, 0, datetime('now'))",
                    sql_text(id),
                    sql_text(name),
                    sql_text(&instructions)
                ))
                .await
            {
                Ok(_) => println!("Created agent `{id}`."),
                Err(e) => println!("error: {e}"),
            }
        }
        other => println!(
            "Unknown /agent subcommand `{other}`. Try list, show <id>, enable <id>, disable <id> or create <name>."
        ),
    }
}

async fn theme_command(args: &str) {
    const PRESETS: &[(&str, &str)] = &[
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
    let store = read_db().await;
    let active = match &store {
        Some(store) => store
            .get_setting("active_theme")
            .await
            .ok()
            .flatten()
            .map(|raw| {
                serde_json::from_str::<String>(&raw)
                    .unwrap_or_else(|_| raw.trim_matches('"').to_string())
            })
            .unwrap_or_else(|| "dark".to_string()),
        None => "unknown".to_string(),
    };
    let parts: Vec<&str> = args.split_whitespace().collect();
    match parts.first().copied() {
        None | Some("list") => {
            println!("active theme  {active}");
            for (id, label) in PRESETS {
                let mark = if *id == active { "*" } else { " " };
                println!("  {mark} {id:<10} {label}");
            }
            println!("\nUse /theme set <id> to change it.");
        }
        Some("set") => {
            let Some(id) = parts.get(1).copied() else {
                println!("Usage: /theme set <id>");
                return;
            };
            if !PRESETS.iter().any(|(name, _)| *name == id) {
                println!("Unknown theme `{id}`. Run /theme list.");
                return;
            }
            let Some(store) = write_db().await else {
                println!("Could not open the database for writing.");
                return;
            };
            let value = serde_json::Value::String(id.to_string()).to_string();
            match store.set_setting("active_theme", &value).await {
                Ok(()) => println!("Theme set to `{id}`."),
                Err(e) => println!("error: {e}"),
            }
        }
        Some("show") => {
            let Some(id) = parts.get(1).copied() else {
                println!("Usage: /theme show <id>");
                return;
            };
            if let Some((id, label)) = PRESETS.iter().find(|(name, _)| *name == id) {
                println!("{id}  {label}  built-in");
            } else {
                let custom = match &store {
                    Some(store) => store
                        .get_setting("custom_themes")
                        .await
                        .ok()
                        .flatten()
                        .and_then(|raw| serde_json::from_str::<Vec<serde_json::Value>>(&raw).ok())
                        .unwrap_or_default(),
                    None => Vec::new(),
                };
                let found = custom
                    .iter()
                    .find(|t| t.get("id").and_then(|v| v.as_str()) == Some(id));
                match found {
                    Some(theme) => println!(
                        "{}",
                        serde_json::to_string_pretty(theme).unwrap_or_default()
                    ),
                    None => println!("No theme `{id}`."),
                }
            }
        }
        Some(other) => {
            println!("Unknown /theme subcommand `{other}`. Try list, set <id> or show <id>.")
        }
    }
}

const PLUGIN_PERMISSIONS: &[&str] = &[
    "filesystem.read",
    "filesystem.write",
    "shell.exec",
    "scanner.read",
    "scanner.run",
    "provider.read",
    "connector.read",
    "connector.write",
    "memory.read",
    "memory.write",
    "email.send",
    "schedule.write",
    "image.generate",
    "workflow.run",
    "voice.use",
];

fn valid_ident(part: &str) -> bool {
    let mut chars = part.chars();
    match chars.next() {
        Some(c) if c.is_ascii_alphabetic() || c == '_' => {}
        _ => return false,
    }
    chars.all(|c| c.is_ascii_alphanumeric() || c == '_')
}

/// Check one `plugin.json` manifest without running any plugin code.
fn check_plugin_file(path: &Path) -> std::result::Result<String, String> {
    let raw = std::fs::read_to_string(path).map_err(|e| e.to_string())?;
    let data: serde_json::Value =
        serde_json::from_str(&raw).map_err(|e| format!("invalid JSON: {e}"))?;
    let obj = data
        .as_object()
        .ok_or("plugin manifest must be a JSON object")?;
    let allowed = [
        "id",
        "name",
        "version",
        "description",
        "author",
        "entry",
        "permissions",
        "tools",
        "enabled",
    ];
    for key in obj.keys() {
        if !allowed.contains(&key.as_str()) {
            return Err(format!("unknown field `{key}`"));
        }
    }
    let id = obj
        .get("id")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string();
    let id_ok = !id.is_empty()
        && id.len() <= 64
        && id
            .chars()
            .next()
            .map(|c| c.is_ascii_lowercase() || c.is_ascii_digit())
            .unwrap_or(false)
        && id
            .chars()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-' || c == '_');
    if !id_ok {
        return Err(format!("invalid plugin id `{id}`"));
    }
    let name = obj
        .get("name")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim();
    if name.is_empty() || name.chars().count() > 120 {
        return Err("plugin name must be 1 to 120 characters".to_string());
    }
    let version = obj
        .get("version")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim();
    let core = version.split(['-', '+']).next().unwrap_or("");
    let parts: Vec<&str> = core.split('.').collect();
    if parts.len() != 3
        || parts
            .iter()
            .any(|p| p.is_empty() || !p.chars().all(|c| c.is_ascii_digit()))
    {
        return Err(format!(
            "invalid plugin version `{version}` (expected a version like 1.0.0)"
        ));
    }
    let entry = obj
        .get("entry")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim();
    let entry_ok = match entry.split_once(':') {
        Some((module, func)) => {
            !module.is_empty()
                && module.split('.').all(valid_ident)
                && !func.contains(':')
                && valid_ident(func)
        }
        None => false,
    };
    if !entry_ok {
        return Err(format!(
            "invalid plugin entry `{entry}` (expected `module.path:register_fn`)"
        ));
    }
    let mut perms: Vec<&str> = Vec::new();
    if let Some(list) = obj.get("permissions") {
        let list = list
            .as_array()
            .ok_or("plugin permissions must be a list of strings")?;
        for item in list {
            let perm = item
                .as_str()
                .ok_or("plugin permissions must be a list of strings")?;
            if !PLUGIN_PERMISSIONS.contains(&perm) {
                return Err(format!("unknown or disallowed permission `{perm}`"));
            }
            if !perms.contains(&perm) {
                perms.push(perm);
            }
        }
    }
    let tools: Vec<&str> = match obj.get("tools") {
        Some(list) => list
            .as_array()
            .ok_or("plugin tools must be a list of tool names")?
            .iter()
            .map(|item| {
                item.as_str()
                    .map(str::trim)
                    .filter(|s| !s.is_empty())
                    .ok_or_else(|| "plugin tools must be non-empty names".to_string())
            })
            .collect::<std::result::Result<Vec<_>, _>>()?,
        None => Vec::new(),
    };
    Ok(format!(
        "{id} v{version}  {name}  entry {entry}  permissions [{}]  tools [{}]",
        perms.join(", "),
        tools.join(", ")
    ))
}

fn plugins_command(args: &str) {
    let parts: Vec<&str> = args.split_whitespace().collect();
    match parts.first().copied().unwrap_or("list") {
        "list" => {
            let dir = PathBuf::from(LoopPaths::discover().display_root()).join("plugins");
            if !dir.is_dir() {
                println!("No plugins folder yet: {}", dir.display());
                return;
            }
            let mut found = 0usize;
            let mut entries: Vec<_> = std::fs::read_dir(&dir)
                .map(|r| r.filter_map(|e| e.ok()).collect())
                .unwrap_or_default();
            entries.sort_by_key(|e| e.file_name());
            for entry in entries {
                let child = entry.path();
                if !child.is_dir() {
                    continue;
                }
                let manifest = child.join("plugin.json");
                if !manifest.is_file() {
                    continue;
                }
                found += 1;
                match check_plugin_file(&manifest) {
                    Ok(line) => println!("ok     {line}"),
                    Err(e) => println!("failed {}: {e}", child.display()),
                }
            }
            if found == 0 {
                println!("No plugin manifests under {}.", dir.display());
            }
            println!("\nListing checks manifests only; no plugin code runs. Use /plugins validate <path> for one file.");
        }
        "validate" => {
            let Some(raw) = parts.get(1) else {
                println!("Usage: /plugins validate <path/to/plugin.json>");
                return;
            };
            let path = Path::new(raw);
            match check_plugin_file(path) {
                Ok(line) => println!("ok     {line}"),
                Err(e) => println!("failed {e}"),
            }
        }
        other => println!("Unknown /plugins subcommand `{other}`. Try list or validate <path>."),
    }
}

async fn load_mcp(store: &Store) -> Vec<serde_json::Value> {
    store
        .get_setting("mcp_servers")
        .await
        .ok()
        .flatten()
        .and_then(|raw| serde_json::from_str(&raw).ok())
        .unwrap_or_default()
}

fn mcp_field(server: &serde_json::Value, key: &str) -> String {
    server
        .get(key)
        .map(|v| match v {
            serde_json::Value::String(s) => s.clone(),
            other => other.to_string(),
        })
        .unwrap_or_default()
}

/// Find one MCP server by id, id prefix or name.
fn find_mcp<'a>(
    servers: &'a [serde_json::Value],
    reference: &str,
) -> Option<&'a serde_json::Value> {
    let needle = reference.trim();
    if needle.is_empty() {
        return None;
    }
    servers
        .iter()
        .find(|s| mcp_field(s, "id") == needle)
        .or_else(|| {
            servers
                .iter()
                .find(|s| mcp_field(s, "name").eq_ignore_ascii_case(needle))
        })
        .or_else(|| {
            servers
                .iter()
                .find(|s| mcp_field(s, "id").starts_with(needle))
        })
}

async fn save_mcp(servers: &[serde_json::Value]) -> bool {
    let Some(store) = write_db().await else {
        println!("Could not open the database for writing.");
        return false;
    };
    let text = match serde_json::to_string(servers) {
        Ok(text) => text,
        Err(e) => {
            println!("error: {e}");
            return false;
        }
    };
    match store.set_setting("mcp_servers", &text).await {
        Ok(()) => true,
        Err(e) => {
            println!("error: {e}");
            false
        }
    }
}

async fn mcp_command(args: &str) {
    let Some(store) = read_db().await else {
        println!("Could not open the database.");
        return;
    };
    let servers = load_mcp(&store).await;
    let tokens: Vec<&str> = args.split_whitespace().collect();
    let sub = tokens
        .first()
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_else(|| "list".to_string());
    match sub.as_str() {
        "list" | "ls" | "status" => {
            if servers.is_empty() {
                println!("No MCP servers configured.");
                println!("Add one with /mcp add <name> --transport http --url <url>.");
                return;
            }
            println!("MCP Servers  {}", servers.len());
            for s in &servers {
                let target = {
                    let url = mcp_field(s, "url");
                    if url.is_empty() {
                        mcp_field(s, "command")
                    } else {
                        url
                    }
                };
                let on = if s.get("enabled").and_then(|v| v.as_bool()).unwrap_or(true) {
                    "on"
                } else {
                    "off"
                };
                let status = s
                    .get("last_status")
                    .and_then(|v| v.as_str())
                    .filter(|v| !v.is_empty())
                    .unwrap_or("unknown");
                let tools = s.get("tool_count").and_then(|v| v.as_u64()).unwrap_or(0);
                let error = s
                    .get("last_error")
                    .and_then(|v| v.as_str())
                    .filter(|v| !v.is_empty())
                    .map(|v| format!(" ({v})"))
                    .unwrap_or_default();
                println!(
                    "  {on:<3} {}  {}  status {status}  {tools} tools  {target}{error}",
                    mcp_field(s, "name"),
                    mcp_field(s, "transport")
                );
            }
            println!("\nUsage: /mcp add <name> ... · /mcp test <name> · /mcp tools <name> · /mcp remove <name>");
        }
        "add" | "create" => {
            let mut name: Option<String> = None;
            let mut transport: Option<String> = None;
            let mut command = String::new();
            let mut url = String::new();
            let mut cwd = String::new();
            let mut enabled = true;
            let mut args_list: Vec<String> = Vec::new();
            let mut env = serde_json::Map::new();
            let mut headers = serde_json::Map::new();
            let mut i = 1;
            while i < tokens.len() {
                let t = tokens[i];
                let next = tokens.get(i + 1).copied();
                match t {
                    "--transport" | "-t" => {
                        transport = next.map(str::to_string);
                        i += 2;
                    }
                    "--command" | "-c" => {
                        command = next.unwrap_or("").to_string();
                        i += 2;
                    }
                    "--arg" | "-a" => {
                        if let Some(a) = next {
                            args_list.push(a.to_string());
                        }
                        i += 2;
                    }
                    "--url" => {
                        url = next.unwrap_or("").to_string();
                        i += 2;
                    }
                    "--cwd" => {
                        cwd = next.unwrap_or("").to_string();
                        i += 2;
                    }
                    "--env" | "-e" => {
                        if let Some((k, v)) = next.and_then(|n| n.split_once('=')) {
                            env.insert(k.to_string(), serde_json::Value::String(v.to_string()));
                        }
                        i += 2;
                    }
                    "--header" | "-H" => {
                        if let Some((k, v)) = next.and_then(|n| n.split_once('=')) {
                            headers.insert(k.to_string(), serde_json::Value::String(v.to_string()));
                        }
                        i += 2;
                    }
                    "--disabled" | "--no-enable" => {
                        enabled = false;
                        i += 1;
                    }
                    other if other.starts_with('-') => i += 1,
                    other => {
                        if name.is_none() {
                            name = Some(other.to_string());
                        }
                        i += 1;
                    }
                }
            }
            let Some(name) = name else {
                println!("Usage: /mcp add <name> [--transport stdio|http|sse] [--command CMD] [--arg X] [--url URL] [--env K=V] [--header K=V] [--cwd DIR] [--disabled]");
                return;
            };
            if find_mcp(&servers, &name).is_some() {
                println!("An MCP server named `{name}` already exists.");
                return;
            }
            let transport = transport.unwrap_or_else(|| {
                if url.is_empty() {
                    "stdio".to_string()
                } else {
                    "http".to_string()
                }
            });
            if !["stdio", "http", "sse"].contains(&transport.as_str()) {
                println!("Unknown transport `{transport}`. Use stdio, http or sse.");
                return;
            }
            if transport == "stdio" && command.is_empty() {
                println!("A stdio server needs --command <program>.");
                return;
            }
            if transport != "stdio" && url.is_empty() {
                println!("A {transport} server needs --url <url>.");
                return;
            }
            // 12 hex characters from the clock, like the Python app does.
            let nanos = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_nanos())
                .unwrap_or(0);
            let id = format!("{:012x}", nanos & 0xffff_ffff_ffff);
            let mut server = serde_json::Map::new();
            server.insert("id".into(), serde_json::Value::String(id));
            server.insert("name".into(), serde_json::Value::String(name.clone()));
            server.insert(
                "transport".into(),
                serde_json::Value::String(transport.clone()),
            );
            server.insert("command".into(), serde_json::Value::String(command));
            server.insert(
                "args".into(),
                serde_json::Value::Array(
                    args_list
                        .into_iter()
                        .map(serde_json::Value::String)
                        .collect(),
                ),
            );
            server.insert("env".into(), serde_json::Value::Object(env));
            server.insert("cwd".into(), serde_json::Value::String(cwd));
            server.insert("url".into(), serde_json::Value::String(url));
            server.insert("headers".into(), serde_json::Value::Object(headers));
            server.insert("enabled".into(), serde_json::Value::Bool(enabled));
            server.insert(
                "created_at".into(),
                serde_json::Value::String(chrono::Utc::now().to_rfc3339()),
            );
            server.insert(
                "last_status".into(),
                serde_json::Value::String(String::new()),
            );
            server.insert(
                "last_error".into(),
                serde_json::Value::String(String::new()),
            );
            let mut next = servers.clone();
            next.push(serde_json::Value::Object(server));
            if save_mcp(&next).await {
                println!(
                    "MCP server `{name}` added ({transport}). Run `/mcp test {name}` or `/mcp tools {name}`."
                );
            }
        }
        "remove" | "rm" | "delete" => {
            let Some(reference) = tokens.get(1).copied() else {
                println!("Usage: /mcp remove <name|id>");
                return;
            };
            let Some(target) = find_mcp(&servers, reference) else {
                println!("MCP server `{reference}` not found.");
                return;
            };
            let name = mcp_field(target, "name");
            let next: Vec<serde_json::Value> = servers
                .iter()
                .filter(|s| mcp_field(s, "name") != name)
                .cloned()
                .collect();
            if save_mcp(&next).await {
                println!("MCP server `{name}` removed.");
            }
        }
        "enable" | "disable" => {
            let Some(reference) = tokens.get(1).copied() else {
                println!("Usage: /mcp {sub} <name>");
                return;
            };
            let Some(target) = find_mcp(&servers, reference) else {
                println!("MCP server `{reference}` not found.");
                return;
            };
            let name = mcp_field(target, "name");
            let on = sub == "enable";
            let next: Vec<serde_json::Value> = servers
                .iter()
                .map(|s| {
                    let mut s = s.clone();
                    if mcp_field(&s, "name") == name {
                        if let Some(obj) = s.as_object_mut() {
                            obj.insert("enabled".into(), serde_json::Value::Bool(on));
                        }
                    }
                    s
                })
                .collect();
            if save_mcp(&next).await {
                println!(
                    "MCP server `{name}` {}.",
                    if on { "enabled" } else { "disabled" }
                );
            }
        }
        "test" | "ping" | "tools" => {
            let Some(reference) = tokens.get(1).copied() else {
                println!("Usage: /mcp {sub} <name>");
                return;
            };
            let Some(target) = find_mcp(&servers, reference) else {
                println!("MCP server `{reference}` not found.");
                return;
            };
            let name = mcp_field(target, "name");
            let id = mcp_field(target, "id");
            let outcome = mcp::list_tools(target, std::time::Duration::from_secs(30)).await;
            let (status, error, count) = match &outcome {
                Ok(tools) => ("ok", String::new(), Some(tools.len())),
                Err(error) => ("error", error.clone(), None),
            };
            let next: Vec<serde_json::Value> = servers
                .iter()
                .map(|s| {
                    let mut s = s.clone();
                    if mcp_field(&s, "id") == id || mcp_field(&s, "name") == name {
                        if let Some(obj) = s.as_object_mut() {
                            obj.insert(
                                "last_status".into(),
                                serde_json::Value::String(status.to_string()),
                            );
                            obj.insert(
                                "last_error".into(),
                                serde_json::Value::String(error.clone()),
                            );
                            if let Some(count) = count {
                                obj.insert("tool_count".into(), serde_json::Value::from(count));
                            }
                        }
                    }
                    s
                })
                .collect();
            save_mcp(&next).await;
            match outcome {
                Ok(tools) => {
                    if sub == "tools" {
                        println!("{name} tools ({})", tools.len());
                        for tool in &tools {
                            let description = if tool.description.is_empty() {
                                "no description"
                            } else {
                                tool.description.as_str()
                            };
                            println!("  {} — {description}", tool.name);
                        }
                    } else {
                        let names = tools
                            .iter()
                            .take(20)
                            .map(|tool| format!("`{}`", tool.name))
                            .collect::<Vec<_>>();
                        let names = if names.is_empty() {
                            "(none)".to_string()
                        } else {
                            names.join(", ")
                        };
                        println!("`{name}` connected — {} tool(s): {names}", tools.len());
                    }
                }
                Err(error) => {
                    if sub == "tools" {
                        println!("`{name}`: {error}");
                    } else {
                        println!("`{name}` failed: {error}");
                    }
                }
            }
        }
        other => {
            println!("Unknown /mcp subcommand `{other}`. Try list, add, remove, enable or disable.")
        }
    }
}

/// Language name for a file extension.
fn language_of(ext: &str) -> Option<&'static str> {
    Some(match ext {
        "py" => "Python",
        "js" | "mjs" | "cjs" | "jsx" => "JavaScript",
        "ts" | "tsx" => "TypeScript",
        "rs" => "Rust",
        "go" => "Go",
        "java" => "Java",
        "c" | "h" => "C",
        "cpp" | "cc" | "hpp" => "C++",
        "cs" => "C#",
        "rb" => "Ruby",
        "php" => "PHP",
        "html" => "HTML",
        "css" => "CSS",
        "json" => "JSON",
        "md" => "Markdown",
        "sh" | "ps1" | "bat" => "Shell",
        "sql" => "SQL",
        "yml" | "yaml" => "YAML",
        _ => return None,
    })
}

const MANIFESTS: &[&str] = &[
    "package.json",
    "requirements.txt",
    "pyproject.toml",
    "Cargo.toml",
    "go.mod",
    "pom.xml",
    "build.gradle",
    "composer.json",
    "Gemfile",
    "package-lock.json",
    "Dockerfile",
];

/// Count files, folders, bytes, languages and manifests under a root.
fn code_command(args: &str) {
    let parts: Vec<&str> = args.split_whitespace().collect();
    let sub = parts.first().copied().unwrap_or("");
    if sub != "analyze" {
        if sub.is_empty() || sub == "help" {
            println!("Usage: /code analyze <root>");
        } else {
            println!("/code {sub} is not ported to the Rust CLI yet. Only /code analyze works.");
        }
        return;
    }
    let root = args.trim_start_matches("analyze").trim();
    if root.is_empty() {
        println!("Usage: /code analyze <root>");
        return;
    }
    let root_path = Path::new(root);
    if !root_path.is_dir() {
        println!("Not a folder: {root}");
        return;
    }
    use std::collections::BTreeMap;
    let mut files = 0u64;
    let mut dirs = 0u64;
    let mut bytes = 0u64;
    let mut languages: BTreeMap<&'static str, u64> = BTreeMap::new();
    let mut manifests: Vec<String> = Vec::new();
    let mut stack = vec![root_path.to_path_buf()];
    let mut seen = 0u64;
    while let Some(dir) = stack.pop() {
        let Ok(read) = std::fs::read_dir(&dir) else {
            continue;
        };
        for entry in read.filter_map(|e| e.ok()) {
            seen += 1;
            if seen > 50_000 {
                println!("Stopped after 50000 entries; the tree is large.");
                stack.clear();
                break;
            }
            let Ok(kind) = entry.file_type() else {
                continue;
            };
            let name = entry.file_name().to_string_lossy().to_string();
            if kind.is_dir() {
                if [
                    ".git",
                    "node_modules",
                    "target",
                    "__pycache__",
                    ".venv",
                    "venv",
                    "dist",
                ]
                .contains(&name.as_str())
                {
                    continue;
                }
                dirs += 1;
                stack.push(entry.path());
            } else if kind.is_file() {
                files += 1;
                bytes += entry.metadata().map(|m| m.len()).unwrap_or(0);
                let ext = Path::new(&name)
                    .extension()
                    .and_then(|e| e.to_str())
                    .unwrap_or("")
                    .to_ascii_lowercase();
                if let Some(lang) = language_of(&ext) {
                    *languages.entry(lang).or_insert(0) += 1;
                }
                if MANIFESTS.contains(&name.as_str()) {
                    manifests.push(name);
                }
            }
        }
    }
    manifests.sort();
    manifests.dedup();
    println!("root      {root}");
    println!("files     {files}");
    println!("folders   {dirs}");
    println!("size      {bytes} bytes");
    if languages.is_empty() {
        println!("languages none");
    } else {
        let text: Vec<String> = languages
            .iter()
            .map(|(lang, n)| format!("{lang} {n}"))
            .collect();
        println!("languages {}", text.join(", "));
    }
    if manifests.is_empty() {
        println!("manifests none");
    } else {
        println!("manifests {}", manifests.join(", "));
    }
    println!("\nPlanning, preview, apply and run for /code are not ported to Rust yet.");
}

fn json_text(cfg: &serde_json::Map<String, serde_json::Value>, key: &str, default: &str) -> String {
    match cfg.get(key) {
        Some(serde_json::Value::String(s)) => s.clone(),
        Some(serde_json::Value::Bool(b)) => b.to_string(),
        Some(serde_json::Value::Number(n)) => n.to_string(),
        Some(serde_json::Value::Null) | None => default.to_string(),
        Some(other) => other.to_string(),
    }
}

pub(crate) async fn json_setting(
    store: &Store,
    key: &str,
) -> serde_json::Map<String, serde_json::Value> {
    store
        .get_setting(key)
        .await
        .ok()
        .flatten()
        .and_then(|raw| serde_json::from_str::<serde_json::Value>(&raw).ok())
        .and_then(|v| v.as_object().cloned())
        .unwrap_or_default()
}

async fn voice_command(args: &str) {
    let Some(store) = read_db().await else {
        println!("Could not open the database.");
        return;
    };
    let cfg = json_setting(&store, "voice_config").await;
    let trimmed = args.trim();
    let (first, rest) = match trimmed.find(char::is_whitespace) {
        Some(index) => (&trimmed[..index], trimmed[index..].trim()),
        None => (trimmed, ""),
    };
    let sub = if first.is_empty() {
        "status".to_string()
    } else {
        first.to_ascii_lowercase()
    };
    match sub.as_str() {
        "on" | "off" => {
            let on = sub == "on";
            let mut next = cfg.clone();
            next.insert("enabled".into(), serde_json::Value::Bool(on));
            let text = serde_json::to_string(&serde_json::Value::Object(next)).unwrap_or_default();
            let Some(store) = write_db().await else {
                println!("Could not open the database for writing.");
                return;
            };
            match store.set_setting("voice_config", &text).await {
                Ok(()) => println!("Voice mode is {}.", if on { "on" } else { "off" }),
                Err(e) => println!("error: {e}"),
            }
        }
        "status" => {
            let provider = json_text(&cfg, "provider", "gemini");
            let label = if provider == "elevenlabs" {
                "ElevenLabs"
            } else {
                "Google Gemini"
            };
            let enabled = cfg
                .get("enabled")
                .and_then(|v| v.as_bool())
                .unwrap_or(false);
            println!("Voice ({label})");
            println!("mode        {}", if enabled { "on" } else { "off" });
            println!(
                "voice       {} ({})",
                json_text(&cfg, "voice_name", "Kore"),
                json_text(&cfg, "voice_id", "Kore")
            );
            println!(
                "tts model   {}",
                json_text(&cfg, "model_id", "gemini-2.5-flash-preview-tts")
            );
            println!(
                "stt model   {}",
                json_text(&cfg, "stt_model", "gemini-2.5-flash")
            );
            println!("API key     kept in the encrypted vault");
            println!(
                "\nUse /voice on, /voice off, /voice voices, /voice say <text> or /voice test."
            );
        }
        "voices" => {
            let paths = LoopPaths::discover();
            match voice::voices(&paths).await {
                Ok(list) => {
                    println!("Voices  {}", list.len());
                    for item in list {
                        println!("  {} — {} ({})", item.voice_id, item.name, item.category);
                    }
                }
                Err(e) => println!("Could not list voices: {e}"),
            }
        }
        "say" => {
            if rest.is_empty() {
                println!("Usage: /voice say <text>");
            } else {
                let paths = LoopPaths::discover();
                match voice::synthesize(&paths, rest, None, true).await {
                    Ok(result) => println!(
                        "Audio saved to `{}` (see the GUI Voice page).",
                        result.file.unwrap_or_default()
                    ),
                    Err(e) => println!("Speech failed: {e}"),
                }
            }
        }
        "test" => {
            let paths = LoopPaths::discover();
            println!("{}", voice::voice_test(&paths).await);
        }
        other => println!(
            "Unknown /voice subcommand `{other}`. Try status, on, off, voices, say or test."
        ),
    }
}

async fn image_command(args: &str) {
    let Some(store) = read_db().await else {
        println!("Could not open the database.");
        return;
    };
    let trimmed = args.trim();
    let first = trimmed
        .split_whitespace()
        .next()
        .unwrap_or("")
        .to_ascii_lowercase();
    if trimmed.is_empty() || first == "help" || first == "config" {
        let cfg = json_setting(&store, "image_config").await;
        let provider = json_text(&cfg, "provider", "gemini");
        let paths = LoopPaths::discover();
        let has_key = image::key_for(&paths, &provider).is_some();
        println!("Image provider");
        println!("provider    {}", provider);
        println!(
            "model       {}",
            json_text(&cfg, "model", "gemini-2.5-flash-image")
        );
        println!("ratio       {}", json_text(&cfg, "default_ratio", "1:1"));
        println!(
            "size        {}",
            json_text(&cfg, "default_size", "1024x1024")
        );
        println!("base url    {}", json_text(&cfg, "base_url", "(default)"));
        println!("API key     {}", if has_key { "set" } else { "not set" });
        println!("\nUsage: /image <prompt> [--ratio 16:9] or /image history.");
        return;
    }
    if first == "history" {
        let rows = store
            .query_text("select substr(id,1,8), prompt, provider, model, aspect_ratio, status, created_at from image_generations order by created_at desc limit 20")
            .await
            .unwrap_or_default();
        if rows.is_empty() {
            println!("No images generated yet.");
        } else {
            println!("Recent images  {}", rows.len());
            print_rows(
                &rows,
                &[
                    "id", "prompt", "provider", "model", "ratio", "status", "created",
                ],
            );
        }
        return;
    }
    let (prompt, ratio) = image::parse_prompt(trimmed);
    if prompt.is_empty() {
        println!("Usage: /image <prompt> [--ratio 16:9]");
        return;
    }
    let paths = LoopPaths::discover();
    let ratio = match ratio {
        Some(value) => value,
        None => json_text(
            &json_setting(&store, "image_config").await,
            "default_ratio",
            "1:1",
        ),
    };
    match image::generate(&store, &paths, &prompt, Some(&ratio)).await {
        Ok(images) => {
            if let Some(first) = images.first() {
                println!(
                    "Generated image `{}` ({ratio}). Open GUI → Images to preview and export.",
                    first.file
                );
            }
        }
        Err(e) => println!("Image generation failed: {e}"),
    }
}

pub(crate) fn db_now() -> String {
    chrono::Utc::now()
        .format("%Y-%m-%d %H:%M:%S%.6f")
        .to_string()
}

pub(crate) fn new_hex_id() -> String {
    uuid::Uuid::new_v4().simple().to_string()
}

fn value_text(value: &serde_json::Value) -> String {
    match value {
        serde_json::Value::String(s) => s.clone(),
        serde_json::Value::Null => String::new(),
        other => other.to_string(),
    }
}

const MACRO_STEP_TYPES: [&str; 8] = [
    "browser",
    "open",
    "wait",
    "condition",
    "loop",
    "approval",
    "notify",
    "output",
];
const MACRO_CONDITION_OPS: [&str; 6] = [
    "equals",
    "not_equals",
    "contains",
    "not_contains",
    "exists",
    "missing",
];
const BROWSER_ACTIONS: [&str; 7] = [
    "navigate",
    "click",
    "type",
    "press",
    "scroll",
    "wait",
    "screenshot",
];
const SECRET_HINTS: [&str; 9] = [
    "password",
    "passwd",
    "secret",
    "token",
    "otp",
    "cvv",
    "card",
    "ssn",
    "security-code",
];

fn validate_macro_steps(
    steps: &serde_json::Value,
    depth: usize,
) -> Result<Vec<serde_json::Value>, String> {
    if depth > 3 {
        return Err("Macro nesting is too deep (max 3)".into());
    }
    let Some(list) = steps.as_array() else {
        return Err("A macro needs at least one step".into());
    };
    if list.is_empty() {
        return Err("A macro needs at least one step".into());
    }
    if list.len() > 200 {
        return Err("A macro supports at most 200 steps".into());
    }
    let mut clean = Vec::new();
    for (i, step) in list.iter().enumerate() {
        let n = i + 1;
        let Some(obj) = step.as_object() else {
            return Err(format!("Step {n} is not an object"));
        };
        let kind = obj
            .get("type")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim()
            .to_ascii_lowercase();
        if !MACRO_STEP_TYPES.contains(&kind.as_str()) {
            return Err(format!(
                "Step {n}: unknown type '{kind}'. Use one of browser, open, wait, condition, loop, approval, notify, output"
            ));
        }
        let mut out = obj.clone();
        out.insert("type".into(), serde_json::Value::String(kind.clone()));
        match kind.as_str() {
            "browser" => {
                let Some(actions) = obj.get("actions").and_then(|v| v.as_array()) else {
                    return Err(format!("Step {n}: browser steps need actions"));
                };
                if actions.is_empty() {
                    return Err(format!("Step {n}: browser steps need actions"));
                }
                for action in actions {
                    let ok = action
                        .as_object()
                        .and_then(|a| a.get("type").and_then(|v| v.as_str()))
                        .map(|t| BROWSER_ACTIONS.contains(&t))
                        .unwrap_or(false);
                    if !ok {
                        return Err(format!("Step {n}: invalid browser action"));
                    }
                }
            }
            "open"
                if obj
                    .get("target")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .is_empty() =>
            {
                return Err(format!("Step {n}: open steps need a target"));
            }
            "condition" => {
                let op = obj.get("op").and_then(|v| v.as_str()).unwrap_or("contains");
                if !MACRO_CONDITION_OPS.contains(&op) {
                    return Err(format!("Step {n}: unknown condition op '{op}'"));
                }
                if obj
                    .get("key")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .is_empty()
                {
                    return Err(format!(
                        "Step {n}: conditions need a key (context, last_output or a variable)"
                    ));
                }
                let then = match obj.get("then") {
                    Some(v) if !v.is_null() => validate_macro_steps(v, depth + 1)?,
                    _ => Vec::new(),
                };
                out.insert("then".into(), serde_json::Value::Array(then));
            }
            "loop" => {
                let limit = obj.get("limit").and_then(|v| v.as_i64()).unwrap_or(3);
                if !(1..=100).contains(&limit) {
                    return Err(format!("Step {n}: loop limit must be 1..100"));
                }
                let nested = validate_macro_steps(
                    obj.get("steps").unwrap_or(&serde_json::Value::Null),
                    depth + 1,
                )?;
                out.insert("limit".into(), serde_json::json!(limit));
                out.insert("steps".into(), serde_json::Value::Array(nested));
            }
            "wait" => {
                let seconds = obj.get("seconds").and_then(|v| v.as_f64()).unwrap_or(1.0);
                if !(0.0..=300.0).contains(&seconds) {
                    return Err(format!("Step {n}: wait must be 0..300 seconds"));
                }
            }
            "notify"
                if obj
                    .get("title")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .is_empty() =>
            {
                return Err(format!("Step {n}: notifications need a title"));
            }
            _ => {}
        }
        clean.push(serde_json::Value::Object(out));
    }
    Ok(clean)
}

fn validate_macro(payload: &serde_json::Value) -> Result<serde_json::Value, String> {
    let Some(obj) = payload.as_object() else {
        return Err("A macro must be a JSON object".into());
    };
    let name = obj
        .get("name")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string();
    if name.is_empty() {
        return Err("A macro needs a name".into());
    }
    let steps = validate_macro_steps(obj.get("steps").unwrap_or(&serde_json::Value::Null), 0)?;
    let inputs_value = obj
        .get("inputs")
        .cloned()
        .unwrap_or_else(|| serde_json::json!([]));
    let Some(inputs_list) = inputs_value.as_array() else {
        return Err("inputs must be a list".into());
    };
    let inputs: Vec<serde_json::Value> = inputs_list
        .iter()
        .map(|v| serde_json::Value::String(value_text(v)))
        .collect();
    let vars_value = obj
        .get("variables")
        .cloned()
        .unwrap_or_else(|| serde_json::json!({}));
    let Some(vars) = vars_value.as_object() else {
        return Err("variables must be an object".into());
    };
    let mut variables = serde_json::Map::new();
    for (k, v) in vars {
        variables.insert(k.clone(), serde_json::Value::String(value_text(v)));
    }
    let tags: Vec<serde_json::Value> = obj
        .get("tags")
        .and_then(|v| v.as_array())
        .map(|a| {
            a.iter()
                .map(|t| serde_json::Value::String(value_text(t)))
                .collect()
        })
        .unwrap_or_default();
    Ok(serde_json::json!({
        "name": name,
        "description": obj.get("description").and_then(|v| v.as_str()).unwrap_or(""),
        "inputs": inputs,
        "variables": variables,
        "steps": steps,
        "tags": tags,
    }))
}

async fn macro_rows(store: &Store) -> Vec<Vec<String>> {
    store
        .query_text("select id, name, description, inputs, variables, steps, tags from operator_macros order by name")
        .await
        .unwrap_or_default()
}

fn find_macro<'a>(rows: &'a [Vec<String>], reference: &str) -> Option<&'a Vec<String>> {
    let reference = reference.trim();
    rows.iter()
        .find(|r| r.first().map(String::as_str) == Some(reference))
        .or_else(|| {
            rows.iter()
                .find(|r| r.get(1).map(String::as_str) == Some(reference))
        })
        .or_else(|| {
            rows.iter().find(|r| {
                r.first()
                    .map(|id| id.starts_with(reference))
                    .unwrap_or(false)
            })
        })
}

fn macro_interpolate(
    value: &str,
    context: &serde_json::Map<String, serde_json::Value>,
) -> Result<String, String> {
    let mut out = String::new();
    let mut rest = value;
    while let Some(start) = rest.find("${") {
        out.push_str(&rest[..start]);
        let after = &rest[start + 2..];
        let Some(end) = after.find('}') else {
            out.push_str("${");
            rest = after;
            continue;
        };
        let name = &after[..end];
        let valid = !name.is_empty()
            && name
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '.' || c == '-');
        if valid {
            let Some(val) = context.get(name) else {
                return Err(format!("Macro variable '${{{name}}}' has no value"));
            };
            out.push_str(&value_text(val));
        } else {
            out.push_str("${");
            out.push_str(name);
            out.push('}');
        }
        rest = &after[end + 1..];
    }
    out.push_str(rest);
    Ok(out)
}

async fn run_macro_steps(
    store: &Store,
    steps: &[serde_json::Value],
    context: &serde_json::Map<String, serde_json::Value>,
    approved: bool,
    outputs: &mut Vec<serde_json::Value>,
    last: &mut String,
) -> Result<(), String> {
    for step in steps {
        let kind = step.get("type").and_then(|v| v.as_str()).unwrap_or("");
        match kind {
            "browser" | "open" => {
                return Err(format!(
                    "{kind} steps need computer use; not ported to the Rust CLI yet"
                ));
            }
            "wait" => {
                let seconds = step
                    .get("seconds")
                    .and_then(|v| v.as_f64())
                    .unwrap_or(1.0)
                    .clamp(0.0, 300.0);
                tokio::time::sleep(std::time::Duration::from_secs_f64(seconds)).await;
            }
            "approval" => {
                if !approved {
                    return Err(format!(
                        "Approval needed: {}",
                        step.get("message")
                            .and_then(|v| v.as_str())
                            .unwrap_or("macro approval step")
                    ));
                }
            }
            "notify" => {
                let title = macro_interpolate(
                    step.get("title")
                        .and_then(|v| v.as_str())
                        .unwrap_or("Macro"),
                    context,
                )?;
                let body = macro_interpolate(
                    step.get("body").and_then(|v| v.as_str()).unwrap_or(""),
                    context,
                )?;
                let level = step
                    .get("level")
                    .and_then(|v| v.as_str())
                    .filter(|l| ["info", "success", "warning", "error"].contains(l))
                    .unwrap_or("info");
                let id = new_hex_id();
                let title: String = title.chars().take(300).collect();
                let body: String = body.chars().take(8000).collect();
                let sql = format!(
                    "insert into operator_notifications (id, kind, title, body, level, source, read, created_at) values ({}, 'macro', {}, {}, {}, 'macro', 0, {})",
                    sql_text(&id),
                    sql_text(&title),
                    sql_text(&body),
                    sql_text(level),
                    sql_text(&db_now()),
                );
                store.execute(&sql).await.map_err(|e| e.to_string())?;
                *last = title.clone();
                outputs.push(serde_json::json!({
                    "id": id,
                    "kind": "macro",
                    "title": title,
                    "body": body,
                    "level": level,
                }));
            }
            "output" => {
                let text = macro_interpolate(
                    step.get("value").and_then(|v| v.as_str()).unwrap_or(""),
                    context,
                )?;
                *last = text.clone();
                outputs.push(serde_json::json!({ "output": text }));
            }
            "condition" => {
                let key = step.get("key").and_then(|v| v.as_str()).unwrap_or("");
                let left = context
                    .get(key)
                    .map(value_text)
                    .unwrap_or_else(|| last.clone());
                let right = macro_interpolate(
                    step.get("value").and_then(|v| v.as_str()).unwrap_or(""),
                    context,
                )?;
                let op = step
                    .get("op")
                    .and_then(|v| v.as_str())
                    .unwrap_or("contains");
                let passed = match op {
                    "equals" => left == right,
                    "not_equals" => left != right,
                    "contains" => left.to_lowercase().contains(&right.to_lowercase()),
                    "not_contains" => !left.to_lowercase().contains(&right.to_lowercase()),
                    "exists" => !left.trim().is_empty(),
                    "missing" => left.trim().is_empty(),
                    _ => false,
                };
                if !passed {
                    break;
                }
                if let Some(then) = step.get("then").and_then(|v| v.as_array()) {
                    if !then.is_empty() {
                        Box::pin(run_macro_steps(
                            store, then, context, approved, outputs, last,
                        ))
                        .await?;
                    }
                }
            }
            "loop" => {
                let limit = step.get("limit").and_then(|v| v.as_i64()).unwrap_or(3);
                let nested = step
                    .get("steps")
                    .and_then(|v| v.as_array())
                    .cloned()
                    .unwrap_or_default();
                for iteration in 1..=limit {
                    let mut inner = context.clone();
                    inner.insert(
                        "iteration".into(),
                        serde_json::Value::String(iteration.to_string()),
                    );
                    Box::pin(run_macro_steps(
                        store, &nested, &inner, approved, outputs, last,
                    ))
                    .await?;
                }
            }
            _ => {}
        }
    }
    Ok(())
}

async fn macro_run(store: &Store, row: &[String], rest: &str) {
    let name = row.get(1).cloned().unwrap_or_default();
    let description = row.get(2).cloned().unwrap_or_default();
    let steps: Vec<serde_json::Value> = row
        .get(5)
        .and_then(|raw| serde_json::from_str(raw).ok())
        .unwrap_or_default();
    let mut context = serde_json::Map::new();
    if let Some(vars) = row
        .get(4)
        .and_then(|raw| serde_json::from_str::<serde_json::Value>(raw).ok())
        .and_then(|v| v.as_object().cloned())
    {
        for (k, v) in vars {
            context.insert(k, v);
        }
    }
    let mut approved = false;
    let mut given: Vec<(String, String)> = Vec::new();
    for token in rest.split_whitespace() {
        if token == "--approve" {
            approved = true;
        } else if let Some((k, v)) = token.split_once('=') {
            given.push((k.to_string(), v.to_string()));
        }
    }
    let declared: Vec<String> = row
        .get(3)
        .and_then(|raw| serde_json::from_str::<Vec<String>>(raw).ok())
        .unwrap_or_default();
    let missing: Vec<String> = declared
        .iter()
        .filter(|name| !given.iter().any(|(k, _)| k == *name))
        .cloned()
        .collect();
    if !missing.is_empty() {
        println!("Missing macro inputs: {}", missing.join(", "));
        return;
    }
    for (k, v) in given {
        context.insert(k, serde_json::Value::String(v));
    }
    let task_id = new_hex_id();
    let now = db_now();
    let task_steps: Vec<serde_json::Value> = steps
        .iter()
        .enumerate()
        .map(|(i, s)| {
            serde_json::json!({
                "title": format!("Step {}: {}", i + 1, s.get("type").and_then(|v| v.as_str()).unwrap_or("")),
                "status": "pending",
            })
        })
        .collect();
    let insert_task = format!(
        "insert into operator_tasks (id, name, objective, kind, status, agent, environment, steps, current_step, retries, paused, cancelled, checkpoint, result, error, created_at, started_at) values ({}, {}, {}, 'macro', 'RUNNING', 'operator', 'computer', {}, 0, 0, 0, 0, '{{}}', '{{}}', '', {}, {})",
        sql_text(&task_id),
        sql_text(&format!("Macro: {name}")),
        sql_text(&description),
        sql_text(&serde_json::Value::Array(task_steps).to_string()),
        sql_text(&now),
        sql_text(&now),
    );
    if let Err(e) = store.execute(&insert_task).await {
        println!("Could not create the macro task: {e}");
        return;
    }
    let mut outputs = Vec::new();
    let mut last = String::new();
    let result = run_macro_steps(store, &steps, &context, approved, &mut outputs, &mut last).await;
    let (status, error) = match &result {
        Ok(()) => ("COMPLETED", String::new()),
        Err(e) => ("FAILED", e.clone()),
    };
    let payload = serde_json::json!({ "ok": result.is_ok(), "error": error, "outputs": outputs });
    let update = format!(
        "update operator_tasks set status = {}, error = {}, result = {}, finished_at = {} where id = {}",
        sql_text(status),
        sql_text(&error),
        sql_text(&payload.to_string()),
        sql_text(&db_now()),
        sql_text(&task_id),
    );
    let _ = store.execute(&update).await;
    println!("Macro `{name}` (task {}) {status}", &task_id[..8]);
    for item in &outputs {
        if let Some(text) = item.get("output") {
            println!("  output: {}", value_text(text));
        } else if let Some(title) = item.get("title") {
            println!("  notify: {}", value_text(title));
        }
    }
    if !error.is_empty() {
        println!("  error: {error}");
    }
}

async fn macro_command(args: &str) {
    let raw = args.trim();
    let sub = raw
        .split_whitespace()
        .next()
        .unwrap_or("list")
        .to_ascii_lowercase();
    let rest = raw[raw.split_whitespace().next().map(str::len).unwrap_or(0)..].trim();
    match sub.as_str() {
        "list" => {
            let Some(store) = read_db().await else {
                println!("Could not open the database.");
                return;
            };
            let rows = macro_rows(&store).await;
            if rows.is_empty() {
                println!("No macros saved yet.");
                println!("Run: /macro create {{\"name\": ..., \"steps\": [...]}}");
                return;
            }
            println!("Macros  {}", rows.len());
            for row in &rows {
                let id: String = row.first().cloned().unwrap_or_default();
                let name = row.get(1).cloned().unwrap_or_default();
                let steps = row
                    .get(5)
                    .and_then(|s| serde_json::from_str::<serde_json::Value>(s).ok())
                    .and_then(|v| v.as_array().map(Vec::len))
                    .unwrap_or(0);
                let inputs: Vec<String> = row
                    .get(3)
                    .and_then(|s| serde_json::from_str(s).ok())
                    .unwrap_or_default();
                let suffix = if inputs.is_empty() {
                    String::new()
                } else {
                    format!(" - inputs: {}", inputs.join(", "))
                };
                println!(
                    "  {} - {name} - {steps} step(s){suffix}",
                    id.chars().take(8).collect::<String>()
                );
            }
            println!("\nRun: /macro run <name|id> [key=value ...] --approve - create: /macro create {{json}}.");
        }
        "show" => {
            let Some(store) = read_db().await else {
                println!("Could not open the database.");
                return;
            };
            let rows = macro_rows(&store).await;
            let Some(row) = find_macro(&rows, rest) else {
                println!("Macro not found.");
                return;
            };
            let parse = |i: usize, fallback: &str| {
                row.get(i)
                    .and_then(|s| serde_json::from_str::<serde_json::Value>(s).ok())
                    .unwrap_or_else(|| serde_json::json!(fallback))
            };
            let item = serde_json::json!({
                "id": row.first(),
                "name": row.get(1),
                "description": row.get(2),
                "inputs": parse(3, "[]"),
                "variables": parse(4, "{}"),
                "steps": parse(5, "[]"),
                "tags": parse(6, "[]"),
            });
            match serde_json::to_string_pretty(&item) {
                Ok(text) => println!("{}", text.chars().take(8000).collect::<String>()),
                Err(e) => println!("error: {e}"),
            }
        }
        "delete" | "rm" => {
            let Some(store) = write_db().await else {
                println!("Could not open the database for writing.");
                return;
            };
            let rows = macro_rows(&store).await;
            let Some(row) = find_macro(&rows, rest) else {
                println!("Macro not found.");
                return;
            };
            let Some(id) = row.first().and_then(|i| safe_id(i)) else {
                println!("Macro id is not valid.");
                return;
            };
            match store
                .execute(&format!(
                    "delete from operator_macros where id = {}",
                    sql_text(id)
                ))
                .await
            {
                Ok(_) => println!(
                    "Deleted macro `{}`.",
                    row.get(1).cloned().unwrap_or_default()
                ),
                Err(e) => println!("error: {e}"),
            }
        }
        "create" => {
            if rest.is_empty() {
                println!("Usage: /macro create {{\"name\": ..., \"steps\": [...]}}");
                return;
            }
            let payload: serde_json::Value = match serde_json::from_str(rest) {
                Ok(v) => v,
                Err(e) => {
                    println!("Invalid JSON: {e}");
                    return;
                }
            };
            let clean = match validate_macro(&payload) {
                Ok(v) => v,
                Err(e) => {
                    println!("error: {e}");
                    return;
                }
            };
            let Some(store) = write_db().await else {
                println!("Could not open the database for writing.");
                return;
            };
            let rows = macro_rows(&store).await;
            let name = clean
                .get("name")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            if rows
                .iter()
                .any(|r| r.get(1).map(String::as_str) == Some(name.as_str()))
            {
                println!("A macro with that name already exists");
                return;
            }
            let id = new_hex_id();
            let now = db_now();
            let field = |key: &str| {
                clean
                    .get(key)
                    .cloned()
                    .unwrap_or(serde_json::Value::Null)
                    .to_string()
            };
            let sql = format!(
                "insert into operator_macros (id, name, description, inputs, variables, steps, tags, created_at, updated_at) values ({}, {}, {}, {}, {}, {}, {}, {}, {})",
                sql_text(&id),
                sql_text(&name),
                sql_text(clean.get("description").and_then(|v| v.as_str()).unwrap_or("")),
                sql_text(&field("inputs")),
                sql_text(&field("variables")),
                sql_text(&field("steps")),
                sql_text(&field("tags")),
                sql_text(&now),
                sql_text(&now),
            );
            match store.execute(&sql).await {
                Ok(_) => println!("Created macro `{name}` ({}).", &id[..8]),
                Err(e) => println!("error: {e}"),
            }
        }
        "run" => {
            let mut parts = rest.splitn(2, char::is_whitespace);
            let reference = parts.next().unwrap_or("").trim();
            let extra = parts.next().unwrap_or("").trim();
            if reference.is_empty() {
                println!("Usage: /macro run <name|id> [key=value ...] --approve");
                return;
            }
            let Some(store) = write_db().await else {
                println!("Could not open the database for writing.");
                return;
            };
            let rows = macro_rows(&store).await;
            let Some(row) = find_macro(&rows, reference).cloned() else {
                println!("Macro not found.");
                return;
            };
            macro_run(&store, &row, extra).await;
        }
        other => {
            println!("Unknown /macro subcommand `{other}`. Try list, show, create, delete or run.")
        }
    }
}

fn record_actions(events: &serde_json::Value) -> Vec<serde_json::Value> {
    events
        .as_array()
        .map(|list| {
            list.iter()
                .filter_map(|e| {
                    let kind = e.get("type").and_then(|v| v.as_str())?;
                    if !BROWSER_ACTIONS.contains(&kind) {
                        return None;
                    }
                    Some(serde_json::json!({
                        "type": kind,
                        "target": e.get("target").and_then(|v| v.as_str()).unwrap_or(""),
                        "value": e.get("value").and_then(|v| v.as_str()).unwrap_or(""),
                        "description": e.get("description").and_then(|v| v.as_str()).unwrap_or(""),
                    }))
                })
                .collect()
        })
        .unwrap_or_default()
}

fn record_script(actions: &[serde_json::Value]) -> String {
    let quote = |s: &str| serde_json::to_string(s).unwrap_or_else(|_| "\"\"".to_string());
    let mut lines = vec![
        "\"\"\"Generated by LOOP workflow recorder. Review before running.\"\"\"".to_string(),
        "import asyncio".to_string(),
        String::new(),
        "from playwright.async_api import async_playwright".to_string(),
        String::new(),
        String::new(),
        "async def main() -> None:".to_string(),
        "    async with async_playwright() as p:".to_string(),
        "        browser = await p.chromium.launch(headless=True)".to_string(),
        "        page = await browser.new_page()".to_string(),
    ];
    for a in actions {
        let kind = a.get("type").and_then(|v| v.as_str()).unwrap_or("");
        let target = a.get("target").and_then(|v| v.as_str()).unwrap_or("");
        let value = a.get("value").and_then(|v| v.as_str()).unwrap_or("");
        match kind {
            "navigate" => lines.push(format!("        await page.goto({})", quote(target))),
            "click" => lines.push(format!("        await page.click({})", quote(target))),
            "type" => {
                if value == "[redacted]" {
                    lines.push(format!(
                        "        # REDACTED: fill {} manually",
                        quote(target)
                    ));
                } else {
                    lines.push(format!(
                        "        await page.fill({}, {})",
                        quote(target),
                        quote(value)
                    ));
                }
            }
            "press" => {
                let key = if value.is_empty() { "Enter" } else { value };
                lines.push(format!("        await page.keyboard.press({})", quote(key)));
            }
            "scroll" => {
                let amount = value.parse::<f64>().unwrap_or(600.0) as i64;
                lines.push(format!("        await page.mouse.wheel(0, {amount})"));
            }
            "wait" => {
                let seconds = value.parse::<f64>().unwrap_or(1.0);
                lines.push(format!(
                    "        await page.wait_for_timeout(int({seconds} * 1000))"
                ));
            }
            "screenshot" => lines.push(
                "        await page.screenshot(path='screenshot.png', full_page=True)".to_string(),
            ),
            _ => {}
        }
        lines.push("        await page.wait_for_timeout(150)".to_string());
    }
    lines.push("        await browser.close()".to_string());
    lines.push(String::new());
    lines.push(String::new());
    lines.push("if __name__ == '__main__':".to_string());
    lines.push("    asyncio.run(main())".to_string());
    lines.push(String::new());
    lines.join("\n")
}

fn record_instruction(actions: &[serde_json::Value]) -> String {
    let mut parts = Vec::new();
    for a in actions {
        let kind = a.get("type").and_then(|v| v.as_str()).unwrap_or("");
        let target = a.get("target").and_then(|v| v.as_str()).unwrap_or("");
        let value = a.get("value").and_then(|v| v.as_str()).unwrap_or("");
        match kind {
            "navigate" => parts.push(format!("Open {target}")),
            "click" => parts.push(format!("click \"{target}\"")),
            "type" => {
                if value == "[redacted]" {
                    parts.push(format!("type \"[redacted]\" into \"{target}\""));
                } else {
                    parts.push(format!("type \"{value}\" into \"{target}\""));
                }
            }
            "press" => parts.push(format!("press \"{value}\"")),
            "scroll" => {
                let amount = value.parse::<f64>().unwrap_or(600.0).abs() as i64;
                parts.push(format!("scroll down {amount}"));
            }
            "wait" => parts.push(format!("wait {value}")),
            "screenshot" => parts.push("take a screenshot".to_string()),
            _ => {}
        }
    }
    if parts.is_empty() {
        "The recording is empty.".to_string()
    } else {
        format!("{}.", parts.join("; "))
    }
}

async fn record_rows(store: &Store) -> Vec<Vec<String>> {
    store
        .query_text("select id, name, status, events, redacted, workflow_id, created_at from operator_recordings order by created_at desc")
        .await
        .unwrap_or_default()
}

fn find_recording<'a>(rows: &'a [Vec<String>], reference: &str) -> Option<&'a Vec<String>> {
    rows.iter()
        .find(|r| r.first().map(String::as_str) == Some(reference))
        .or_else(|| {
            rows.iter().find(|r| {
                r.first()
                    .map(|id| id.starts_with(reference))
                    .unwrap_or(false)
            })
        })
}

fn find_active_recording(rows: &[Vec<String>]) -> Option<&Vec<String>> {
    rows.iter()
        .find(|r| matches!(r.get(2).map(String::as_str), Some("recording" | "paused")))
}

async fn record_command(args: &str) {
    let raw = args.trim();
    let tokens: Vec<&str> = raw.split_whitespace().collect();
    let sub = tokens
        .first()
        .copied()
        .unwrap_or("list")
        .to_ascii_lowercase();
    let rest = tokens.first().map(|t| raw[t.len()..].trim()).unwrap_or("");
    match sub.as_str() {
        "list" => {
            let Some(store) = read_db().await else {
                println!("Could not open the database.");
                return;
            };
            let rows = record_rows(&store).await;
            if rows.is_empty() {
                println!("No recordings yet.");
                return;
            }
            println!("Recordings  {}", rows.len());
            for row in &rows {
                let id: String = row.first().cloned().unwrap_or_default();
                let events: Vec<serde_json::Value> = row
                    .get(3)
                    .and_then(|s| serde_json::from_str(s).ok())
                    .unwrap_or_default();
                println!(
                    "  {} - {} - {} - {} event(s) - {} redacted",
                    id.chars().take(8).collect::<String>(),
                    row.get(1).cloned().unwrap_or_default(),
                    row.get(2).cloned().unwrap_or_default(),
                    events.len(),
                    row.get(4).cloned().unwrap_or_default(),
                );
            }
            if let Some(active) = find_active_recording(&rows) {
                let id: String = active.first().cloned().unwrap_or_default();
                println!(
                    "\nActive: {} ({}).",
                    id.chars().take(8).collect::<String>(),
                    active.get(2).cloned().unwrap_or_default()
                );
            }
            println!("\nStart: /record start <name> - stop: /record stop - save: /record save <name>.");
        }
        "start" => {
            let Some(store) = write_db().await else {
                println!("Could not open the database for writing.");
                return;
            };
            let rows = record_rows(&store).await;
            if let Some(active) = find_active_recording(&rows) {
                println!(
                    "Recording '{}' is already {}. Stop it first.",
                    active.get(1).cloned().unwrap_or_default(),
                    active.get(2).cloned().unwrap_or_default()
                );
                return;
            }
            let name = if rest.is_empty() { "Recording" } else { rest };
            let id = new_hex_id();
            let now = db_now();
            let sql = format!(
                "insert into operator_recordings (id, name, status, events, redacted, workflow_id, created_at, updated_at) values ({}, {}, 'recording', '[]', 0, '', {}, {})",
                sql_text(&id),
                sql_text(name),
                sql_text(&now),
                sql_text(&now),
            );
            match store.execute(&sql).await {
                Ok(_) => println!(
                    "Recording `{}` started. Add events with /record add ... then /record save.",
                    &id[..8]
                ),
                Err(e) => println!("error: {e}"),
            }
        }
        "pause" | "resume" | "stop" => {
            let Some(store) = write_db().await else {
                println!("Could not open the database for writing.");
                return;
            };
            let rows = record_rows(&store).await;
            let Some(active) = find_active_recording(&rows) else {
                println!("No active recording");
                return;
            };
            let Some(id) = active.first().and_then(|i| safe_id(i)) else {
                println!("Recording id is not valid.");
                return;
            };
            let status = match sub.as_str() {
                "pause" => "paused",
                "resume" => "recording",
                _ => "stopped",
            };
            let sql = format!(
                "update operator_recordings set status = {}, updated_at = {} where id = {}",
                sql_text(status),
                sql_text(&db_now()),
                sql_text(id),
            );
            match store.execute(&sql).await {
                Ok(_) => println!("Recording `{}` is now {status}.", &id[..8]),
                Err(e) => println!("error: {e}"),
            }
        }
        "add" => {
            if tokens.len() < 3 {
                println!("Usage: /record add <type> <target> [:: value]");
                return;
            }
            let kind = tokens[1].to_ascii_lowercase();
            if !BROWSER_ACTIONS.contains(&kind.as_str()) {
                println!(
                    "Unsupported action '{}'. Use one of navigate, click, type, press, scroll, wait, screenshot",
                    tokens[1]
                );
                return;
            }
            let remainder = raw.splitn(3, char::is_whitespace).nth(2).unwrap_or("");
            let (target, value) = match remainder.split_once("::") {
                Some((t, v)) => (t.trim(), v.trim()),
                None => (remainder.trim(), ""),
            };
            let description = format!("{kind} {target}");
            let hint = format!("{target} {description}").to_lowercase();
            let secret = kind == "type" && SECRET_HINTS.iter().any(|h| hint.contains(h));
            let value = if secret { "[redacted]" } else { value };
            let Some(store) = write_db().await else {
                println!("Could not open the database for writing.");
                return;
            };
            let rows = record_rows(&store).await;
            let Some(row) = rows
                .iter()
                .find(|r| r.get(2).map(String::as_str) == Some("recording"))
            else {
                println!("Recording is not active");
                return;
            };
            let Some(id) = row.first().and_then(|i| safe_id(i)) else {
                println!("Recording id is not valid.");
                return;
            };
            let mut events: Vec<serde_json::Value> = row
                .get(3)
                .and_then(|s| serde_json::from_str(s).ok())
                .unwrap_or_default();
            events.push(serde_json::json!({
                "type": kind,
                "target": target,
                "value": value,
                "description": description,
                "url": "",
                "sensitive": secret,
                "ts": chrono::Utc::now().to_rfc3339(),
            }));
            let redacted: i64 = row
                .get(4)
                .and_then(|s| s.parse().ok())
                .unwrap_or(0)
                + i64::from(secret);
            let sql = format!(
                "update operator_recordings set events = {}, redacted = {redacted}, updated_at = {} where id = {}",
                sql_text(&serde_json::Value::Array(events.clone()).to_string()),
                sql_text(&db_now()),
                sql_text(id),
            );
            match store.execute(&sql).await {
                Ok(_) => println!("Recorded {kind}. {} event(s) so far.", events.len()),
                Err(e) => println!("error: {e}"),
            }
        }
        "show" | "script" | "instruction" | "save" | "replay" => {
            let reference = if sub == "save" {
                rest
            } else {
                tokens.get(1).copied().unwrap_or("")
            };
            let Some(store) = read_db().await else {
                println!("Could not open the database.");
                return;
            };
            let rows = record_rows(&store).await;
            let row = if sub == "save" {
                find_active_recording(&rows).cloned().or_else(|| {
                    rows.iter()
                        .find(|r| r.get(2).map(String::as_str) == Some("stopped"))
                        .cloned()
                })
            } else {
                find_recording(&rows, reference).cloned()
            };
            let Some(row) = row else {
                if sub == "save" {
                    println!("No recording to save.");
                } else {
                    println!("Recording not found.");
                }
                return;
            };
            let events: serde_json::Value = row
                .get(3)
                .and_then(|s| serde_json::from_str(s).ok())
                .unwrap_or_else(|| serde_json::json!([]));
            match sub.as_str() {
                "show" => {
                    let item = serde_json::json!({
                        "id": row.first(),
                        "name": row.get(1),
                        "status": row.get(2),
                        "events": events,
                        "event_count": events.as_array().map(Vec::len).unwrap_or(0),
                        "redacted": row.get(4),
                        "workflow_id": row.get(5),
                        "created_at": row.get(6),
                    });
                    match serde_json::to_string_pretty(&item) {
                        Ok(text) => println!("{}", text.chars().take(8000).collect::<String>()),
                        Err(e) => println!("error: {e}"),
                    }
                }
                "script" => {
                    println!("{}", record_script(&record_actions(&events)));
                }
                "instruction" => {
                    println!("{}", record_instruction(&record_actions(&events)));
                }
                "replay" => {
                    println!("/record replay needs the browser engine; not ported to the Rust CLI yet. The Python app still has it. Saved recordings can be replayed there.");
                }
                _ => {
                    // save
                    let actions = record_actions(&events);
                    if actions.is_empty() {
                        println!("Nothing to save: the recording has no browser actions");
                        return;
                    }
                    let note = if actions
                        .iter()
                        .any(|a| a.get("value").and_then(|v| v.as_str()) == Some("[redacted]"))
                    {
                        "One or more fields were redacted. Fill those fields manually when the workflow reaches them."
                    } else {
                        "Review the recorded browser actions before the first run."
                    };
                    let steps = serde_json::json!([
                        { "type": "approval", "message": note },
                        { "type": "browser", "actions": actions },
                    ]);
                    let name = if rest.is_empty() {
                        row.get(1).cloned().unwrap_or_default()
                    } else {
                        rest.to_string()
                    };
                    let Some(recording_id) = row.first().and_then(|i| safe_id(i)) else {
                        println!("Recording id is not valid.");
                        return;
                    };
                    let count = events.as_array().map(Vec::len).unwrap_or(0);
                    let Some(store) = write_db().await else {
                        println!("Could not open the database for writing.");
                        return;
                    };
                    let workflow_id = new_hex_id();
                    let now = db_now();
                    let trigger = serde_json::json!({
                        "type": "manual",
                        "tags": [],
                        "source": "recording",
                        "recording_id": recording_id,
                    });
                    let insert = format!(
                        "insert into workflows (id, name, description, trigger, steps, enabled, created_at, updated_at) values ({}, {}, {}, {}, {}, 1, {}, {})",
                        sql_text(&workflow_id),
                        sql_text(&name),
                        sql_text(&format!("Recorded workflow with {count} events")),
                        sql_text(&trigger.to_string()),
                        sql_text(&steps.to_string()),
                        sql_text(&now),
                        sql_text(&now),
                    );
                    if let Err(e) = store.execute(&insert).await {
                        println!("error: {e}");
                        return;
                    }
                    let update = format!(
                        "update operator_recordings set workflow_id = {}, status = 'stopped', updated_at = {} where id = {}",
                        sql_text(&workflow_id),
                        sql_text(&now),
                        sql_text(recording_id),
                    );
                    let _ = store.execute(&update).await;
                    println!(
                        "Saved workflow `{}` ({name}) with {} step(s). Running it needs the browser engine; not ported to the Rust CLI yet.",
                        &workflow_id[..8],
                        steps.as_array().map(Vec::len).unwrap_or(0)
                    );
                }
            }
        }
        other => println!(
            "Unknown /record subcommand `{other}`. Try start, pause, resume, stop, add, save, list, show, script or instruction."
        ),
    }
}

fn print_help() {
    use commands::State;
    println!("ready commands");
    for command in commands::COMMANDS
        .iter()
        .filter(|c| c.state == State::Ready)
    {
        println!("  {:<22} {}", command.signature(), command.description);
    }
    let later: Vec<String> = commands::COMMANDS
        .iter()
        .filter(|c| c.state == State::NotPorted)
        .map(|c| format!("/{}", c.name))
        .collect();
    println!("\nnot ported yet (they work in the Python app)");
    println!("  {}", later.join("  "));
}

async fn history_command(
    chat: &mut Chat,
    store: Option<&Store>,
    conversation_id: &mut Option<String>,
    args: &str,
) -> Result<()> {
    let Some(store) = store else {
        println!("Messages are not saved in this chat. Start with --save or --conversation <id>.");
        return Ok(());
    };
    if args.is_empty() {
        for chat_row in store.list_conversations(10).await? {
            let title = chat_row.title.unwrap_or_else(|| "(untitled)".into());
            println!("{:<32}  {}", chat_row.id, title);
        }
        println!("\nUse /history <id> to resume one.");
        return Ok(());
    }
    let messages = store.list_messages(args).await?;
    if messages.is_empty() {
        println!("Conversation {args} has no messages, or does not exist.");
        return Ok(());
    }
    chat.clear_history();
    for message in &messages {
        chat.seed(message.role, message.content.clone());
    }
    *conversation_id = Some(args.to_string());
    println!("Resumed {args} with {} message(s).", messages.len());
    Ok(())
}

fn status_command(chat: &Chat, model: &str) {
    let shown = chat.model().unwrap_or(model);
    println!("model    {shown}");
    println!("turns    {}", chat.history().len());
    let engines = loop_security::detected_engines();
    if engines.is_empty() {
        println!("engines  none");
    } else {
        let names: Vec<&str> = engines.iter().map(|e| e.name()).collect();
        println!("engines  {}", names.join(", "));
    }
    for line in loop_security::engine::missing_engines() {
        println!("not run  {line}");
    }
}

fn scan_summary(path: &Path) {
    let report = match loop_security::scan_file_auto(path) {
        Ok(report) => report,
        Err(e) => {
            println!("error: {e}");
            return;
        }
    };
    println!("file     {}", report.name);
    println!("sha256   {}", report.sha256);
    println!("kind     {}", report.kind_name);
    println!("verdict  {}", report.verdict.as_str());
    for finding in &report.findings {
        println!("  [{:<8}] {}", finding.severity.as_str(), finding.title);
    }
    if report.engines.is_empty() {
        println!("engines  none ran, so this is not a clean result");
    } else {
        println!("engines  {}", report.engines.join(", "));
    }
}

/// Split a command line into a program and its arguments, with quotes.
fn split_command(line: &str) -> (String, Vec<String>) {
    let mut parts: Vec<String> = Vec::new();
    let mut current = String::new();
    let mut quote: Option<char> = None;
    for ch in line.chars() {
        match (quote, ch) {
            (Some(q), c) if c == q => quote = None,
            (Some(_), c) => current.push(c),
            (None, '"') | (None, '\'') => quote = Some(ch),
            (None, c) if c.is_whitespace() => {
                if !current.is_empty() {
                    parts.push(std::mem::take(&mut current));
                }
            }
            (None, c) => current.push(c),
        }
    }
    if !current.is_empty() {
        parts.push(current);
    }
    if parts.is_empty() {
        return (String::new(), Vec::new());
    }
    let program = parts.remove(0);
    (program, parts)
}

async fn run_command(line: &str) -> Result<()> {
    let (program, args) = split_command(line);
    if program.is_empty() {
        println!("Give a program: /run <program> [args]");
        return Ok(());
    }
    println!("run      {program} {}", args.join(" "));
    // The human at the terminal approves each program, like the agent does.
    let tools = loop_tools::Tools::new(
        std::env::current_dir()?,
        loop_tools::permissions::Policy::new(Box::new(TerminalApprover)),
    );
    let spec = loop_tools::shell::CommandSpec::new(program, args);
    let result = match tools.shell().run(&spec).await {
        Ok(result) => result,
        Err(e) => {
            println!("error: {e}");
            return Ok(());
        }
    };
    println!("\n{}", result.summary);
    if !result.output.is_empty() {
        println!("\n{}", result.output);
    }
    if result.truncated {
        println!("\n(output was cut)");
    }
    Ok(())
}

fn default_export_name() -> PathBuf {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    PathBuf::from(format!("loop-transcript-{secs}.md"))
}

fn write_transcript(path: &Path, transcript: &[(String, String)]) -> Result<()> {
    let mut text = String::from("# LOOP chat\n\n");
    for (question, answer) in transcript {
        text.push_str(&format!("**you:** {question}\n\n**loop:** {answer}\n\n"));
    }
    if transcript.is_empty() {
        text.push_str("(no turns yet)\n");
    }
    std::fs::write(path, text).with_context(|| format!("write {}", path.display()))?;
    Ok(())
}

/// Check the criteria in a JSON file and print the report.
fn verify(
    criteria: &Path,
    root: Option<PathBuf>,
    task: Option<String>,
    json: bool,
    yes: bool,
) -> Result<()> {
    let text = std::fs::read_to_string(criteria)
        .with_context(|| format!("read {}", criteria.display()))?;
    let list: Vec<loop_core::AcceptanceCriterion> = serde_json::from_str(&text)
        .with_context(|| format!("{} is not a JSON list of criteria", criteria.display()))?;
    let root = match root {
        Some(root) => root,
        None => std::env::current_dir()?,
    };
    let root = root.canonicalize().unwrap_or(root);
    let name = task.unwrap_or_else(|| "task".to_string());
    let mut approver = |program: &str, args: &[String]| -> bool {
        if yes {
            return true;
        }
        use std::io::BufRead;
        print!(
            "\nrun \"{program} {}\" in {}? [y/N]: ",
            args.join(" "),
            root.display()
        );
        let _ = stdout().flush();
        let mut line = String::new();
        if std::io::stdin().lock().read_line(&mut line).is_err() {
            return false;
        }
        matches!(line.trim().to_ascii_lowercase().as_str(), "y" | "yes")
    };
    let report = loop_verifier::report_approved(&name, 1, &root, list, &mut approver);

    if json {
        println!(
            "{}",
            serde_json::to_string_pretty(&report)
                .unwrap_or_else(|e| format!("{{\"error\":\"{e}\"}}"))
        );
    } else {
        println!("root     {}", root.display());
        println!("status   {:?}", report.status);
        for item in &report.criteria {
            println!("\n[{:<7}] {}", item.status.as_str(), item.requirement);
            println!("  method  {}", item.method);
            if let Some(actual) = &item.actual {
                println!("  actual  {actual}");
            }
        }
        println!("\nA criterion passes only with evidence from a real check.");
    }

    let code = match report.status {
        loop_core::VerificationStatus::Passed => 0,
        loop_core::VerificationStatus::Failed => 2,
        _ => 3,
    };
    if code != 0 {
        std::process::exit(code);
    }
    Ok(())
}

/// Open the chat screen and show the saved sessions.
async fn ui(db_path: &Path) -> Result<()> {
    let store = Store::open(db_path).await?;
    let mut app = loop_tui::App::new();
    let mut sessions = Vec::new();
    for chat in store.list_conversations(50).await? {
        sessions.push(loop_tui::SessionRow {
            id: chat.id,
            title: chat.title.unwrap_or_else(|| "(untitled)".into()),
            when: chat.updated_at.unwrap_or_default(),
            agent: chat.agent.unwrap_or_else(|| "-".into()),
        });
    }
    app.model = store
        .default_provider()
        .await
        .map(|row| {
            if row.default_model.is_empty() {
                row.fallback_model
            } else {
                row.default_model
            }
        })
        .unwrap_or_else(|_| "-".into());
    if let Some(first) = sessions.first() {
        let messages = store.list_messages(&first.id).await?;
        for message in messages {
            let who = match message.role {
                Role::User => "you",
                Role::Assistant => "loop",
                _ => "note",
            };
            app = app.with_line(who, &message.content);
        }
    }
    app = app.with_sessions(sessions);

    // One thread owns the chat with the model. The screen sends a command and
    // reads the answer back in steps, so a slow answer does not freeze the
    // screen.
    let mut bridge = None;
    match build_client(db_path, None, None, "openai", None, None).await {
        Ok(client) => {
            let model = client.config().model_or(None);
            let mut chat = Chat::new(
                client,
                if model.is_empty() {
                    None
                } else {
                    Some(model.clone())
                },
                "You are LOOP, a careful coding assistant. Answer briefly.",
            );
            let (command_tx, command_rx) = std::sync::mpsc::channel::<loop_tui::Command>();
            let (update_tx, update_rx) = std::sync::mpsc::channel::<loop_tui::Update>();
            let db_for_worker = db_path.to_path_buf();
            let model_for_worker = if model.is_empty() {
                app.model.clone()
            } else {
                model
            };
            std::thread::spawn(move || {
                let runtime = match tokio::runtime::Builder::new_current_thread()
                    .enable_all()
                    .build()
                {
                    Ok(runtime) => runtime,
                    Err(e) => {
                        let _ = update_tx.send(loop_tui::Update::Failed(e.to_string()));
                        return;
                    }
                };
                runtime.block_on(async move {
                    let store = Store::open_rw(&db_for_worker).await.ok();
                    let mut conversation_id: Option<String> = None;
                    // The command channel closes when the screen quits.
                    while let Ok(cmd) = command_rx.recv() {
                        match cmd {
                            loop_tui::Command::Prompt(prompt) => {
                                if let (Some(store), None) = (&store, conversation_id.as_ref()) {
                                    if let Ok(id) = store
                                        .create_conversation(
                                            "Rust chat",
                                            "assistant",
                                            &model_for_worker,
                                            None,
                                        )
                                        .await
                                    {
                                        conversation_id = Some(id);
                                    }
                                }
                                if let (Some(store), Some(id)) =
                                    (&store, conversation_id.as_deref())
                                {
                                    let _ = store
                                        .append_message(
                                            id,
                                            Role::User,
                                            &prompt,
                                            Some(&model_for_worker),
                                        )
                                        .await;
                                }
                                let answer = chat
                                    .send(&prompt, |token| {
                                        let _ = update_tx
                                            .send(loop_tui::Update::Token(token.to_string()));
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
                                                    Role::Assistant,
                                                    &text,
                                                    Some(&model_for_worker),
                                                )
                                                .await;
                                        }
                                        let _ = update_tx.send(loop_tui::Update::Done);
                                    }
                                    Err(e) => {
                                        let _ =
                                            update_tx.send(loop_tui::Update::Failed(e.to_string()));
                                    }
                                }
                            }
                            loop_tui::Command::SetModel(name) => {
                                chat.set_model(&name);
                                let _ = update_tx
                                    .send(loop_tui::Update::Note(format!("model  {name}")));
                            }
                            loop_tui::Command::ClearHistory => {
                                chat.clear_history();
                                conversation_id = None;
                                let _ = update_tx
                                    .send(loop_tui::Update::Note("history cleared".to_string()));
                            }
                        }
                    }
                });
            });
            app.connect();
            bridge = Some(loop_tui::Bridge {
                commands: command_tx,
                updates: update_rx,
            });
        }
        Err(e) => {
            eprintln!("note: no model is connected ({e}). The screen shows the saved turns only.");
        }
    }

    tokio::task::spawn_blocking(move || loop_tui::run(app, bridge)).await??;
    Ok(())
}

fn list_commands(query: &str) {
    for command in commands::filter(query) {
        let state = match command.state {
            commands::State::Ready => "ready",
            commands::State::NotPorted => "later",
        };
        println!(
            "{:<8} {:<24} {:<14} {}",
            state,
            command.signature(),
            command.group,
            command.description
        );
    }
}

async fn stream_reply(chat: &mut Chat, prompt: &str) -> Result<String> {
    print!("\nloop> ");
    stdout().flush()?;
    let answer = chat
        .send(prompt, |token| {
            print!("{token}");
            let _ = stdout().flush();
        })
        .await?;
    println!();
    Ok(answer)
}

struct AgentOptions {
    task: String,
    rounds: u32,
    root: Option<PathBuf>,
    yes: bool,
    no_tools: bool,
    provider: Option<String>,
    model: Option<String>,
    api_key: Option<String>,
    base_url: Option<String>,
    kind: String,
}

/// Ask the human on the terminal before a sensitive tool runs.
struct TerminalApprover;

impl loop_tools::permissions::Approver for TerminalApprover {
    fn approve(
        &self,
        request: &loop_tools::permissions::ApprovalRequest,
    ) -> loop_tools::permissions::Decision {
        use std::io::BufRead;
        if let Some(preview) = &request.preview {
            println!("\n{preview}");
        }
        println!(
            "\napprove {} ({})? {} — [y]es, [n]o, [a]lways: ",
            request.tool,
            request.risk.as_str(),
            request.detail
        );
        let _ = stdout().flush();
        let mut line = String::new();
        if std::io::stdin().lock().read_line(&mut line).is_err() {
            return loop_tools::permissions::Decision::Deny;
        }
        match line.trim().to_ascii_lowercase().as_str() {
            "y" | "yes" => loop_tools::permissions::Decision::Allow,
            "a" | "always" => loop_tools::permissions::Decision::AllowForSession,
            _ => loop_tools::permissions::Decision::Deny,
        }
    }
}

async fn agent_run(db_path: &Path, options: AgentOptions) -> Result<()> {
    if options.task.trim().is_empty() {
        bail!("the task is empty");
    }
    let client = build_client(
        db_path,
        options.provider.as_deref(),
        options.base_url.as_deref(),
        &options.kind,
        options.api_key.as_deref(),
        options.model.as_deref(),
    )
    .await?;
    let judge = build_client(
        db_path,
        options.provider.as_deref(),
        options.base_url.as_deref(),
        &options.kind,
        options.api_key.as_deref(),
        options.model.as_deref(),
    )
    .await?;

    let config = AgentConfig {
        max_rounds: options.rounds,
        worker_model: options.model.clone(),
        ..AgentConfig::default()
    };
    let mut engine = Engine::new(client, judge, config);
    let root = options
        .root
        .clone()
        .unwrap_or(std::env::current_dir()?)
        .canonicalize()
        .unwrap_or_else(|_| std::env::current_dir().unwrap_or_default());
    if !options.no_tools {
        let tools = if options.yes {
            loop_tools::Tools::unguarded(root.clone())
        } else {
            loop_tools::Tools::new(
                root.clone(),
                loop_tools::permissions::Policy::new(Box::new(TerminalApprover)),
            )
        };
        engine = engine.with_tools(tools);
    }

    println!("task  {}", options.task);
    println!("rounds at most {}", options.rounds);
    if options.no_tools {
        println!("tools none");
    } else {
        println!("root  {}", root.display());
        println!(
            "tools {}",
            if options.yes {
                "on, sensitive tools approved"
            } else {
                "on, sensitive tools ask first"
            }
        );
    }
    let report = engine
        .run_with_tools(
            &options.task,
            |token| {
                print!("{token}");
                let _ = stdout().flush();
            },
            |round| {
                let verdict = match &round.verdict {
                    loop_agent::Verdict::Done => "DONE".to_string(),
                    loop_agent::Verdict::Continue(note) => format!("CONTINUE: {note}"),
                };
                println!("\n[round {}] judge: {verdict}", round.number);
            },
            |name, _result| {
                println!("\n[tool] {name}");
            },
        )
        .await?;

    println!("\nstatus  {:?}", report.status);
    println!("rounds  {}", report.rounds);
    if let Some(remaining) = &report.remaining {
        println!("left    {remaining}");
        std::process::exit(2);
    }
    Ok(())
}

async fn download(url: &str, dir: &Path, allow_private: bool, max_mb: u64) -> Result<()> {
    let policy = loop_download::NetworkPolicy {
        allow_private,
        max_bytes: max_mb.saturating_mul(1024 * 1024).max(1),
        ..loop_download::NetworkPolicy::default()
    };
    let downloader = loop_download::Downloader::new(policy)?;
    println!("url    {url}");
    println!("dir    {}", dir.display());
    if allow_private {
        println!("note   private addresses are allowed for this run");
    }
    let cancel = std::sync::atomic::AtomicBool::new(false);
    let got = downloader.fetch(url, dir, &cancel).await?;
    println!("name   {}", got.file_name);
    println!("size   {} bytes", got.size);
    println!("sha256 {}", got.sha256);
    println!("type   {}", got.content_type.unwrap_or_else(|| "-".into()));
    println!("final  {}", got.final_url);
    println!("file   {}", got.path.display());
    println!("\nThe file is in quarantine. Nothing scanned it yet.");
    Ok(())
}

fn quarantine_dir(paths: &LoopPaths) -> PathBuf {
    paths
        .database()
        .parent()
        .map(|p| p.join("quarantine"))
        .unwrap_or_else(|| paths.database())
}

async fn security(action: SecurityAction, paths: &LoopPaths) -> Result<()> {
    match action {
        SecurityAction::ScanFile { path, json } => {
            let report = loop_security::scan_file_auto(&path)?;
            print_report(&report, json);
        }
        SecurityAction::ScanUrl {
            url,
            dir,
            allow_private,
            max_mb,
            json,
        } => {
            let dir = dir.unwrap_or_else(|| quarantine_dir(paths));
            let policy = loop_download::NetworkPolicy {
                allow_private,
                max_bytes: max_mb.saturating_mul(1024 * 1024).max(1),
                ..loop_download::NetworkPolicy::default()
            };
            let downloader = loop_download::Downloader::new(policy)?;
            let cancel = std::sync::atomic::AtomicBool::new(false);
            let got = downloader.fetch(&url, &dir, &cancel).await?;
            let report = loop_security::scan_file_with(
                &got.path,
                &got.file_name,
                &loop_security::detected_engines(),
            )?
            .from_source(&got.source_url, &got.final_url);
            if report.sha256 != got.sha256 {
                eprintln!("warning: the hash changed between the download and the scan");
            }
            if !json {
                println!("url      {url}");
                println!("final    {}", got.final_url);
                println!("file     {}", got.path.display());
                println!();
            }
            print_report(&report, json);
        }
        SecurityAction::Remediate { path, dir, force } => {
            let dir = dir.unwrap_or_else(|| quarantine_dir(paths));
            let report = loop_security::scan_file_auto(&path)?;
            println!("verdict  {}", report.verdict.as_str());
            if !report.needs_attention() && !force {
                bail!(
                    "the scan found nothing that needs a move. Add --force to move the file anyway"
                );
            }
            let reason = if report.findings.is_empty() {
                "moved on request".to_string()
            } else {
                report
                    .findings
                    .iter()
                    .map(|f| f.title.as_str())
                    .collect::<Vec<_>>()
                    .join("; ")
            };
            let entry = loop_security::quarantine::remediate(
                &path,
                &dir,
                &report.sha256,
                report.size,
                report.verdict.as_str(),
                &reason,
            )?;
            println!(
                "moved    {} -> {}",
                entry.original_path,
                dir.join(&entry.quarantined_name).display()
            );
            println!("sha256   {}", entry.sha256);
            println!("reason   {}", entry.reason);
            println!(
                "manifest {}",
                loop_security::quarantine::manifest_path(&dir).display()
            );
            println!(
                "\nThe bytes did not change. The file cannot run from quarantine by accident."
            );
        }
        SecurityAction::Quarantine { dir } => {
            let dir = dir.unwrap_or_else(|| quarantine_dir(paths));
            let list = loop_security::quarantine::read_manifest(&dir)?;
            if list.is_empty() {
                println!("No file in quarantine ({}).", dir.display());
            } else {
                for entry in list {
                    println!(
                        "{:<10} {:<28} {:<40} {}",
                        entry.verdict,
                        entry.quarantined_name,
                        &entry.sha256[..entry.sha256.len().min(16)],
                        entry.original_path
                    );
                }
            }
        }
        SecurityAction::Status => {
            let engines = loop_security::detected_engines();
            if engines.is_empty() {
                println!("engines   none found");
            } else {
                for engine in &engines {
                    let place = engine
                        .program()
                        .map(|p| p.display().to_string())
                        .unwrap_or_else(|| "-".into());
                    println!("engines   {} at {place}", engine.name());
                }
            }
            println!("checks    type from bytes, name against bytes, file end, headers, locked archives, text hints");
            let missing = loop_security::engine::missing_engines();
            for line in &missing {
                println!("not run   {line}");
            }
            if engines.is_empty() {
                println!("\nNo virus engine ran. Install ClamAV, YARA or Windows Defender, or set LOOP_CLAMAV, LOOP_YARA and LOOP_YARA_RULES.");
            }
        }
    }
    Ok(())
}

fn print_report(report: &loop_security::Report, json: bool) {
    let code = report.verdict.exit_code();
    if json {
        println!("{}", report.to_json());
        if code != 0 {
            std::process::exit(code);
        }
        return;
    }

    println!("name     {}", report.name);
    println!("path     {}", report.path);
    println!("size     {} bytes", report.size);
    println!("sha256   {}", report.sha256);
    println!("kind     {} ({})", report.kind_name, report.mime);
    println!("verdict  {}", report.verdict.as_str());
    println!("         {}", report.verdict.sentence());

    if !report.findings.is_empty() {
        println!("\nfindings");
        for finding in &report.findings {
            println!("  [{:<8}] {}", finding.severity.as_str(), finding.title);
            println!("             {}", finding.detail);
        }
    }

    println!("\nchecks");
    for check in &report.checks {
        let state = match check.state {
            loop_security::CheckState::Pass => "pass",
            loop_security::CheckState::Fail => "FAIL",
            loop_security::CheckState::Note => "note",
            loop_security::CheckState::Skipped => "skip",
        };
        println!("  {:<5} {:<18} {}", state, check.name, check.detail);
    }

    println!("\nengines");
    if report.engines.is_empty() {
        println!("  ran      none");
    } else {
        println!("  ran      {}", report.engines.join(", "));
    }
    for engine in &report.not_scanned {
        println!("  not run  {engine}");
    }
    if report.engines.is_empty() {
        println!("\nNo virus engine ran. This file is NOT virus-scanned.");
    }
    if report.needs_attention() {
        println!("Look at this file before you open it.");
    }

    if code != 0 {
        std::process::exit(code);
    }
}

async fn tool(root: Option<PathBuf>, yes: bool, action: ToolAction) -> Result<()> {
    if matches!(action, ToolAction::List) {
        for spec in loop_tools::TOOLS {
            println!(
                "{:<12}  {:<12}  {}",
                spec.id,
                spec.risk.as_str(),
                spec.description
            );
            println!("{:<12}  input {}", "", spec.input_schema);
        }
        return Ok(());
    }

    let root = match root {
        Some(p) => p,
        None => std::env::current_dir()?,
    };
    let root = root.canonicalize().unwrap_or(root);
    let tools = if yes {
        loop_tools::Tools::unguarded(root.clone())
    } else {
        loop_tools::Tools::guarded(root.clone())
    };
    println!("root  {}", root.display());
    if !yes {
        println!("mode  ask (add --yes to approve sensitive tools)");
    }

    let result = match action {
        ToolAction::List => unreachable!(),
        ToolAction::Read { path, max_bytes } => tools.files().read_file(&path, Some(max_bytes))?,
        ToolAction::Write { path, content } => {
            let content = if content == "-" {
                let mut text = String::new();
                std::io::Read::read_to_string(&mut std::io::stdin(), &mut text)?;
                text
            } else {
                content
            };
            tools.files().write_file(&path, &content)?
        }
        ToolAction::Edit { path, old, new } => tools.files().edit_file(&path, &old, &new)?,
        ToolAction::Ls { path } => tools.files().list_dir(&path)?,
        ToolAction::Mkdir { path } => tools.files().create_dir(&path)?,
        ToolAction::Copy {
            from,
            to,
            overwrite,
        } => tools.files().copy_path(&from, &to, overwrite)?,
        ToolAction::Move { from, to } => tools.files().move_path(&from, &to)?,
        ToolAction::Rm { path } => tools.files().delete_path(&path)?,
        ToolAction::Search { pattern, path } => tools.files().search(&pattern, &path)?,
        ToolAction::Run {
            program,
            args,
            cwd,
            timeout,
        } => {
            let mut spec = loop_tools::shell::CommandSpec::new(program, args);
            spec.cwd = cwd;
            spec.timeout_s = timeout;
            tools.shell().run(&spec).await?
        }
    };

    println!("\n{}", result.summary);
    if !result.output.is_empty() {
        println!("\n{}", result.output);
    }
    if result.truncated {
        println!("\n(output was cut)");
    }
    Ok(())
}

pub(crate) async fn build_client(
    db_path: &Path,
    provider_id: Option<&str>,
    base_url: Option<&str>,
    kind: &str,
    api_key: Option<&str>,
    model: Option<&str>,
) -> Result<Client> {
    let key = api_key
        .map(str::to_string)
        .or_else(|| std::env::var("LOOP_API_KEY").ok())
        .unwrap_or_default();

    let config = if let Some(url) = base_url {
        let mut cfg = ProviderConfig::new(kind, url);
        cfg.default_model = model.unwrap_or_default().to_string();
        cfg
    } else {
        let store = Store::open(db_path).await?;
        let row = match provider_id {
            Some(id) => store.get_provider(id).await?,
            None => store.default_provider().await?,
        };
        from_row(&row)
    };

    Ok(Client::new(config, key)?)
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
