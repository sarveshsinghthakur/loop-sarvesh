//! Minimal MCP client for the Rust CLI.
//!
//! Mirrors the client part of `backend/mcp/__init__.py`: `list_tools` opens a
//! real JSON-RPC session over stdio, streamable HTTP or SSE and asks for
//! `tools/list`. Nothing is mocked.

use std::process::Stdio;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Duration;

use futures_util::StreamExt;
use serde_json::Value;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};

const PROTOCOL_VERSION: &str = "2024-11-05";

/// One tool an MCP server exposes.
#[derive(Debug, Clone)]
pub struct McpTool {
    pub name: String,
    pub description: String,
}

static NEXT_ID: AtomicU64 = AtomicU64::new(1);

fn next_id() -> u64 {
    NEXT_ID.fetch_add(1, Ordering::Relaxed)
}

/// Hide secret values from an error string, like `_redact_server_error`.
pub fn redact_server_error(server: &Value, message: &str) -> String {
    let mut out = message.to_string();
    for field in ["headers", "env"] {
        if let Some(map) = server.get(field).and_then(Value::as_object) {
            for (key, value) in map {
                let val = value.as_str().unwrap_or("");
                if val.len() < 6 {
                    continue;
                }
                let low_key = key.to_ascii_lowercase();
                let sensitive = ["auth", "key", "token", "secret", "pass", "cookie"]
                    .iter()
                    .any(|token| low_key.contains(token));
                if !sensitive {
                    continue;
                }
                out = out.replace(val, "[REDACTED]");
                if let Some(rest) = val
                    .strip_prefix("Bearer ")
                    .or_else(|| val.strip_prefix("bearer "))
                {
                    if val.len() > 12 && rest.trim().len() >= 6 {
                        out = out.replace(rest.trim(), "[REDACTED]");
                    }
                }
            }
        }
    }
    out.chars().take(500).collect()
}

fn server_str(server: &Value, key: &str) -> String {
    server
        .get(key)
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_string()
}

fn server_headers(server: &Value) -> Vec<(String, String)> {
    server
        .get("headers")
        .and_then(Value::as_object)
        .map(|map| {
            map.iter()
                .map(|(k, v)| (k.clone(), v.as_str().unwrap_or("").to_string()))
                .collect()
        })
        .unwrap_or_default()
}

fn rpc_request(id: u64, method: &str, params: Value) -> Value {
    serde_json::json!({
        "jsonrpc": "2.0",
        "id": id,
        "method": method,
        "params": params,
    })
}

fn rpc_notification(method: &str, params: Value) -> Value {
    serde_json::json!({
        "jsonrpc": "2.0",
        "method": method,
        "params": params,
    })
}

fn initialize_params() -> Value {
    serde_json::json!({
        "protocolVersion": PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "loop-cli", "version": env!("CARGO_PKG_VERSION")},
    })
}

fn rpc_result(value: &Value, id: u64) -> Option<Result<Value, String>> {
    let same_id = value.get("id").and_then(Value::as_u64) == Some(id);
    if !same_id {
        return None;
    }
    if let Some(error) = value.get("error") {
        let message = error
            .get("message")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        let message = if message.is_empty() {
            error.to_string()
        } else {
            message
        };
        return Some(Err(message));
    }
    Some(Ok(value.get("result").cloned().unwrap_or(Value::Null)))
}

fn tools_from_result(result: &Value) -> Vec<McpTool> {
    result
        .get("tools")
        .and_then(Value::as_array)
        .map(|tools| {
            tools
                .iter()
                .map(|tool| McpTool {
                    name: tool
                        .get("name")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .to_string(),
                    description: tool
                        .get("description")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .to_string(),
                })
                .collect()
        })
        .unwrap_or_default()
}

fn parse_message(data: &str) -> Option<Value> {
    serde_json::from_str::<Value>(data).ok()
}

/// Split an SSE body into `(event, data)` pairs.
pub fn parse_sse(text: &str) -> Vec<(Option<String>, String)> {
    let mut events = Vec::new();
    let mut event: Option<String> = None;
    let mut data: Vec<String> = Vec::new();
    for raw in text.lines() {
        let line = raw.trim_end_matches('\r');
        if line.is_empty() {
            if !data.is_empty() {
                events.push((event.take(), data.join("\n")));
                data.clear();
            } else {
                event = None;
            }
            continue;
        }
        if let Some(rest) = line.strip_prefix("event:") {
            event = Some(rest.trim().to_string());
        } else if let Some(rest) = line.strip_prefix("data:") {
            data.push(rest.strip_prefix(' ').unwrap_or(rest).to_string());
        }
    }
    if !data.is_empty() {
        events.push((event, data.join("\n")));
    }
    events
}

