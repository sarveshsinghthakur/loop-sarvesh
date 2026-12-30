//! AI provider client for LOOP.
//!
//! One client covers the three wire formats the app supports:
//!
//! * `openai` — OpenAI and every OpenAI-compatible server (Ollama, Groq,
//!   OpenRouter, DeepSeek, Mistral, ...).
//! * `anthropic` — the Messages API.
//! * `gemini` — the Google Generative Language API.
//!
//! The API key is passed in at call time. It is never stored on the client
//! struct, never written to the database and never printed in an error.

mod config;
mod sse;

pub use config::{ApiFormat, ProviderConfig};

use loop_core::{LoopError, Result, Role};
use serde_json::Value;
use sse::SseBuffer;
use std::time::Duration;

/// One message in a chat request.
#[derive(Debug, Clone)]
pub struct ChatMessage {
    pub role: Role,
    pub content: String,
    /// The tool calls an assistant asked for. Empty for most messages.
    pub tool_calls: Vec<ToolCall>,
    /// The id of the call that a tool result answers.
    pub tool_call_id: Option<String>,
    /// The tool name that a tool result comes from.
    pub tool_name: Option<String>,
}

impl ChatMessage {
    pub fn new(role: Role, content: impl Into<String>) -> Self {
        Self {
            role,
            content: content.into(),
            tool_calls: Vec::new(),
            tool_call_id: None,
            tool_name: None,
        }
    }

    pub fn user(content: impl Into<String>) -> Self {
        Self::new(Role::User, content)
    }

    pub fn system(content: impl Into<String>) -> Self {
        Self::new(Role::System, content)
    }

    /// An assistant message that asks for tools.
    pub fn assistant_with_tools(content: impl Into<String>, tool_calls: Vec<ToolCall>) -> Self {
        let mut message = Self::new(Role::Assistant, content);
        message.tool_calls = tool_calls;
        message
    }

    /// The answer to one tool call.
    pub fn tool_result(
        tool_call_id: impl Into<String>,
        tool_name: impl Into<String>,
        content: impl Into<String>,
    ) -> Self {
        let mut message = Self::new(Role::Tool, content);
        message.tool_call_id = Some(tool_call_id.into());
        message.tool_name = Some(tool_name.into());
        message
    }
}

/// One tool that the model may call.
#[derive(Debug, Clone)]
pub struct ToolDefinition {
    pub name: String,
    pub description: String,
    /// A JSON Schema object for the arguments.
    pub parameters: Value,
}

#[derive(Debug, Clone)]
pub struct ChatRequest {
    pub model: String,
    pub messages: Vec<ChatMessage>,
    pub temperature: f32,
    pub max_tokens: u32,
    /// Tools the model may call. Empty means a plain chat.
    pub tools: Vec<ToolDefinition>,
}

impl ChatRequest {
    pub fn new(model: impl Into<String>, messages: Vec<ChatMessage>) -> Self {
        Self {
            model: model.into(),
            messages,
            temperature: 0.7,
            max_tokens: 4096,
            tools: Vec::new(),
        }
    }
}

/// Token counts. A missing field means the provider did not report it.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Usage {
    pub prompt_tokens: Option<u32>,
    pub completion_tokens: Option<u32>,
    pub total_tokens: Option<u32>,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ToolCall {
    pub id: String,
    pub name: String,
    pub arguments: String,
}

#[derive(Debug, Clone, Default)]
pub struct ChatResult {
    pub text: String,
    pub tool_calls: Vec<ToolCall>,
    pub finish_reason: Option<String>,
    pub usage: Usage,
    pub model: String,
}

impl ChatResult {
    pub fn summary(&self) -> String {
        format!(
            "{} chars, {} tool call(s), finish {}",
            self.text.chars().count(),
            self.tool_calls.len(),
            self.finish_reason.as_deref().unwrap_or("unknown")
        )
    }
}

const TRANSIENT_STATUS: [u16; 4] = [429, 502, 503, 504];

pub struct Client {
    http: reqwest::Client,
    cfg: ProviderConfig,
    api_key: String,
}

impl Client {
    pub fn new(cfg: ProviderConfig, api_key: impl Into<String>) -> Result<Self> {
        let http = reqwest::Client::builder()
            .timeout(Duration::from_secs(cfg.timeout_s.clamp(5, 600)))
            .build()
            .map_err(|e| LoopError::Provider(format!("{}: http client: {e}", cfg.kind)))?;
        Ok(Self {
            http,
            cfg,
            api_key: api_key.into(),
        })
    }

