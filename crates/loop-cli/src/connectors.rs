//! Connector actions for the Rust CLI.
//!
//! Ports `backend/connectors/manager.py`, `google.py`, `extra.py`, `microsoft.py`,
//! `slack.py`, `discord.py`, `notion.py` and the other connector classes. The
//! OAuth connectors read access tokens from the encrypted vault and refresh an
//! expired token when a refresh token is present. Every successful action
//! writes a `connector_audit` row, like `BaseConnector.audit` in Python.

use base64::Engine as _;
use loop_core::LoopPaths;
use loop_storage::Store;
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::time::Duration;

use crate::vault::Vault;
use crate::{db_now, new_hex_id, sql_text};

/// Run one connector action for a saved account.
pub(crate) async fn execute(
    store: &Store,
    account_id: &str,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<Value, String> {
    let vault = Vault::load(&LoopPaths::discover());
    execute_with_vault(store, vault.as_ref(), account_id, action, params, approved).await
}

/// Same as [`execute`], with an explicit vault (tests pass `None`).
pub(crate) async fn execute_with_vault(
    store: &Store,
    vault: Option<&Vault>,
    account_id: &str,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<Value, String> {
    let rows = store
        .query_text(&format!(
            "select connector_id, coalesce(config,''), case when enabled then 1 else 0 end \
             from connector_accounts where id = {} limit 1",
            sql_text(account_id)
        ))
        .await
        .map_err(|e| e.to_string())?;
    let Some(row) = rows.first() else {
        return Err(format!("Connector account {account_id} not found"));
    };
    let connector_id = row.first().cloned().unwrap_or_default();
    let config = serde_json::from_str::<Value>(row.get(1).map(String::as_str).unwrap_or(""))
        .ok()
        .filter(Value::is_object)
        .unwrap_or_else(|| json!({}));
    if row.get(2).map(String::as_str) != Some("1") {
        return Err(format!("Connector account {account_id} is disabled"));
    }
    let secret = vault
        .and_then(|v| v.get(&format!("{connector_id}:{account_id}:secret")))
        .unwrap_or_default();
    let tokens_text = vault
        .and_then(|v| v.get(&format!("{connector_id}:{account_id}:tokens")))
        .unwrap_or_default();
    let tokens = serde_json::from_str::<Value>(&tokens_text)
        .ok()
        .filter(Value::is_object)
        .unwrap_or_else(|| json!({}));

    let oauth = OAuthCtx {
        vault,
        connector_id: &connector_id,
        account_id,
        config: &config,
        secret: &secret,
        tokens_text: &tokens_text,
    };
    let outcome = match connector_id.as_str() {
        "local-fs" => local_fs(store, action, params).await,
        "custom-api" => custom_api(&config, &secret, action, params, approved).await,
        "ollama" => ollama(&config, action, params).await,
        "openai-compatible" => openai_compatible(&config, &secret, action, params).await,
        "slack" => slack(&secret, &tokens, action, params, approved).await,
        "discord" => discord(&secret, &tokens, action, params, approved).await,
        "notion" => notion(&secret, &tokens, action, params, approved).await,
        "github" => github(&secret, &tokens, action, params, approved).await,
        "linear" => linear(&secret, action, params, approved).await,
        "jira" => jira(&config, &secret, action, params, approved).await,
        "telegram" => telegram(&secret, action, params, approved).await,
        "google-drive" => google_drive_action(&oauth, action, params, approved).await,
        "gmail" => gmail_action(&oauth, action, params, approved).await,
        "google-calendar" => google_calendar_action(&oauth, action, params, approved).await,
        "google-sheets" => google_sheets_action(&oauth, action, params, approved).await,
        "onedrive" => onedrive_action(&oauth, action, params, approved).await,
        "outlook" => outlook_action(&oauth, action, params, approved).await,
        "microsoft-calendar" => {
            microsoft_calendar_action(&oauth, action, params, approved).await
        }
        "teams" => teams_action(&oauth, action, params, approved).await,
        other => Err(format!(
            "Connector '{other}' needs the Python connectors runtime; not ported to the Rust CLI yet"
        )),
    };

    match outcome {
        Ok((value, detail)) => {
            audit(store, &connector_id, account_id, action, &detail).await;
            Ok(value)
        }
        Err(error) => Err(redact_secret(&error, &secret)),
    }
}

async fn audit(store: &Store, connector_id: &str, account_id: &str, action: &str, detail: &Value) {
    let sql = format!(
        "insert into connector_audit (id, connector_id, account_id, action, detail, ok, created_at) \
         values ({}, {}, {}, {}, {}, 1, {})",
        sql_text(&new_hex_id()),
        sql_text(connector_id),
        sql_text(account_id),
        sql_text(action),
        sql_text(&detail.to_string()),
        sql_text(&db_now()),
    );
    let _ = store.execute(&sql).await;
}

pub(crate) fn redact_secret(text: &str, secret: &str) -> String {
    if secret.len() < 4 {
        return text.to_string();
    }
    text.replace(secret, "[REDACTED]")
}

fn take_chars(text: &str, max: usize) -> String {
    text.chars().take(max).collect()
}

fn param_str<'a>(params: &'a Value, key: &str) -> &'a str {
    params.get(key).and_then(Value::as_str).unwrap_or("")
}

fn config_str<'a>(config: &'a Value, key: &str) -> &'a str {
    config.get(key).and_then(Value::as_str).unwrap_or("")
}

// ------------------------------------------------------------------- local-fs
async fn local_fs(store: &Store, action: &str, params: &Value) -> Result<(Value, Value), String> {
    if action != "list_files" {
        return Err(format!("Unknown action: {action}"));
    }
    let raw = param_str(params, "path");
    let root = crate::workflow::resolve_safe_path(store, raw).await?;
    let files = list_visible_files(&root)?;
    let names: Vec<String> = files.iter().map(|p| p.display().to_string()).collect();
    let detail = json!({"path": raw, "count": names.len()});
    Ok((json!({"files": names}), detail))
}

fn list_visible_files(root: &PathBuf) -> Result<Vec<PathBuf>, String> {
    if root.is_file() {
        return Ok(vec![root.clone()]);
    }
    let entries = std::fs::read_dir(root).map_err(|e| e.to_string())?;
    let mut names: Vec<PathBuf> = entries
        .filter_map(Result::ok)
        .map(|entry| entry.path())
        .collect();
    names.sort();
    let mut files = Vec::new();
    for path in names {
        if !path.is_file() {
            continue;
        }
        if let Ok(target) = std::fs::canonicalize(&path) {
            if let Ok(root) = std::fs::canonicalize(root) {
                if !target.starts_with(&root) {
                    continue;
                }
            }
        }
        files.push(path);
    }
    Ok(files)
}

// ----------------------------------------------------------------- custom-api
async fn custom_api(
    config: &Value,
    secret: &str,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let (headers, mut query) = custom_auth(config, secret);
    match action {
        "ping" => {
            let path = {
                let value = param_str(params, "path");
                if value.is_empty() {
                    config_str(config, "test_path")
                } else {
                    value
                }
            };
            let url = custom_url(config, path)?;
            if let Some(extra) = params.get("query").and_then(Value::as_object) {
                for (key, value) in extra {
                    query.push((key.clone(), json_scalar(value)));
                }
            }
            let client = http_client(20)?;
            let mut request = client.get(&url).header("Accept", "application/json");
            for (key, value) in &headers {
                request = request.header(key, value);
            }
            if !query.is_empty() {
                request = request.query(&query);
            }
            let response = request
                .send()
                .await
                .map_err(|_| format!("Custom API unreachable: {url}"))?;
            let (status, body) = response_json(response).await;
            let detail = json!({"url": url, "status": status});
            Ok((json!({"status": status, "body": body}), detail))
        }
        "request" => {
            let method = {
                let value = param_str(params, "method");
                if value.is_empty() {
                    "GET".to_string()
                } else {
                    value.to_ascii_uppercase()
                }
            };
            if !["GET", "POST", "PUT", "PATCH", "DELETE"].contains(&method.as_str()) {
                return Err(format!("Unsupported method: {method}"));
            }
            if method != "GET" && !approved {
                return Err(format!(
                    "{method} request to the custom API requires explicit approval."
                ));
            }
            let url = custom_url(config, param_str(params, "path"))?;
            if let Some(extra) = params.get("query").and_then(Value::as_object) {
                for (key, value) in extra {
                    query.push((key.clone(), json_scalar(value)));
                }
            }
            let client = http_client(30)?;
            let mut request = client
                .request(
                    reqwest::Method::from_bytes(method.as_bytes()).map_err(|e| e.to_string())?,
                    &url,
                )
                .header("Accept", "application/json");
            for (key, value) in &headers {
                request = request.header(key, value);
            }
            if !query.is_empty() {
                request = request.query(&query);
            }
            if method != "GET" {
                if let Some(body) = params.get("body").filter(|v| !v.is_null()) {
                    request = request.json(body);
                }
            }
            let response = request
                .send()
                .await
                .map_err(|_| format!("Custom API request failed: {url}"))?;
            let (status, body) = response_json(response).await;
            let detail = json!({"method": method, "url": url, "status": status});
            Ok((json!({"status": status, "body": body}), detail))
        }
        other => Err(format!("Unknown action: {other}")),
    }
}

fn custom_url(config: &Value, path: &str) -> Result<String, String> {
    let base = config_str(config, "base_url").trim_end_matches('/');
    if base.is_empty() {
        return Err("Custom API base_url not set.".to_string());
    }
    if !(base.starts_with("http://") || base.starts_with("https://")) {
        return Err("Custom API base_url must start with http:// or https://".to_string());
    }
    if path.is_empty() {
        return Ok(base.to_string());
    }
    Ok(format!("{}/{}", base, path.trim_start_matches('/')))
}

type Pairs = Vec<(String, String)>;

fn custom_auth(config: &Value, secret: &str) -> (Pairs, Pairs) {
    let auth_type = {
        let value = config_str(config, "auth_type");
        if value.is_empty() {
            "bearer".to_string()
        } else {
            value.to_ascii_lowercase()
        }
    };
    let mut headers = Vec::new();
    let mut query = Vec::new();
    if auth_type == "none" || secret.is_empty() {
        return (headers, query);
    }
    match auth_type.as_str() {
        "bearer" => headers.push(("Authorization".to_string(), format!("Bearer {secret}"))),
        "header" => {
            let name = {
                let value = config_str(config, "auth_header");
                if value.is_empty() {
                    "X-API-Key".to_string()
                } else {
                    value.to_string()
                }
            };
            headers.push((name, secret.to_string()));
        }
        "query" => {
            let name = {
                let value = config_str(config, "auth_header");
                if value.is_empty() {
                    "api_key".to_string()
                } else {
                    value.to_string()
                }
            };
            query.push((name, secret.to_string()));
        }
        "basic" => {
            let token = if secret.contains(':') {
                secret.to_string()
            } else {
                format!(":{secret}")
            };
            let encoded = base64::engine::general_purpose::STANDARD.encode(token);
            headers.push(("Authorization".to_string(), format!("Basic {encoded}")));
        }
        _ => {}
    }
    (headers, query)
}

fn json_scalar(value: &Value) -> String {
    match value {
        Value::String(text) => text.clone(),
        other => other.to_string(),
    }
}

fn http_client(timeout_s: u64) -> Result<reqwest::Client, String> {
    reqwest::Client::builder()
        .timeout(Duration::from_secs(timeout_s))
        .build()
        .map_err(|e| format!("Could not start the HTTP client: {e}"))
}

async fn response_json(response: reqwest::Response) -> (u16, Value) {
    let status = response.status().as_u16();
    let text = response.text().await.unwrap_or_default();
    let body =
        serde_json::from_str::<Value>(&text).unwrap_or_else(|_| json!(take_chars(&text, 2000)));
    (status, body)
}

// -------------------------------------------------------------------- ollama
async fn ollama(config: &Value, action: &str, params: &Value) -> Result<(Value, Value), String> {
    let base = {
        let value = config_str(config, "base_url");
        if value.is_empty() {
            "http://127.0.0.1:11434"
        } else {
            value
        }
    }
    .trim_end_matches('/')
    .to_string();
    match action {
        "list_models" => {
            let client = http_client(20)?;
            let response = client
                .get(format!("{base}/api/tags"))
                .send()
                .await
                .map_err(|_| {
                    format!(
                        "Ollama is not reachable at {base}. Make sure Ollama is running locally."
                    )
                })?;
            if response.status().as_u16() >= 400 {
                return Err(format!(
                    "Ollama request failed ({})",
                    response.status().as_u16()
                ));
            }
            let data = response.json::<Value>().await.map_err(|e| e.to_string())?;
            let models: Vec<String> = data
                .get("models")
                .and_then(Value::as_array)
                .map(|items| {
                    items
                        .iter()
                        .filter_map(|item| item.get("name").and_then(Value::as_str))
                        .filter(|name| !name.is_empty())
                        .map(str::to_string)
                        .collect()
                })
                .unwrap_or_default();
            let detail = json!({"count": models.len()});
            Ok((json!({"models": models}), detail))
        }
        "chat" => {
            let message = param_str(params, "message");
            let model = param_str(params, "model");
            if message.is_empty() || model.is_empty() {
                return Err("message and model are required".to_string());
            }
            let client = http_client(180)?;
            let response = client
                .post(format!("{base}/api/chat"))
                .json(&json!({
                    "model": model,
                    "messages": [{"role": "user", "content": message}],
                    "stream": false,
                }))
                .send()
                .await
                .map_err(|_| {
                    format!(
                        "Ollama is not reachable at {base}. Make sure Ollama is running locally."
                    )
                })?;
            let status = response.status().as_u16();
            if status >= 400 {
                let text = response.text().await.unwrap_or_default();
                return Err(format!(
                    "Ollama chat failed ({status}): {}",
                    take_chars(&text, 200)
                ));
            }
            let data = response.json::<Value>().await.map_err(|e| e.to_string())?;
            let content = data
                .get("message")
                .and_then(|m| m.get("content"))
                .and_then(Value::as_str)
                .unwrap_or("");
            let detail = json!({"model": model});
            Ok((json!({"content": content, "model": model}), detail))
        }
        other => Err(format!("Unknown action: {other}")),
    }
}

// ---------------------------------------------------------- openai-compatible
async fn openai_compatible(
    config: &Value,
    secret: &str,
    action: &str,
    params: &Value,
) -> Result<(Value, Value), String> {
    let base = config_str(config, "base_url").trim_end_matches('/');
    if base.is_empty() {
        return Err("The API base URL is not configured.".to_string());
    }
    match action {
        "list_models" => {
            let client = http_client(20)?;
            let mut request = client
                .get(format!("{base}/models"))
                .header("Accept", "application/json");
            if !secret.is_empty() {
                request = request.header("Authorization", format!("Bearer {secret}"));
            }
            let response = request
                .send()
                .await
                .map_err(|_| "Endpoint unreachable".to_string())?;
            let status = response.status().as_u16();
            if status >= 400 {
                let text = response.text().await.unwrap_or_default();
                return Err(format!(
                    "Model list failed ({status}): {}",
                    take_chars(&text, 200)
                ));
            }
            let data = response.json::<Value>().await.map_err(|e| e.to_string())?;
            let models: Vec<String> = data
                .get("data")
                .and_then(Value::as_array)
                .map(|items| {
                    items
                        .iter()
                        .filter_map(|item| item.get("id").and_then(Value::as_str))
                        .map(str::to_string)
                        .collect()
                })
                .unwrap_or_default();
            let detail = json!({"count": models.len()});
            Ok((json!({"models": models}), detail))
        }
        "chat" => {
            let message = param_str(params, "message");
            let model = {
                let value = param_str(params, "model");
                if value.is_empty() {
                    config_str(config, "model")
                } else {
                    value
                }
            };
            if message.is_empty() || model.is_empty() {
                return Err("message and model are required".to_string());
            }
            let client = http_client(120)?;
            let mut request = client
                .post(format!("{base}/chat/completions"))
                .header("Accept", "application/json")
                .json(&json!({
                    "model": model,
                    "messages": [{"role": "user", "content": message}],
                }));
            if !secret.is_empty() {
                request = request.header("Authorization", format!("Bearer {secret}"));
            }
            let response = request
                .send()
                .await
                .map_err(|_| "Endpoint unreachable".to_string())?;
            let status = response.status().as_u16();
            if status >= 400 {
                let text = response.text().await.unwrap_or_default();
                return Err(format!(
                    "Chat request failed ({status}): {}",
                    take_chars(&text, 200)
                ));
            }
            let data = response.json::<Value>().await.map_err(|e| e.to_string())?;
            let content = data
                .get("choices")
                .and_then(Value::as_array)
                .and_then(|choices| choices.first())
                .and_then(|choice| choice.get("message"))
                .and_then(|message| message.get("content"))
                .and_then(Value::as_str)
                .unwrap_or("");
            let detail = json!({"model": model});
            Ok((json!({"content": content, "model": model}), detail))
        }
        other => Err(format!("Unknown action: {other}")),
    }
}

fn int_param(params: &Value, key: &str, default: i64) -> i64 {
    match params.get(key) {
        Some(Value::Number(n)) => n.as_i64().unwrap_or(default),
        Some(Value::String(s)) => s.trim().parse::<i64>().unwrap_or(default),
        _ => default,
    }
}

fn token_field(tokens: &Value, key: &str) -> String {
    tokens
        .get(key)
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string()
}

