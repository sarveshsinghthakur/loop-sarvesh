//! Image generation for the Rust CLI.
//!
//! Mirrors `backend/images/service.py`: the provider config lives in the
//! `image_config` setting, the API key lives in the encrypted vault under
//! `image:<provider>`, and every call is saved under `<data>/images` and
//! recorded in `image_generations`.

use std::time::Duration;

use crate::vault::Vault;
use base64::Engine as _;
use loop_core::LoopPaths;
use loop_storage::Store;
use serde_json::Value;

const GEMINI_BASE: &str = "https://generativelanguage.googleapis.com/v1beta";
const OPENAI_BASE: &str = "https://api.openai.com/v1";
const STABILITY_BASE: &str = "https://api.stability.ai";

/// One saved image from a generation call.
#[derive(Debug, Clone)]
pub struct GeneratedImage {
    pub file: String,
}

/// Split `/image <prompt> [--ratio 16:9]` into the prompt and ratio.
pub fn parse_prompt(raw: &str) -> (String, Option<String>) {
    let mut tokens: Vec<&str> = raw.split_whitespace().collect();
    let mut ratio = None;
    if let Some(idx) = tokens.iter().position(|token| *token == "--ratio") {
        if idx + 1 < tokens.len() {
            ratio = Some(tokens[idx + 1].to_string());
        }
        let tail: Vec<&str> = tokens[idx + 2..].to_vec();
        tokens.truncate(idx);
        tokens.extend(tail);
    }
    (tokens.join(" "), ratio)
}

pub fn size_for_ratio(ratio: &str) -> &'static str {
    match ratio {
        "16:9" => "1792x1024",
        "9:16" => "1024x1792",
        "4:3" => "1024x768",
        "3:4" => "768x1024",
        "3:2" => "1536x1024",
        "2:3" => "1024x1536",
        _ => "1024x1024",
    }
}

fn ext_for_mime(mime: &str) -> &'static str {
    let lower = mime.to_ascii_lowercase();
    if lower.contains("jpeg") || lower.contains("jpg") {
        "jpg"
    } else if lower.contains("webp") {
        "webp"
    } else {
        "png"
    }
}

/// Read the API key for one image provider from the encrypted vault.
pub fn key_for(paths: &LoopPaths, provider: &str) -> Option<String> {
    Vault::load(paths)
        .and_then(|vault| vault.get(&format!("image:{provider}")))
        .filter(|key| !key.trim().is_empty())
}

fn config_text(cfg: &Value, key: &str, default: &str) -> String {
    match cfg.get(key).and_then(Value::as_str) {
        Some(value) if !value.trim().is_empty() => value.to_string(),
        _ => default.to_string(),
    }
}

async fn image_config(store: &Store) -> Value {
    store
        .get_setting("image_config")
        .await
        .ok()
        .flatten()
        .and_then(|raw| serde_json::from_str(&raw).ok())
        .unwrap_or_else(|| serde_json::json!({}))
}

/// Generate images for a prompt with the configured provider.
///
/// A provider failure is recorded as an `error` row and returned as an error
/// string; nothing is faked.
pub async fn generate(
    store: &Store,
    paths: &LoopPaths,
    prompt: &str,
    ratio: Option<&str>,
) -> Result<Vec<GeneratedImage>, String> {
    let prompt = prompt.trim();
    if prompt.is_empty() {
        return Err("Prompt is empty".to_string());
    }
    let cfg = image_config(store).await;
    let provider = config_text(&cfg, "provider", "gemini").to_ascii_lowercase();
    let default_model = match provider.as_str() {
        "gemini" => "gemini-2.5-flash-image",
        "openai" => "gpt-image-1",
        "stability" => "core",
        "generic" => "custom",
        _ => "",
    };
    if default_model.is_empty() {
        return Err(format!("Unknown image provider: {provider}"));
    }
    let model = match cfg.get("model").and_then(Value::as_str) {
        Some(value) if !value.trim().is_empty() => value.trim().to_string(),
        _ => default_model.to_string(),
    };
    let ratio = ratio
        .map(str::to_string)
        .or_else(|| {
            cfg.get("default_ratio")
                .and_then(Value::as_str)
                .filter(|value| !value.trim().is_empty())
                .map(str::to_string)
        })
        .unwrap_or_else(|| "1:1".to_string());
    let size = {
        let mapped = size_for_ratio(&ratio);
        if mapped == "1024x1024" && ratio != "1:1" {
            config_text(&cfg, "default_size", "1024x1024")
        } else {
            mapped.to_string()
        }
    };
    let Some(key) = key_for(paths, &provider) else {
        return Err(format!(
            "Image provider '{provider}' has no API key. Add one in Image settings."
        ));
    };

    let result = match provider.as_str() {
        "gemini" => gemini(&cfg, &key, &model, prompt, &ratio).await,
        "stability" => stability(&cfg, &key, &model, prompt, &ratio).await,
        _ => openai_like(&cfg, &key, &provider, &model, prompt, &size).await,
    };
    let images = match result {
        Ok(images) => images,
        Err(error) => {
            let safe = loop_providers::redact(&error, &key);
            record(
                &provider,
                &model,
                &size,
                &ratio,
                prompt,
                "",
                "image/png",
                "error",
                &safe,
            )
            .await;
            return Err(safe);
        }
    };

    let mut saved = Vec::new();
    for (data, mime) in images {
        let ext = ext_for_mime(&mime);
        let stamp = chrono::Utc::now().timestamp();
        let hex = uuid::Uuid::new_v4().simple().to_string();
        let name = format!("img-{stamp}-{}.{ext}", &hex[..8]);
        save(paths, &name, &data)?;
        record(
            &provider, &model, &size, &ratio, prompt, &name, &mime, "done", "",
        )
        .await;
        saved.push(GeneratedImage { file: name });
    }
    Ok(saved)
}