    pub fn config(&self) -> &ProviderConfig {
        &self.cfg
    }

    /// Send one request and wait for the full answer.
    pub async fn chat(&self, request: &ChatRequest) -> Result<ChatResult> {
        let body = self.body(request, false)?;
        let url = self.endpoint(&request.model, false)?;
        let mut last_error = None;

        for attempt in 0..=2u32 {
            let mut builder = self.http.post(&url).json(&body);
            for (name, value) in self.headers() {
                builder = builder.header(name, value);
            }
            let response = match builder.send().await {
                Ok(r) => r,
                Err(e) => {
                    last_error = Some(LoopError::Provider(self.network_error(&e)));
                    if attempt < 2 {
                        backoff(attempt).await;
                        continue;
                    }
                    break;
                }
            };
            let status = response.status().as_u16();
            if TRANSIENT_STATUS.contains(&status) && attempt < 2 {
                backoff(attempt).await;
                continue;
            }
            let text = response.text().await.unwrap_or_default();
            if status >= 400 {
                return Err(self.http_error(status, &text));
            }
            let json: Value = serde_json::from_str(&text)
                .map_err(|e| LoopError::Provider(format!("{}: bad JSON: {e}", self.cfg.kind)))?;
            let mut result = self.parse_full(&json)?;
            if result.model.is_empty() {
                result.model = request.model.clone();
            }
            return Ok(result);
        }

        Err(last_error
            .unwrap_or_else(|| LoopError::Provider(format!("{}: request failed", self.cfg.kind))))
    }

    /// Stream one request. `on_token` gets each text piece as it arrives.
    pub async fn chat_stream(
        &self,
        request: &ChatRequest,
        mut on_token: impl FnMut(&str),
    ) -> Result<ChatResult> {
        let body = self.body(request, true)?;
        let url = self.endpoint(&request.model, true)?;
        let mut last_error = None;

        for attempt in 0..=2u32 {
            let mut builder = self.http.post(&url).json(&body);
            for (name, value) in self.headers() {
                builder = builder.header(name, value);
            }
            let response = match builder.send().await {
                Ok(r) => r,
                Err(e) => {
                    last_error = Some(LoopError::Provider(self.network_error(&e)));
                    if attempt < 2 {
                        backoff(attempt).await;
                        continue;
                    }
                    break;
                }
            };
            let status = response.status().as_u16();
            if status >= 400 {
                let text = response.text().await.unwrap_or_default();
                if TRANSIENT_STATUS.contains(&status) && attempt < 2 {
                    backoff(attempt).await;
                    continue;
                }
                return Err(self.http_error(status, &text));
            }
            return self
                .read_stream(response, &request.model, &mut on_token)
                .await;
        }

        Err(last_error
            .unwrap_or_else(|| LoopError::Provider(format!("{}: request failed", self.cfg.kind))))
    }

    /// List model ids from the provider. Every wire format has a list endpoint;
    /// an older Ollama server that answers 404 falls back to `/api/tags`.
    pub async fn list_models(&self) -> Result<Vec<String>> {
        let base = self.cfg.base_url.trim_end_matches('/');
        if base.is_empty() {
            return Err(LoopError::Invalid(format!(
                "{}: base_url is required",
                self.cfg.kind
            )));
        }
        let url = if self.cfg.kind == "ollama" {
            let root = base.strip_suffix("/v1").unwrap_or(base);
            format!("{root}/v1/models")
        } else {
            format!("{base}/models")
        };
        let mut last_error = None;
        for attempt in 0..=2u32 {
            let mut builder = self.http.get(&url);
            for (name, value) in self.headers() {
                builder = builder.header(name, value);
            }
            let response = match builder.send().await {
                Ok(r) => r,
                Err(e) => {
                    last_error = Some(LoopError::Provider(self.network_error(&e)));
                    if attempt < 2 {
                        backoff(attempt).await;
                        continue;
                    }
                    break;
                }
            };
            let status = response.status().as_u16();
            let text = response.text().await.unwrap_or_default();
            if TRANSIENT_STATUS.contains(&status) && attempt < 2 {
                backoff(attempt).await;
                continue;
            }
            if status >= 400 {
                if self.cfg.kind == "ollama" && status == 404 {
                    let root = base.strip_suffix("/v1").unwrap_or(base);
                    if let Ok(models) = self.ollama_tags(root).await {
                        return Ok(models);
                    }
                }
                return Err(self.http_error(status, &text));
            }
            let json: Value = serde_json::from_str(&text)
                .map_err(|e| LoopError::Provider(format!("{}: bad JSON: {e}", self.cfg.kind)))?;
            return Ok(self.parse_models(&json));
        }
        Err(last_error
            .unwrap_or_else(|| LoopError::Provider(format!("{}: request failed", self.cfg.kind))))
    }