async fn read_json(response: reqwest::Response) -> (u16, Value, String) {
    let status = response.status().as_u16();
    let text = response.text().await.unwrap_or_default();
    let data = serde_json::from_str::<Value>(&text).unwrap_or(Value::Null);
    (status, data, text)
}

// -------------------------------------------------------------------- slack
const SLACK_API: &str = "https://slack.com/api";

fn slack_error(status: u16, data: &Value, raw: &str) -> String {
    if data.is_null() {
        return format!("Slack API error ({status}): {}", take_chars(raw, 200));
    }
    let error = data.get("error").and_then(Value::as_str).unwrap_or("");
    if !error.is_empty() {
        format!("Slack API error: {error}")
    } else {
        format!("Slack API error: {}", take_chars(&data.to_string(), 200))
    }
}

async fn slack(
    _secret: &str,
    tokens: &Value,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let token = token_field(tokens, "access_token");
    if token.is_empty() {
        return Err("Slack OAuth token not configured. Authorize the account first.".to_string());
    }
    slack_with_base(SLACK_API, &token, action, params, approved).await
}

async fn slack_with_base(
    base: &str,
    token: &str,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let client = http_client(30)?;
    let auth = format!("Bearer {token}");
    match action {
        "list_channels" => {
            let limit = int_param(params, "limit", 100);
            let response = client
                .get(format!("{base}/conversations.list"))
                .header("Authorization", &auth)
                .query(&[
                    ("limit", limit.to_string()),
                    ("types", "public_channel,private_channel".to_string()),
                    ("exclude_archived", "true".to_string()),
                ])
                .send()
                .await
                .map_err(|e| format!("Slack request failed: {e}"))?;
            let (status, data, raw) = read_json(response).await;
            if !(200..300).contains(&status)
                || data.get("ok") == Some(&Value::Bool(false))
                || data.get("error").is_some()
            {
                return Err(slack_error(status, &data, &raw));
            }
            let channels = data.get("channels").cloned().unwrap_or_else(|| json!([]));
            let count = channels.as_array().map(Vec::len).unwrap_or(0);
            Ok((json!({"channels": channels}), json!({"count": count})))
        }
        "post_message" => {
            if !approved {
                return Err("Posting to Slack requires explicit approval.".to_string());
            }
            let channel = param_str(params, "channel");
            let text = param_str(params, "text");
            if channel.is_empty() || text.is_empty() {
                return Err("channel and text are required".to_string());
            }
            let response = client
                .post(format!("{base}/chat.postMessage"))
                .header("Authorization", &auth)
                .json(&json!({"channel": channel, "text": text}))
                .send()
                .await
                .map_err(|e| format!("Slack request failed: {e}"))?;
            let (status, data, raw) = read_json(response).await;
            if !(200..300).contains(&status)
                || data.get("ok") == Some(&Value::Bool(false))
                || data.get("error").is_some()
            {
                return Err(slack_error(status, &data, &raw));
            }
            let sent = data.get("ok").and_then(Value::as_bool).unwrap_or(true);
            Ok((data, json!({"channel": channel, "sent": sent})))
        }
        "files_upload" => {
            if !approved {
                return Err("Uploading to Slack requires explicit approval.".to_string());
            }
            let channel = param_str(params, "channel");
            let file_path = param_str(params, "file_path");
            let filename = {
                let value = param_str(params, "filename");
                if value.is_empty() {
                    "upload.txt"
                } else {
                    value
                }
            };
            let bytes = std::fs::read(file_path)
                .map_err(|e| format!("Could not read `{file_path}`: {e}"))?;
            let form = reqwest::multipart::Form::new()
                .text("channels", channel.to_string())
                .part(
                    "file",
                    reqwest::multipart::Part::bytes(bytes).file_name(filename.to_string()),
                );
            let response = client
                .post(format!("{base}/files.upload"))
                .header("Authorization", &auth)
                .multipart(form)
                .send()
                .await
                .map_err(|e| format!("Slack upload failed: {e}"))?;
            let (status, data, raw) = read_json(response).await;
            if !(200..300).contains(&status)
                || data.get("ok") == Some(&Value::Bool(false))
                || data.get("error").is_some()
            {
                return Err(slack_error(status, &data, &raw));
            }
            let sent = data.get("ok").and_then(Value::as_bool).unwrap_or(true);
            Ok((
                data,
                json!({"channel": channel, "file": filename, "sent": sent}),
            ))
        }
        other => Err(format!("Unknown action: {other}")),
    }
}

async fn slack_test(base: &str, token: &str) -> Result<(), String> {
    let client = http_client(15)?;
    let response = client
        .get(format!("{base}/conversations.list"))
        .header("Authorization", format!("Bearer {token}"))
        .query(&[
            ("limit", "1".to_string()),
            ("types", "public_channel,private_channel".to_string()),
            ("exclude_archived", "true".to_string()),
        ])
        .send()
        .await
        .map_err(|e| format!("Slack request failed: {e}"))?;
    let (status, data, raw) = read_json(response).await;
    if !(200..300).contains(&status)
        || data.get("ok") == Some(&Value::Bool(false))
        || data.get("error").is_some()
    {
        return Err(slack_error(status, &data, &raw));
    }
    Ok(())
}

// ------------------------------------------------------------------- discord
const DISCORD_API: &str = "https://discord.com/api/v10";

async fn discord(
    secret: &str,
    tokens: &Value,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let mut token = token_field(tokens, "access_token");
    if token.is_empty() && !secret.is_empty() {
        token = if secret.starts_with("Bot ") {
            secret.to_string()
        } else {
            format!("Bot {secret}")
        };
    }
    if token.is_empty() {
        return Err("Discord OAuth token not configured. Authorize the account first.".to_string());
    }
    discord_with_base(DISCORD_API, &token, action, params, approved).await
}

fn discord_auth(token: &str) -> String {
    if token.starts_with("Bot ") || token.starts_with("Bearer ") {
        token.to_string()
    } else {
        format!("Bearer {token}")
    }
}

async fn discord_request(
    client: &reqwest::Client,
    method: reqwest::Method,
    url: &str,
    auth: &str,
    body: Option<&Value>,
) -> Result<Value, String> {
    let mut request = client.request(method, url).header("Authorization", auth);
    if let Some(body) = body {
        request = request.json(body);
    }
    let response = request
        .send()
        .await
        .map_err(|e| format!("Discord request failed: {e}"))?;
    if response.status().as_u16() == 204 {
        return Ok(json!({}));
    }
    let (status, data, text) = read_json(response).await;
    if !(200..300).contains(&status) || (data.is_object() && data.get("error").is_some()) {
        let message = data.get("message").and_then(Value::as_str).unwrap_or("");
        if !message.is_empty() {
            return Err(format!("Discord API error: {message}"));
        }
        if data.is_null() {
            return Err(format!(
                "Discord API error ({status}): {}",
                take_chars(&text, 200)
            ));
        }
        return Err(format!(
            "Discord API error: {}",
            take_chars(&data.to_string(), 200)
        ));
    }
    Ok(data)
}

async fn discord_with_base(
    base: &str,
    token: &str,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let client = http_client(30)?;
    let auth = discord_auth(token);
    match action {
        "list_text_channels" => {
            let limit = int_param(params, "limit", 100).max(0) as usize;
            let guilds: Vec<String> = {
                let one = param_str(params, "guild_id");
                if !one.is_empty() {
                    vec![one.to_string()]
                } else {
                    let data = discord_request(
                        &client,
                        reqwest::Method::GET,
                        &format!("{base}/users/@me/guilds"),
                        &auth,
                        None,
                    )
                    .await?;
                    data.as_array()
                        .map(|items| {
                            items
                                .iter()
                                .filter_map(|g| g.get("id").and_then(Value::as_str))
                                .map(str::to_string)
                                .collect()
                        })
                        .unwrap_or_default()
                }
            };
            let mut channels: Vec<Value> = Vec::new();
            for guild in guilds {
                let Ok(data) = discord_request(
                    &client,
                    reqwest::Method::GET,
                    &format!("{base}/guilds/{guild}/channels"),
                    &auth,
                    None,
                )
                .await
                else {
                    continue;
                };
                if let Some(items) = data.as_array() {
                    for channel in items {
                        if channel.get("type").and_then(Value::as_i64) == Some(0) {
                            channels.push(channel.clone());
                        }
                    }
                }
                if channels.len() >= limit {
                    break;
                }
            }
            channels.truncate(limit);
            let count = channels.len();
            Ok((json!({"channels": channels}), json!({"count": count})))
        }
        "send_message" => {
            if !approved {
                return Err("Sending to Discord requires explicit approval.".to_string());
            }
            let channel_id = param_str(params, "channel_id");
            let content = param_str(params, "content");
            if channel_id.is_empty() || content.is_empty() {
                return Err("channel_id and content are required".to_string());
            }
            let result = discord_request(
                &client,
                reqwest::Method::POST,
                &format!("{base}/channels/{channel_id}/messages"),
                &auth,
                Some(&json!({"content": content})),
            )
            .await?;
            let sent = result.get("id").map(|v| !v.is_null()).unwrap_or(false);
            Ok((result, json!({"channel": channel_id, "sent": sent})))
        }
        "files_upload" => {
            if !approved {
                return Err("Uploading to Discord requires explicit approval.".to_string());
            }
            let channel_id = param_str(params, "channel_id");
            let file_path = param_str(params, "file_path");
            let filename = {
                let value = param_str(params, "filename");
                if value.is_empty() {
                    "upload.txt"
                } else {
                    value
                }
            };
            let bytes = std::fs::read(file_path)
                .map_err(|e| format!("Could not read `{file_path}`: {e}"))?;
            let form = reqwest::multipart::Form::new().part(
                "file",
                reqwest::multipart::Part::bytes(bytes).file_name(filename.to_string()),
            );
            let response = client
                .post(format!("{base}/channels/{channel_id}/messages"))
                .header("Authorization", &auth)
                .multipart(form)
                .send()
                .await
                .map_err(|e| format!("Discord upload failed: {e}"))?;
            let (status, data, raw) = read_json(response).await;
            if !(200..300).contains(&status) {
                let message = data.get("message").and_then(Value::as_str).unwrap_or("");
                let detail = if message.is_empty() {
                    take_chars(&raw, 200)
                } else {
                    message.to_string()
                };
                return Err(format!("Discord upload failed: {detail}"));
            }
            let sent = data.get("id").map(|v| !v.is_null()).unwrap_or(false);
            Ok((
                data,
                json!({"channel": channel_id, "file": filename, "sent": sent}),
            ))
        }
        other => Err(format!("Unknown action: {other}")),
    }
}

async fn discord_test(base: &str, token: &str) -> Result<(), String> {
    let client = http_client(15)?;
    let auth = discord_auth(token);
    let response = client
        .get(format!("{base}/users/@me/guilds"))
        .header("Authorization", &auth)
        .send()
        .await
        .map_err(|e| format!("Discord request failed: {e}"))?;
    let (status, data, text) = read_json(response).await;
    if !(200..300).contains(&status) || (data.is_object() && data.get("error").is_some()) {
        let message = data.get("message").and_then(Value::as_str).unwrap_or("");
        if !message.is_empty() {
            return Err(format!("Discord API error: {message}"));
        }
        return Err(format!(
            "Discord API error ({status}): {}",
            take_chars(&text, 200)
        ));
    }
    Ok(())
}

// -------------------------------------------------------------------- notion
const NOTION_BASE: &str = "https://api.notion.com/v1";

async fn notion(
    secret: &str,
    tokens: &Value,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let mut token = secret.to_string();
    if token.is_empty() {
        token = token_field(tokens, "access_token");
    }
    if token.is_empty() {
        return Err(
            "Notion is not connected. Use Continue with Notion or add an integration token."
                .to_string(),
        );
    }
    notion_with_base(NOTION_BASE, &token, action, params, approved).await
}

async fn notion_request(
    client: &reqwest::Client,
    method: reqwest::Method,
    url: &str,
    token: &str,
    body: Option<&Value>,
) -> Result<Value, String> {
    let mut request = client
        .request(method, url)
        .header("Authorization", format!("Bearer {token}"))
        .header("Content-Type", "application/json")
        .header("Notion-Version", "2022-06-28");
    if let Some(body) = body {
        request = request.json(body);
    }
    let response = request
        .send()
        .await
        .map_err(|e| format!("Notion request failed: {e}"))?;
    let (status, data, text) = read_json(response).await;
    if !(200..300).contains(&status) {
        let message = data.get("message").and_then(Value::as_str).unwrap_or("");
        let detail = if message.is_empty() {
            take_chars(&text, 300)
        } else {
            message.to_string()
        };
        return Err(format!("Notion API error ({status}): {detail}"));
    }
    Ok(data)
}

async fn notion_with_base(
    base: &str,
    token: &str,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let client = http_client(30)?;
    match action {
        "query_db" => {
            let database_id = param_str(params, "database_id");
            if database_id.is_empty() {
                return Err("database_id is required".to_string());
            }
            let mut payload = serde_json::Map::new();
            payload.insert("page_size".into(), json!(100));
            if let Some(filter) = params.get("filter").filter(|v| !v.is_null()) {
                payload.insert("filter".into(), filter.clone());
            }
            if let Some(sorts) = params.get("sorts").filter(|v| !v.is_null()) {
                payload.insert("sorts".into(), sorts.clone());
            }
            let result = notion_request(
                &client,
                reqwest::Method::POST,
                &format!("{base}/databases/{database_id}/query"),
                token,
                Some(&Value::Object(payload)),
            )
            .await?;
            let results = result
                .get("results")
                .and_then(Value::as_array)
                .map(Vec::len)
                .unwrap_or(0);
            Ok((
                result,
                json!({"database_id": database_id, "results": results}),
            ))
        }
        "create_page" => {
            if !approved {
                return Err("Creating a Notion page requires explicit approval.".to_string());
            }
            let parent = params
                .get("parent")
                .cloned()
                .filter(|v| v.is_object() && !v.as_object().is_some_and(|o| o.is_empty()))
                .unwrap_or(Value::Null);
            if parent.is_null() {
                return Err("parent is required (e.g. {\"database_id\": \"...\"})".to_string());
            }
            let mut payload = serde_json::Map::new();
            payload.insert("parent".into(), parent);
            payload.insert(
                "properties".into(),
                params
                    .get("properties")
                    .cloned()
                    .unwrap_or_else(|| json!({})),
            );
            if let Some(children) = params
                .get("children")
                .and_then(Value::as_array)
                .filter(|items| !items.is_empty())
            {
                payload.insert("children".into(), json!(children));
            }
            let result = notion_request(
                &client,
                reqwest::Method::POST,
                &format!("{base}/pages"),
                token,
                Some(&Value::Object(payload)),
            )
            .await?;
            Ok((
                result.clone(),
                json!({"page_id": result.get("id").cloned().unwrap_or(Value::Null)}),
            ))
        }
        "update_page" => {
            if !approved {
                return Err("Updating a Notion page requires explicit approval.".to_string());
            }
            let page_id = param_str(params, "page_id");
            if page_id.is_empty() {
                return Err("page_id is required".to_string());
            }
            let payload = json!({
                "properties": params.get("properties").cloned().unwrap_or_else(|| json!({})),
            });
            let result = notion_request(
                &client,
                reqwest::Method::PATCH,
                &format!("{base}/pages/{page_id}"),
                token,
                Some(&payload),
            )
            .await?;
            Ok((result, json!({"page_id": page_id})))
        }
        other => Err(format!("Unknown action: {other}")),
    }
}

async fn notion_test(base: &str, token: &str) -> Result<(), String> {
    let client = http_client(15)?;
    let response = client
        .get(format!("{base}/users/me"))
        .header("Authorization", format!("Bearer {token}"))
        .header("Notion-Version", "2022-06-28")
        .send()
        .await
        .map_err(|e| format!("Notion request failed: {e}"))?;
    let (status, data, text) = read_json(response).await;
    if !(200..300).contains(&status) {
        let message = data.get("message").and_then(Value::as_str).unwrap_or("");
        let detail = if message.is_empty() {
            take_chars(&text, 300)
        } else {
            message.to_string()
        };
        return Err(format!("Notion API error ({status}): {detail}"));
    }
    Ok(())
}

// -------------------------------------------------------------------- github
const GITHUB_API: &str = "https://api.github.com";

async fn github(
    secret: &str,
    tokens: &Value,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let mut token = secret.to_string();
    if token.is_empty() {
        token = token_field(tokens, "access_token");
    }
    if token.is_empty() {
        return Err(
            "GitHub is not connected. Use Continue with GitHub or add a personal access token."
                .to_string(),
        );
    }
    github_with_base(GITHUB_API, &token, action, params, approved).await
}

async fn github_request(
    client: &reqwest::Client,
    method: reqwest::Method,
    url: &str,
    token: &str,
    query: &[(String, String)],
    body: Option<&Value>,
) -> Result<Value, String> {
    let mut request = client
        .request(method, url)
        .header("Authorization", format!("Bearer {token}"))
        .header("Accept", "application/vnd.github+json")
        .header("X-GitHub-Api-Version", "2022-11-28")
        .header("User-Agent", "LOOP-agent");
    if !query.is_empty() {
        request = request.query(query);
    }
    if let Some(body) = body {
        request = request.json(body);
    }
    let response = request
        .send()
        .await
        .map_err(|e| format!("GitHub request failed: {e}"))?;
    let (status, data, text) = read_json(response).await;
    if !(200..300).contains(&status) {
        let message = data.get("message").and_then(Value::as_str).unwrap_or("");
        let detail = if message.is_empty() {
            take_chars(&text, 200)
        } else {
            message.to_string()
        };
        return Err(format!("GitHub API error ({status}): {detail}"));
    }
    Ok(data)
}

