//! Read access to the existing LOOP SQLite database.
//!
//! This crate does not create or change tables. It opens the database that the
//! Python application already made, so the Rust tools work on real user data
//! from the first run.

use loop_core::{Conversation, LoopError, Message, Provider, Result, Role};
use sqlx::sqlite::{SqliteConnectOptions, SqlitePoolOptions};
use sqlx::{Row, SqlitePool};
use std::path::Path;
use std::str::FromStr;

pub struct Store {
    pool: SqlitePool,
}

impl Store {
    /// Open an existing database. The file must be there.
    pub async fn open(path: &Path) -> Result<Self> {
        if !path.exists() {
            return Err(LoopError::NotFound(format!(
                "database not found: {}",
                path.display()
            )));
        }
        let options = SqliteConnectOptions::from_str(&format!("sqlite://{}", path.display()))
            .map_err(|e| LoopError::Storage(e.to_string()))?
            .read_only(true)
            .create_if_missing(false);
        let pool = SqlitePoolOptions::new()
            .max_connections(4)
            .connect_with(options)
            .await
            .map_err(|e| LoopError::Storage(e.to_string()))?;
        Ok(Self { pool })
    }

    pub async fn ping(&self) -> Result<()> {
        sqlx::query("select 1")
            .fetch_one(&self.pool)
            .await
            .map(|_| ())
            .map_err(|e| LoopError::Storage(e.to_string()))
    }

    pub async fn list_conversations(&self, limit: i64) -> Result<Vec<Conversation>> {
        let rows = sqlx::query(
            "select id, title, agent, model, archived, updated_at
             from conversations
             order by updated_at desc
             limit ?",
        )
        .bind(limit)
        .fetch_all(&self.pool)
        .await
        .map_err(|e| LoopError::Storage(e.to_string()))?;

        Ok(rows
            .into_iter()
            .map(|r| Conversation {
                id: r.get("id"),
                title: r.get("title"),
                agent: r.get("agent"),
                model: r.get("model"),
                archived: r
                    .try_get::<i64, _>("archived")
                    .map(|v| v != 0)
                    .unwrap_or(false),
                updated_at: r.get("updated_at"),
            })
            .collect())
    }

    pub async fn list_messages(&self, conversation_id: &str) -> Result<Vec<Message>> {
        let rows = sqlx::query(
            "select id, conversation_id, role, content, model, created_at
             from messages
             where conversation_id = ?
             order by created_at asc",
        )
        .bind(conversation_id)
        .fetch_all(&self.pool)
        .await
        .map_err(|e| LoopError::Storage(e.to_string()))?;

        Ok(rows
            .into_iter()
            .map(|r| {
                let role: String = r.get("role");
                Message {
                    id: r.get("id"),
                    conversation_id: r.get("conversation_id"),
                    role: Role::parse(&role),
                    content: r.get("content"),
                    model: r.get("model"),
                    created_at: r.get("created_at"),
                }
            })
            .collect())
    }

    pub async fn list_providers(&self) -> Result<Vec<Provider>> {
        let rows = sqlx::query(
            "select id, name, kind, default_model, enabled, is_local, last_status
             from providers
             order by name asc",
        )
        .fetch_all(&self.pool)
        .await
        .map_err(|e| LoopError::Storage(e.to_string()))?;

        Ok(rows
            .into_iter()
            .map(|r| Provider {
                id: r.get("id"),
                name: r.get("name"),
                kind: r.get("kind"),
                default_model: r.get("default_model"),
                enabled: r
                    .try_get::<i64, _>("enabled")
                    .map(|v| v != 0)
                    .unwrap_or(false),
                is_local: r
                    .try_get::<i64, _>("is_local")
                    .map(|v| v != 0)
                    .unwrap_or(false),
                last_status: r.get("last_status"),
            })
            .collect())
    }

    pub async fn get_setting(&self, key: &str) -> Result<Option<String>> {
        let row = sqlx::query("select value from settings where key = ?")
            .bind(key)
            .fetch_optional(&self.pool)
            .await
            .map_err(|e| LoopError::Storage(e.to_string()))?;
        Ok(row.map(|r| r.get::<String, _>("value")))
    }

    pub async fn counts(&self) -> Result<(i64, i64, i64)> {
        let conversations: i64 = sqlx::query_scalar("select count(*) from conversations")
            .fetch_one(&self.pool)
            .await
            .unwrap_or(0);
        let messages: i64 = sqlx::query_scalar("select count(*) from messages")
            .fetch_one(&self.pool)
            .await
            .unwrap_or(0);
        let providers: i64 = sqlx::query_scalar("select count(*) from providers")
            .fetch_one(&self.pool)
            .await
            .unwrap_or(0);
        Ok((conversations, messages, providers))
    }

    /// Build a small database with the same column layout, for tests.
    pub async fn open_for_tests() -> Result<Self> {
        let pool = SqlitePoolOptions::new()
            .max_connections(1)
            .connect("sqlite::memory:")
            .await
            .map_err(|e| LoopError::Storage(e.to_string()))?;
        for sql in [
            "create table conversations (id varchar(32) primary key, title varchar(300), agent varchar(60), provider_id varchar(32), model varchar(200), archived boolean, created_at datetime, updated_at datetime)",
            "create table messages (id varchar(32) primary key, conversation_id varchar(32), role varchar(20), content text, model varchar(200), agent varchar(60), tool_calls json, attachments json, created_at datetime)",
            "create table providers (id varchar(32) primary key, name varchar(120), kind varchar(40), default_model varchar(200), is_local boolean, enabled boolean, last_status varchar(40))",
            "create table settings (key varchar(120) primary key, value json)",
        ] {
            sqlx::query(sql)
                .execute(&pool)
                .await
                .map_err(|e| LoopError::Storage(e.to_string()))?;
        }
        Ok(Self { pool })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn reads_conversations_and_messages() {
        let store = Store::open_for_tests().await.unwrap();
        sqlx::query("insert into conversations (id, title, agent, archived, updated_at) values ('c1', 'First chat', 'assistant', 0, '2026-12-29 10:00:00')")
            .execute(&store.pool)
            .await
            .unwrap();
        sqlx::query("insert into messages (id, conversation_id, role, content) values ('m1', 'c1', 'user', 'hello')")
            .execute(&store.pool)
            .await
            .unwrap();

        let chats = store.list_conversations(10).await.unwrap();
        assert_eq!(chats.len(), 1);
        assert_eq!(chats[0].title.as_deref(), Some("First chat"));
        assert!(!chats[0].archived);

        let messages = store.list_messages("c1").await.unwrap();
        assert_eq!(messages.len(), 1);
        assert_eq!(messages[0].role, Role::User);
        assert_eq!(store.counts().await.unwrap(), (1, 1, 0));
    }
}