    fn parse_models(&self, json: &Value) -> Vec<String> {
        let mut models: Vec<String> = match self.cfg.api_format {
            ApiFormat::Gemini => json
                .get("models")
                .and_then(|m| m.as_array())
                .map(|rows| {
                    rows.iter()
                        .filter_map(|r| {
                            r.get("name")
                                .and_then(|n| n.as_str())
                                .map(|n| n.strip_prefix("models/").unwrap_or(n).to_string())
                        })
                        .filter(|n| !n.is_empty())
                        .collect()
                })
                .unwrap_or_default(),
            _ => json
                .get("data")
                .and_then(|d| d.as_array())
                .map(|rows| {
                    rows.iter()
                        .filter_map(|r| r.get("id").and_then(|i| i.as_str()).map(str::to_string))
                        .filter(|i| !i.is_empty())
                        .collect()
                })
                .unwrap_or_default(),
        };
        models.sort();
        models
    }

    async fn ollama_tags(&self, root: &str) -> Result<Vec<String>> {
        let url = format!("{root}/api/tags");
        let mut builder = self.http.get(&url);
        for (name, value) in self.headers() {
            builder = builder.header(name, value);
        }
        let response = builder
            .send()
            .await
            .map_err(|e| LoopError::Provider(self.network_error(&e)))?;
        let status = response.status().as_u16();
        let text = response.text().await.unwrap_or_default();
        if status >= 400 {
            return Err(self.http_error(status, &text));
        }
        let json: Value = serde_json::from_str(&text)
            .map_err(|e| LoopError::Provider(format!("{}: bad JSON: {e}", self.cfg.kind)))?;
        let mut models: Vec<String> = json
            .get("models")
            .and_then(|m| m.as_array())
            .map(|rows| {
                rows.iter()
                    .filter_map(|r| r.get("name").and_then(|n| n.as_str()).map(str::to_string))
                    .filter(|n| !n.is_empty())
                    .collect()
            })
            .unwrap_or_default();
        models.sort();
        Ok(models)
    }

    async fn read_stream(
        &self,
        response: reqwest::Response,
        model: &str,
        on_token: &mut impl FnMut(&str),
    ) -> Result<ChatResult> {
        use futures_util::StreamExt;

        let mut stream = response.bytes_stream();
        let mut buffer = SseBuffer::new();
        let mut state = StreamState::default();
        let mut raw = Vec::new();
        let mut events = 0usize;

        while let Some(item) = stream.next().await {
            let bytes = item.map_err(|e| LoopError::Provider(self.network_error(&e)))?;
            if raw.len() < 1_048_576 {
                raw.extend_from_slice(&bytes);
            }
            for data in buffer.push(&bytes) {
                events += 1;
                self.apply_stream_event(&data, &mut state, on_token)?;
            }
        }
        for data in buffer.finish() {
            events += 1;
            self.apply_stream_event(&data, &mut state, on_token)?;
        }

        // Some compatible servers ignore `stream: true` and send one JSON
        // document. Use it instead of returning an empty answer.
        if events == 0 {
            let text = String::from_utf8_lossy(&raw);
            if let Ok(json) = serde_json::from_str::<Value>(&text) {
                let mut result = self.parse_full(&json)?;
                if !result.text.is_empty() {
                    on_token(&result.text);
                }
                if result.model.is_empty() {
                    result.model = model.to_string();
                }
                return Ok(result);
            }
            return Err(LoopError::Provider(format!(
                "{}: empty stream",
                self.cfg.kind
            )));
        }

        Ok(ChatResult {
            text: state.text,
            tool_calls: state.tool_calls,
            finish_reason: state.finish_reason,
            usage: state.usage,
            model: if state.model.is_empty() {
                model.to_string()
            } else {
                state.model
            },
        })
    }