async fn github_with_base(
    base: &str,
    token: &str,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let client = http_client(30)?;
    match action {
        "get_user" => {
            let user = github_request(
                &client,
                reqwest::Method::GET,
                &format!("{base}/user"),
                token,
                &[],
                None,
            )
            .await?;
            let login = user.get("login").cloned().unwrap_or(Value::Null);
            Ok((
                json!({
                    "login": login,
                    "name": user.get("name").cloned().unwrap_or(Value::Null),
                    "id": user.get("id").cloned().unwrap_or(Value::Null),
                    "html_url": user.get("html_url").cloned().unwrap_or(Value::Null),
                }),
                json!({"login": login}),
            ))
        }
        "list_repos" => {
            let per_page = int_param(params, "per_page", 30).max(1);
            let sort = {
                let value = param_str(params, "sort");
                if value.is_empty() {
                    "updated"
                } else {
                    value
                }
            };
            let data = github_request(
                &client,
                reqwest::Method::GET,
                &format!("{base}/user/repos"),
                token,
                &[
                    ("per_page".to_string(), per_page.to_string()),
                    ("sort".to_string(), sort.to_string()),
                ],
                None,
            )
            .await?;
            let repos: Vec<Value> = data
                .as_array()
                .map(|items| {
                    items
                        .iter()
                        .map(|r| {
                            json!({
                                "full_name": r.get("full_name").cloned().unwrap_or(Value::Null),
                                "private": r.get("private").cloned().unwrap_or(Value::Null),
                                "description": r.get("description").cloned().unwrap_or(Value::Null),
                                "html_url": r.get("html_url").cloned().unwrap_or(Value::Null),
                                "default_branch": r.get("default_branch").cloned().unwrap_or(Value::Null),
                                "updated_at": r.get("updated_at").cloned().unwrap_or(Value::Null),
                            })
                        })
                        .collect()
                })
                .unwrap_or_default();
            let count = repos.len();
            Ok((json!({"repositories": repos}), json!({"count": count})))
        }
        "list_issues" => {
            let owner = param_str(params, "owner");
            let repo = param_str(params, "repo");
            if owner.is_empty() || repo.is_empty() {
                return Err("owner and repo are required".to_string());
            }
            let state = {
                let value = param_str(params, "state");
                if value.is_empty() {
                    "open"
                } else {
                    value
                }
            };
            let per_page = int_param(params, "per_page", 30).max(1);
            let data = github_request(
                &client,
                reqwest::Method::GET,
                &format!("{base}/repos/{owner}/{repo}/issues"),
                token,
                &[
                    ("state".to_string(), state.to_string()),
                    ("per_page".to_string(), per_page.to_string()),
                ],
                None,
            )
            .await?;
            let issues: Vec<Value> = data
                .as_array()
                .map(|items| {
                    items
                        .iter()
                        .filter(|i| i.is_object())
                        .map(|i| {
                            json!({
                                "number": i.get("number").cloned().unwrap_or(Value::Null),
                                "title": i.get("title").cloned().unwrap_or(Value::Null),
                                "state": i.get("state").cloned().unwrap_or(Value::Null),
                                "html_url": i.get("html_url").cloned().unwrap_or(Value::Null),
                                "user": i.get("user").and_then(|u| u.get("login")).cloned().unwrap_or(Value::Null),
                                "pull_request": !i.get("pull_request").map(Value::is_null).unwrap_or(true),
                            })
                        })
                        .collect()
                })
                .unwrap_or_default();
            let count = issues.len();
            Ok((
                json!({"issues": issues}),
                json!({"repo": format!("{owner}/{repo}"), "count": count}),
            ))
        }
        "create_issue" => {
            if !approved {
                return Err("Creating a GitHub issue requires explicit approval.".to_string());
            }
            let owner = param_str(params, "owner");
            let repo = param_str(params, "repo");
            let title = param_str(params, "title");
            if owner.is_empty() || repo.is_empty() || title.is_empty() {
                return Err("owner, repo and title are required".to_string());
            }
            let mut payload = serde_json::Map::new();
            payload.insert("title".into(), json!(title));
            payload.insert("body".into(), json!(param_str(params, "body")));
            if let Some(labels) = params
                .get("labels")
                .filter(|v| v.as_array().is_some_and(|items| !items.is_empty()))
            {
                payload.insert("labels".into(), labels.clone());
            }
            let issue = github_request(
                &client,
                reqwest::Method::POST,
                &format!("{base}/repos/{owner}/{repo}/issues"),
                token,
                &[],
                Some(&Value::Object(payload)),
            )
            .await?;
            let number = issue.get("number").cloned().unwrap_or(Value::Null);
            Ok((
                json!({
                    "number": number,
                    "html_url": issue.get("html_url").cloned().unwrap_or(Value::Null),
                    "title": issue.get("title").cloned().unwrap_or(Value::Null),
                }),
                json!({"repo": format!("{owner}/{repo}"), "number": number}),
            ))
        }
        other => Err(format!("Unknown action: {other}")),
    }
}

async fn github_test(base: &str, token: &str) -> Result<(), String> {
    let client = http_client(15)?;
    let response = client
        .get(format!("{base}/user"))
        .header("Authorization", format!("Bearer {token}"))
        .header("Accept", "application/vnd.github+json")
        .header("User-Agent", "LOOP-agent")
        .send()
        .await
        .map_err(|e| format!("GitHub request failed: {e}"))?;
    let (status, data, text) = read_json(response).await;
    if status != 200 {
        let message = data.get("message").and_then(Value::as_str).unwrap_or("");
        let detail = if message.is_empty() {
            take_chars(&text, 200)
        } else {
            message.to_string()
        };
        return Err(format!("GitHub API error ({status}): {detail}"));
    }
    Ok(())
}

// -------------------------------------------------------------------- linear
const LINEAR_API: &str = "https://api.linear.app/graphql";

async fn linear(
    secret: &str,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    if secret.is_empty() {
        return Err("Linear API key not configured.".to_string());
    }
    linear_with_base(LINEAR_API, secret, action, params, approved).await
}

async fn linear_graphql(
    base: &str,
    token: &str,
    query: &str,
    variables: Value,
) -> Result<Value, String> {
    let client = http_client(30)?;
    let response = client
        .post(base)
        .header("Authorization", token)
        .header("Content-Type", "application/json")
        .json(&json!({"query": query, "variables": variables}))
        .send()
        .await
        .map_err(|e| format!("Linear request failed: {e}"))?;
    let (status, data, text) = read_json(response).await;
    if status != 200 {
        return Err(format!(
            "Linear API error ({status}): {}",
            take_chars(&text, 200)
        ));
    }
    if let Some(errors) = data.get("errors").and_then(Value::as_array) {
        if let Some(first) = errors.first() {
            let message = first.get("message").and_then(Value::as_str).unwrap_or("");
            if !message.is_empty() {
                return Err(format!("Linear API error: {message}"));
            }
        }
        return Err(format!(
            "Linear API error: {}",
            take_chars(&json!(errors).to_string(), 200)
        ));
    }
    Ok(data
        .get("data")
        .cloned()
        .filter(Value::is_object)
        .unwrap_or_else(|| json!({})))
}

async fn linear_with_base(
    base: &str,
    token: &str,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    match action {
        "list_issues" => {
            let query = "query($first: Int, $teamId: String) { issues(first: $first, filter: { team: { id: { eq: $teamId } } }) { nodes { id identifier title state { name } url team { id name } } } }";
            let team_id = {
                let value = param_str(params, "team_id");
                if value.is_empty() {
                    Value::Null
                } else {
                    json!(value)
                }
            };
            let variables = json!({
                "first": int_param(params, "first", 25),
                "teamId": team_id,
            });
            let data = linear_graphql(base, token, query, variables).await?;
            let issues: Vec<Value> = data
                .get("issues")
                .and_then(|v| v.get("nodes"))
                .and_then(Value::as_array)
                .map(|nodes| nodes.iter().filter(|n| !n.is_null()).cloned().collect())
                .unwrap_or_default();
            let count = issues.len();
            Ok((json!({"issues": issues}), json!({"count": count})))
        }
        "create_issue" => {
            if !approved {
                return Err("Creating a Linear issue requires explicit approval.".to_string());
            }
            let team_id = param_str(params, "team_id");
            let title = param_str(params, "title");
            if team_id.is_empty() || title.is_empty() {
                return Err("team_id and title are required".to_string());
            }
            let query = "mutation($teamId: String!, $title: String!, $description: String) { issueCreate(input: { teamId: $teamId, title: $title, description: $description }) { success issue { id identifier title url } } }";
            let variables = json!({
                "teamId": team_id,
                "title": title,
                "description": param_str(params, "description"),
            });
            let data = linear_graphql(base, token, query, variables).await?;
            let payload = data
                .get("issueCreate")
                .cloned()
                .unwrap_or_else(|| json!({}));
            if payload.get("success").and_then(Value::as_bool) != Some(true) {
                return Err("Linear did not create the issue".to_string());
            }
            let issue = payload
                .get("issue")
                .cloned()
                .filter(Value::is_object)
                .unwrap_or_else(|| json!({}));
            let identifier = issue.get("identifier").cloned().unwrap_or(Value::Null);
            Ok((issue, json!({"identifier": identifier})))
        }
        other => Err(format!("Unknown action: {other}")),
    }
}

async fn linear_test(base: &str, token: &str) -> Result<(), String> {
    let data = linear_graphql(base, token, "{ viewer { id name } }", json!({})).await?;
    let has_id = data
        .get("viewer")
        .and_then(|v| v.get("id"))
        .and_then(Value::as_str)
        .is_some_and(|id| !id.is_empty());
    if has_id {
        Ok(())
    } else {
        Err("Linear viewer not found".to_string())
    }
}

// ---------------------------------------------------------------------- jira
fn encode_path(segment: &str) -> String {
    let mut out = String::new();
    for byte in segment.bytes() {
        if byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.' | b'~') {
            out.push(byte as char);
        } else {
            out.push_str(&format!("%{byte:02X}"));
        }
    }
    out
}

fn jira_config(config: &Value, secret: &str) -> Result<(String, String, String), String> {
    let base = config_str(config, "base_url")
        .trim_end_matches('/')
        .to_string();
    let email = config_str(config, "email").to_string();
    if base.is_empty() {
        return Err(
            "Jira base_url is not configured (e.g. https://your-domain.atlassian.net).".to_string(),
        );
    }
    if email.is_empty() || secret.is_empty() {
        return Err("Jira email and API token are required.".to_string());
    }
    Ok((base, email, secret.to_string()))
}

fn jira_headers(email: &str, token: &str) -> String {
    let raw = base64::engine::general_purpose::STANDARD.encode(format!("{email}:{token}"));
    format!("Basic {raw}")
}

async fn jira(
    config: &Value,
    secret: &str,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let (base, email, token) = jira_config(config, secret)?;
    jira_with_base(&base, &email, &token, action, params, approved).await
}

async fn jira_with_base(
    base: &str,
    email: &str,
    token: &str,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let client = http_client(30)?;
    let auth = jira_headers(email, token);
    match action {
        "search_issues" => {
            let jql = {
                let value = param_str(params, "jql");
                if value.is_empty() {
                    "order by updated DESC"
                } else {
                    value
                }
            };
            let max_results = int_param(params, "max_results", 25);
            let response = client
                .get(format!("{base}/rest/api/3/search"))
                .header("Authorization", &auth)
                .header("Accept", "application/json")
                .query(&[
                    ("jql", jql.to_string()),
                    ("maxResults", max_results.to_string()),
                    (
                        "fields",
                        "summary,status,assignee,priority,updated".to_string(),
                    ),
                ])
                .send()
                .await
                .map_err(|e| format!("Jira request failed: {e}"))?;
            let (status, data, text) = read_json(response).await;
            if status != 200 {
                return Err(format!(
                    "Jira search failed ({status}): {}",
                    take_chars(&text, 200)
                ));
            }
            let issues: Vec<Value> = data
                .get("issues")
                .and_then(Value::as_array)
                .map(|items| {
                    items
                        .iter()
                        .map(|i| {
                            let fields = i.get("fields").cloned().unwrap_or_else(|| json!({}));
                            json!({
                                "key": i.get("key").cloned().unwrap_or(Value::Null),
                                "summary": fields.get("summary").cloned().unwrap_or(Value::Null),
                                "status": fields.get("status").and_then(|v| v.get("name")).cloned().unwrap_or(Value::Null),
                                "priority": fields.get("priority").and_then(|v| v.get("name")).cloned().unwrap_or(Value::Null),
                                "updated": fields.get("updated").cloned().unwrap_or(Value::Null),
                            })
                        })
                        .collect()
                })
                .unwrap_or_default();
            let count = issues.len();
            let total = data
                .get("total")
                .and_then(Value::as_i64)
                .unwrap_or(count as i64);
            Ok((
                json!({"total": total, "issues": issues}),
                json!({"count": count, "jql": jql}),
            ))
        }
        "get_issue" => {
            let key = param_str(params, "issue_key");
            if key.is_empty() {
                return Err("issue_key is required".to_string());
            }
            let response = client
                .get(format!("{base}/rest/api/3/issue/{}", encode_path(key)))
                .header("Authorization", &auth)
                .header("Accept", "application/json")
                .send()
                .await
                .map_err(|e| format!("Jira request failed: {e}"))?;
            let (status, data, text) = read_json(response).await;
            if status != 200 {
                return Err(format!(
                    "Jira get issue failed ({status}): {}",
                    take_chars(&text, 200)
                ));
            }
            let fields = data.get("fields").cloned().unwrap_or_else(|| json!({}));
            Ok((
                json!({
                    "key": data.get("key").cloned().unwrap_or(Value::Null),
                    "summary": fields.get("summary").cloned().unwrap_or(Value::Null),
                    "description": fields.get("description").cloned().unwrap_or(Value::Null),
                    "status": fields.get("status").and_then(|v| v.get("name")).cloned().unwrap_or(Value::Null),
                    "issuetype": fields.get("issuetype").and_then(|v| v.get("name")).cloned().unwrap_or(Value::Null),
                    "assignee": fields.get("assignee").and_then(|v| v.get("displayName")).cloned().unwrap_or(Value::Null),
                    "created": fields.get("created").cloned().unwrap_or(Value::Null),
                    "updated": fields.get("updated").cloned().unwrap_or(Value::Null),
                }),
                json!({"issue_key": key}),
            ))
        }
        "create_issue" => {
            if !approved {
                return Err("Creating a Jira issue requires explicit approval.".to_string());
            }
            let project_key = param_str(params, "project_key");
            let summary = param_str(params, "summary");
            if project_key.is_empty() || summary.is_empty() {
                return Err("project_key and summary are required".to_string());
            }
            let description = param_str(params, "description");
            let issue_type = {
                let value = param_str(params, "issue_type");
                if value.is_empty() {
                    "Task"
                } else {
                    value
                }
            };
            let content = if description.is_empty() {
                json!([])
            } else {
                json!([{"type": "text", "text": description}])
            };
            let payload = json!({
                "fields": {
                    "project": {"key": project_key},
                    "summary": summary,
                    "issuetype": {"name": issue_type},
                    "description": {
                        "type": "doc",
                        "version": 1,
                        "content": [{"type": "paragraph", "content": content}],
                    },
                }
            });
            let response = client
                .post(format!("{base}/rest/api/3/issue"))
                .header("Authorization", &auth)
                .header("Accept", "application/json")
                .header("Content-Type", "application/json")
                .json(&payload)
                .send()
                .await
                .map_err(|e| format!("Jira request failed: {e}"))?;
            let (status, data, text) = read_json(response).await;
            if status != 200 && status != 201 {
                return Err(format!(
                    "Jira create failed ({status}): {}",
                    take_chars(&text, 300)
                ));
            }
            let key = data.get("key").cloned().unwrap_or(Value::Null);
            Ok((
                json!({
                    "id": data.get("id").cloned().unwrap_or(Value::Null),
                    "key": key,
                    "self": data.get("self").cloned().unwrap_or(Value::Null),
                }),
                json!({"key": key, "project": project_key}),
            ))
        }
        other => Err(format!("Unknown action: {other}")),
    }
}

async fn jira_test(base: &str, email: &str, token: &str) -> Result<(), String> {
    let client = http_client(20)?;
    let response = client
        .get(format!("{base}/rest/api/3/myself"))
        .header("Authorization", jira_headers(email, token))
        .header("Accept", "application/json")
        .send()
        .await
        .map_err(|e| format!("Jira request failed: {e}"))?;
    let (status, _data, text) = read_json(response).await;
    if status != 200 {
        return Err(format!(
            "Jira test failed ({status}): {}",
            take_chars(&text, 200)
        ));
    }
    Ok(())
}

// ------------------------------------------------------------------ telegram
async fn telegram(
    secret: &str,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    if secret.is_empty() {
        return Err("Telegram bot token not configured.".to_string());
    }
    let base = format!("https://api.telegram.org/bot{secret}");
    telegram_with_base(&base, action, params, approved).await
}

async fn telegram_unwrap(response: reqwest::Response) -> Result<Value, String> {
    let (status, data, text) = read_json(response).await;
    if data.is_null() {
        return Err(format!(
            "Telegram API error ({status}): {}",
            take_chars(&text, 200)
        ));
    }
    if status != 200 || data.get("ok").and_then(Value::as_bool) != Some(true) {
        let description = data
            .get("description")
            .and_then(Value::as_str)
            .unwrap_or("");
        if !description.is_empty() {
            return Err(format!("Telegram API error: {description}"));
        }
        return Err(format!(
            "Telegram API error: {}",
            take_chars(&data.to_string(), 200)
        ));
    }
    Ok(data.get("result").cloned().unwrap_or(Value::Null))
}

