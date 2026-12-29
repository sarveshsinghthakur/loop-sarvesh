//! `loop-rs` — Rust CLI for LOOP.
//!
//! First commands read the existing SQLite database that the Python app made:
//!   loop-rs doctor
//!   loop-rs history --limit 10
//!   loop-rs models

use anyhow::{Context, Result};
use clap::{Parser, Subcommand};
use loop_core::LoopPaths;
use loop_storage::Store;
use std::path::PathBuf;
use tracing_subscriber::EnvFilter;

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
    /// Show version, data folder and database state.
    Doctor,
    /// List recent conversations.
    History {
        #[arg(long, default_value_t = 10)]
        limit: i64,
    },
    /// List configured AI providers.
    Models,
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
        Command::Doctor => doctor(&paths, &db_path).await?,
        Command::History { limit } => history(&db_path, limit).await?,
        Command::Models => models(&db_path).await?,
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
        println!("No providers configured. Add one with `loop` (Python app) or later in loop-rs.");
        return Ok(());
    }
    for p in providers {
        let state = if p.enabled { "on " } else { "off" };
        let model = p.default_model.unwrap_or_else(|| "-".into());
        println!("{state}  {:<24}  {:<14}  {}", p.name, p.kind, model);
    }
    Ok(())
}