    fn apply_stream_event(
        &self,
        data: &str,
        state: &mut StreamState,
        on_token: &mut impl FnMut(&str),
    ) -> Result<()> {
        if data.trim() == "[DONE]" {
            return Ok(());
        }
        let json: Value = match serde_json::from_str(data) {
            Ok(v) => v,
            // Some servers send keep-alive text that is not JSON.
            Err(_) => return Ok(()),
        };
        if let Some(err) = json.get("error") {
            return Err(LoopError::Provider(format!(
                "{}: stream error: {}",
                self.cfg.kind,
                redact(&err.to_string(), &self.api_key)
            )));
        }
        match self.cfg.api_format {
            ApiFormat::OpenAi => {
                if let Some(model) = json.get("model").and_then(|m| m.as_str()) {
                    state.model = model.to_string();
                }
                if let Some(usage) = json.get("usage") {
                    state.usage = usage_openai(usage);
                }
                let Some(choice) = json
                    .get("choices")
                    .and_then(|c| c.as_array())
                    .and_then(|c| c.first())
                else {
                    return Ok(());
                };
                if let Some(delta) = choice.get("delta") {
                    if let Some(text) = delta.get("content").and_then(|t| t.as_str()) {
                        if !text.is_empty() {
                            state.text.push_str(text);
                            on_token(text);
                        }
                    }
                    if let Some(calls) = delta.get("tool_calls").and_then(|c| c.as_array()) {
                        merge_tool_calls(&mut state.tool_calls, calls);
                    }
                }
                if let Some(reason) = choice.get("finish_reason").and_then(|r| r.as_str()) {
                    state.finish_reason = Some(reason.to_string());
                }
            }
            ApiFormat::Anthropic => {
                let kind = json.get("type").and_then(|t| t.as_str()).unwrap_or("");
                match kind {
                    "content_block_delta" => {
                        if let Some(text) = json
                            .get("delta")
                            .and_then(|d| d.get("text"))
                            .and_then(|t| t.as_str())
                        {
                            if !text.is_empty() {
                                state.text.push_str(text);
                                on_token(text);
                            }
                        }
                    }
                    "message_delta" => {
                        if let Some(reason) = json
                            .get("delta")
                            .and_then(|d| d.get("stop_reason"))
                            .and_then(|r| r.as_str())
                        {
                            state.finish_reason = Some(reason.to_string());
                        }
                        if let Some(usage) = json.get("usage") {
                            state.usage = usage_anthropic(usage);
                        }
                    }
                    "message_start" => {
                        if let Some(model) = json
                            .get("message")
                            .and_then(|m| m.get("model"))
                            .and_then(|m| m.as_str())
                        {
                            state.model = model.to_string();
                        }
                    }
                    _ => {}
                }
            }
            ApiFormat::Gemini => {
                if let Some(model) = json.get("modelVersion").and_then(|m| m.as_str()) {
                    state.model = model.to_string();
                }
                if let Some(candidate) = json
                    .get("candidates")
                    .and_then(|c| c.as_array())
                    .and_then(|c| c.first())
                {
                    if let Some(parts) = candidate
                        .get("content")
                        .and_then(|c| c.get("parts"))
                        .and_then(|p| p.as_array())
                    {
                        for part in parts {
                            if let Some(text) = part.get("text").and_then(|t| t.as_str()) {
                                if !text.is_empty() {
                                    state.text.push_str(text);
                                    on_token(text);
                                }
                            }
                        }
                    }
                    if let Some(reason) = candidate.get("finishReason").and_then(|r| r.as_str()) {
                        state.finish_reason = Some(reason.to_string());
                    }
                }
                if let Some(usage) = json.get("usageMetadata") {
                    state.usage = usage_gemini(usage);
                }
            }
        }
        Ok(())
    }

    // -- request building ---------------------------------------------------