async fn telegram_with_base(
    base: &str,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let client = http_client(40)?;
    match action {
        "get_me" => {
            let response = client
                .get(format!("{base}/getMe"))
                .send()
                .await
                .map_err(|e| format!("Telegram request failed: {e}"))?;
            let result = telegram_unwrap(response).await?;
            let username = result.get("username").cloned().unwrap_or(Value::Null);
            Ok((result, json!({"username": username})))
        }
        "get_updates" => {
            let response = client
                .get(format!("{base}/getUpdates"))
                .query(&[
                    ("limit", int_param(params, "limit", 20).to_string()),
                    ("timeout", int_param(params, "timeout", 0).to_string()),
                ])
                .send()
                .await
                .map_err(|e| format!("Telegram request failed: {e}"))?;
            let result = telegram_unwrap(response).await?;
            let updates = if result.is_array() { result } else { json!([]) };
            let count = updates.as_array().map(Vec::len).unwrap_or(0);
            Ok((json!({"updates": updates}), json!({"count": count})))
        }
        "send_message" => {
            if !approved {
                return Err("Sending a Telegram message requires explicit approval.".to_string());
            }
            let chat_id = param_str(params, "chat_id");
            let text = param_str(params, "text");
            if chat_id.is_empty() || text.is_empty() {
                return Err("chat_id and text are required".to_string());
            }
            let response = client
                .post(format!("{base}/sendMessage"))
                .json(&json!({"chat_id": chat_id, "text": text}))
                .send()
                .await
                .map_err(|e| format!("Telegram request failed: {e}"))?;
            let result = telegram_unwrap(response).await?;
            let message_id = result.get("message_id").cloned().unwrap_or(Value::Null);
            Ok((
                json!({
                    "message_id": message_id,
                    "chat": result.get("chat").cloned().unwrap_or(Value::Null),
                }),
                json!({"chat_id": chat_id, "message_id": message_id}),
            ))
        }
        other => Err(format!("Unknown action: {other}")),
    }
}

async fn telegram_test(base: &str) -> Result<(), String> {
    let client = http_client(20)?;
    let response = client
        .get(format!("{base}/getMe"))
        .send()
        .await
        .map_err(|e| format!("Telegram request failed: {e}"))?;
    telegram_unwrap(response).await?;
    Ok(())
}

// ---------------------------------------------------------------- oauth
const GOOGLE_TOKEN_URL: &str = "https://oauth2.googleapis.com/token";
const DRIVE_API: &str = "https://www.googleapis.com/drive/v3";
const UPLOAD_API: &str = "https://www.googleapis.com/upload/drive/v3";
const GMAIL_API: &str = "https://gmail.googleapis.com/gmail/v1";
const CALENDAR_API: &str = "https://www.googleapis.com/calendar/v3";
const SHEETS_API: &str = "https://sheets.googleapis.com/v4/spreadsheets";
const MS_TOKEN_URL: &str = "https://login.microsoftonline.com/common/oauth2/v2.0/token";
const GRAPH_API: &str = "https://graph.microsoft.com/v1.0";

fn unix_secs() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

fn token_number(tokens: &Value, key: &str, default: f64) -> f64 {
    match tokens.get(key) {
        Some(Value::Number(n)) => n.as_f64().unwrap_or(default),
        Some(Value::String(s)) => s.trim().parse::<f64>().unwrap_or(default),
        _ => default,
    }
}

fn redirect_port(config: &Value) -> u16 {
    match config.get("port") {
        Some(Value::Number(n)) => n.as_u64().filter(|p| *p > 0).map(|p| p as u16),
        Some(Value::String(s)) => s.trim().parse::<u16>().ok().filter(|p| *p > 0),
        _ => None,
    }
    .or_else(|| {
        std::env::var("LOOP_PORT")
            .ok()
            .and_then(|v| v.trim().parse::<u16>().ok())
            .filter(|p| *p > 0)
    })
    .unwrap_or(8765)
}

struct OAuthCtx<'a> {
    vault: Option<&'a Vault>,
    connector_id: &'a str,
    account_id: &'a str,
    config: &'a Value,
    secret: &'a str,
    tokens_text: &'a str,
}

impl OAuthCtx<'_> {
    async fn google_token(&self) -> Result<String, String> {
        let client_id = config_str(self.config, "client_id");
        if client_id.is_empty() || self.secret.is_empty() {
            return Err(format!(
                "{} client_id/client_secret not set.",
                self.connector_id
            ));
        }
        if self.tokens_text.trim().is_empty() {
            return Err("Google account not connected.".to_string());
        }
        let tokens: Value = serde_json::from_str(self.tokens_text)
            .ok()
            .filter(Value::is_object)
            .ok_or_else(|| {
                "Stored Google tokens are corrupt; reconnect the account.".to_string()
            })?;
        if unix_secs() < token_number(&tokens, "expires_at", 0.0) {
            let access = token_field(&tokens, "access_token");
            if access.is_empty() {
                return Err("Stored Google tokens are corrupt; reconnect the account.".to_string());
            }
            return Ok(access);
        }
        let refresh = token_field(&tokens, "refresh_token");
        if refresh.is_empty() {
            return Err("Google session expired and no refresh token; reconnect.".to_string());
        }
        let client = http_client(30)?;
        let fresh =
            google_refresh(&client, GOOGLE_TOKEN_URL, client_id, self.secret, &refresh).await?;
        if let Some(vault) = self.vault {
            let key = format!("{}:{}:tokens", self.connector_id, self.account_id);
            vault.save(&key, &fresh.to_string())?;
        }
        let access = token_field(&fresh, "access_token");
        if access.is_empty() {
            return Err("Google token refresh returned no access token.".to_string());
        }
        Ok(access)
    }

    async fn microsoft_token(&self) -> Result<String, String> {
        if self.tokens_text.trim().is_empty() {
            return Err(
                "Microsoft account not connected. Use Continue with Microsoft.".to_string(),
            );
        }
        let tokens: Value = serde_json::from_str(self.tokens_text)
            .ok()
            .filter(Value::is_object)
            .ok_or_else(|| {
                "Stored Microsoft tokens are corrupt; reconnect the account.".to_string()
            })?;
        if unix_secs() < token_number(&tokens, "expires_at", 0.0) {
            let access = token_field(&tokens, "access_token");
            if access.is_empty() {
                return Err(
                    "Stored Microsoft tokens are corrupt; reconnect the account.".to_string(),
                );
            }
            return Ok(access);
        }
        let refresh = token_field(&tokens, "refresh_token");
        if refresh.is_empty() {
            return Err("Microsoft session expired; reconnect the account.".to_string());
        }
        let client_id = {
            let value = config_str(self.config, "client_id");
            if value.is_empty() {
                std::env::var("LOOP_MICROSOFT_CLIENT_ID").unwrap_or_default()
            } else {
                value.to_string()
            }
        };
        let client_secret = if self.secret.is_empty() {
            std::env::var("LOOP_MICROSOFT_CLIENT_SECRET").unwrap_or_default()
        } else {
            self.secret.to_string()
        };
        let redirect_uri = format!(
            "http://127.0.0.1:{}/api/connectors/microsoft/callback",
            redirect_port(self.config)
        );
        let client = http_client(30)?;
        let fresh = microsoft_refresh(
            &client,
            MS_TOKEN_URL,
            &client_id,
            &client_secret,
            &refresh,
            &redirect_uri,
        )
        .await?;
        if let Some(vault) = self.vault {
            let key = format!("{}:{}:tokens", self.connector_id, self.account_id);
            vault.save(&key, &fresh.to_string())?;
        }
        let access = token_field(&fresh, "access_token");
        if access.is_empty() {
            return Err("Microsoft token refresh returned no access token.".to_string());
        }
        Ok(access)
    }
}

async fn google_refresh(
    client: &reqwest::Client,
    token_url: &str,
    client_id: &str,
    client_secret: &str,
    refresh_token: &str,
) -> Result<Value, String> {
    let body = format!(
        "refresh_token={}&client_id={}&client_secret={}&grant_type=refresh_token",
        encode_path(refresh_token),
        encode_path(client_id),
        encode_path(client_secret)
    );
    let response = client
        .post(token_url)
        .header("Content-Type", "application/x-www-form-urlencoded")
        .body(body)
        .send()
        .await
        .map_err(|e| format!("Google token refresh failed: {e}"))?;
    let (status, mut data, text) = read_json(response).await;
    if status != 200 {
        return Err(format!(
            "Google token refresh failed ({status}): {}",
            take_chars(&text, 200)
        ));
    }
    if !data.is_object() {
        return Err(format!(
            "Google token refresh returned an unexpected response: {}",
            take_chars(&text, 200)
        ));
    }
    if token_field(&data, "refresh_token").is_empty() {
        data["refresh_token"] = json!(refresh_token);
    }
    let expires_in = token_number(&data, "expires_in", 3600.0);
    data["expires_at"] = json!(unix_secs() + expires_in - 60.0);
    Ok(data)
}

async fn microsoft_refresh(
    client: &reqwest::Client,
    token_url: &str,
    client_id: &str,
    client_secret: &str,
    refresh_token: &str,
    redirect_uri: &str,
) -> Result<Value, String> {
    let mut body = format!(
        "client_id={}&grant_type=refresh_token&refresh_token={}&redirect_uri={}",
        encode_path(client_id),
        encode_path(refresh_token),
        encode_path(redirect_uri)
    );
    if !client_secret.is_empty() {
        body.push_str(&format!("&client_secret={}", encode_path(client_secret)));
    }
    let response = client
        .post(token_url)
        .header("Content-Type", "application/x-www-form-urlencoded")
        .body(body)
        .send()
        .await
        .map_err(|e| format!("Microsoft token refresh failed: {e}"))?;
    let (status, mut data, text) = read_json(response).await;
    if status != 200 {
        return Err(format!(
            "Microsoft token refresh failed ({status}): {}",
            take_chars(&text, 200)
        ));
    }
    if !data.is_object() {
        return Err(format!(
            "Microsoft token refresh returned an unexpected response: {}",
            take_chars(&text, 200)
        ));
    }
    if token_field(&data, "refresh_token").is_empty() {
        data["refresh_token"] = json!(refresh_token);
    }
    let expires_in = token_number(&data, "expires_in", 3600.0);
    data["expires_at"] = json!(unix_secs() + expires_in - 60.0);
    Ok(data)
}

fn bearer(token: &str) -> String {
    format!("Bearer {token}")
}

fn max_file_size_bytes() -> u64 {
    std::env::var("LOOP_MAX_FILE_SIZE_MB")
        .ok()
        .and_then(|v| v.trim().parse::<u64>().ok())
        .filter(|v| *v > 0)
        .unwrap_or(200)
        * 1024
        * 1024
}

// ------------------------------------------------------------ google drive
async fn google_drive_action(
    ctx: &OAuthCtx<'_>,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let token = ctx.google_token().await?;
    let temp_dir = LoopPaths::discover().root.join("tmp");
    google_drive_with_base(
        DRIVE_API, UPLOAD_API, &token, action, params, approved, &temp_dir,
    )
    .await
}

async fn google_drive_with_base(
    drive_base: &str,
    upload_base: &str,
    token: &str,
    action: &str,
    params: &Value,
    approved: bool,
    temp_dir: &Path,
) -> Result<(Value, Value), String> {
    let client = http_client(60)?;
    match action {
        "list_files" => {
            let folder_id = param_str(params, "folder_id");
            let page_size = int_param(params, "page_size", 100);
            let mut q_parts = vec!["trashed = false".to_string()];
            if !folder_id.is_empty() {
                q_parts.push(format!("'{folder_id}' in parents"));
            }
            let q = q_parts.join(" and ");
            let mut files: Vec<Value> = Vec::new();
            let mut page_token = String::new();
            loop {
                let mut query = vec![
                    ("q".to_string(), q.clone()),
                    ("pageSize".to_string(), page_size.to_string()),
                    (
                        "fields".to_string(),
                        "files(id,name,mimeType,size,modifiedTime,parents),nextPageToken"
                            .to_string(),
                    ),
                    ("supportsAllDrives".to_string(), "true".to_string()),
                    ("includeItemsFromAllDrives".to_string(), "true".to_string()),
                ];
                if !page_token.is_empty() {
                    query.push(("pageToken".to_string(), page_token.clone()));
                }
                let response = client
                    .get(format!("{drive_base}/files"))
                    .query(&query)
                    .header("Authorization", bearer(token))
                    .send()
                    .await
                    .map_err(|e| format!("Drive list failed: {e}"))?;
                let (status, data, text) = read_json(response).await;
                if status != 200 {
                    return Err(format!(
                        "Drive list failed ({status}): {}",
                        take_chars(&text, 200)
                    ));
                }
                if let Some(items) = data.get("files").and_then(Value::as_array) {
                    files.extend(items.iter().cloned());
                }
                page_token = data
                    .get("nextPageToken")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string();
                if page_token.is_empty() || files.len() >= 1000 {
                    break;
                }
            }
            let count = files.len();
            Ok((json!({"files": files}), json!({"count": count})))
        }
        "download_file" => {
            use futures_util::StreamExt;
            use std::io::Write as _;
            let file_id = param_str(params, "file_id");
            if file_id.is_empty() {
                return Err("file_id is required".to_string());
            }
            std::fs::create_dir_all(temp_dir)
                .map_err(|e| format!("Could not create the temp folder: {e}"))?;
            let dest = temp_dir.join(format!(
                "drive_{file_id}_{}",
                chrono::Utc::now().timestamp()
            ));
            let max_bytes = max_file_size_bytes();
            let response = client
                .get(format!("{drive_base}/files/{}", encode_path(file_id)))
                .query(&[("alt", "media"), ("supportsAllDrives", "true")])
                .header("Authorization", bearer(token))
                .send()
                .await
                .map_err(|e| format!("Drive download failed: {e}"))?;
            let status = response.status().as_u16();
            if status != 200 {
                return Err(format!("Drive download failed ({status})"));
            }
            let mut file = std::fs::File::create(&dest)
                .map_err(|e| format!("Could not write `{}`: {e}", dest.display()))?;
            let mut stream = response.bytes_stream();
            let mut written: u64 = 0;
            while let Some(chunk) = stream.next().await {
                let chunk = chunk.map_err(|e| format!("Drive download failed: {e}"))?;
                written += chunk.len() as u64;
                if written > max_bytes {
                    drop(file);
                    let _ = std::fs::remove_file(&dest);
                    return Err(format!("File exceeds size limit ({max_bytes} bytes)"));
                }
                file.write_all(&chunk)
                    .map_err(|e| format!("Could not write `{}`: {e}", dest.display()))?;
            }
            Ok((
                json!({"local_path": dest.display().to_string(), "bytes": written}),
                json!({"file_id": file_id, "bytes": written}),
            ))
        }
        "upload_copy" => {
            if !approved {
                return Err("Uploading to Google Drive requires explicit approval.".to_string());
            }
            let local_path = param_str(params, "local_path");
            let name = param_str(params, "name");
            if local_path.is_empty() || name.is_empty() {
                return Err("local_path and name are required".to_string());
            }
            let content = std::fs::read(local_path)
                .map_err(|e| format!("Could not read `{local_path}`: {e}"))?;
            let mut metadata = serde_json::Map::new();
            metadata.insert("name".to_string(), json!(name));
            let folder_id = param_str(params, "folder_id");
            if !folder_id.is_empty() {
                metadata.insert("parents".to_string(), json!([folder_id]));
            }
            let boundary = uuid::Uuid::new_v4().simple().to_string();
            let mut body: Vec<u8> = Vec::new();
            body.extend_from_slice(
                format!("--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n")
                    .as_bytes(),
            );
            body.extend_from_slice(Value::Object(metadata).to_string().as_bytes());
            body.extend_from_slice(
                format!("\r\n--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n")
                    .as_bytes(),
            );
            body.extend_from_slice(&content);
            body.extend_from_slice(format!("\r\n--{boundary}--").as_bytes());
            let response = client
                .post(format!("{upload_base}/files"))
                .query(&[
                    ("uploadType", "multipart"),
                    ("fields", "id,name,mimeType,size"),
                    ("supportsAllDrives", "true"),
                ])
                .header("Authorization", bearer(token))
                .header(
                    "Content-Type",
                    format!("multipart/related; boundary={boundary}"),
                )
                .body(body)
                .send()
                .await
                .map_err(|e| format!("Drive upload failed: {e}"))?;
            let (status, data, text) = read_json(response).await;
            if status != 200 && status != 201 {
                return Err(format!(
                    "Drive upload failed ({status}): {}",
                    take_chars(&text, 200)
                ));
            }
            let file_id = data.get("id").cloned().unwrap_or(Value::Null);
            Ok((data, json!({"file_id": file_id, "name": name})))
        }
        other => Err(format!("Unknown action: {other}")),
    }
}

async fn google_drive_test(base: &str, token: &str) -> Result<(), String> {
    let client = http_client(30)?;
    let response = client
        .get(format!("{base}/files"))
        .query(&[
            ("q", "trashed = false"),
            ("pageSize", "1"),
            (
                "fields",
                "files(id,name,mimeType,size,modifiedTime,parents),nextPageToken",
            ),
            ("supportsAllDrives", "true"),
            ("includeItemsFromAllDrives", "true"),
        ])
        .header("Authorization", bearer(token))
        .send()
        .await
        .map_err(|e| format!("Drive list failed: {e}"))?;
    let (status, _, text) = read_json(response).await;
    if status != 200 {
        return Err(format!(
            "Drive list failed ({status}): {}",
            take_chars(&text, 200)
        ));
    }
    Ok(())
}