/// Find the JSON-RPC answer for `id` in one parsed value or an SSE body.
fn find_response_in_text(text: &str, content_type: &str, id: u64) -> Option<Result<Value, String>> {
    if content_type.contains("text/event-stream") {
        for (_, data) in parse_sse(text) {
            for line in data.lines() {
                if let Some(value) = parse_message(line.trim()) {
                    if let Some(found) = rpc_result(&value, id) {
                        return Some(found);
                    }
                }
            }
        }
        return None;
    }
    let value = parse_message(text.trim())?;
    if let Some(found) = rpc_result(&value, id) {
        return Some(found);
    }
    if let Some(items) = value.as_array() {
        for item in items {
            if let Some(found) = rpc_result(item, id) {
                return Some(found);
            }
        }
    }
    None
}

async fn read_http_answer(
    response: reqwest::Response,
    id: u64,
    timeout: Duration,
) -> Result<Value, String> {
    let content_type = response
        .headers()
        .get(reqwest::header::CONTENT_TYPE)
        .and_then(|value| value.to_str().ok())
        .unwrap_or("")
        .to_ascii_lowercase();
    if !content_type.contains("text/event-stream") {
        let text = response
            .text()
            .await
            .map_err(|e| format!("Could not read the MCP response: {e}"))?;
        return match find_response_in_text(&text, "", id) {
            Some(Ok(value)) => Ok(value),
            Some(Err(error)) => Err(error),
            None => Err("MCP server returned no answer to the request.".to_string()),
        };
    }
    let work = async {
        let mut stream = response.bytes_stream();
        let mut buffer = String::new();
        while let Some(chunk) = stream.next().await {
            let bytes = chunk.map_err(|e| format!("Could not read the MCP stream: {e}"))?;
            buffer.push_str(&String::from_utf8_lossy(&bytes));
            while let Some(pos) = buffer.find('\n') {
                let line: String = buffer.drain(..=pos).collect();
                let line = line.trim_end_matches(['\r', '\n']);
                if let Some(rest) = line.strip_prefix("data:") {
                    let payload = rest.strip_prefix(' ').unwrap_or(rest);
                    if let Some(value) = parse_message(payload.trim()) {
                        if let Some(found) = rpc_result(&value, id) {
                            return found;
                        }
                    }
                }
            }
        }
        Err("MCP stream closed before the server answered.".to_string())
    };
    match tokio::time::timeout(timeout, work).await {
        Ok(result) => result,
        Err(_) => Err("MCP request timed out.".to_string()),
    }
}

async fn post_rpc(
    client: &reqwest::Client,
    url: &str,
    server: &Value,
    session: Option<&str>,
    body: &Value,
    expect_id: Option<u64>,
    timeout: Duration,
) -> Result<Option<Value>, String> {
    let mut request = client
        .post(url)
        .header("Content-Type", "application/json")
        .header("Accept", "application/json, text/event-stream")
        .json(body);
    for (key, value) in server_headers(server) {
        if !key.eq_ignore_ascii_case("content-type")
            && !key.eq_ignore_ascii_case("accept")
            && !key.eq_ignore_ascii_case("host")
            && !key.eq_ignore_ascii_case("content-length")
        {
            request = request.header(&key, value);
        }
    }
    if let Some(session) = session {
        request = request.header("mcp-session-id", session);
    }
    let response = request
        .send()
        .await
        .map_err(|e| format!("MCP server unreachable ({e})."))?;
    if let Some(id) = expect_id {
        let status = response.status();
        if status.is_client_error() || status.is_server_error() {
            let text = response.text().await.unwrap_or_default();
            let short: String = text.chars().take(300).collect();
            return Err(format!("MCP request failed ({status}): {short}"));
        }
        let value = read_http_answer(response, id, timeout).await?;
        Ok(Some(value))
    } else {
        let status = response.status();
        if status.is_client_error() || status.is_server_error() {
            let text = response.text().await.unwrap_or_default();
            let short: String = text.chars().take(300).collect();
            return Err(format!("MCP request failed ({status}): {short}"));
        }
        Ok(None)
    }
}