    fn endpoint(&self, model: &str, stream: bool) -> Result<String> {
        let base = self.cfg.base_url.trim_end_matches('/');
        if base.is_empty() {
            return Err(LoopError::Invalid(format!(
                "{}: base_url is required",
                self.cfg.kind
            )));
        }
        let model = valid_model(model, &self.cfg.kind)?;
        let url = match self.cfg.api_format {
            ApiFormat::OpenAi => {
                if base.ends_with("/chat/completions") {
                    base.to_string()
                } else {
                    format!("{base}/chat/completions")
                }
            }
            ApiFormat::Anthropic => {
                if base.ends_with("/messages") {
                    base.to_string()
                } else {
                    format!("{base}/v1/messages")
                }
            }
            ApiFormat::Gemini => {
                let action = if stream {
                    "streamGenerateContent?alt=sse"
                } else {
                    "generateContent"
                };
                if base.ends_with(":generateContent") || base.contains(":streamGenerateContent") {
                    base.to_string()
                } else {
                    format!("{base}/v1beta/models/{model}:{action}")
                }
            }
        };
        Ok(url)
    }

    fn headers(&self) -> Vec<(String, String)> {
        let mut headers = self.cfg.headers.clone();
        if !self.api_key.is_empty() {
            match self.cfg.auth_method.as_str() {
                "none" => {}
                "x-api-key" => {
                    headers.insert("x-api-key".into(), self.api_key.clone());
                }
                "custom-header" if !self.cfg.auth_header.is_empty() => {
                    headers.insert(self.cfg.auth_header.clone(), self.api_key.clone());
                }
                _ if self.cfg.api_format == ApiFormat::Gemini => {
                    headers.insert("x-goog-api-key".into(), self.api_key.clone());
                }
                _ => {
                    headers.insert("Authorization".into(), format!("Bearer {}", self.api_key));
                }
            }
        }
        if self.cfg.api_format == ApiFormat::Anthropic && !headers.contains_key("anthropic-version")
        {
            headers.insert("anthropic-version".into(), "2023-06-01".into());
        }
        headers.into_iter().collect()
    }

    fn body(&self, request: &ChatRequest, stream: bool) -> Result<Value> {
        valid_model(&request.model, &self.cfg.kind)?;
        let openai: Vec<Value> = request.messages.iter().map(openai_message).collect();

        Ok(match self.cfg.api_format {
            ApiFormat::OpenAi => {
                let mut body = serde_json::json!({
                    "model": request.model,
                    "messages": openai,
                    "temperature": request.temperature,
                    "max_tokens": request.max_tokens,
                    "stream": stream,
                });
                if !request.tools.is_empty() {
                    let tools: Vec<Value> = request
                        .tools
                        .iter()
                        .map(|t| {
                            serde_json::json!({
                                "type": "function",
                                "function": {
                                    "name": t.name,
                                    "description": t.description,
                                    "parameters": t.parameters,
                                }
                            })
                        })
                        .collect();
                    body["tools"] = Value::Array(tools);
                }
                body
            }
            ApiFormat::Anthropic => {
                let system = request
                    .messages
                    .iter()
                    .filter(|m| m.role == Role::System)
                    .map(|m| m.content.clone())
                    .collect::<Vec<_>>()
                    .join("\n\n");
                let messages: Vec<Value> = request
                    .messages
                    .iter()
                    .filter(|m| m.role != Role::System)
                    .map(anthropic_message)
                    .collect();
                let mut body = serde_json::json!({
                    "model": request.model,
                    "messages": messages,
                    "max_tokens": request.max_tokens,
                    "temperature": request.temperature,
                    "stream": stream,
                });
                if !system.is_empty() {
                    body["system"] = Value::String(system);
                }
                if !request.tools.is_empty() {
                    let tools: Vec<Value> = request
                        .tools
                        .iter()
                        .map(|t| {
                            serde_json::json!({
                                "name": t.name,
                                "description": t.description,
                                "input_schema": t.parameters,
                            })
                        })
                        .collect();
                    body["tools"] = Value::Array(tools);
                }
                body
            }
            ApiFormat::Gemini => {
                let contents: Vec<Value> = request
                    .messages
                    .iter()
                    .filter(|m| m.role != Role::System)
                    .map(gemini_content)
                    .collect();
                let system = request
                    .messages
                    .iter()
                    .filter(|m| m.role == Role::System)
                    .map(|m| m.content.clone())
                    .collect::<Vec<_>>()
                    .join("\n\n");
                let mut body = serde_json::json!({
                    "contents": contents,
                    "generationConfig": {
                        "temperature": request.temperature,
                        "maxOutputTokens": request.max_tokens,
                    },
                });
                if !system.is_empty() {
                    body["systemInstruction"] =
                        serde_json::json!({ "parts": [{ "text": system }] });
                }
                if !request.tools.is_empty() {
                    let declarations: Vec<Value> = request
                        .tools
                        .iter()
                        .map(|t| {
                            serde_json::json!({
                                "name": t.name,
                                "description": t.description,
                                "parameters": t.parameters,
                            })
                        })
                        .collect();
                    body["tools"] = serde_json::json!([{ "functionDeclarations": declarations }]);
                }
                body
            }
        })
    }

