//! Tests run against a small local HTTP server, so no network and no real key.

use super::*;
use std::collections::BTreeMap;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

pub struct Reply {
    pub status: u16,
    pub body: String,
    pub content_type: &'static str,
}

impl Reply {
    pub fn json(body: impl Into<String>) -> Self {
        Self {
            status: 200,
            body: body.into(),
            content_type: "application/json",
        }
    }

    pub fn sse(body: impl Into<String>) -> Self {
        Self {
            status: 200,
            body: body.into(),
            content_type: "text/event-stream",
        }
    }

    pub fn status(status: u16, body: impl Into<String>) -> Self {
        Self {
            status,
            body: body.into(),
            content_type: "application/json",
        }
    }
}

/// Serve the given replies in order. Returns the base URL and the requests seen.
pub async fn serve(replies: Vec<Reply>) -> (String, tokio::task::JoinHandle<Vec<String>>) {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let handle = tokio::spawn(async move {
        let mut seen = Vec::new();
        for reply in replies {
            let (mut socket, _) = listener.accept().await.unwrap();
            let mut head = Vec::new();
            let mut chunk = [0u8; 4096];
            loop {
                let read = socket.read(&mut chunk).await.unwrap();
                if read == 0 {
                    break;
                }
                head.extend_from_slice(&chunk[..read]);
                if head.windows(4).any(|w| w == b"\r\n\r\n") {
                    break;
                }
            }
            // Read the body too, so the test can check the JSON we sent.
            let split = head
                .windows(4)
                .position(|w| w == b"\r\n\r\n")
                .map(|i| i + 4)
                .unwrap_or(head.len());
            let headers = String::from_utf8_lossy(&head[..split]).to_lowercase();
            let want: usize = headers
                .lines()
                .find_map(|line| line.strip_prefix("content-length:").map(str::trim))
                .and_then(|v| v.parse().ok())
                .unwrap_or(0);
            while head.len() < split + want {
                let read = socket.read(&mut chunk).await.unwrap();
                if read == 0 {
                    break;
                }
                head.extend_from_slice(&chunk[..read]);
            }
            seen.push(String::from_utf8_lossy(&head).to_string());
            let head = format!(
                "HTTP/1.1 {} X\r\nContent-Type: {}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                reply.status,
                reply.content_type,
                reply.body.len()
            );
            socket.write_all(head.as_bytes()).await.unwrap();
            socket.write_all(reply.body.as_bytes()).await.unwrap();
            socket.flush().await.unwrap();
            let _ = socket.shutdown().await;
        }
        seen
    });
    (format!("http://{addr}"), handle)
}

fn text_of(requests: &[String]) -> String {
    requests.join("\n")
}

fn openai_reply(text: &str) -> Reply {
    Reply::json(format!(
        r#"{{"model":"test-model","choices":[{{"index":0,"message":{{"role":"assistant","content":"{text}"}},"finish_reason":"stop"}}],"usage":{{"prompt_tokens":11,"completion_tokens":5,"total_tokens":16}}}}"#
    ))
}

#[tokio::test]
async fn openai_chat_sends_bearer_and_reads_usage() {
    let (base, server) = serve(vec![openai_reply("hello")]).await;
    let client = Client::new(ProviderConfig::new("openai", &base), "sk-test-123456").unwrap();
    let request = ChatRequest::new("test-model", vec![ChatMessage::user("hi")]);
    let result = client.chat(&request).await.unwrap();

    assert_eq!(result.text, "hello");
    assert_eq!(result.model, "test-model");
    assert_eq!(result.usage.prompt_tokens, Some(11));
    assert_eq!(result.usage.completion_tokens, Some(5));
    assert_eq!(result.usage.total_tokens, Some(16));
    assert_eq!(result.finish_reason.as_deref(), Some("stop"));

    let seen = text_of(&server.await.unwrap()).to_lowercase();
    assert!(seen.contains("post /chat/completions"), "{seen}");
    assert!(
        seen.contains("authorization: bearer sk-test-123456"),
        "{seen}"
    );
    assert!(seen.contains("\"model\":\"test-model\""), "{seen}");
}

