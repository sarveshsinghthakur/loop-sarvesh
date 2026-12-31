//! Read access to the existing LOOP SQLite database.
//!
//! This crate does not create or change tables. It opens the database that the
//! Python application already made, so the Rust tools work on real user data
//! from the first run.

use loop_core::{Conversation, LoopError, Message, Provider, Result, Role};
use sqlx::sqlite::{SqliteConnectOptions, SqlitePoolOptions};
use sqlx::{Row, SqlitePool};
use std::collections::BTreeMap;
use std::path::Path;
use std::str::FromStr;

/// A full provider row, including the fields needed to make a request.
#[derive(Debug, Clone)]
pub struct ProviderRow {
    pub id: String,
    pub name: String,
    pub kind: String,
    pub base_url: String,
    pub api_format: String,
    pub auth_method: String,
    pub auth_header: String,
    pub default_model: String,
    pub fallback_model: String,
    pub headers: BTreeMap<String, String>,
    pub timeout_s: i64,
    pub temperature: f64,
    pub max_tokens: i64,
    pub is_local: bool,
    pub enabled: bool,
}

pub struct Store {
    pool: SqlitePool,
}

impl Store {
    /// Open an existing database for reading. The file must be there.
    pub async fn open(path: &Path) -> Result<Self> {
        Self::connect(path, true).await
    }

    /// Open the database for reading and writing. Use this only for new rows
    /// that the Rust app owns (chats it started).
    pub async fn open_rw(path: &Path) -> Result<Self> {
        Self::connect(path, false).await
    }

