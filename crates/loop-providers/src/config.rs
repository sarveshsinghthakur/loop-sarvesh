//! Provider configuration and wire-format selection.

use std::collections::BTreeMap;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ApiFormat {
    OpenAi,
    Anthropic,
    Gemini,
}

impl ApiFormat {
    pub fn parse(value: &str) -> Self {
        match value.trim().to_ascii_lowercase().as_str() {
            "anthropic" => ApiFormat::Anthropic,
            "gemini" => ApiFormat::Gemini,
            _ => ApiFormat::OpenAi,
        }
    }

    pub fn as_str(&self) -> &'static str {
        match self {
            ApiFormat::OpenAi => "openai",
            ApiFormat::Anthropic => "anthropic",
            ApiFormat::Gemini => "gemini",
        }
    }
}

/// One provider row, ready to make requests.
#[derive(Debug, Clone)]
pub struct ProviderConfig {
    pub id: String,
    pub name: String,
    pub kind: String,
    pub base_url: String,
    pub api_format: ApiFormat,
    pub auth_method: String,
    pub auth_header: String,
    pub default_model: String,
    pub headers: BTreeMap<String, String>,
    pub timeout_s: u64,
    pub temperature: f32,
    pub max_tokens: u32,
    pub is_local: bool,
}

impl ProviderConfig {
    /// Minimal config, mostly for tests and for `--base-url` on the CLI.
    pub fn new(kind: &str, base_url: &str) -> Self {
        Self {
            id: String::new(),
            name: kind.to_string(),
            kind: kind.to_string(),
            base_url: base_url.trim_end_matches('/').to_string(),
            api_format: if kind == "anthropic" {
                ApiFormat::Anthropic
            } else if kind == "gemini" {
                ApiFormat::Gemini
            } else {
                ApiFormat::OpenAi
            },
            auth_method: if kind == "ollama" {
                "none".into()
            } else if kind == "anthropic" {
                "x-api-key".into()
            } else {
                "bearer".into()
            },
            auth_header: String::new(),
            default_model: String::new(),
            headers: BTreeMap::new(),
            timeout_s: 120,
            temperature: 0.7,
            max_tokens: 4096,
            is_local: false,
        }
    }

    pub fn model_or(&self, model: Option<&str>) -> String {
        model
            .map(str::trim)
            .filter(|m| !m.is_empty())
            .unwrap_or(&self.default_model)
            .to_string()
    }
}
