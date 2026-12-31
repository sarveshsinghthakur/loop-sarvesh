//! Connector actions for the Rust CLI.
//!
//! Ports the parts of `backend/connectors/manager.py` and the connectors that
//! do not need an OAuth sign-in: `local-fs` (list_files), `custom-api`
//! (ping, request), `ollama` (list_models, chat) and `openai-compatible`
//! (list_models, chat). Every successful action writes a `connector_audit`
//! row, like `BaseConnector.audit` in Python. Other connectors still need the
//! Python connectors runtime.

use base64::Engine as _;
use loop_core::LoopPaths;
use loop_storage::Store;
use serde_json::{json, Value};
use std::path::PathBuf;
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

    let outcome = match connector_id.as_str() {
        "local-fs" => local_fs(store, action, params).await,
        "custom-api" => custom_api(&config, &secret, action, params, approved).await,
        "ollama" => ollama(&config, action, params).await,
        "openai-compatible" => openai_compatible(&config, &secret, action, params).await,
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
    async fn other_connectors_report_not_ported() {
        let store = Store::open_for_tests().await.unwrap();
        insert_account(&store, "acc-slack", "slack", json!({}), true).await;
        let err = execute_with_vault(&store, None, "acc-slack", "send", &json!({}), true)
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

    #[test]
    fn hides_secret_values_in_errors() {
        assert_eq!(
            redact_secret("failed with key abcdef1234", "abcdef1234"),
            "failed with key [REDACTED]"
        );
        assert_eq!(redact_secret("failed", "abc"), "failed");
    }
}