async fn http_list_tools(server: &Value, timeout: Duration) -> Result<Vec<McpTool>, String> {
    let url = server_str(server, "url");
    if url.is_empty() {
        return Err("MCP server has no URL.".to_string());
    }
    let client = reqwest::Client::builder()
        .timeout(timeout)
        .build()
        .map_err(|e| format!("Could not start the HTTP client: {e}"))?;
    let init_id = next_id();
    let init = rpc_request(init_id, "initialize", initialize_params());
    let response = {
        let mut request = client
            .post(&url)
            .header("Content-Type", "application/json")
            .header("Accept", "application/json, text/event-stream")
            .json(&init);
        for (key, value) in server_headers(server) {
            if !key.eq_ignore_ascii_case("content-type")
                && !key.eq_ignore_ascii_case("accept")
                && !key.eq_ignore_ascii_case("host")
                && !key.eq_ignore_ascii_case("content-length")
            {
                request = request.header(&key, value);
            }
        }
        request
            .send()
            .await
            .map_err(|e| format!("MCP server unreachable ({e})."))?
    };
    let session = response
        .headers()
        .get("mcp-session-id")
        .and_then(|v| v.to_str().ok())
        .map(str::to_string);
    let status = response.status();
    if status.is_client_error() || status.is_server_error() {
        let text = response.text().await.unwrap_or_default();
        let short: String = text.chars().take(300).collect();
        return Err(format!("MCP request failed ({status}): {short}"));
    }
    read_http_answer(response, init_id, timeout).await?;
    let session_ref = session.as_deref();
    post_rpc(
        &client,
        &url,
        server,
        session_ref,
        &rpc_notification("notifications/initialized", serde_json::json!({})),
        None,
        timeout,
    )
    .await?;
    let list_id = next_id();
    let result = post_rpc(
        &client,
        &url,
        server,
        session_ref,
        &rpc_request(list_id, "tools/list", serde_json::json!({})),
        Some(list_id),
        timeout,
    )
    .await?
    .unwrap_or(Value::Null);
    Ok(tools_from_result(&result))
}