    // -- response parsing ---------------------------------------------------

    fn parse_full(&self, json: &Value) -> Result<ChatResult> {
        if let Some(err) = json.get("error") {
            return Err(LoopError::Provider(format!(
                "{}: {}",
                self.cfg.kind,
                redact(&err.to_string(), &self.api_key)
            )));
        }
        let mut result = ChatResult::default();
        match self.cfg.api_format {
            ApiFormat::OpenAi => {
                if let Some(model) = json.get("model").and_then(|m| m.as_str()) {
                    result.model = model.to_string();
                }
                if let Some(usage) = json.get("usage") {
                    result.usage = usage_openai(usage);
                }
                let Some(choice) = json
                    .get("choices")
                    .and_then(|c| c.as_array())
                    .and_then(|c| c.first())
                else {
                    return Err(LoopError::Provider(format!(
                        "{}: response has no choices",
                        self.cfg.kind
                    )));
                };
                if let Some(message) = choice.get("message") {
                    result.text = message
                        .get("content")
                        .and_then(|c| c.as_str())
                        .unwrap_or("")
                        .to_string();
                    if let Some(calls) = message.get("tool_calls").and_then(|c| c.as_array()) {
                        merge_tool_calls(&mut result.tool_calls, calls);
                    }
                }
                result.finish_reason = choice
                    .get("finish_reason")
                    .and_then(|r| r.as_str())
                    .map(str::to_string);
            }
            ApiFormat::Anthropic => {
                if let Some(model) = json.get("model").and_then(|m| m.as_str()) {
                    result.model = model.to_string();
                }
                if let Some(blocks) = json.get("content").and_then(|c| c.as_array()) {
                    let mut text = String::new();
                    for block in blocks {
                        if block.get("type").and_then(|t| t.as_str()) == Some("text") {
                            if let Some(piece) = block.get("text").and_then(|t| t.as_str()) {
                                text.push_str(piece);
                            }
                        }
                        if block.get("type").and_then(|t| t.as_str()) == Some("tool_use") {
                            result.tool_calls.push(ToolCall {
                                id: block
                                    .get("id")
                                    .and_then(|i| i.as_str())
                                    .unwrap_or_default()
                                    .to_string(),
                                name: block
                                    .get("name")
                                    .and_then(|n| n.as_str())
                                    .unwrap_or_default()
                                    .to_string(),
                                arguments: block
                                    .get("input")
                                    .map(|i| i.to_string())
                                    .unwrap_or_else(|| "{}".into()),
                            });
                        }
                    }
                    result.text = text;
                }
                result.finish_reason = json
                    .get("stop_reason")
                    .and_then(|r| r.as_str())
                    .map(str::to_string);
                if let Some(usage) = json.get("usage") {
                    result.usage = usage_anthropic(usage);
                }
            }
            ApiFormat::Gemini => {
                if let Some(model) = json.get("modelVersion").and_then(|m| m.as_str()) {
                    result.model = model.to_string();
                }
                let Some(candidate) = json
                    .get("candidates")
                    .and_then(|c| c.as_array())
                    .and_then(|c| c.first())
                else {
                    return Err(LoopError::Provider(format!(
                        "{}: response has no candidates",
                        self.cfg.kind
                    )));
                };
                if let Some(parts) = candidate
                    .get("content")
                    .and_then(|c| c.get("parts"))
                    .and_then(|p| p.as_array())
                {
                    result.text = parts
                        .iter()
                        .filter_map(|p| p.get("text").and_then(|t| t.as_str()))
                        .collect::<Vec<_>>()
                        .join("");
                }
                result.finish_reason = candidate
                    .get("finishReason")
                    .and_then(|r| r.as_str())
                    .map(str::to_string);
                if let Some(usage) = json.get("usageMetadata") {
                    result.usage = usage_gemini(usage);
                }
            }
        }
        Ok(result)
    }