fn save(paths: &LoopPaths, name: &str, data: &[u8]) -> Result<(), String> {
    let folder = paths.root.join("images");
    std::fs::create_dir_all(&folder)
        .map_err(|e| format!("Could not create the images folder: {e}"))?;
    std::fs::write(folder.join(name), data).map_err(|e| format!("Could not save image: {e}"))?;
    Ok(())
}

#[allow(clippy::too_many_arguments)]
async fn record(
    provider: &str,
    model: &str,
    size: &str,
    ratio: &str,
    prompt: &str,
    image_path: &str,
    mime: &str,
    status: &str,
    error: &str,
) {
    let id = uuid::Uuid::new_v4().simple().to_string();
    if let Some(store) = crate::write_db().await {
        let sql = format!(
            "insert into image_generations (id, prompt, provider, model, size, aspect_ratio, status, error, image_path, mime, params, created_at) values ({}, {}, {}, {}, {}, {}, {}, {}, {}, {}, '{{\"reference\":false}}', {})",
            crate::sql_text(&id),
            crate::sql_text(prompt),
            crate::sql_text(provider),
            crate::sql_text(model),
            crate::sql_text(size),
            crate::sql_text(ratio),
            crate::sql_text(status),
            crate::sql_text(error),
            crate::sql_text(image_path),
            crate::sql_text(mime),
            crate::sql_text(&crate::db_now()),
        );
        let _ = store.execute(&sql).await;
    }
}

fn base64_bytes(data: &str) -> Result<Vec<u8>, String> {
    base64::engine::general_purpose::STANDARD
        .decode(data)
        .map_err(|e| format!("The provider returned invalid base64 image data: {e}"))
}

fn api_error(label: &str, status: reqwest::StatusCode, text: &str, key: &str) -> String {
    let short: String = text.chars().take(300).collect();
    format!(
        "{label} image request failed ({status}): {}",
        loop_providers::redact(&short, key)
    )
}

pub fn gemini_images(payload: &Value) -> Vec<(String, String)> {
    let mut out = Vec::new();
    for candidate in payload
        .get("candidates")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        for part in candidate
            .get("content")
            .and_then(|content| content.get("parts"))
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
        {
            let Some(inline) = part.get("inlineData").or_else(|| part.get("inline_data")) else {
                continue;
            };
            let Some(data) = inline.get("data").and_then(Value::as_str) else {
                continue;
            };
            if data.is_empty() {
                continue;
            }
            let mime = inline
                .get("mimeType")
                .or_else(|| inline.get("mime_type"))
                .and_then(Value::as_str)
                .unwrap_or("image/png")
                .to_string();
            out.push((data.to_string(), mime));
        }
    }
    out
}

pub fn imagen_images(payload: &Value) -> Vec<(String, String)> {
    let mut out = Vec::new();
    for item in payload
        .get("predictions")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        let data = item
            .get("bytesBase64Encoded")
            .or_else(|| item.get("bytes_base64_encoded"))
            .and_then(Value::as_str);
        if let Some(data) = data.filter(|data| !data.is_empty()) {
            let mime = item
                .get("mimeType")
                .and_then(Value::as_str)
                .unwrap_or("image/png")
                .to_string();
            out.push((data.to_string(), mime));
        }
    }
    out
}