async fn stdio_list_tools(server: &Value, timeout: Duration) -> Result<Vec<McpTool>, String> {
    let command = server_str(server, "command");
    if command.is_empty() {
        return Err("stdio MCP server has no command.".to_string());
    }
    let args: Vec<String> = server
        .get("args")
        .and_then(Value::as_array)
        .map(|items| {
            items
                .iter()
                .map(|item| item.as_str().unwrap_or("").to_string())
                .collect()
        })
        .unwrap_or_default();
    let mut process = tokio::process::Command::new(&command);
    process
        .args(&args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    if let Some(env) = server.get("env").and_then(Value::as_object) {
        for (key, value) in env {
            process.env(key, value.as_str().unwrap_or(""));
        }
    }
    let cwd = server_str(server, "cwd");
    if !cwd.is_empty() {
        process.current_dir(cwd);
    }
    let mut child = process
        .spawn()
        .map_err(|e| format!("Could not start `{command}`: {e}"))?;
    let mut stdin = child
        .stdin
        .take()
        .ok_or_else(|| "Could not open the server input.".to_string())?;
    let stdout = child
        .stdout
        .take()
        .ok_or_else(|| "Could not open the server output.".to_string())?;
    let mut lines = BufReader::new(stdout).lines();

    let work = async {
        let init_id = next_id();
        let init = serde_json::to_string(&rpc_request(init_id, "initialize", initialize_params()))
            .map_err(|e| e.to_string())?;
        stdin
            .write_all(format!("{init}\n").as_bytes())
            .await
            .map_err(|e| format!("Could not write to the MCP server: {e}"))?;
        stdin.flush().await.map_err(|e| e.to_string())?;
        let mut answered = None;
        while let Some(line) = lines
            .next_line()
            .await
            .map_err(|e| format!("Could not read the MCP server output: {e}"))?
        {
            if let Some(value) = parse_message(line.trim()) {
                if let Some(found) = rpc_result(&value, init_id) {
                    answered = Some(found);
                    break;
                }
            }
        }
        match answered {
            Some(Ok(_)) => {}
            Some(Err(error)) => return Err(error),
            None => return Err("MCP server closed before it answered.".to_string()),
        }
        let note = serde_json::to_string(&rpc_notification(
            "notifications/initialized",
            serde_json::json!({}),
        ))
        .map_err(|e| e.to_string())?;
        stdin
            .write_all(format!("{note}\n").as_bytes())
            .await
            .map_err(|e| format!("Could not write to the MCP server: {e}"))?;
        stdin.flush().await.map_err(|e| e.to_string())?;
        let list_id = next_id();
        let list =
            serde_json::to_string(&rpc_request(list_id, "tools/list", serde_json::json!({})))
                .map_err(|e| e.to_string())?;
        stdin
            .write_all(format!("{list}\n").as_bytes())
            .await
            .map_err(|e| format!("Could not write to the MCP server: {e}"))?;
        stdin.flush().await.map_err(|e| e.to_string())?;
        let mut result = None;
        while let Some(line) = lines
            .next_line()
            .await
            .map_err(|e| format!("Could not read the MCP server output: {e}"))?
        {
            if let Some(value) = parse_message(line.trim()) {
                if let Some(found) = rpc_result(&value, list_id) {
                    result = Some(found);
                    break;
                }
            }
        }
        match result {
            Some(Ok(value)) => Ok(tools_from_result(&value)),
            Some(Err(error)) => Err(error),
            None => Err("MCP server closed before it listed tools.".to_string()),
        }
    };
    let outcome = tokio::time::timeout(timeout, work).await;
    let _ = child.kill().await;
    let _ = child.wait().await;
    match outcome {
        Ok(result) => result,
        Err(_) => Err("MCP request timed out.".to_string()),
    }
}

enum SseEvent {
    Endpoint(String),
    Message(Value),
}

async fn sse_list_tools(server: &Value, timeout: Duration) -> Result<Vec<McpTool>, String> {
    let url = server_str(server, "url");
    if url.is_empty() {
        return Err("MCP server has no URL.".to_string());
    }
    let client = reqwest::Client::builder()
        .timeout(timeout)
        .build()
        .map_err(|e| format!("Could not start the HTTP client: {e}"))?;
    let mut request = client
        .get(&url)
        .header("Accept", "text/event-stream")
        .header("Cache-Control", "no-cache");
    for (key, value) in server_headers(server) {
        if !key.eq_ignore_ascii_case("accept")
            && !key.eq_ignore_ascii_case("host")
            && !key.eq_ignore_ascii_case("cache-control")
        {
            request = request.header(&key, value);
        }
    }
    let response = request
        .send()
        .await
        .map_err(|e| format!("MCP SSE server unreachable ({e})."))?;
    let status = response.status();
    if status.is_client_error() || status.is_server_error() {
        let text = response.text().await.unwrap_or_default();
        let short: String = text.chars().take(300).collect();
        return Err(format!("MCP SSE connection failed ({status}): {short}"));
    }
    let (tx, mut rx) = tokio::sync::mpsc::channel::<SseEvent>(32);
    let reader = tokio::spawn(async move {
        let mut stream = response.bytes_stream();
        let mut buffer = String::new();
        let mut event: Option<String> = None;
        let mut data: Vec<String> = Vec::new();
        while let Some(chunk) = stream.next().await {
            let Ok(bytes) = chunk else {
                break;
            };
            buffer.push_str(&String::from_utf8_lossy(&bytes));
            while let Some(pos) = buffer.find('\n') {
                let raw: String = buffer.drain(..=pos).collect();
                let line = raw.trim_end_matches(['\r', '\n']);
                if line.is_empty() {
                    if !data.is_empty() {
                        let name = event.take();
                        let body = data.join("\n");
                        data.clear();
                        if name.as_deref() == Some("endpoint") {
                            if tx
                                .send(SseEvent::Endpoint(body.trim().to_string()))
                                .await
                                .is_err()
                            {
                                return;
                            }
                        } else if let Some(value) = parse_message(&body) {
                            if tx.send(SseEvent::Message(value)).await.is_err() {
                                return;
                            }
                        }
                    } else {
                        event = None;
                    }
                    continue;
                }
                if let Some(rest) = line.strip_prefix("event:") {
                    event = Some(rest.trim().to_string());
                } else if let Some(rest) = line.strip_prefix("data:") {
                    data.push(rest.strip_prefix(' ').unwrap_or(rest).to_string());
                }
            }
        }
    });
    let work = async {
        let endpoint = loop {
            match rx.recv().await {
                Some(SseEvent::Endpoint(value)) => break value,
                Some(SseEvent::Message(_)) => continue,
                None => return Err("MCP SSE stream closed before the endpoint event.".to_string()),
            }
        };
        let endpoint = if endpoint.starts_with("http://") || endpoint.starts_with("https://") {
            endpoint
        } else {
            let base = reqwest::Url::parse(&url).map_err(|e| format!("Invalid MCP URL: {e}"))?;
            base.join(&endpoint)
                .map_err(|e| format!("Invalid MCP SSE endpoint: {e}"))?
                .to_string()
        };
        let post = |body: Value| {
            let mut request = client
                .post(&endpoint)
                .header("Content-Type", "application/json")
                .header("Accept", "application/json, text/event-stream")
                .json(&body);
            for (key, value) in server_headers(server) {
                if !key.eq_ignore_ascii_case("content-type")
                    && !key.eq_ignore_ascii_case("accept")
                    && !key.eq_ignore_ascii_case("host")
                    && !key.eq_ignore_ascii_case("content-length")
                {
                    request = request.header(&key, value);
                }
            }
            request.send()
        };
        let init_id = next_id();
        let response = post(rpc_request(init_id, "initialize", initialize_params()))
            .await
            .map_err(|e| format!("MCP SSE server unreachable ({e})."))?;
        if response.status().is_client_error() || response.status().is_server_error() {
            let status = response.status();
            let text = response.text().await.unwrap_or_default();
            let short: String = text.chars().take(300).collect();
            return Err(format!("MCP request failed ({status}): {short}"));
        }
        let mut answered = None;
        while let Some(event) = rx.recv().await {
            if let SseEvent::Message(value) = event {
                if let Some(found) = rpc_result(&value, init_id) {
                    answered = Some(found);
                    break;
                }
            }
        }
        match answered {
            Some(Ok(_)) => {}
            Some(Err(error)) => return Err(error),
            None => return Err("MCP SSE stream closed before it answered.".to_string()),
        }
        let response = post(rpc_notification(
            "notifications/initialized",
            serde_json::json!({}),
        ))
        .await
        .map_err(|e| format!("MCP SSE server unreachable ({e})."))?;
        if response.status().is_client_error() || response.status().is_server_error() {
            let status = response.status();
            let text = response.text().await.unwrap_or_default();
            let short: String = text.chars().take(300).collect();
            return Err(format!("MCP request failed ({status}): {short}"));
        }
        let list_id = next_id();
        let response = post(rpc_request(list_id, "tools/list", serde_json::json!({})))
            .await
            .map_err(|e| format!("MCP SSE server unreachable ({e})."))?;
        if response.status().is_client_error() || response.status().is_server_error() {
            let status = response.status();
            let text = response.text().await.unwrap_or_default();
            let short: String = text.chars().take(300).collect();
            return Err(format!("MCP request failed ({status}): {short}"));
        }
        let mut result = None;
        while let Some(event) = rx.recv().await {
            if let SseEvent::Message(value) = event {
                if let Some(found) = rpc_result(&value, list_id) {
                    result = Some(found);
                    break;
                }
            }
        }
        match result {
            Some(Ok(value)) => Ok(tools_from_result(&value)),
            Some(Err(error)) => Err(error),
            None => Err("MCP SSE stream closed before it listed tools.".to_string()),
        }
    };
    let outcome = tokio::time::timeout(timeout, work).await;
    reader.abort();
    match outcome {
        Ok(result) => result,
        Err(_) => Err("MCP request timed out.".to_string()),
    }
}

/// Open a session with one saved server and list its tools.
pub async fn list_tools(server: &Value, timeout: Duration) -> Result<Vec<McpTool>, String> {
    let transport = {
        let value = server_str(server, "transport").to_ascii_lowercase();
        if value.is_empty() {
            "stdio".to_string()
        } else {
            value
        }
    };
    let result = match transport.as_str() {
        "stdio" => stdio_list_tools(server, timeout).await,
        "http" => http_list_tools(server, timeout).await,
        "sse" => sse_list_tools(server, timeout).await,
        other => Err(format!(
            "Unsupported MCP transport '{other}'. Use stdio, http or sse."
        )),
    };
    result.map_err(|error| redact_server_error(server, &error))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_sse_events_and_answers() {
        let body = "event: message\ndata: {\"jsonrpc\":\"2.0\",\"id\":7,\"result\":{\"tools\":[{\"name\":\"ping\",\"description\":\"Ping\"}]}}\n\n";
        let events = parse_sse(body);
        assert_eq!(events.len(), 1);
        assert_eq!(events[0].0.as_deref(), Some("message"));
        let found = find_response_in_text(body, "text/event-stream", 7)
            .unwrap()
            .unwrap();
        let tools = tools_from_result(&found);
        assert_eq!(tools.len(), 1);
        assert_eq!(tools[0].name, "ping");
        assert_eq!(tools[0].description, "Ping");
    }

    #[tokio::test]
    async fn http_client_lists_tools() {
        use tokio::io::AsyncReadExt;
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let server = tokio::spawn(async move {
            for _ in 0..3 {
                let (mut stream, _) = listener.accept().await.unwrap();
                let mut buf = Vec::new();
                let mut chunk = [0u8; 2048];
                loop {
                    let n = stream.read(&mut chunk).await.unwrap();
                    if n == 0 {
                        break;
                    }
                    buf.extend_from_slice(&chunk[..n]);
                    let text = String::from_utf8_lossy(&buf);
                    if let Some(pos) = text.find("\r\n\r\n") {
                        let headers = &text[..pos];
                        let length = headers
                            .lines()
                            .find_map(|line| {
                                line.to_ascii_lowercase()
                                    .strip_prefix("content-length:")
                                    .and_then(|value| value.trim().parse::<usize>().ok())
                            })
                            .unwrap_or(0);
                        if buf.len() >= pos + 4 + length {
                            break;
                        }
                    }
                }
                let req = String::from_utf8_lossy(&buf).to_string();
                let body = req.split("\r\n\r\n").nth(1).unwrap_or("");
                let json: Value = serde_json::from_str(body).unwrap_or(Value::Null);
                let method = json.get("method").and_then(Value::as_str).unwrap_or("");
                let id = json.get("id").cloned().unwrap_or(Value::Null);
                let (status, extra, payload) = match method {
                    "initialize" => (
                        "200 OK",
                        "Content-Type: application/json\r\nmcp-session-id: test-session\r\n",
                        format!(
                            "{{\"jsonrpc\":\"2.0\",\"id\":{id},\"result\":{{\"protocolVersion\":\"2024-11-05\"}}}}"
                        ),
                    ),
                    "tools/list" => (
                        "200 OK",
                        "Content-Type: application/json\r\n",
                        format!(
                            "{{\"jsonrpc\":\"2.0\",\"id\":{id},\"result\":{{\"tools\":[{{\"name\":\"ping\",\"description\":\"Ping\"}}]}}}}"
                        ),
                    ),
                    _ => ("202 Accepted", "Content-Type: application/json\r\n", String::new()),
                };
                let response = format!(
                    "HTTP/1.1 {status}\r\n{extra}Content-Length: {}\r\nConnection: close\r\n\r\n{payload}",
                    payload.len()
                );
                let _ = stream.write_all(response.as_bytes()).await;
            }
        });
        let server_cfg = serde_json::json!({
            "transport": "http",
            "url": format!("http://{addr}/mcp"),
            "headers": {},
        });
        let tools = http_list_tools(&server_cfg, Duration::from_secs(5))
            .await
            .unwrap();
        assert_eq!(tools.len(), 1);
        assert_eq!(tools[0].name, "ping");
        server.await.unwrap();
    }

    #[test]
    fn redacts_header_and_env_secrets() {
        let server = serde_json::json!({
            "headers": {"Authorization": "Bearer abcdef123456"},
            "env": {"API_KEY": "supersecret"},
        });
        let out = redact_server_error(
            &server,
            "failed: Bearer abcdef123456 with supersecret and short key abc",
        );
        assert!(!out.contains("abcdef123456"));
        assert!(!out.contains("supersecret"));
        assert!(out.contains("[REDACTED]"));
        assert!(out.contains("short key abc"));
    }
}