// ------------------------------------------------------------------- gmail
async fn gmail_action(
    ctx: &OAuthCtx<'_>,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let token = ctx.google_token().await?;
    gmail_with_base(GMAIL_API, &token, action, params, approved).await
}

async fn gmail_with_base(
    base: &str,
    token: &str,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let client = http_client(60)?;
    match action {
        "list_messages" => {
            let max_results = int_param(params, "max_results", 25);
            let query = param_str(params, "query");
            let mut request = client
                .get(format!("{base}/users/me/messages"))
                .header("Authorization", bearer(token))
                .query(&[("maxResults", max_results.to_string())]);
            if !query.is_empty() {
                request = request.query(&[("q", query)]);
            }
            let response = request
                .send()
                .await
                .map_err(|e| format!("Gmail list failed: {e}"))?;
            let (status, data, text) = read_json(response).await;
            if status != 200 {
                return Err(format!(
                    "Gmail list failed ({status}): {}",
                    take_chars(&text, 200)
                ));
            }
            let messages = data.get("messages").cloned().unwrap_or_else(|| json!([]));
            let count = messages.as_array().map(Vec::len).unwrap_or(0);
            Ok((json!({"messages": messages}), json!({"count": count})))
        }
        "get_message" => {
            let message_id = param_str(params, "message_id");
            if message_id.is_empty() {
                return Err("message_id is required".to_string());
            }
            let response = client
                .get(format!(
                    "{base}/users/me/messages/{}",
                    encode_path(message_id)
                ))
                .query(&[("format", "full")])
                .header("Authorization", bearer(token))
                .send()
                .await
                .map_err(|e| format!("Gmail get failed: {e}"))?;
            let (status, data, text) = read_json(response).await;
            if status != 200 {
                return Err(format!(
                    "Gmail get failed ({status}): {}",
                    take_chars(&text, 200)
                ));
            }
            let parsed = gmail_parse_message(&data);
            Ok((parsed, json!({"message_id": message_id})))
        }
        "send_message" => {
            if !approved {
                return Err("Sending email requires explicit approval.".to_string());
            }
            let to = param_str(params, "to");
            let subject = param_str(params, "subject");
            if to.is_empty() || subject.is_empty() {
                return Err("to and subject are required".to_string());
            }
            let body = param_str(params, "body");
            let cc = param_str(params, "cc");
            let raw = gmail_build_raw(to, subject, body, cc);
            let response = client
                .post(format!("{base}/users/me/messages/send"))
                .header("Authorization", bearer(token))
                .json(&json!({"raw": raw}))
                .send()
                .await
                .map_err(|e| format!("Gmail send failed: {e}"))?;
            let (status, data, text) = read_json(response).await;
            if status != 200 {
                return Err(format!(
                    "Gmail send failed ({status}): {}",
                    take_chars(&text, 200)
                ));
            }
            let message_id = data.get("id").cloned().unwrap_or(Value::Null);
            Ok((
                data,
                json!({"to": to, "subject": subject, "message_id": message_id}),
            ))
        }
        other => Err(format!("Unknown action: {other}")),
    }
}

fn gmail_decode_b64url(text: &str) -> String {
    let cleaned: String = text.chars().filter(|c| !c.is_whitespace()).collect();
    let trimmed = cleaned.trim_end_matches('=');
    base64::engine::general_purpose::URL_SAFE_NO_PAD
        .decode(trimmed)
        .map(|bytes| String::from_utf8_lossy(&bytes).to_string())
        .unwrap_or_default()
}

fn gmail_walk(part: &Value) -> String {
    if part.get("mimeType").and_then(Value::as_str) == Some("text/plain") {
        if let Some(data) = part
            .get("body")
            .and_then(|b| b.get("data"))
            .and_then(Value::as_str)
        {
            if !data.is_empty() {
                return gmail_decode_b64url(data);
            }
        }
    }
    if let Some(parts) = part.get("parts").and_then(Value::as_array) {
        for sub in parts {
            let found = gmail_walk(sub);
            if !found.is_empty() {
                return found;
            }
        }
    }
    String::new()
}

fn gmail_collect_attachments(part: &Value, out: &mut Vec<Value>) {
    let body = part.get("body").cloned().unwrap_or_else(|| json!({}));
    let filename = part.get("filename").and_then(Value::as_str).unwrap_or("");
    if !filename.is_empty() {
        if let Some(attachment_id) = body.get("attachmentId").and_then(Value::as_str) {
            if !attachment_id.is_empty() {
                out.push(json!({
                    "filename": filename,
                    "attachment_id": attachment_id,
                    "mime": part.get("mimeType").cloned().unwrap_or(Value::Null),
                    "size": body.get("size").cloned().unwrap_or(json!(0)),
                }));
            }
        }
    }
    if let Some(parts) = part.get("parts").and_then(Value::as_array) {
        for sub in parts {
            gmail_collect_attachments(sub, out);
        }
    }
}

fn gmail_parse_message(data: &Value) -> Value {
    let payload = data.get("payload").cloned().unwrap_or_else(|| json!({}));
    let mut headers = std::collections::HashMap::new();
    if let Some(list) = payload.get("headers").and_then(Value::as_array) {
        for header in list {
            let name = header
                .get("name")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_ascii_lowercase();
            let value = header
                .get("value")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            if !name.is_empty() {
                headers.insert(name, value);
            }
        }
    }
    let header = |key: &str| headers.get(key).cloned().unwrap_or_default();
    let mut attachments = Vec::new();
    gmail_collect_attachments(&payload, &mut attachments);
    json!({
        "id": data.get("id").cloned().unwrap_or(Value::Null),
        "thread_id": data.get("threadId").cloned().unwrap_or(Value::Null),
        "from": header("from"),
        "to": header("to"),
        "subject": header("subject"),
        "date": header("date"),
        "snippet": data.get("snippet").cloned().unwrap_or(Value::Null),
        "body": gmail_walk(&payload),
        "attachments": attachments,
        "label_ids": data.get("labelIds").cloned().unwrap_or_else(|| json!([])),
    })
}

fn gmail_build_raw(to: &str, subject: &str, body: &str, cc: &str) -> String {
    let mut message = format!(
        "Content-Type: text/plain; charset=\"utf-8\"\nMIME-Version: 1.0\nContent-Transfer-Encoding: base64\nTo: {to}\nSubject: {subject}\n"
    );
    if !cc.is_empty() {
        message.push_str(&format!("Cc: {cc}\n"));
    }
    let encoded = base64::engine::general_purpose::STANDARD.encode(body.as_bytes());
    let wrapped: Vec<String> = encoded
        .as_bytes()
        .chunks(76)
        .map(|chunk| String::from_utf8_lossy(chunk).to_string())
        .collect();
    message.push('\n');
    message.push_str(&wrapped.join("\n"));
    message.push('\n');
    base64::engine::general_purpose::URL_SAFE.encode(message.as_bytes())
}

async fn gmail_test(base: &str, token: &str) -> Result<(), String> {
    let client = http_client(30)?;
    let response = client
        .get(format!("{base}/users/me/messages"))
        .query(&[("maxResults", "1")])
        .header("Authorization", bearer(token))
        .send()
        .await
        .map_err(|e| format!("Gmail list failed: {e}"))?;
    let (status, _, text) = read_json(response).await;
    if status != 200 {
        return Err(format!(
            "Gmail list failed ({status}): {}",
            take_chars(&text, 200)
        ));
    }
    Ok(())
}

// ---------------------------------------------------------- google calendar
async fn google_calendar_action(
    ctx: &OAuthCtx<'_>,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let token = ctx.google_token().await?;
    google_calendar_with_base(CALENDAR_API, &token, action, params, approved).await
}

async fn google_calendar_with_base(
    base: &str,
    token: &str,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let client = http_client(30)?;
    let calendar = {
        let value = param_str(params, "calendar_id");
        if value.is_empty() {
            "primary".to_string()
        } else {
            value.to_string()
        }
    };
    let calendar_id = encode_path(&calendar);
    match action {
        "list_events" => {
            let now = chrono::Utc::now().format("%Y-%m-%dT%H:%M:%SZ").to_string();
            let time_min = {
                let value = param_str(params, "time_min");
                if value.is_empty() {
                    now
                } else {
                    value.to_string()
                }
            };
            let max_results = int_param(params, "max_results", 25).max(1);
            let mut query = vec![
                ("timeMin", time_min),
                ("maxResults", max_results.to_string()),
                ("singleEvents", "true".to_string()),
                ("orderBy", "startTime".to_string()),
            ];
            let time_max = param_str(params, "time_max");
            if !time_max.is_empty() {
                query.push(("timeMax", time_max.to_string()));
            }
            let response = client
                .get(format!("{base}/calendars/{calendar_id}/events"))
                .query(&query)
                .header("Authorization", bearer(token))
                .send()
                .await
                .map_err(|e| format!("Calendar list failed: {e}"))?;
            let (status, data, text) = read_json(response).await;
            if status != 200 {
                return Err(format!(
                    "Calendar list failed ({status}): {}",
                    take_chars(&text, 200)
                ));
            }
            let events: Vec<Value> = data
                .get("items")
                .and_then(Value::as_array)
                .map(|items| {
                    items
                        .iter()
                        .map(|e| {
                            json!({
                                "id": e.get("id").cloned().unwrap_or(Value::Null),
                                "summary": e.get("summary").cloned().unwrap_or(Value::Null),
                                "start": e.get("start").cloned().unwrap_or(Value::Null),
                                "end": e.get("end").cloned().unwrap_or(Value::Null),
                                "htmlLink": e.get("htmlLink").cloned().unwrap_or(Value::Null),
                                "status": e.get("status").cloned().unwrap_or(Value::Null),
                            })
                        })
                        .collect()
                })
                .unwrap_or_default();
            let count = events.len();
            Ok((json!({"events": events}), json!({"count": count})))
        }
        "create_event" => {
            if !approved {
                return Err("Creating a calendar event requires explicit approval.".to_string());
            }
            let summary = param_str(params, "summary");
            let start = param_str(params, "start");
            let end = param_str(params, "end");
            if summary.is_empty() || start.is_empty() || end.is_empty() {
                return Err("summary, start and end are required (ISO 8601 timestamps)".to_string());
            }
            let start_value = if start.contains('T') {
                json!({"dateTime": start})
            } else {
                json!({"date": start})
            };
            let end_value = if end.contains('T') {
                json!({"dateTime": end})
            } else {
                json!({"date": end})
            };
            let body = json!({
                "summary": summary,
                "description": param_str(params, "description"),
                "start": start_value,
                "end": end_value,
            });
            let response = client
                .post(format!("{base}/calendars/{calendar_id}/events"))
                .header("Authorization", bearer(token))
                .json(&body)
                .send()
                .await
                .map_err(|e| format!("Calendar create failed: {e}"))?;
            let (status, data, text) = read_json(response).await;
            if status != 200 && status != 201 {
                return Err(format!(
                    "Calendar create failed ({status}): {}",
                    take_chars(&text, 200)
                ));
            }
            let id = data.get("id").cloned().unwrap_or(Value::Null);
            Ok((
                json!({
                    "id": id,
                    "htmlLink": data.get("htmlLink").cloned().unwrap_or(Value::Null),
                    "summary": data.get("summary").cloned().unwrap_or(Value::Null),
                }),
                json!({"id": id, "summary": summary}),
            ))
        }
        other => Err(format!("Unknown action: {other}")),
    }
}

async fn google_calendar_test(base: &str, token: &str) -> Result<(), String> {
    let client = http_client(30)?;
    let response = client
        .get(format!("{base}/calendars/primary/events"))
        .query(&[("maxResults", "1")])
        .header("Authorization", bearer(token))
        .send()
        .await
        .map_err(|e| format!("Calendar list failed: {e}"))?;
    let (status, _, text) = read_json(response).await;
    if status != 200 {
        return Err(format!(
            "Calendar list failed ({status}): {}",
            take_chars(&text, 200)
        ));
    }
    Ok(())
}

// ------------------------------------------------------------ google sheets
async fn google_sheets_action(
    ctx: &OAuthCtx<'_>,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let token = ctx.google_token().await?;
    google_sheets_with_base(SHEETS_API, &token, action, params, approved).await
}

async fn google_sheets_with_base(
    base: &str,
    token: &str,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let client = http_client(30)?;
    let sheet_id = param_str(params, "spreadsheet_id");
    let cell_range = param_str(params, "range");
    if sheet_id.is_empty() || cell_range.is_empty() {
        return Err("spreadsheet_id and range are required".to_string());
    }
    let range_path = encode_path(cell_range);
    match action {
        "get_values" => {
            let response = client
                .get(format!("{base}/{sheet_id}/values/{range_path}"))
                .header("Authorization", bearer(token))
                .send()
                .await
                .map_err(|e| format!("Sheets read failed: {e}"))?;
            let (status, data, text) = read_json(response).await;
            if status != 200 {
                return Err(format!(
                    "Sheets read failed ({status}): {}",
                    take_chars(&text, 200)
                ));
            }
            let range = data.get("range").cloned().unwrap_or(Value::Null);
            let values = data.get("values").cloned().unwrap_or_else(|| json!([]));
            Ok((
                json!({"range": range, "values": values}),
                json!({"spreadsheet_id": sheet_id, "range": range}),
            ))
        }
        "append_row" => {
            if !approved {
                return Err(
                    "Appending rows to Google Sheets requires explicit approval.".to_string(),
                );
            }
            let mut rows = params
                .get("values")
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default();
            if !rows.is_empty() && !rows[0].is_array() {
                rows = vec![Value::Array(rows)];
            }
            if rows.is_empty() {
                return Err("values is required (a row as an array of cells)".to_string());
            }
            let response = client
                .post(format!("{base}/{sheet_id}/values/{range_path}:append"))
                .query(&[
                    ("valueInputOption", "USER_ENTERED"),
                    ("insertDataOption", "INSERT_ROWS"),
                ])
                .header("Authorization", bearer(token))
                .json(&json!({"values": rows}))
                .send()
                .await
                .map_err(|e| format!("Sheets append failed: {e}"))?;
            let (status, data, text) = read_json(response).await;
            if status != 200 {
                return Err(format!(
                    "Sheets append failed ({status}): {}",
                    take_chars(&text, 200)
                ));
            }
            let updates = data.get("updates").cloned().unwrap_or_else(|| json!({}));
            Ok((
                json!({
                    "updatedRange": updates.get("updatedRange").cloned().unwrap_or(Value::Null),
                    "updatedRows": updates.get("updatedRows").cloned().unwrap_or(Value::Null),
                }),
                json!({"spreadsheet_id": sheet_id, "range": cell_range, "rows": rows.len()}),
            ))
        }
        other => Err(format!("Unknown action: {other}")),
    }
}

// ---------------------------------------------------------------- onedrive
async fn graph_request(
    client: &reqwest::Client,
    base: &str,
    method: reqwest::Method,
    path: &str,
    token: &str,
    query: &Pairs,
    body: Option<&Value>,
) -> Result<Value, String> {
    let mut request = client
        .request(method, format!("{base}{path}"))
        .header("Authorization", bearer(token))
        .header("Accept", "application/json");
    if !query.is_empty() {
        request = request.query(query);
    }
    if let Some(body) = body {
        request = request.json(body);
    }
    let response = request
        .send()
        .await
        .map_err(|e| format!("Microsoft Graph request failed: {e}"))?;
    graph_json(response).await
}

async fn graph_upload(
    client: &reqwest::Client,
    base: &str,
    path: &str,
    token: &str,
    content: Vec<u8>,
) -> Result<Value, String> {
    let response = client
        .put(format!("{base}{path}"))
        .header("Authorization", bearer(token))
        .header("Content-Type", "application/octet-stream")
        .body(content)
        .send()
        .await
        .map_err(|e| format!("Microsoft Graph request failed: {e}"))?;
    graph_json(response).await
}

async fn graph_json(response: reqwest::Response) -> Result<Value, String> {
    let (status, data, text) = read_json(response).await;
    if status == 204 {
        return Ok(json!({}));
    }
    if status >= 400 {
        let message = data
            .get("error")
            .and_then(|e| e.get("message"))
            .and_then(Value::as_str)
            .map(str::to_string)
            .unwrap_or_else(|| take_chars(&text, 200));
        return Err(format!("Microsoft Graph error ({status}): {message}"));
    }
    if data.is_null() {
        Ok(json!({}))
    } else {
        Ok(data)
    }
}

async fn onedrive_action(
    ctx: &OAuthCtx<'_>,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let token = ctx.microsoft_token().await?;
    onedrive_with_base(GRAPH_API, &token, action, params, approved).await
}