#[tokio::test]
async fn openai_stream_returns_pieces_in_order() {
    let body = concat!(
        "data: {\"choices\":[{\"delta\":{\"content\":\"Hel\"}}]}\n\n",
        "data: {\"choices\":[{\"delta\":{\"content\":\"lo\"},\"finish_reason\":\"stop\"}]}\n\n",
        "data: [DONE]\n\n"
    );
    let (base, server) = serve(vec![Reply::sse(body)]).await;
    let client = Client::new(ProviderConfig::new("openai", &base), "sk-test-123456").unwrap();
    let request = ChatRequest::new("test-model", vec![ChatMessage::user("hi")]);

    let mut pieces = Vec::new();
    let result = client
        .chat_stream(&request, |token| pieces.push(token.to_string()))
        .await
        .unwrap();

    assert_eq!(pieces, vec!["Hel".to_string(), "lo".to_string()]);
    assert_eq!(result.text, "Hello");
    assert_eq!(result.finish_reason.as_deref(), Some("stop"));
    let seen = text_of(&server.await.unwrap());
    assert!(seen.contains("\"stream\":true"), "{seen}");
}

#[tokio::test]
async fn stream_falls_back_to_a_plain_json_reply() {
    // Some servers ignore stream:true and send one JSON document.
    let (base, server) = serve(vec![openai_reply("plain")]).await;
    let client = Client::new(ProviderConfig::new("openai", &base), "sk-test-123456").unwrap();
    let request = ChatRequest::new("test-model", vec![ChatMessage::user("hi")]);
    let mut pieces = Vec::new();
    let result = client
        .chat_stream(&request, |t| pieces.push(t.to_string()))
        .await
        .unwrap();
    server.await.unwrap();
    assert_eq!(result.text, "plain");
    assert_eq!(pieces, vec!["plain".to_string()]);
}