pub fn gemini_text(payload: &Value) -> String {
    let mut text = String::new();
    for candidate in payload
        .get("candidates")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        for part in candidate
            .get("content")
            .and_then(|content| content.get("parts"))
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
        {
            if let Some(piece) = part.get("text").and_then(Value::as_str) {
                text.push_str(piece);
            }
        }
    }
    text
}

async fn gemini(
    cfg: &Value,
    key: &str,
    model: &str,
    prompt: &str,
    ratio: &str,
) -> Result<Vec<(Vec<u8>, String)>, String> {
    let base_url = cfg.get("base_url").and_then(Value::as_str).unwrap_or("");
    let base = if base_url.trim().is_empty() {
        GEMINI_BASE
    } else {
        base_url.trim().trim_end_matches('/')
    };
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(240))
        .build()
        .map_err(|e| format!("Could not start the HTTP client: {e}"))?;
    let (url, body) = if model.starts_with("imagen") {
        (
            format!("{base}/models/{model}:predict"),
            serde_json::json!({
                "instances": [{"prompt": prompt}],
                "parameters": {"sampleCount": 1, "aspectRatio": ratio},
            }),
        )
    } else {
        (
            format!("{base}/models/{model}:generateContent"),
            serde_json::json!({
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]},
            }),
        )
    };
    let response = client
        .post(&url)
        .header("x-goog-api-key", key)
        .json(&body)
        .send()
        .await
        .map_err(|e| {
            format!(
                "Gemini image API unreachable ({}). Check your internet connection.",
                loop_providers::redact(&e.to_string(), key)
            )
        })?;
    let status = response.status();
    if status.is_client_error() || status.is_server_error() {
        let text = response.text().await.unwrap_or_default();
        return Err(api_error("Gemini", status, &text, key));
    }
    let payload: Value = response
        .json()
        .await
        .map_err(|e| format!("Gemini image response was not JSON: {e}"))?;
    let raw = if model.starts_with("imagen") {
        imagen_images(&payload)
    } else {
        gemini_images(&payload)
    };
    let mut out = Vec::new();
    for (data, mime) in raw {
        out.push((base64_bytes(&data)?, mime));
    }
    if out.is_empty() {
        let text = gemini_text(&payload);
        let short: String = text.chars().take(300).collect();
        return Err(format!("Gemini returned no image. {short}")
            .trim()
            .to_string());
    }
    Ok(out)
}

async fn openai_like(
    cfg: &Value,
    key: &str,
    provider: &str,
    model: &str,
    prompt: &str,
    size: &str,
) -> Result<Vec<(Vec<u8>, String)>, String> {
    let base_url = cfg.get("base_url").and_then(Value::as_str).unwrap_or("");
    let base = if provider == "openai" {
        OPENAI_BASE
    } else {
        base_url.trim()
    };
    if base.is_empty() {
        return Err("Custom image API has no base URL. Set one in Image settings.".to_string());
    }
    let base = base.trim_end_matches('/');
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(180))
        .build()
        .map_err(|e| format!("Could not start the HTTP client: {e}"))?;
    let body = serde_json::json!({
        "prompt": prompt,
        "model": model,
        "n": 1,
        "size": size,
        "response_format": "b64_json",
    });
    let response = client
        .post(format!("{base}/images/generations"))
        .header("Authorization", format!("Bearer {key}"))
        .json(&body)
        .send()
        .await
        .map_err(|e| {
            format!(
                "{provider} image API unreachable ({}). Check your internet connection.",
                loop_providers::redact(&e.to_string(), key)
            )
        })?;
    let status = response.status();
    if status.is_client_error() || status.is_server_error() {
        let text = response.text().await.unwrap_or_default();
        return Err(api_error(provider, status, &text, key));
    }
    let payload: Value = response
        .json()
        .await
        .map_err(|e| format!("{provider} image response was not JSON: {e}"))?;
    let mut out = Vec::new();
    for item in payload
        .get("data")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        if let Some(data) = item.get("b64_json").and_then(Value::as_str) {
            if !data.is_empty() {
                out.push((base64_bytes(data)?, "image/png".to_string()));
            }
        } else if let Some(url) = item.get("url").and_then(Value::as_str) {
            let download = client
                .get(url)
                .timeout(Duration::from_secs(120))
                .send()
                .await
                .map_err(|e| {
                    format!(
                        "Could not download the generated image: {}",
                        loop_providers::redact(&e.to_string(), key)
                    )
                })?;
            let status = download.status();
            if status.is_client_error() || status.is_server_error() {
                return Err(format!("Image download failed ({status})."));
            }
            let mime = download
                .headers()
                .get(reqwest::header::CONTENT_TYPE)
                .and_then(|value| value.to_str().ok())
                .unwrap_or("image/png")
                .to_string();
            let bytes = download
                .bytes()
                .await
                .map_err(|e| format!("Could not read the generated image: {e}"))?;
            if !bytes.is_empty() {
                out.push((bytes.to_vec(), mime));
            }
        }
    }
    if out.is_empty() {
        return Err("The image provider returned no image data".to_string());
    }
    Ok(out)
}