async fn onedrive_with_base(
    base: &str,
    token: &str,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let client = http_client(40)?;
    match action {
        "list_files" => {
            let folder = {
                let value = param_str(params, "folder_id");
                if value.is_empty() {
                    "root".to_string()
                } else {
                    value.to_string()
                }
            };
            let query = vec![("$top".to_string(), "100".to_string())];
            let data = graph_request(
                &client,
                base,
                reqwest::Method::GET,
                &format!("/me/drive/items/{}/children", encode_path(&folder)),
                token,
                &query,
                None,
            )
            .await?;
            let files: Vec<Value> = data
                .get("value")
                .and_then(Value::as_array)
                .map(|items| {
                    items
                        .iter()
                        .map(|f| {
                            json!({
                                "id": f.get("id").cloned().unwrap_or(Value::Null),
                                "name": f.get("name").cloned().unwrap_or(Value::Null),
                                "size": f.get("size").cloned().unwrap_or(Value::Null),
                                "type": if f.get("folder").map(|v| !v.is_null()).unwrap_or(false) { "folder" } else { "file" },
                                "modified": f.get("lastModifiedDateTime").cloned().unwrap_or(Value::Null),
                            })
                        })
                        .collect()
                })
                .unwrap_or_default();
            let count = files.len();
            Ok((json!({"files": files}), json!({"count": count})))
        }
        "get_file" => {
            let item_id = param_str(params, "item_id");
            let item = graph_request(
                &client,
                base,
                reqwest::Method::GET,
                &format!("/me/drive/items/{}", encode_path(item_id)),
                token,
                &Vec::new(),
                None,
            )
            .await?;
            let id = item.get("id").cloned().unwrap_or(Value::Null);
            Ok((item, json!({"id": id})))
        }
        "upload_file" => {
            if !approved {
                return Err("Uploading a file to OneDrive requires approval.".to_string());
            }
            let local_path = param_str(params, "local_path");
            let name = param_str(params, "name");
            if local_path.is_empty() || name.is_empty() {
                return Err("local_path and name are required".to_string());
            }
            let content = std::fs::read(local_path)
                .map_err(|e| format!("Could not read `{local_path}`: {e}"))?;
            let data = graph_upload(
                &client,
                base,
                &format!("/me/drive/root:/{name}:/content"),
                token,
                content,
            )
            .await?;
            let id = data.get("id").cloned().unwrap_or(Value::Null);
            Ok((
                json!({
                    "id": id,
                    "name": data.get("name").cloned().unwrap_or(Value::Null),
                    "webUrl": data.get("webUrl").cloned().unwrap_or(Value::Null),
                }),
                json!({"id": id, "name": name}),
            ))
        }
        other => Err(format!("Unknown action: {other}")),
    }
}

async fn onedrive_test(base: &str, token: &str) -> Result<(), String> {
    let client = http_client(30)?;
    let data = graph_request(
        &client,
        base,
        reqwest::Method::GET,
        "/me/drive/root",
        token,
        &Vec::new(),
        None,
    )
    .await?;
    let has_value = data.get("id").map(|v| !v.is_null()).unwrap_or(false)
        || data.get("name").map(|v| !v.is_null()).unwrap_or(false);
    if !has_value {
        return Err("OneDrive test failed".to_string());
    }
    Ok(())
}

// ---------------------------------------------------------------- outlook
async fn outlook_action(
    ctx: &OAuthCtx<'_>,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let token = ctx.microsoft_token().await?;
    outlook_with_base(GRAPH_API, &token, action, params, approved).await
}

async fn outlook_with_base(
    base: &str,
    token: &str,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let client = http_client(40)?;
    match action {
        "list_messages" => {
            let max_results = int_param(params, "max_results", 25).max(1);
            let query = vec![
                ("$top".to_string(), max_results.to_string()),
                (
                    "$select".to_string(),
                    "id,subject,from,receivedDateTime,isRead,bodyPreview".to_string(),
                ),
            ];
            let data = graph_request(
                &client,
                base,
                reqwest::Method::GET,
                "/me/messages",
                token,
                &query,
                None,
            )
            .await?;
            let messages: Vec<Value> = data
                .get("value")
                .and_then(Value::as_array)
                .map(|items| {
                    items
                        .iter()
                        .map(|m| {
                            let from = m
                                .get("from")
                                .and_then(|f| f.get("emailAddress"))
                                .and_then(|e| e.get("address"))
                                .cloned()
                                .unwrap_or(Value::Null);
                            json!({
                                "id": m.get("id").cloned().unwrap_or(Value::Null),
                                "subject": m.get("subject").cloned().unwrap_or(Value::Null),
                                "from": from,
                                "received": m.get("receivedDateTime").cloned().unwrap_or(Value::Null),
                                "is_read": m.get("isRead").cloned().unwrap_or(Value::Null),
                                "preview": m.get("bodyPreview").cloned().unwrap_or(Value::Null),
                            })
                        })
                        .collect()
                })
                .unwrap_or_default();
            let count = messages.len();
            Ok((json!({"messages": messages}), json!({"count": count})))
        }
        "get_message" => {
            let message_id = param_str(params, "message_id");
            let message = graph_request(
                &client,
                base,
                reqwest::Method::GET,
                &format!("/me/messages/{}", encode_path(message_id)),
                token,
                &Vec::new(),
                None,
            )
            .await?;
            let id = message.get("id").cloned().unwrap_or(Value::Null);
            Ok((message, json!({"id": id})))
        }
        "send_message" => {
            if !approved {
                return Err("Sending email requires explicit approval.".to_string());
            }
            let to = param_str(params, "to");
            let subject = param_str(params, "subject");
            if to.is_empty() || subject.is_empty() {
                return Err("to and subject are required".to_string());
            }
            let body = json!({
                "message": {
                    "subject": subject,
                    "body": {
                        "contentType": "Text",
                        "content": param_str(params, "body"),
                    },
                    "toRecipients": [{"emailAddress": {"address": to}}],
                }
            });
            graph_request(
                &client,
                base,
                reqwest::Method::POST,
                "/me/sendMail",
                token,
                &Vec::new(),
                Some(&body),
            )
            .await?;
            Ok((
                json!({"ok": true, "to": to, "subject": subject}),
                json!({"to": to, "subject": subject}),
            ))
        }
        other => Err(format!("Unknown action: {other}")),
    }
}

async fn outlook_test(base: &str, token: &str) -> Result<(), String> {
    let client = http_client(30)?;
    let data = graph_request(
        &client,
        base,
        reqwest::Method::GET,
        "/me/messages",
        token,
        &vec![("$top".to_string(), "1".to_string())],
        None,
    )
    .await?;
    if data.get("value").is_none() {
        return Err("Outlook test failed".to_string());
    }
    Ok(())
}

// ------------------------------------------------------- microsoft calendar
async fn microsoft_calendar_action(
    ctx: &OAuthCtx<'_>,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let token = ctx.microsoft_token().await?;
    microsoft_calendar_with_base(GRAPH_API, &token, action, params, approved).await
}

async fn microsoft_calendar_with_base(
    base: &str,
    token: &str,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let client = http_client(40)?;
    match action {
        "list_events" => {
            let max_results = int_param(params, "max_results", 25).max(1);
            let query = vec![
                ("$top".to_string(), max_results.to_string()),
                ("$orderby".to_string(), "start/dateTime".to_string()),
            ];
            let data = graph_request(
                &client,
                base,
                reqwest::Method::GET,
                "/me/events",
                token,
                &query,
                None,
            )
            .await?;
            let events: Vec<Value> = data
                .get("value")
                .and_then(Value::as_array)
                .map(|items| {
                    items
                        .iter()
                        .map(|e| {
                            let location = e
                                .get("location")
                                .and_then(|l| l.get("displayName"))
                                .cloned()
                                .unwrap_or(Value::Null);
                            json!({
                                "id": e.get("id").cloned().unwrap_or(Value::Null),
                                "subject": e.get("subject").cloned().unwrap_or(Value::Null),
                                "start": e.get("start").cloned().unwrap_or(Value::Null),
                                "end": e.get("end").cloned().unwrap_or(Value::Null),
                                "location": location,
                                "webLink": e.get("webLink").cloned().unwrap_or(Value::Null),
                            })
                        })
                        .collect()
                })
                .unwrap_or_default();
            let count = events.len();
            Ok((json!({"events": events}), json!({"count": count})))
        }
        "create_event" => {
            if !approved {
                return Err("Creating a calendar event requires approval.".to_string());
            }
            let subject = param_str(params, "subject");
            let start = param_str(params, "start");
            let end = param_str(params, "end");
            if subject.is_empty() || start.is_empty() || end.is_empty() {
                return Err("subject, start and end are required (ISO 8601)".to_string());
            }
            let body = json!({
                "subject": subject,
                "start": {"dateTime": start, "timeZone": "UTC"},
                "end": {"dateTime": end, "timeZone": "UTC"},
            });
            let data = graph_request(
                &client,
                base,
                reqwest::Method::POST,
                "/me/events",
                token,
                &Vec::new(),
                Some(&body),
            )
            .await?;
            let id = data.get("id").cloned().unwrap_or(Value::Null);
            Ok((
                json!({
                    "id": id,
                    "webLink": data.get("webLink").cloned().unwrap_or(Value::Null),
                }),
                json!({"id": id, "subject": subject}),
            ))
        }
        other => Err(format!("Unknown action: {other}")),
    }
}

async fn microsoft_calendar_test(base: &str, token: &str) -> Result<(), String> {
    let client = http_client(30)?;
    let data = graph_request(
        &client,
        base,
        reqwest::Method::GET,
        "/me/events",
        token,
        &vec![("$top".to_string(), "1".to_string())],
        None,
    )
    .await?;
    if data.get("value").is_none() {
        return Err("Microsoft Calendar test failed".to_string());
    }
    Ok(())
}

// ------------------------------------------------------------------- teams
async fn teams_action(
    ctx: &OAuthCtx<'_>,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let token = ctx.microsoft_token().await?;
    teams_with_base(GRAPH_API, &token, action, params, approved).await
}

async fn teams_with_base(
    base: &str,
    token: &str,
    action: &str,
    params: &Value,
    approved: bool,
) -> Result<(Value, Value), String> {
    let client = http_client(40)?;
    match action {
        "list_chats" => {
            let max_results = int_param(params, "max_results", 20).max(1);
            let data = graph_request(
                &client,
                base,
                reqwest::Method::GET,
                "/me/chats",
                token,
                &vec![("$top".to_string(), max_results.to_string())],
                None,
            )
            .await?;
            let chats: Vec<Value> = data
                .get("value")
                .and_then(Value::as_array)
                .map(|items| {
                    items
                        .iter()
                        .map(|c| {
                            json!({
                                "id": c.get("id").cloned().unwrap_or(Value::Null),
                                "topic": c.get("topic").cloned().unwrap_or(Value::Null),
                                "type": c.get("chatType").cloned().unwrap_or(Value::Null),
                                "updated": c.get("lastUpdatedDateTime").cloned().unwrap_or(Value::Null),
                            })
                        })
                        .collect()
                })
                .unwrap_or_default();
            let count = chats.len();
            Ok((json!({"chats": chats}), json!({"count": count})))
        }
        "send_chat_message" => {
            if !approved {
                return Err("Sending a Teams message requires explicit approval.".to_string());
            }
            let chat_id = param_str(params, "chat_id");
            let text = param_str(params, "text");
            if chat_id.is_empty() || text.is_empty() {
                return Err("chat_id and text are required".to_string());
            }
            let body = json!({"body": {"content": text}});
            let data = graph_request(
                &client,
                base,
                reqwest::Method::POST,
                &format!("/me/chats/{}/messages", encode_path(chat_id)),
                token,
                &Vec::new(),
                Some(&body),
            )
            .await?;
            let id = data.get("id").cloned().unwrap_or(Value::Null);
            Ok((
                json!({"id": id, "ok": true}),
                json!({"chat_id": chat_id, "id": id}),
            ))
        }
        other => Err(format!("Unknown action: {other}")),
    }
}

async fn teams_test(base: &str, token: &str) -> Result<(), String> {
    let client = http_client(30)?;
    let data = graph_request(
        &client,
        base,
        reqwest::Method::GET,
        "/me/chats",
        token,
        &vec![("$top".to_string(), "1".to_string())],
        None,
    )
    .await?;
    if data.get("value").is_none() {
        return Err("Teams test failed".to_string());
    }
    Ok(())
}

// ------------------------------------------------------------- account tests
async fn set_account_status(store: &Store, account_id: &str, status: &str, error: &str) {
    let sql = format!(
        "update connector_accounts set status = {}, last_error = {}, updated_at = {} where id = {}",
        sql_text(status),
        sql_text(error),
        sql_text(&db_now()),
        sql_text(account_id),
    );
    let _ = store.execute(&sql).await;
}

async fn test_custom_api(config: &Value, secret: &str) -> Result<(), String> {
    let url = custom_url(config, config_str(config, "test_path"))?;
    let (headers, query) = custom_auth(config, secret);
    let timeout = config
        .get("timeout")
        .and_then(Value::as_f64)
        .filter(|v| *v > 0.0)
        .unwrap_or(15.0);
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs_f64(timeout))
        .build()
        .map_err(|e| e.to_string())?;
    let mut request = client.get(&url).header("Accept", "application/json");
    for (key, value) in &headers {
        request = request.header(key, value);
    }
    if !query.is_empty() {
        request = request.query(&query);
    }
    let response = request
        .send()
        .await
        .map_err(|e| format!("Custom API unreachable: {e}"))?;
    let status = response.status().as_u16();
    if status >= 400 {
        return Err(format!("HTTP {status} from {url}"));
    }
    Ok(())
}

async fn test_ollama(config: &Value) -> Result<(), String> {
    let base = {
        let value = config_str(config, "base_url");
        if value.is_empty() {
            "http://127.0.0.1:11434"
        } else {
            value
        }
    }
    .trim_end_matches('/')
    .to_string();
    let client = http_client(8)?;
    let response = client
        .get(format!("{base}/api/tags"))
        .send()
        .await
        .map_err(|_| {
            format!("Ollama is not reachable at {base}. Make sure Ollama is running locally (ollama serve).")
        })?;
    let status = response.status().as_u16();
    if status != 200 {
        return Err(format!("Ollama returned HTTP {status} at {base}"));
    }
    Ok(())
}

async fn test_openai_compatible(config: &Value, secret: &str) -> Result<(), String> {
    let base = config_str(config, "base_url").trim_end_matches('/');
    if base.is_empty() {
        return Err("The API base URL is not configured.".to_string());
    }
    let client = http_client(15)?;
    let mut request = client
        .get(format!("{base}/models"))
        .header("Accept", "application/json");
    if !secret.is_empty() {
        request = request.header("Authorization", format!("Bearer {secret}"));
    }
    let response = request
        .send()
        .await
        .map_err(|e| format!("Endpoint unreachable: {e}"))?;
    let status = response.status().as_u16();
    if status >= 400 {
        let text = response.text().await.unwrap_or_default();
        return Err(format!("HTTP {status}: {}", take_chars(&text, 200)));
    }
    Ok(())
}

/// Test a saved connector account, like `ConnectorManager.test`.
/// Updates the account `status` and `last_error` columns.
pub(crate) async fn test_account(store: &Store, account_id: &str) -> (bool, String) {
    let vault = Vault::load(&LoopPaths::discover());
    test_account_with_vault(store, vault.as_ref(), account_id).await
}

pub(crate) async fn test_account_with_vault(
    store: &Store,
    vault: Option<&Vault>,
    account_id: &str,
) -> (bool, String) {
    let rows = store
        .query_text(&format!(
            "select connector_id, coalesce(config,''), case when enabled then 1 else 0 end \
             from connector_accounts where id = {} limit 1",
            sql_text(account_id)
        ))
        .await
        .unwrap_or_default();
    let Some(row) = rows.first() else {
        return (false, format!("Connector account {account_id} not found"));
    };
    let connector_id = row.first().cloned().unwrap_or_default();
    let config = serde_json::from_str::<Value>(row.get(1).map(String::as_str).unwrap_or(""))
        .ok()
        .filter(Value::is_object)
        .unwrap_or_else(|| json!({}));
    if row.get(2).map(String::as_str) != Some("1") {
        let message = format!("Connector account {account_id} is disabled");
        set_account_status(store, account_id, "error", &message).await;
        return (false, message);
    }
    let secret = vault
        .and_then(|v| v.get(&format!("{connector_id}:{account_id}:secret")))
        .unwrap_or_default();
    let tokens_text = vault
        .and_then(|v| v.get(&format!("{connector_id}:{account_id}:tokens")))
        .unwrap_or_default();
    let tokens = serde_json::from_str::<Value>(&tokens_text)
        .ok()
        .filter(Value::is_object)
        .unwrap_or_else(|| json!({}));
    let oauth = OAuthCtx {
        vault,
        connector_id: &connector_id,
        account_id,
        config: &config,
        secret: &secret,
        tokens_text: &tokens_text,
    };
    let outcome: Result<(), String> = match connector_id.as_str() {
        "local-fs" => Ok(()),
        "custom-api" => test_custom_api(&config, &secret).await,
        "ollama" => test_ollama(&config).await,
        "openai-compatible" => test_openai_compatible(&config, &secret).await,
        "slack" => {
            let token = token_field(&tokens, "access_token");
            if token.is_empty() {
                Err("Slack OAuth token not configured. Authorize the account first.".to_string())
            } else {
                slack_test(SLACK_API, &token).await
            }
        }
        "discord" => {
            let mut token = token_field(&tokens, "access_token");
            if token.is_empty() && !secret.is_empty() {
                token = secret.clone();
            }
            if token.is_empty() {
                Err("Discord OAuth token not configured. Authorize the account first.".to_string())
            } else {
                discord_test(DISCORD_API, &token).await
            }
        }
        "notion" => {
            let mut token = secret.clone();
            if token.is_empty() {
                token = token_field(&tokens, "access_token");
            }
            if token.is_empty() {
                Err("Notion is not connected. Use Continue with Notion or add an integration token.".to_string())
            } else {
                notion_test(NOTION_BASE, &token).await
            }
        }
        "github" => {
            let mut token = secret.clone();
            if token.is_empty() {
                token = token_field(&tokens, "access_token");
            }
            if token.is_empty() {
                Err("GitHub is not connected. Use Continue with GitHub or add a personal access token.".to_string())
            } else {
                github_test(GITHUB_API, &token).await
            }
        }
        "linear" => linear_test(LINEAR_API, &secret).await,
        "jira" => match jira_config(&config, &secret) {
            Ok((base, email, token)) => jira_test(&base, &email, &token).await,
            Err(e) => Err(e),
        },
        "telegram" => {
            if secret.is_empty() {
                Err("Telegram bot token not configured.".to_string())
            } else {
                telegram_test(&format!("https://api.telegram.org/bot{secret}")).await
            }
        }
        "google-drive" => match oauth.google_token().await {
            Ok(token) => google_drive_test(DRIVE_API, &token).await,
            Err(e) => Err(e),
        },
        "gmail" => match oauth.google_token().await {
            Ok(token) => gmail_test(GMAIL_API, &token).await,
            Err(e) => Err(e),
        },
        "google-calendar" => match oauth.google_token().await {
            Ok(token) => google_calendar_test(CALENDAR_API, &token).await,
            Err(e) => Err(e),
        },
        "google-sheets" => oauth.google_token().await.map(|_| ()),
        "onedrive" => match oauth.microsoft_token().await {
            Ok(token) => onedrive_test(GRAPH_API, &token).await,
            Err(e) => Err(e),
        },
        "outlook" => match oauth.microsoft_token().await {
            Ok(token) => outlook_test(GRAPH_API, &token).await,
            Err(e) => Err(e),
        },
        "microsoft-calendar" => match oauth.microsoft_token().await {
            Ok(token) => microsoft_calendar_test(GRAPH_API, &token).await,
            Err(e) => Err(e),
        },
        "teams" => match oauth.microsoft_token().await {
            Ok(token) => teams_test(GRAPH_API, &token).await,
            Err(e) => Err(e),
        },
        other => Err(format!(
            "Connector '{other}' needs the Python connectors runtime; not ported to the Rust CLI yet"
        )),
    };
    match outcome {
        Ok(()) => {
            set_account_status(store, account_id, "connected", "").await;
            (true, String::new())
        }
        Err(error) => {
            let error = redact_secret(&error, &secret);
            let error = take_chars(&error, 300);
            set_account_status(store, account_id, "error", &error).await;
            (false, error)
        }
    }
}