    fn http_error(&self, status: u16, body: &str) -> LoopError {
        let mut message = body.trim().to_string();
        if let Ok(json) = serde_json::from_str::<Value>(body) {
            if let Some(err) = json.get("error") {
                message = err
                    .get("message")
                    .and_then(|m| m.as_str())
                    .map(str::to_string)
                    .unwrap_or_else(|| err.to_string());
            }
        }
        if message.chars().count() > 300 {
            message = message.chars().take(300).collect();
        }
        LoopError::Provider(format!(
            "{}: HTTP {} — {}",
            self.cfg.kind,
            status,
            redact(&message, &self.api_key)
        ))
    }

    fn network_error(&self, error: &reqwest::Error) -> String {
        let kind = if error.is_timeout() {
            "timed out"
        } else if error.is_connect() {
            "connection failed"
        } else {
            "network error"
        };
        format!("{}: {kind}", self.cfg.kind)
    }
}

#[derive(Default)]
struct StreamState {
    text: String,
    tool_calls: Vec<ToolCall>,
    finish_reason: Option<String>,
    usage: Usage,
    model: String,
}

fn valid_model(model: &str, kind: &str) -> Result<String> {
    let clean = model.trim();
    if clean.is_empty() {
        return Err(LoopError::Invalid(format!("{kind}: model id is required")));
    }
    if clean
        .chars()
        .any(|c| c.is_whitespace() || "?#\\".contains(c))
        || clean.contains("..")
    {
        return Err(LoopError::Invalid(format!("{kind}: invalid model id")));
    }
    Ok(clean.to_string())
}

fn openai_message(message: &ChatMessage) -> Value {
    let role = match message.role {
        Role::Tool => "tool",
        other => other.as_str(),
    };
    let mut value = serde_json::json!({ "role": role, "content": message.content });
    if !message.tool_calls.is_empty() {
        let calls: Vec<Value> = message
            .tool_calls
            .iter()
            .map(|c| {
                serde_json::json!({
                    "id": c.id,
                    "type": "function",
                    "function": { "name": c.name, "arguments": c.arguments },
                })
            })
            .collect();
        value["tool_calls"] = Value::Array(calls);
    }
    if message.role == Role::Tool {
        value["tool_call_id"] = Value::String(message.tool_call_id.clone().unwrap_or_default());
    }
    value
}

fn anthropic_message(message: &ChatMessage) -> Value {
    if message.role == Role::Tool {
        return serde_json::json!({
            "role": "user",
            "content": [{
                "type": "tool_result",
                "tool_use_id": message.tool_call_id.clone().unwrap_or_default(),
                "content": message.content,
            }],
        });
    }
    if message.role == Role::Assistant && !message.tool_calls.is_empty() {
        let mut blocks: Vec<Value> = Vec::new();
        if !message.content.is_empty() {
            blocks.push(serde_json::json!({ "type": "text", "text": message.content }));
        }
        for call in &message.tool_calls {
            let input: Value = serde_json::from_str(&call.arguments).unwrap_or(Value::Null);
            blocks.push(serde_json::json!({
                "type": "tool_use",
                "id": call.id,
                "name": call.name,
                "input": if input.is_null() { serde_json::json!({}) } else { input },
            }));
        }
        return serde_json::json!({ "role": "assistant", "content": blocks });
    }
    let role = if message.role == Role::Assistant {
        "assistant"
    } else {
        "user"
    };
    serde_json::json!({ "role": role, "content": message.content })
}

fn gemini_content(message: &ChatMessage) -> Value {
    if message.role == Role::Tool {
        let response: Value = serde_json::from_str(&message.content)
            .unwrap_or_else(|_| serde_json::json!({ "result": message.content }));
        return serde_json::json!({
            "role": "user",
            "parts": [{
                "functionResponse": {
                    "name": message.tool_name.clone().unwrap_or_default(),
                    "response": if response.is_object() { response } else { serde_json::json!({ "result": response }) },
                }
            }],
        });
    }
    if message.role == Role::Assistant && !message.tool_calls.is_empty() {
        let mut parts: Vec<Value> = Vec::new();
        if !message.content.is_empty() {
            parts.push(serde_json::json!({ "text": message.content }));
        }
        for call in &message.tool_calls {
            let args: Value = serde_json::from_str(&call.arguments).unwrap_or(Value::Null);
            parts.push(serde_json::json!({
                "functionCall": {
                    "name": call.name,
                    "args": if args.is_null() { serde_json::json!({}) } else { args },
                }
            }));
        }
        return serde_json::json!({ "role": "model", "parts": parts });
    }
    let role = if message.role == Role::Assistant {
        "model"
    } else {
        "user"
    };
    serde_json::json!({ "role": role, "parts": [{ "text": message.content }] })
}