async fn stability(
    cfg: &Value,
    key: &str,
    model: &str,
    prompt: &str,
    ratio: &str,
) -> Result<Vec<(Vec<u8>, String)>, String> {
    let base_url = cfg.get("base_url").and_then(Value::as_str).unwrap_or("");
    let base = if base_url.trim().is_empty() {
        STABILITY_BASE
    } else {
        base_url.trim().trim_end_matches('/')
    };
    let endpoint = if model.starts_with("sd3") {
        "sd3"
    } else {
        "core"
    };
    let client = reqwest::Client::builder()
        .timeout(Duration::from_secs(180))
        .build()
        .map_err(|e| format!("Could not start the HTTP client: {e}"))?;
    let mut form = vec![
        ("prompt", prompt.to_string()),
        ("aspect_ratio", ratio.to_string()),
        ("output_format", "png".to_string()),
    ];
    if model.starts_with("sd3") {
        form.push(("model", model.to_string()));
    }
    let response = client
        .post(format!("{base}/v2beta/stable-image/generate/{endpoint}"))
        .header("Authorization", format!("Bearer {key}"))
        .header("Accept", "image/*")
        .form(&form)
        .send()
        .await
        .map_err(|e| {
            format!(
                "Stability image API unreachable ({}). Check your internet connection.",
                loop_providers::redact(&e.to_string(), key)
            )
        })?;
    let status = response.status();
    if status.is_client_error() || status.is_server_error() {
        let text = response.text().await.unwrap_or_default();
        return Err(api_error("Stability", status, &text, key));
    }
    let bytes = response
        .bytes()
        .await
        .map_err(|e| format!("Stability image response failed: {e}"))?;
    if bytes.is_empty() {
        return Err("Stability returned no image data".to_string());
    }
    Ok(vec![(bytes.to_vec(), "image/png".to_string())])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_prompt_reads_ratio_flag() {
        let (prompt, ratio) = parse_prompt("a red fox --ratio 16:9");
        assert_eq!(prompt, "a red fox");
        assert_eq!(ratio.as_deref(), Some("16:9"));
        let (prompt, ratio) = parse_prompt("just a prompt");
        assert_eq!(prompt, "just a prompt");
        assert!(ratio.is_none());
    }

    #[test]
    fn size_and_extension_defaults_match_python() {
        assert_eq!(size_for_ratio("1:1"), "1024x1024");
        assert_eq!(size_for_ratio("16:9"), "1792x1024");
        assert_eq!(size_for_ratio("9:16"), "1024x1792");
        assert_eq!(ext_for_mime("image/jpeg"), "jpg");
        assert_eq!(ext_for_mime("image/webp"), "webp");
        assert_eq!(ext_for_mime("image/png"), "png");
    }

    #[test]
    fn payload_parsers_read_image_bytes() {
        let data = base64::engine::general_purpose::STANDARD.encode(b"img");
        let gemini = serde_json::json!({
            "candidates": [{"content": {"parts": [
                {"text": "here"},
                {"inlineData": {"mimeType": "image/png", "data": data}},
            ]}}]
        });
        let found = gemini_images(&gemini);
        assert_eq!(found.len(), 1);
        assert_eq!(found[0].1, "image/png");
        assert_eq!(base64_bytes(&found[0].0).unwrap(), b"img");

        let imagen = serde_json::json!({
            "predictions": [{"bytesBase64Encoded": data}]
        });
        let found = imagen_images(&imagen);
        assert_eq!(found.len(), 1);
        assert_eq!(found[0].1, "image/png");

        let text = serde_json::json!({
            "candidates": [{"content": {"parts": [{"text": "blocked"}]}}]
        });
        assert!(gemini_images(&text).is_empty());
        assert_eq!(gemini_text(&text), "blocked");
    }
}