// ------------------------------------------------------------------- command
const KNOWN_CONNECTORS: [&str; 19] = [
    "google-drive",
    "gmail",
    "google-calendar",
    "google-sheets",
    "local-fs",
    "slack",
    "discord",
    "notion",
    "github",
    "linear",
    "jira",
    "telegram",
    "custom-api",
    "onedrive",
    "outlook",
    "microsoft-calendar",
    "teams",
    "openai-compatible",
    "ollama",
];

fn is_mcp_url(url: &str) -> bool {
    let lower = url.to_ascii_lowercase();
    let rest = lower
        .strip_prefix("https://")
        .or_else(|| lower.strip_prefix("http://"))
        .unwrap_or(&lower);
    let (host, path) = match rest.split_once('/') {
        Some((host, path)) => (host, format!("/{path}")),
        None => (rest, String::new()),
    };
    let path = path.trim_end_matches('/');
    if host.ends_with("composio.dev") {
        return true;
    }
    if host.starts_with("mcp.") || host.contains(".mcp.") {
        return true;
    }
    path.ends_with("/mcp") || path.ends_with("/sse") || path.contains("/mcp/")
}

async fn find_account(store: &Store, reference: &str) -> Option<(String, String, String)> {
    let reference = reference.trim();
    if reference.is_empty() {
        return None;
    }
    let rows = store
        .query_text(
            "select id, connector_id, coalesce(name,'') from connector_accounts order by created_at desc",
        )
        .await
        .unwrap_or_default();
    let accounts: Vec<(String, String, String)> = rows
        .into_iter()
        .map(|r| {
            (
                r.first().cloned().unwrap_or_default(),
                r.get(1).cloned().unwrap_or_default(),
                r.get(2).cloned().unwrap_or_default(),
            )
        })
        .collect();
    if let Some(found) = accounts.iter().find(|a| a.0 == reference) {
        return Some(found.clone());
    }
    if let Some(found) = accounts.iter().find(|a| a.0.starts_with(reference)) {
        return Some(found.clone());
    }
    let low = reference.to_ascii_lowercase();
    accounts
        .into_iter()
        .find(|a| a.2.to_ascii_lowercase() == low)
}

async fn connectors_list(store: &Store) {
    let rows = store
        .query_text(
            "select substr(id,1,8), name, connector_id, status, case when enabled then 'on' else 'off' end, coalesce(last_error,'') from connector_accounts order by name",
        )
        .await
        .unwrap_or_default();
    println!("Connector accounts  {}", rows.len());
    if rows.is_empty() {
        println!("  (none)");
    } else {
        println!("  id | name | connector | status | on | last error");
        for row in &rows {
            println!("  {}", row.join(" | "));
        }
    }
    let mcp = store
        .get_setting("mcp_servers")
        .await
        .ok()
        .flatten()
        .and_then(|raw| serde_json::from_str::<Vec<Value>>(&raw).ok())
        .unwrap_or_default();
    println!("MCP servers  {}", mcp.len());
    for server in &mcp {
        let name = server.get("name").and_then(Value::as_str).unwrap_or("");
        let transport = server
            .get("transport")
            .and_then(Value::as_str)
            .unwrap_or("");
        let on = if server
            .get("enabled")
            .and_then(Value::as_bool)
            .unwrap_or(true)
        {
            "on"
        } else {
            "off"
        };
        println!("  {on:<3} {name}  {transport}");
    }
    println!();
    println!("Supported connectors: {}", KNOWN_CONNECTORS.join(", "));
    println!("Actions: add <connector> <name> [config-json] · test <account> · run <account> <action> [params-json] [--approve] · remove <account> · audit");
}

async fn connectors_add(store: &Store, raw: &str, tokens: &[&str]) {
    if tokens.len() < 3 {
        println!("Usage: /connectors add <connector> <name> [config-json]");
        return;
    }
    let connector_id = tokens[1].to_ascii_lowercase();
    if !KNOWN_CONNECTORS.contains(&connector_id.as_str()) {
        println!("Unknown connector: {connector_id}");
        return;
    }
    let name = tokens[2];
    let after_name = raw
        .splitn(3, char::is_whitespace)
        .nth(2)
        .unwrap_or("")
        .trim()
        .strip_prefix(name)
        .unwrap_or("")
        .trim();
    let config_text = if after_name.is_empty() {
        "{}"
    } else {
        after_name
    };
    let mut config = match serde_json::from_str::<Value>(config_text) {
        Ok(value) if value.is_object() => value.as_object().cloned().unwrap_or_default(),
        _ => {
            println!("Config must be a JSON object, for example {{\"base_url\": \"https://api.example.com\"}}.");
            return;
        }
    };
    let mut secret = String::new();
    for key in ["api_key", "token", "client_secret"] {
        if let Some(value) = config.remove(key) {
            if secret.is_empty() {
                if let Some(text) = value.as_str() {
                    secret = text.to_string();
                }
            }
        }
    }
    if connector_id == "custom-api" {
        let base_url = config
            .get("base_url")
            .and_then(Value::as_str)
            .unwrap_or("")
            .trim()
            .to_string();
        if !base_url.is_empty() && is_mcp_url(&base_url) {
            println!("This URL is an MCP endpoint (for example Composio). Add it as an MCP server in Connectors → MCP servers, or use Quick connect so it is detected automatically.");
            return;
        }
    }
    let id = new_hex_id();
    if !secret.is_empty() {
        if let Err(e) = Vault::set(
            &LoopPaths::discover(),
            &format!("{connector_id}:{id}:secret"),
            &secret,
        ) {
            println!("Could not save the secret: {e}");
            return;
        }
    }
    let now = db_now();
    let sql = format!(
        "insert into connector_accounts (id, connector_id, name, config, secret_ref, status, scopes, enabled, last_error, created_at, updated_at) \
         values ({}, {}, {}, {}, '', 'pending', '[]', 1, '', {}, {})",
        sql_text(&id),
        sql_text(&connector_id),
        sql_text(name),
        sql_text(&Value::Object(config).to_string()),
        sql_text(&now),
        sql_text(&now),
    );
    match store.execute(&sql).await {
        Ok(_) => println!(
            "Added connector account `{name}` (id `{}`, {connector_id}). Test it with `/connectors test {}`.",
            &id[..8],
            &id[..8]
        ),
        Err(e) => println!("Could not add connector account: {e}"),
    }
}