fn merge_tool_calls(target: &mut Vec<ToolCall>, incoming: &[Value]) {
    for call in incoming {
        let index = call
            .get("index")
            .and_then(|i| i.as_u64())
            .map(|i| i as usize)
            .unwrap_or(target.len());
        let function = call.get("function");
        let name = function
            .and_then(|f| f.get("name"))
            .and_then(|n| n.as_str())
            .unwrap_or("");
        let args = function
            .and_then(|f| f.get("arguments"))
            .and_then(|a| a.as_str())
            .unwrap_or("");
        if target.len() <= index {
            target.resize(
                index + 1,
                ToolCall {
                    id: String::new(),
                    name: String::new(),
                    arguments: String::new(),
                },
            );
        }
        let slot = &mut target[index];
        if let Some(id) = call.get("id").and_then(|i| i.as_str()) {
            if !id.is_empty() {
                slot.id = id.to_string();
            }
        }
        if !name.is_empty() {
            slot.name.push_str(name);
        }
        slot.arguments.push_str(args);
    }
    target.retain(|c| !c.name.is_empty() || !c.arguments.is_empty());
}

fn number(value: Option<&Value>) -> Option<u32> {
    value.and_then(|v| v.as_u64()).map(|v| v as u32)
}

fn usage_openai(usage: &Value) -> Usage {
    let prompt = number(usage.get("prompt_tokens"));
    let completion = number(usage.get("completion_tokens"));
    let total = number(usage.get("total_tokens")).or_else(|| Some(prompt? + completion?));
    Usage {
        prompt_tokens: prompt,
        completion_tokens: completion,
        total_tokens: total,
    }
}

fn usage_anthropic(usage: &Value) -> Usage {
    let prompt = number(usage.get("input_tokens"));
    let completion = number(usage.get("output_tokens"));
    let total = match (prompt, completion) {
        (Some(p), Some(c)) => Some(p + c),
        _ => None,
    };
    Usage {
        prompt_tokens: prompt,
        completion_tokens: completion,
        total_tokens: total,
    }
}

fn usage_gemini(usage: &Value) -> Usage {
    let prompt = number(usage.get("promptTokenCount"));
    let completion = number(usage.get("candidatesTokenCount"));
    let total = number(usage.get("totalTokenCount")).or(match (prompt, completion) {
        (Some(p), Some(c)) => Some(p + c),
        _ => None,
    });
    Usage {
        prompt_tokens: prompt,
        completion_tokens: completion,
        total_tokens: total,
    }
}

async fn backoff(attempt: u32) {
    let millis = 250u64.saturating_mul(1 << attempt).min(4000);
    tokio::time::sleep(Duration::from_millis(millis)).await;
}

/// Remove the API key and key-like strings from a message.
pub fn redact(text: &str, api_key: &str) -> String {
    let mut out = text.to_string();
    if api_key.len() >= 4 {
        out = out.replace(api_key, "[REDACTED]");
    }
    let mut cleaned = String::with_capacity(out.len());
    for token in out.split_inclusive(|c: char| c.is_whitespace()) {
        let trimmed = token.trim();
        let looks_secret = trimmed.starts_with("sk-")
            || trimmed.starts_with("AIza")
            || trimmed.starts_with("Bearer ")
            || trimmed.starts_with("gsk_")
            || trimmed.starts_with("nfp_")
            || trimmed.starts_with("vcp_");
        if looks_secret && trimmed.len() >= 12 {
            cleaned.push_str("[REDACTED]");
            if token.ends_with(char::is_whitespace) {
                cleaned.push(' ');
            }
        } else {
            cleaned.push_str(token);
        }
    }
    cleaned
}

#[cfg(test)]
mod tests;