    async fn connect(path: &Path, read_only: bool) -> Result<Self> {
        if !path.exists() {
            return Err(LoopError::NotFound(format!(
                "database not found: {}",
                path.display()
            )));
        }
        let options = SqliteConnectOptions::from_str(&format!("sqlite://{}", path.display()))
            .map_err(|e| LoopError::Storage(e.to_string()))?
            .read_only(read_only)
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

    pub async fn set_setting(&self, key: &str, value: &str) -> Result<()> {
        sqlx::query("insert or replace into settings (key, value) values (?, ?)")
            .bind(key)
            .bind(value)
            .execute(&self.pool)
            .await
            .map_err(|e| LoopError::Storage(e.to_string()))?;
        Ok(())
    }

    pub async fn list_settings(&self) -> Result<Vec<(String, String)>> {
        let rows = sqlx::query("select key, value from settings order by key")
            .fetch_all(&self.pool)
            .await
            .map_err(|e| LoopError::Storage(e.to_string()))?;
        Ok(rows
            .into_iter()
            .map(|r| (r.get::<String, _>("key"), r.get::<String, _>("value")))
            .collect())
    }

    /// Full provider row, for making real requests.
    pub async fn get_provider(&self, id: &str) -> Result<ProviderRow> {
        let row = sqlx::query(
            "select id, name, kind, base_url, api_format, auth_method, auth_header,
                    default_model, fallback_model, headers, timeout_s, temperature,
                    max_tokens, is_local, enabled
             from providers where id = ?",
        )
        .bind(id)
        .fetch_optional(&self.pool)
        .await
        .map_err(|e| LoopError::Storage(e.to_string()))?
        .ok_or_else(|| LoopError::NotFound(format!("provider {id}")))?;

        let raw_headers: Option<String> = row.get("headers");
        let headers = raw_headers
            .and_then(|h| serde_json::from_str::<BTreeMap<String, String>>(&h).ok())
            .unwrap_or_default();

        Ok(ProviderRow {
            id: row.get("id"),
            name: row.get("name"),
            kind: row.get("kind"),
            base_url: row.try_get("base_url").unwrap_or_default(),
            api_format: row.try_get("api_format").unwrap_or_default(),
            auth_method: row.try_get("auth_method").unwrap_or_default(),
            auth_header: row.try_get("auth_header").unwrap_or_default(),
            default_model: row.try_get("default_model").unwrap_or_default(),
            fallback_model: row.try_get("fallback_model").unwrap_or_default(),
            headers,
            timeout_s: row.try_get("timeout_s").unwrap_or(120),
            temperature: row.try_get("temperature").unwrap_or(0.7),
            max_tokens: row.try_get("max_tokens").unwrap_or(4096),
            is_local: row
                .try_get::<i64, _>("is_local")
                .map(|v| v != 0)
                .unwrap_or(false),
            enabled: row
                .try_get::<i64, _>("enabled")
                .map(|v| v != 0)
                .unwrap_or(true),
        })
    }

    /// The first enabled provider, used when the user names none.
    pub async fn default_provider(&self) -> Result<ProviderRow> {
        let id: Option<String> = sqlx::query_scalar(
            "select id from providers where enabled = 1 order by is_local asc, name asc limit 1",
        )
        .fetch_optional(&self.pool)
        .await
        .map_err(|e| LoopError::Storage(e.to_string()))?;
        match id {
            Some(id) => self.get_provider(&id).await,
            None => Err(LoopError::NotFound("no enabled provider".into())),
        }
    }

    /// Start a new chat. Returns its id.
    pub async fn create_conversation(
        &self,
        title: &str,
        agent: &str,
        model: &str,
        provider_id: Option<&str>,
    ) -> Result<String> {
        let id = new_id();
        let now = timestamp();
        sqlx::query(
            "insert into conversations (id, title, agent, provider_id, model, archived, created_at, updated_at)
             values (?, ?, ?, ?, ?, 0, ?, ?)",
        )
        .bind(&id)
        .bind(title)
        .bind(agent)
        .bind(provider_id)
        .bind(model)
        .bind(&now)
        .bind(&now)
        .execute(&self.pool)
        .await
        .map_err(|e| LoopError::Storage(e.to_string()))?;
        Ok(id)
    }

    /// Add one message to a chat. Returns its id.
    pub async fn delete_conversation(&self, id: &str) -> Result<()> {
        sqlx::query("delete from messages where conversation_id = ?")
            .bind(id)
            .execute(&self.pool)
            .await
            .map_err(|e| LoopError::Storage(e.to_string()))?;
        sqlx::query("delete from conversations where id = ?")
            .bind(id)
            .execute(&self.pool)
            .await
            .map_err(|e| LoopError::Storage(e.to_string()))?;
        Ok(())
    }

    pub async fn set_conversation_title(&self, id: &str, title: &str) -> Result<()> {
        sqlx::query("update conversations set title = ? where id = ?")
            .bind(title)
            .bind(id)
            .execute(&self.pool)
            .await
            .map_err(|e| LoopError::Storage(e.to_string()))?;
        Ok(())
    }

    pub async fn append_message(
        &self,
        conversation_id: &str,
        role: Role,
        content: &str,
        model: Option<&str>,
    ) -> Result<String> {
        let id = new_id();
        let now = timestamp();
        sqlx::query(
            "insert into messages (id, conversation_id, role, content, model, created_at)
             values (?, ?, ?, ?, ?, ?)",
        )
        .bind(&id)
        .bind(conversation_id)
        .bind(role.as_str())
        .bind(content)
        .bind(model)
        .bind(&now)
        .execute(&self.pool)
        .await
        .map_err(|e| LoopError::Storage(e.to_string()))?;
        sqlx::query("update conversations set updated_at = ? where id = ?")
            .bind(&now)
            .bind(conversation_id)
            .execute(&self.pool)
            .await
            .map_err(|e| LoopError::Storage(e.to_string()))?;
        Ok(id)
    }

    /// Read any query as text rows. Only for SELECT statements on tables the
    /// Python app made. Every cell becomes a string; a NULL becomes empty.
    pub async fn query_text(&self, sql: &str) -> Result<Vec<Vec<String>>> {
        let rows = sqlx::query(sql)
            .fetch_all(&self.pool)
            .await
            .map_err(|e| LoopError::Storage(e.to_string()))?;
        Ok(rows
            .iter()
            .map(|row| (0..row.len()).map(|i| cell_text(row, i)).collect())
            .collect())
    }

    /// Run one write statement on a row the Rust app owns or changes (for
    /// example marking a notification read, or enabling an agent).
    pub async fn execute(&self, sql: &str) -> Result<u64> {
        let out = sqlx::query(sql)
            .execute(&self.pool)
            .await
            .map_err(|e| LoopError::Storage(e.to_string()))?;
        Ok(out.rows_affected())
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
    #[allow(clippy::too_many_lines)]
    pub async fn open_for_tests() -> Result<Self> {
        let pool = SqlitePoolOptions::new()
            .max_connections(1)
            .connect("sqlite::memory:")
            .await
            .map_err(|e| LoopError::Storage(e.to_string()))?;
        for sql in [
            "create table conversations (id varchar(32) primary key, title varchar(300), agent varchar(60), provider_id varchar(32), model varchar(200), archived boolean, created_at datetime, updated_at datetime)",
            "create table messages (id varchar(32) primary key, conversation_id varchar(32), role varchar(20), content text, model varchar(200), agent varchar(60), tool_calls json, attachments json, created_at datetime)",
            "create table providers (id varchar(32) primary key, name varchar(120), kind varchar(40), base_url varchar(500), api_format varchar(40), auth_method varchar(40), auth_header varchar(120), default_model varchar(200), fallback_model varchar(200), headers json, timeout_s integer, temperature real, max_tokens integer, is_local boolean, enabled boolean, last_status varchar(40))",
            "create table settings (key varchar(120) primary key, value json)",
            "create table workflows (id varchar(32) primary key, name varchar(300), description text, trigger json, steps json, enabled boolean, created_at datetime, updated_at datetime)",
            "create table workflow_runs (id varchar(32) primary key, workflow_id varchar(32), status varchar(30), trigger varchar(40), log json, output json, error text, started_at datetime, finished_at datetime)",
            "create table operator_notifications (id varchar(32) primary key, kind varchar(40), title varchar(300), body text, level varchar(20), source varchar(80), read boolean, created_at datetime)",
            "create table operator_tasks (id varchar(32) primary key, name varchar(300), objective text, kind varchar(40), status varchar(30), agent varchar(80), environment varchar(40), steps json, current_step integer, retries integer, paused boolean, cancelled boolean, checkpoint json, result json, error text, created_at datetime, started_at datetime, finished_at datetime)",
            "create table operator_task_events (id varchar(32) primary key, task_id varchar(32), seq integer, kind varchar(40), status varchar(30), message text, detail json, created_at datetime)",
            "create table schedule_tasks (id varchar(32) primary key, name varchar(300), kind varchar(40), prompt text, schedule json, params json, timezone varchar(80), enabled boolean, paused boolean, requires_approval boolean, approved boolean, retries integer, retry_delay_s integer, retry_count integer, next_run datetime, last_run datetime, last_status varchar(40), last_error text, created_at datetime, updated_at datetime)",
            "create table agent_profiles (id varchar(64) primary key, name varchar(200), instructions text, model varchar(200), enabled boolean)",
            "create table audit_log (id varchar(32) primary key, actor varchar(60), action varchar(200), detail json, created_at datetime)",
            "create table schedule_runs (id varchar(32) primary key, task_id varchar(32), status varchar(30), attempt integer, output text, error text, started_at datetime, finished_at datetime)",
            "create table connector_accounts (id varchar(32) primary key, connector_id varchar(80), name varchar(200), config json, secret_ref varchar(120), status varchar(30), scopes json, enabled boolean, last_error text, created_at datetime, updated_at datetime)",
            "create table connector_audit (id varchar(32) primary key, connector_id varchar(80), account_id varchar(32), action varchar(120), detail json, ok boolean, created_at datetime)",
        ] {
            sqlx::query(sql)
                .execute(&pool)
                .await
                .map_err(|e| LoopError::Storage(e.to_string()))?;
        }
        Ok(Self { pool })
    }
}

fn cell_text(row: &sqlx::sqlite::SqliteRow, i: usize) -> String {
    if let Ok(v) = row.try_get::<Option<String>, _>(i) {
        return v.unwrap_or_default();
    }
    if let Ok(v) = row.try_get::<Option<i64>, _>(i) {
        return v.map(|x| x.to_string()).unwrap_or_default();
    }
    if let Ok(v) = row.try_get::<Option<f64>, _>(i) {
        return v.map(|x| x.to_string()).unwrap_or_default();
    }
    String::new()
}

fn new_id() -> String {
    uuid::Uuid::new_v4().simple().to_string()
}

/// Store timestamps the same way the Python app does: local-naive text.
fn timestamp() -> String {
    chrono::Utc::now()
        .format("%Y-%m-%d %H:%M:%S%.6f")
        .to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn writes_a_new_chat_and_its_messages() {
        let store = Store::open_for_tests().await.unwrap();
        let chat = store
            .create_conversation("Rust chat", "assistant", "test-model", None)
            .await
            .unwrap();
        assert_eq!(chat.len(), 32);

        store
            .append_message(&chat, Role::User, "hello", None)
            .await
            .unwrap();
        store
            .append_message(&chat, Role::Assistant, "hi", Some("test-model"))
            .await
            .unwrap();

        let chats = store.list_conversations(5).await.unwrap();
        assert_eq!(chats.len(), 1);
        assert_eq!(chats[0].title.as_deref(), Some("Rust chat"));

        let messages = store.list_messages(&chat).await.unwrap();
        assert_eq!(messages.len(), 2);
        assert_eq!(messages[1].role, Role::Assistant);
        assert_eq!(messages[1].model.as_deref(), Some("test-model"));
    }

    #[tokio::test]
    async fn reads_any_table_as_text_rows() {
        let store = Store::open_for_tests().await.unwrap();
        sqlx::query("insert into settings (key, value) values ('k', 'v')")
            .execute(&store.pool)
            .await
            .unwrap();
        let rows = store
            .query_text("select key, value, null as empty from settings")
            .await
            .unwrap();
        assert_eq!(rows.len(), 1);
        assert_eq!(rows[0], vec!["k", "v", ""]);
        // A bad query is an error, not an empty table.
        assert!(store
            .query_text("select * from missing_table")
            .await
            .is_err());
    }

    #[tokio::test]
    async fn runs_a_write_statement() {
        let store = Store::open_for_tests().await.unwrap();
        let changed = store
            .execute("insert into settings (key, value) values ('a', '1'), ('b', '2')")
            .await
            .unwrap();
        assert_eq!(changed, 2);
        assert!(store.execute("delete from missing_table").await.is_err());
    }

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