/// Handle `/connectors [list | add ... | test <account> | run <account> <action> [params-json] [--approve] | remove <account> | audit]`.
pub async fn connectors_command(args: &str) {
    let Some(store) = crate::read_db().await else {
        println!("Could not open the database.");
        return;
    };
    let raw = args.trim();
    let tokens: Vec<&str> = raw.split_whitespace().collect();
    let sub = tokens
        .first()
        .map(|t| t.to_ascii_lowercase())
        .unwrap_or_else(|| "list".to_string());
    match sub.as_str() {
        "list" | "ls" => connectors_list(&store).await,
        "add" | "create" => {
            let Some(write) = crate::write_db().await else {
                println!("Could not open the database for writing.");
                return;
            };
            connectors_add(&write, raw, &tokens).await;
        }
        "test" | "ping" => {
            if tokens.len() < 2 {
                println!("Usage: /connectors test <account>");
                return;
            }
            let Some(account) = find_account(&store, tokens[1]).await else {
                println!("Connector account `{}` not found.", tokens[1]);
                return;
            };
            let Some(write) = crate::write_db().await else {
                println!("Could not open the database for writing.");
                return;
            };
            let (ok, error) = test_account(&write, &account.0).await;
            if ok {
                println!("`{}` ({}) connected.", account.2, account.1);
            } else {
                println!("`{}` ({}) failed: {error}", account.2, account.1);
            }
        }
        "remove" | "rm" | "delete" => {
            if tokens.len() < 2 {
                println!("Usage: /connectors remove <account>");
                return;
            }
            let Some(account) = find_account(&store, tokens[1]).await else {
                println!("Connector account `{}` not found.", tokens[1]);
                return;
            };
            let Some(write) = crate::write_db().await else {
                println!("Could not open the database for writing.");
                return;
            };
            let sql = format!(
                "delete from connector_accounts where id = {}",
                sql_text(&account.0)
            );
            match write.execute(&sql).await {
                Ok(_) => {
                    let paths = LoopPaths::discover();
                    let _ = Vault::delete(&paths, &format!("{}:{}:secret", account.1, account.0));
                    let _ = Vault::delete(&paths, &format!("{}:{}:tokens", account.1, account.0));
                    println!("Removed connector account `{}` ({}).", account.2, account.1);
                }
                Err(e) => println!("Could not remove connector account: {e}"),
            }
        }
        "run" | "execute" => {
            if tokens.len() < 3 {
                println!("Usage: /connectors run <account> <action> [params-json] [--approve]");
                return;
            }
            let Some(account) = find_account(&store, tokens[1]).await else {
                println!("Connector account `{}` not found.", tokens[1]);
                return;
            };
            let action = tokens[2].to_ascii_lowercase();
            let approved = tokens.contains(&"--approve");
            let params_text = tokens[3..]
                .iter()
                .filter(|t| **t != "--approve")
                .copied()
                .collect::<Vec<&str>>()
                .join(" ");
            let params = if params_text.is_empty() {
                json!({})
            } else {
                match serde_json::from_str::<Value>(&params_text) {
                    Ok(value) if value.is_object() => value,
                    _ => {
                        println!("Params must be a JSON object, for example {{\"channel\": \"general\", \"text\": \"hi\"}}.");
                        return;
                    }
                }
            };
            let Some(write) = crate::write_db().await else {
                println!("Could not open the database for writing.");
                return;
            };
            match execute(&write, &account.0, &action, &params, approved).await {
                Ok(result) => match serde_json::to_string_pretty(&result) {
                    Ok(text) => println!("{}", take_chars(&text, 8000)),
                    Err(e) => println!("error: {e}"),
                },
                Err(e) => println!("error: {e}"),
            }
        }
        "audit" => {
            let reference = tokens.get(1).copied().unwrap_or("");
            let mut sql = "select substr(account_id,1,8), connector_id, action, case when ok then 'ok' else 'failed' end, coalesce(created_at,'') from connector_audit".to_string();
            if !reference.is_empty() {
                if let Some(account) = find_account(&store, reference).await {
                    sql.push_str(&format!(" where account_id = {}", sql_text(&account.0)));
                } else {
                    println!("Connector account `{reference}` not found.");
                    return;
                }
            }
            sql.push_str(" order by created_at desc limit 20");
            let rows = store.query_text(&sql).await.unwrap_or_default();
            println!("Connector audit  {}", rows.len());
            if rows.is_empty() {
                println!("  (none)");
            } else {
                println!("  account | connector | action | ok | at");
                for row in &rows {
                    println!("  {}", row.join(" | "));
                }
            }
        }
        other => println!(
            "Unknown /connectors subcommand `{other}`. Try list, add, test, run, remove or audit."
        ),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    async fn insert_account(
        store: &Store,
        id: &str,
        connector_id: &str,
        config: Value,
        enabled: bool,
    ) {
        let sql = format!(
            "insert into connector_accounts (id, connector_id, name, config, secret_ref, status, scopes, enabled, last_error, created_at, updated_at) \
             values ({}, {}, 'Test', {}, '', 'pending', '[]', {}, '', {}, {})",
            sql_text(id),
            sql_text(connector_id),
            sql_text(&config.to_string()),
            if enabled { 1 } else { 0 },
            sql_text(&db_now()),
            sql_text(&db_now()),
        );
        store.execute(&sql).await.unwrap();
    }

    #[tokio::test]
    async fn local_fs_lists_authorized_folder() {
        let store = Store::open_for_tests().await.unwrap();
        let dir = std::env::temp_dir().join(format!("loop-connector-{}", new_hex_id()));
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("one.txt"), "a").unwrap();
        std::fs::write(dir.join("two.txt"), "b").unwrap();
        store
            .set_setting(
                "allowed_dirs",
                &json!([dir.display().to_string()]).to_string(),
            )
            .await
            .unwrap();
        insert_account(&store, "acc1", "local-fs", json!({}), true).await;
        let out = execute_with_vault(
            &store,
            None,
            "acc1",
            "list_files",
            &json!({"path": dir.display().to_string()}),
            false,
        )
        .await
        .unwrap();
        let files = out["files"].as_array().unwrap();
        assert_eq!(files.len(), 2, "{out}");
        let audit = store
            .query_text("select connector_id, account_id, action, ok from connector_audit")
            .await
            .unwrap();
        assert_eq!(audit.len(), 1);
        assert_eq!(audit[0], vec!["local-fs", "acc1", "list_files", "1"]);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn custom_api_ping_uses_mock_server() {
        use tokio::io::{AsyncReadExt, AsyncWriteExt};
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let server = tokio::spawn(async move {
            let (mut stream, _) = listener.accept().await.unwrap();
            let mut buf = [0u8; 2048];
            let _ = stream.read(&mut buf).await.unwrap();
            let body = "{\"ok\":true}";
            let response = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
            stream.write_all(response.as_bytes()).await.unwrap();
        });
        let store = Store::open_for_tests().await.unwrap();
        insert_account(
            &store,
            "acc-api",
            "custom-api",
            json!({"base_url": format!("http://{addr}"), "auth_type": "none"}),
            true,
        )
        .await;
        let out = execute_with_vault(&store, None, "acc-api", "ping", &json!({}), false)
            .await
            .unwrap();
        assert_eq!(out["status"], 200);
        assert_eq!(out["body"]["ok"], true);
        server.await.unwrap();
        let audit = store
            .query_text("select action from connector_audit where action = 'ping'")
            .await
            .unwrap();
        assert_eq!(audit.len(), 1);
    }

    #[tokio::test]
    async fn custom_api_request_needs_approval() {
        let store = Store::open_for_tests().await.unwrap();
        insert_account(
            &store,
            "acc-req",
            "custom-api",
            json!({"base_url": "http://127.0.0.1:1", "auth_type": "none"}),
            true,
        )
        .await;
        let err = execute_with_vault(
            &store,
            None,
            "acc-req",
            "request",
            &json!({"method": "POST", "path": "/x"}),
            false,
        )
        .await
        .unwrap_err();
        assert!(err.contains("requires explicit approval"), "{err}");
    }

    #[tokio::test]
    async fn unknown_connectors_report_not_ported() {
        let store = Store::open_for_tests().await.unwrap();
        insert_account(&store, "acc-unknown", "future-connector", json!({}), true).await;
        let err = execute_with_vault(&store, None, "acc-unknown", "list_files", &json!({}), true)
            .await
            .unwrap_err();
        assert!(err.contains("not ported"), "{err}");
    }

    #[tokio::test]
    async fn missing_or_disabled_account_is_rejected() {
        let store = Store::open_for_tests().await.unwrap();
        let err = execute_with_vault(&store, None, "nope", "ping", &json!({}), true)
            .await
            .unwrap_err();
        assert!(err.contains("not found"), "{err}");
        insert_account(&store, "acc-off", "local-fs", json!({}), false).await;
        let err = execute_with_vault(&store, None, "acc-off", "list_files", &json!({}), true)
            .await
            .unwrap_err();
        assert!(err.contains("disabled"), "{err}");
    }

    async fn mock_once(body: &'static str) -> (String, tokio::task::JoinHandle<()>) {
        use tokio::io::{AsyncReadExt, AsyncWriteExt};
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let handle = tokio::spawn(async move {
            let (mut stream, _) = listener.accept().await.unwrap();
            let mut buf = [0u8; 4096];
            let _ = stream.read(&mut buf).await.unwrap();
            let response = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
            stream.write_all(response.as_bytes()).await.unwrap();
        });
        (format!("http://{addr}"), handle)
    }

    #[tokio::test]
    async fn slack_lists_channels_and_needs_approval() {
        let (base, server) =
            mock_once(r#"{"ok":true,"channels":[{"id":"C1","name":"general"}]}"#).await;
        let (channels, detail) = slack_with_base(&base, "tok", "list_channels", &json!({}), false)
            .await
            .unwrap();
        assert_eq!(channels["channels"][0]["name"], "general");
        assert_eq!(detail["count"], 1);
        server.await.unwrap();
        let err = slack_with_base(
            "http://127.0.0.1:1",
            "tok",
            "post_message",
            &json!({"channel": "C1", "text": "hi"}),
            false,
        )
        .await
        .unwrap_err();
        assert!(err.contains("explicit approval"), "{err}");
    }

    #[tokio::test]
    async fn discord_sends_message_to_mock() {
        let (base, server) = mock_once(r#"{"id":"m1"}"#).await;
        let (result, detail) = discord_with_base(
            &base,
            "bot-token",
            "send_message",
            &json!({"channel_id": "C", "content": "hi"}),
            true,
        )
        .await
        .unwrap();
        assert_eq!(result["id"], "m1");
        assert_eq!(detail["sent"], true);
        server.await.unwrap();
    }

    #[tokio::test]
    async fn notion_create_page_needs_approval() {
        let err = notion_with_base(
            "http://127.0.0.1:1",
            "tok",
            "create_page",
            &json!({"parent": {"database_id": "d1"}}),
            false,
        )
        .await
        .unwrap_err();
        assert!(err.contains("explicit approval"), "{err}");
    }

    #[tokio::test]
    async fn github_get_user_uses_mock() {
        let (base, server) = mock_once(
            r#"{"login":"octo","id":1,"name":"Octo","html_url":"https://github.com/octo"}"#,
        )
        .await;
        let (user, detail) = github_with_base(&base, "tok", "get_user", &json!({}), false)
            .await
            .unwrap();
        assert_eq!(user["login"], "octo");
        assert_eq!(detail["login"], "octo");
        server.await.unwrap();
    }

    #[tokio::test]
    async fn linear_lists_issues_and_create_needs_approval() {
        let (base, server) =
            mock_once(r#"{"data":{"issues":{"nodes":[{"id":"i1","identifier":"ENG-1"}]}}}"#).await;
        let (issues, detail) = linear_with_base(&base, "key", "list_issues", &json!({}), false)
            .await
            .unwrap();
        assert_eq!(issues["issues"][0]["identifier"], "ENG-1");
        assert_eq!(detail["count"], 1);
        server.await.unwrap();
        let err = linear_with_base(
            "http://127.0.0.1:1",
            "key",
            "create_issue",
            &json!({"team_id": "t1", "title": "Bug"}),
            false,
        )
        .await
        .unwrap_err();
        assert!(err.contains("explicit approval"), "{err}");
    }

    #[tokio::test]
    async fn jira_search_uses_mock() {
        let (base, server) = mock_once(
            r#"{"total":1,"issues":[{"key":"ABC-1","fields":{"summary":"Fix","status":{"name":"Open"}}}]}"#,
        )
        .await;
        let (result, detail) =
            jira_with_base(&base, "a@b.c", "tok", "search_issues", &json!({}), false)
                .await
                .unwrap();
        assert_eq!(result["total"], 1);
        assert_eq!(result["issues"][0]["status"], "Open");
        assert_eq!(detail["count"], 1);
        server.await.unwrap();
    }

    #[tokio::test]
    async fn telegram_sends_message_to_mock() {
        let (base, server) =
            mock_once(r#"{"ok":true,"result":{"message_id":7,"chat":{"id":5}}}"#).await;
        let (result, detail) = telegram_with_base(
            &base,
            "send_message",
            &json!({"chat_id": "5", "text": "hi"}),
            true,
        )
        .await
        .unwrap();
        assert_eq!(result["message_id"], 7);
        assert_eq!(detail["message_id"], 7);
        server.await.unwrap();
        let err = telegram_with_base(
            "http://127.0.0.1:1",
            "send_message",
            &json!({"chat_id": "5", "text": "hi"}),
            false,
        )
        .await
        .unwrap_err();
        assert!(err.contains("explicit approval"), "{err}");
    }

    #[tokio::test]
    async fn test_account_updates_status() {
        let store = Store::open_for_tests().await.unwrap();
        insert_account(&store, "acc-local", "local-fs", json!({}), true).await;
        let (ok, error) = test_account_with_vault(&store, None, "acc-local").await;
        assert!(ok, "{error}");
        let rows = store
            .query_text("select status, last_error from connector_accounts where id = 'acc-local'")
            .await
            .unwrap();
        assert_eq!(rows[0][0], "connected");
        insert_account(
            &store,
            "acc-bad",
            "custom-api",
            json!({"base_url": "http://127.0.0.1:1", "auth_type": "none", "timeout": 1}),
            true,
        )
        .await;
        let (ok, error) = test_account_with_vault(&store, None, "acc-bad").await;
        assert!(!ok);
        assert!(!error.is_empty());
        let rows = store
            .query_text("select status, last_error from connector_accounts where id = 'acc-bad'")
            .await
            .unwrap();
        assert_eq!(rows[0][0], "error");
        assert!(!rows[0][1].is_empty());
        let (ok, error) = test_account_with_vault(&store, None, "missing").await;
        assert!(!ok);
        assert!(error.contains("not found"));
    }

    #[tokio::test]
    async fn finds_accounts_and_detects_mcp_urls() {
        let store = Store::open_for_tests().await.unwrap();
        insert_account(&store, "abcd1234efgh", "local-fs", json!({}), true).await;
        let by_prefix = find_account(&store, "abcd1234").await.unwrap();
        assert_eq!(by_prefix.0, "abcd1234efgh");
        let by_name = find_account(&store, "test").await.unwrap();
        assert_eq!(by_name.0, "abcd1234efgh");
        assert!(find_account(&store, "nope").await.is_none());
        assert!(is_mcp_url("https://mcp.composio.dev/foo"));
        assert!(is_mcp_url("https://mcp.example.com/sse"));
        assert!(!is_mcp_url("https://api.example.com/v1"));
    }

    #[test]
    fn hides_secret_values_in_errors() {
        assert_eq!(
            redact_secret("failed with key abcdef1234", "abcdef1234"),
            "failed with key [REDACTED]"
        );
        assert_eq!(redact_secret("failed", "abc"), "failed");
    }

    #[tokio::test]
    async fn google_drive_lists_files_and_upload_needs_approval() {
        let (base, server) = mock_once(r#"{"files":[{"id":"f1","name":"notes.txt"}]}"#).await;
        let (result, detail) = google_drive_with_base(
            &base,
            &base,
            "tok",
            "list_files",
            &json!({}),
            false,
            &std::env::temp_dir(),
        )
        .await
        .unwrap();
        assert_eq!(result["files"][0]["name"], "notes.txt");
        assert_eq!(detail["count"], 1);
        server.await.unwrap();
        let err = google_drive_with_base(
            "http://127.0.0.1:1",
            "http://127.0.0.1:1",
            "tok",
            "upload_copy",
            &json!({"local_path": "x", "name": "y"}),
            false,
            &std::env::temp_dir(),
        )
        .await
        .unwrap_err();
        assert!(err.contains("explicit approval"), "{err}");
        let dir = std::env::temp_dir().join(format!("loop-drive-{}", new_hex_id()));
        std::fs::create_dir_all(&dir).unwrap();
        let local = dir.join("copy.txt");
        std::fs::write(&local, "hello").unwrap();
        let (up_base, up_server) = mock_once(r#"{"id":"up1","name":"copy.txt"}"#).await;
        let (result, detail) = google_drive_with_base(
            &up_base,
            &up_base,
            "tok",
            "upload_copy",
            &json!({"local_path": local.display().to_string(), "name": "copy.txt"}),
            true,
            &dir,
        )
        .await
        .unwrap();
        assert_eq!(result["id"], "up1");
        assert_eq!(detail["name"], "copy.txt");
        up_server.await.unwrap();
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn gmail_parses_message_and_send_uses_mock() {
        let (base, server) = mock_once(
            r#"{"id":"m1","threadId":"t1","snippet":"snip","labelIds":["INBOX"],"payload":{"mimeType":"multipart/alternative","headers":[{"name":"From","value":"a@b.c"},{"name":"Subject","value":"Hi"}],"parts":[{"mimeType":"text/plain","body":{"data":"SGVsbG8"}}]}}"#,
        )
        .await;
        let (parsed, detail) = gmail_with_base(
            &base,
            "tok",
            "get_message",
            &json!({"message_id": "m1"}),
            false,
        )
        .await
        .unwrap();
        assert_eq!(parsed["subject"], "Hi");
        assert_eq!(parsed["body"], "Hello");
        assert_eq!(parsed["from"], "a@b.c");
        assert_eq!(detail["message_id"], "m1");
        server.await.unwrap();
        let err = gmail_with_base(
            "http://127.0.0.1:1",
            "tok",
            "send_message",
            &json!({"to": "a@b.c", "subject": "Hi", "body": "Hello"}),
            false,
        )
        .await
        .unwrap_err();
        assert!(err.contains("explicit approval"), "{err}");
        let (send_base, send_server) = mock_once(r#"{"id":"sent1"}"#).await;
        let (result, detail) = gmail_with_base(
            &send_base,
            "tok",
            "send_message",
            &json!({"to": "a@b.c", "subject": "Hi", "body": "Hello"}),
            true,
        )
        .await
        .unwrap();
        assert_eq!(result["id"], "sent1");
        assert_eq!(detail["message_id"], "sent1");
        send_server.await.unwrap();
    }

    #[tokio::test]
    async fn google_calendar_lists_events_and_create_needs_approval() {
        let (base, server) =
            mock_once(r#"{"items":[{"id":"e1","summary":"Meet","status":"confirmed"}]}"#).await;
        let (result, detail) = google_calendar_with_base(
            &base,
            "tok",
            "list_events",
            &json!({"time_min": "2026-01-01T00:00:00Z"}),
            false,
        )
        .await
        .unwrap();
        assert_eq!(result["events"][0]["summary"], "Meet");
        assert_eq!(detail["count"], 1);
        server.await.unwrap();
        let err = google_calendar_with_base(
            "http://127.0.0.1:1",
            "tok",
            "create_event",
            &json!({"summary": "Meet", "start": "2026-01-01T10:00:00Z", "end": "2026-01-01T11:00:00Z"}),
            false,
        )
        .await
        .unwrap_err();
        assert!(err.contains("explicit approval"), "{err}");
    }

    #[tokio::test]
    async fn google_sheets_reads_range_and_append_needs_approval() {
        let (base, server) = mock_once(r#"{"range":"Sheet1!A1:B2","values":[["a","b"]]}"#).await;
        let (result, detail) = google_sheets_with_base(
            &base,
            "tok",
            "get_values",
            &json!({"spreadsheet_id": "sheet1", "range": "Sheet1!A1:B2"}),
            false,
        )
        .await
        .unwrap();
        assert_eq!(result["values"][0][1], "b");
        assert_eq!(detail["range"], "Sheet1!A1:B2");
        server.await.unwrap();
        let err = google_sheets_with_base(
            "http://127.0.0.1:1",
            "tok",
            "append_row",
            &json!({"spreadsheet_id": "sheet1", "range": "A1", "values": ["x"]}),
            false,
        )
        .await
        .unwrap_err();
        assert!(err.contains("explicit approval"), "{err}");
    }

    #[tokio::test]
    async fn onedrive_lists_files_and_upload_needs_approval() {
        let (base, server) =
            mock_once(r#"{"value":[{"id":"d1","name":"docs","folder":{},"size":0}]}"#).await;
        let (result, detail) = onedrive_with_base(&base, "tok", "list_files", &json!({}), false)
            .await
            .unwrap();
        assert_eq!(result["files"][0]["type"], "folder");
        assert_eq!(detail["count"], 1);
        server.await.unwrap();
        let err = onedrive_with_base(
            "http://127.0.0.1:1",
            "tok",
            "upload_file",
            &json!({"local_path": "x", "name": "y"}),
            false,
        )
        .await
        .unwrap_err();
        assert!(err.contains("requires approval"), "{err}");
    }

    #[tokio::test]
    async fn outlook_lists_messages_and_send_needs_approval() {
        let (base, server) = mock_once(
            r#"{"value":[{"id":"m1","subject":"Hi","from":{"emailAddress":{"address":"a@b.c"}},"isRead":false}]}"#,
        )
        .await;
        let (result, detail) = outlook_with_base(&base, "tok", "list_messages", &json!({}), false)
            .await
            .unwrap();
        assert_eq!(result["messages"][0]["from"], "a@b.c");
        assert_eq!(detail["count"], 1);
        server.await.unwrap();
        let err = outlook_with_base(
            "http://127.0.0.1:1",
            "tok",
            "send_message",
            &json!({"to": "a@b.c", "subject": "Hi", "body": "Hello"}),
            false,
        )
        .await
        .unwrap_err();
        assert!(err.contains("explicit approval"), "{err}");
    }

    #[tokio::test]
    async fn microsoft_calendar_lists_and_create_needs_approval() {
        let (base, server) = mock_once(
            r#"{"value":[{"id":"e1","subject":"Meet","location":{"displayName":"Room"}}]}"#,
        )
        .await;
        let (result, detail) =
            microsoft_calendar_with_base(&base, "tok", "list_events", &json!({}), false)
                .await
                .unwrap();
        assert_eq!(result["events"][0]["location"], "Room");
        assert_eq!(detail["count"], 1);
        server.await.unwrap();
        let err = microsoft_calendar_with_base(
            "http://127.0.0.1:1",
            "tok",
            "create_event",
            &json!({"subject": "Meet", "start": "2026-01-01T10:00:00Z", "end": "2026-01-01T11:00:00Z"}),
            false,
        )
        .await
        .unwrap_err();
        assert!(err.contains("requires approval"), "{err}");
    }

    #[tokio::test]
    async fn teams_lists_chats_and_send_needs_approval() {
        let (base, server) =
            mock_once(r#"{"value":[{"id":"c1","topic":"Chat","chatType":"oneOnOne"}]}"#).await;
        let (result, detail) = teams_with_base(&base, "tok", "list_chats", &json!({}), false)
            .await
            .unwrap();
        assert_eq!(result["chats"][0]["topic"], "Chat");
        assert_eq!(detail["count"], 1);
        server.await.unwrap();
        let err = teams_with_base(
            "http://127.0.0.1:1",
            "tok",
            "send_chat_message",
            &json!({"chat_id": "c1", "text": "Hi"}),
            false,
        )
        .await
        .unwrap_err();
        assert!(err.contains("explicit approval"), "{err}");
    }

    #[tokio::test]
    async fn oauth_refresh_uses_mock_token_endpoint() {
        let (base, server) = mock_once(r#"{"access_token":"new","expires_in":3600}"#).await;
        let client = http_client(5).unwrap();
        let fresh = google_refresh(&client, &format!("{base}/token"), "cid", "secret", "rt")
            .await
            .unwrap();
        assert_eq!(fresh["access_token"], "new");
        assert_eq!(fresh["refresh_token"], "rt");
        assert!(fresh["expires_at"].as_f64().unwrap() > unix_secs());
        server.await.unwrap();
        let (base, server) = mock_once(r#"{"access_token":"msnew","expires_in":3600}"#).await;
        let fresh = microsoft_refresh(
            &client,
            &format!("{base}/token"),
            "cid",
            "secret",
            "rt",
            "http://127.0.0.1:8765/api/connectors/microsoft/callback",
        )
        .await
        .unwrap();
        assert_eq!(fresh["access_token"], "msnew");
        assert_eq!(fresh["refresh_token"], "rt");
        server.await.unwrap();
    }

    #[tokio::test]
    async fn oauth_token_errors_are_clear() {
        let config = json!({"client_id": "cid"});
        let ctx = OAuthCtx {
            vault: None,
            connector_id: "google-drive",
            account_id: "acc",
            config: &config,
            secret: "sec",
            tokens_text: "",
        };
        let err = ctx.google_token().await.unwrap_err();
        assert!(err.contains("not connected"), "{err}");
        let expired = json!({"expires_at": 0}).to_string();
        let ctx = OAuthCtx {
            tokens_text: &expired,
            ..ctx
        };
        let err = ctx.google_token().await.unwrap_err();
        assert!(err.contains("no refresh token"), "{err}");
        let ctx = OAuthCtx {
            vault: None,
            connector_id: "onedrive",
            account_id: "acc",
            config: &config,
            secret: "",
            tokens_text: "",
        };
        let err = ctx.microsoft_token().await.unwrap_err();
        assert!(err.contains("not connected"), "{err}");
        let expired = json!({"expires_at": 0}).to_string();
        let ctx = OAuthCtx {
            tokens_text: &expired,
            ..ctx
        };
        let err = ctx.microsoft_token().await.unwrap_err();
        assert!(err.contains("session expired"), "{err}");
    }
}