#[tokio::test]
async fn retries_once_after_503() {
    let (base, server) = serve(vec![
        Reply::status(503, r#"{"error":{"message":"busy"}}"#),
        openai_reply("second try"),
    ])
    .await;
    let client = Client::new(ProviderConfig::new("openai", &base), "sk-test-123456").unwrap();
    let request = ChatRequest::new("test-model", vec![ChatMessage::user("hi")]);
    let result = client.chat(&request).await.unwrap();
    assert_eq!(result.text, "second try");
    assert_eq!(server.await.unwrap().len(), 2);
}

#[tokio::test]
async fn http_error_hides_the_api_key() {
    let (base, server) = serve(vec![Reply::status(
        401,
        r#"{"error":{"message":"bad key sk-live-SECRETVALUE123"}}"#,
    )])
    .await;
    let client = Client::new(
        ProviderConfig::new("openai", &base),
        "sk-live-SECRETVALUE123",
    )
    .unwrap();
    let request = ChatRequest::new("test-model", vec![ChatMessage::user("hi")]);
    let error = client.chat(&request).await.unwrap_err().to_string();
    server.await.unwrap();
    assert!(error.contains("HTTP 401"), "{error}");
    assert!(!error.contains("SECRETVALUE"), "{error}");
}

#[tokio::test]
async fn anthropic_moves_system_out_of_messages() {
    let body = r#"{"model":"claude-test","content":[{"type":"text","text":"Hi there"}],"stop_reason":"end_turn","usage":{"input_tokens":7,"output_tokens":3}}"#;
    let (base, server) = serve(vec![Reply::json(body)]).await;
    let cfg = ProviderConfig::new("anthropic", &base);
    let client = Client::new(cfg, "sk-ant-test-123456").unwrap();
    let request = ChatRequest::new(
        "claude-test",
        vec![ChatMessage::system("be brief"), ChatMessage::user("hi")],
    );
    let result = client.chat(&request).await.unwrap();

    assert_eq!(result.text, "Hi there");
    assert_eq!(result.usage.total_tokens, Some(10));
    let seen = text_of(&server.await.unwrap());
    assert!(seen.contains("POST /v1/messages"), "{seen}");
    assert!(seen.contains("x-api-key: sk-ant-test-123456"), "{seen}");
    assert!(seen.contains("anthropic-version: 2023-06-01"), "{seen}");
    assert!(seen.contains("\"system\":\"be brief\""), "{seen}");
}

#[tokio::test]
async fn gemini_uses_model_path_and_parses_parts() {
    let body = r#"{"modelVersion":"gemini-test","candidates":[{"content":{"parts":[{"text":"Gem"}],"role":"model"},"finishReason":"STOP"}],"usageMetadata":{"promptTokenCount":4,"candidatesTokenCount":2,"totalTokenCount":6}}"#;
    let (base, server) = serve(vec![Reply::json(body)]).await;
    let cfg = ProviderConfig::new("gemini", &base);
    let client = Client::new(cfg, "AIza-test-123456").unwrap();
    let request = ChatRequest::new("gemini-test", vec![ChatMessage::user("hi")]);
    let result = client.chat(&request).await.unwrap();

    assert_eq!(result.text, "Gem");
    assert_eq!(result.usage.total_tokens, Some(6));
    let seen = text_of(&server.await.unwrap());
    assert!(
        seen.contains("/v1beta/models/gemini-test:generateContent"),
        "{seen}"
    );
}

#[tokio::test]
async fn rejects_a_model_with_a_path_separator() {
    let cfg = ProviderConfig::new("gemini", "http://127.0.0.1:1");
    let client = Client::new(cfg, "k").unwrap();
    let request = ChatRequest::new("../etc/passwd", vec![ChatMessage::user("hi")]);
    let error = client.chat(&request).await.unwrap_err().to_string();
    assert!(error.contains("invalid model id"), "{error}");
}

#[test]
fn custom_header_auth_is_used() {
    let mut cfg = ProviderConfig::new("openai_compatible", "http://127.0.0.1:1");
    cfg.auth_method = "custom-header".into();
    cfg.auth_header = "X-Key".into();
    cfg.headers = BTreeMap::from([("X-Org".to_string(), "loop".to_string())]);
    let client = Client::new(cfg, "secret-value").unwrap();
    let headers = client.headers();
    assert!(headers
        .iter()
        .any(|(k, v)| k == "X-Key" && v == "secret-value"));
    assert!(headers.iter().any(|(k, v)| k == "X-Org" && v == "loop"));
    assert!(!headers.iter().any(|(k, _)| k == "Authorization"));
}

#[test]
fn redact_removes_common_key_shapes() {
    let text = "failed with sk-abcdefghijklmn and key-here";
    assert_eq!(
        redact(text, "key-here"),
        "failed with [REDACTED] and [REDACTED]"
    );
}

fn tool_request(format: ApiFormat) -> ChatRequest {
    let mut cfg = ProviderConfig::new("test", "http://127.0.0.1:1");
    cfg.api_format = format;
    let client = Client::new(cfg, "k").unwrap();
    let mut request = ChatRequest::new(
        "test-model",
        vec![
            ChatMessage::user("list the folder"),
            ChatMessage::assistant_with_tools(
                "",
                vec![ToolCall {
                    id: "call_1".into(),
                    name: "list_dir".into(),
                    arguments: r#"{"path":"."}"#.into(),
                }],
            ),
            ChatMessage::tool_result("call_1", "list_dir", "1 entry: notes.txt"),
        ],
    );
    request.tools = vec![ToolDefinition {
        name: "list_dir".into(),
        description: "List a folder.".into(),
        parameters: serde_json::json!({
            "type": "object",
            "properties": { "path": { "type": "string" } },
            "required": ["path"],
        }),
    }];
    let _ = client;
    request
}

#[test]
fn openai_body_carries_tools_and_tool_results() {
    let mut cfg = ProviderConfig::new("test", "http://127.0.0.1:1");
    cfg.api_format = ApiFormat::OpenAi;
    let client = Client::new(cfg, "k").unwrap();
    let body = client
        .body(&tool_request(ApiFormat::OpenAi), false)
        .unwrap();
    assert_eq!(body["tools"][0]["type"], "function");
    assert_eq!(body["tools"][0]["function"]["name"], "list_dir");
    assert_eq!(body["messages"][1]["tool_calls"][0]["id"], "call_1");
    assert_eq!(
        body["messages"][1]["tool_calls"][0]["function"]["arguments"],
        r#"{"path":"."}"#
    );
    assert_eq!(body["messages"][2]["role"], "tool");
    assert_eq!(body["messages"][2]["tool_call_id"], "call_1");
}

#[test]
fn anthropic_body_carries_tools_and_tool_results() {
    let mut cfg = ProviderConfig::new("test", "http://127.0.0.1:1");
    cfg.api_format = ApiFormat::Anthropic;
    let client = Client::new(cfg, "k").unwrap();
    let body = client
        .body(&tool_request(ApiFormat::Anthropic), false)
        .unwrap();
    assert_eq!(body["tools"][0]["name"], "list_dir");
    assert!(body["tools"][0]["input_schema"].is_object());
    assert_eq!(body["messages"][1]["content"][0]["type"], "tool_use");
    assert_eq!(body["messages"][1]["content"][0]["input"]["path"], ".");
    assert_eq!(body["messages"][2]["content"][0]["type"], "tool_result");
    assert_eq!(body["messages"][2]["content"][0]["tool_use_id"], "call_1");
}

#[test]
fn gemini_body_carries_tools_and_tool_results() {
    let mut cfg = ProviderConfig::new("test", "http://127.0.0.1:1");
    cfg.api_format = ApiFormat::Gemini;
    let client = Client::new(cfg, "k").unwrap();
    let body = client
        .body(&tool_request(ApiFormat::Gemini), false)
        .unwrap();
    assert_eq!(
        body["tools"][0]["functionDeclarations"][0]["name"],
        "list_dir"
    );
    assert_eq!(
        body["contents"][1]["parts"][0]["functionCall"]["args"]["path"],
        "."
    );
    assert_eq!(
        body["contents"][2]["parts"][0]["functionResponse"]["name"],
        "list_dir"
    );
}

#[tokio::test]
async fn list_models_reads_openai_data() {
    let body = r#"{"data":[{"id":"b-model"},{"id":"a-model"}]}"#;
    let (base, server) = serve(vec![Reply::json(body)]).await;
    let client = Client::new(ProviderConfig::new("openai", &base), "sk-test-123456").unwrap();
    let models = client.list_models().await.unwrap();
    assert_eq!(models, vec!["a-model".to_string(), "b-model".to_string()]);
    let seen = text_of(&server.await.unwrap());
    assert!(seen.contains("GET /models"), "{seen}");
    assert!(
        seen.to_lowercase()
            .contains("authorization: bearer sk-test-123456"),
        "{seen}"
    );
}

#[tokio::test]
async fn list_models_reads_anthropic_data_and_key() {
    let body = r#"{"data":[{"id":"claude-test"}]}"#;
    let (base, server) = serve(vec![Reply::json(body)]).await;
    let client = Client::new(
        ProviderConfig::new("anthropic", &base),
        "sk-ant-test-123456",
    )
    .unwrap();
    let models = client.list_models().await.unwrap();
    assert_eq!(models, vec!["claude-test".to_string()]);
    let seen = text_of(&server.await.unwrap());
    assert!(seen.contains("GET /models"), "{seen}");
    assert!(seen.contains("x-api-key: sk-ant-test-123456"), "{seen}");
}

#[tokio::test]
async fn list_models_reads_gemini_names_and_header() {
    let body = r#"{"models":[{"name":"models/gemini-test"},{"name":"models/gemini-other"}]}"#;
    let (base, server) = serve(vec![Reply::json(body)]).await;
    let client = Client::new(ProviderConfig::new("gemini", &base), "AIza-test-123456").unwrap();
    let models = client.list_models().await.unwrap();
    assert_eq!(
        models,
        vec!["gemini-other".to_string(), "gemini-test".to_string()]
    );
    let seen = text_of(&server.await.unwrap());
    assert!(seen.contains("GET /models"), "{seen}");
    assert!(seen.contains("x-goog-api-key: AIza-test-123456"), "{seen}");
    assert!(!seen.to_lowercase().contains("authorization:"), "{seen}");
}

#[tokio::test]
async fn list_models_falls_back_to_ollama_tags() {
    let tags = r#"{"models":[{"name":"llama3.2"},{"name":"qwen2.5"}]}"#;
    let (base, server) = serve(vec![
        Reply::status(404, r#"{"error":"not found"}"#),
        Reply::json(tags),
    ])
    .await;
    let client = Client::new(ProviderConfig::new("ollama", &base), "").unwrap();
    let models = client.list_models().await.unwrap();
    assert_eq!(models, vec!["llama3.2".to_string(), "qwen2.5".to_string()]);
    let seen = text_of(&server.await.unwrap());
    assert!(seen.contains("GET /v1/models"), "{seen}");
    assert!(seen.contains("GET /api/tags"), "{seen}");
}

#[tokio::test]
async fn list_models_error_redacts_the_key() {
    let (base, server) = serve(vec![Reply::status(
        401,
        r#"{"error":{"message":"bad key sk-live-SECRETVALUE123"}}"#,
    )])
    .await;
    let client = Client::new(
        ProviderConfig::new("openai", &base),
        "sk-live-SECRETVALUE123",
    )
    .unwrap();
    let error = client.list_models().await.unwrap_err().to_string();
    server.await.unwrap();
    assert!(error.contains("HTTP 401"), "{error}");
    assert!(!error.contains("SECRETVALUE"), "{error}");
}
