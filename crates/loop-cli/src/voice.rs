//! Voice helpers for the Rust CLI.
//!
//! These mirror the HTTP parts of `backend/voice/service.py`. Audio capture
//! for `/mic` is not ported yet.

use std::path::Path;

use crate::vault::Vault;
use base64::Engine as _;
use loop_core::LoopPaths;
use loop_storage::Store;
use serde_json::Value;

const GEMINI_BASE: &str = "https://generativelanguage.googleapis.com/v1beta";
const ELEVEN_BASE: &str = "https://api.elevenlabs.io/v1";

pub async fn transcribe_file(paths: &LoopPaths, audio_path: &Path) -> Result<String, String> {
    let bytes = std::fs::read(audio_path).map_err(|e| format!("Could not read audio file: {e}"))?;
    if bytes.is_empty() {
        return Err("Audio file is empty.".to_string());
    }
    if bytes.len() > 25 * 1024 * 1024 {
        return Err("Audio file is larger than 25 MB.".to_string());
    }

    let store = Store::open(&paths.database())
        .await
        .map_err(|e| format!("Could not open the database: {e}"))?;
    let cfg = voice_config(&store).await;
    let provider = cfg
        .get("provider")
        .and_then(Value::as_str)
        .unwrap_or("gemini")
        .to_string();
    let stt_model = cfg
        .get("stt_model")
        .and_then(Value::as_str)
        .unwrap_or(if provider == "gemini" {
            "gemini-2.5-flash"
        } else {
            "scribe_v1"
        })
        .to_string();
    let base_url = cfg
        .get("base_url")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();

    let vault = Vault::load(paths)
        .ok_or_else(|| "Voice API key is not set. Add it in the GUI Voice page.".to_string())?;
    let key = vault
        .get(&format!("voice:{provider}"))
        .ok_or_else(|| "Voice API key is not set. Add it in the GUI Voice page.".to_string())?;

    let filename = audio_path
        .file_name()
        .and_then(|name| name.to_str())
        .unwrap_or("audio.webm");
    let mime = mime_for(filename);

    match provider.as_str() {
        "gemini" => gemini_stt(&base_url, &stt_model, &key, &bytes, filename, mime).await,
        "elevenlabs" => eleven_stt(&stt_model, &key, &bytes, filename).await,
        other => Err(format!("Unsupported voice provider '{other}'.")),
    }
}

pub async fn outbound_call(
    paths: &LoopPaths,
    to_number: &str,
    first_message: &str,
) -> Result<String, String> {
    let store = Store::open(&paths.database())
        .await
        .map_err(|e| format!("Could not open the database: {e}"))?;
    let cfg = voice_config(&store).await;
    let agent_id = cfg.get("agent_id").and_then(Value::as_str).unwrap_or("");
    let phone_number_id = cfg
        .get("phone_number_id")
        .and_then(Value::as_str)
        .unwrap_or("");
    if agent_id.is_empty() || phone_number_id.is_empty() {
        return Err(
            "Set an ElevenLabs agent ID and a Twilio phone number ID in Voice settings first."
                .to_string(),
        );
    }

    let vault = Vault::load(paths)
        .ok_or_else(|| "Outbound calls need an ElevenLabs API key.".to_string())?;
    let key = vault
        .get("voice:elevenlabs")
        .ok_or_else(|| "Outbound calls need an ElevenLabs API key.".to_string())?;

    let body = serde_json::json!({
        "agent_id": agent_id,
        "agent_phone_number_id": phone_number_id,
        "to_number": to_number,
        "conversation_initiation_client_data": if first_message.is_empty() {
            serde_json::json!({})
        } else {
            serde_json::json!({"first_message": first_message})
        },
    });

    let client = reqwest::Client::new();
    let response = client
        .post(format!("{ELEVEN_BASE}/convai/twilio/outbound-call"))
        .header("xi-api-key", key)
        .json(&body)
        .send()
        .await
        .map_err(|e| format!("ElevenLabs unreachable ({e})."))?;
    if response.status().is_client_error() || response.status().is_server_error() {
        let status = response.status();
        let text = response.text().await.unwrap_or_default();
        return Err(format!(
            "ElevenLabs outbound call failed ({status}): {}",
            text.chars().take(300).collect::<String>()
        ));
    }
    Ok("Call started.".to_string())
}

async fn voice_config(store: &Store) -> Value {
    store
        .get_setting("voice_config")
        .await
        .ok()
        .flatten()
        .and_then(|raw| serde_json::from_str(&raw).ok())
        .unwrap_or_else(|| serde_json::json!({}))
}

async fn gemini_stt(
    base_url: &str,
    model: &str,
    key: &str,
    bytes: &[u8],
    _filename: &str,
    mime: &str,
) -> Result<String, String> {
    let base = if base_url.trim().is_empty() {
        GEMINI_BASE
    } else {
        base_url.trim().trim_end_matches('/')
    };
    let url = format!("{base}/models/{model}:generateContent");
    let body = serde_json::json!({
        "contents": [{
            "parts": [
                {"inline_data": {"mime_type": mime, "data": base64::engine::general_purpose::STANDARD.encode(bytes)}},
                {"text": "Transcribe this audio exactly. Reply with the transcript only, no commentary."}
            ]
        }]
    });
    let client = reqwest::Client::new();
    let response = client
        .post(url)
        .header("x-goog-api-key", key)
        .json(&body)
        .send()
        .await
        .map_err(|e| format!("Gemini unreachable ({e})."))?;
    if response.status().is_client_error() || response.status().is_server_error() {
        let status = response.status();
        let text = response.text().await.unwrap_or_default();
        return Err(format!(
            "Gemini STT failed ({status}): {}",
            text.chars().take(300).collect::<String>()
        ));
    }
    let payload: Value = response
        .json()
        .await
        .map_err(|e| format!("Bad Gemini response: {e}"))?;
    let mut text = String::new();
    for candidate in payload
        .get("candidates")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        for part in candidate
            .get("content")
            .and_then(|v| v.get("parts"))
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
        {
            if let Some(piece) = part.get("text").and_then(Value::as_str) {
                text.push_str(piece);
            }
        }
    }
    Ok(text.trim().to_string())
}

async fn eleven_stt(
    model: &str,
    key: &str,
    bytes: &[u8],
    filename: &str,
) -> Result<String, String> {
    let part = reqwest::multipart::Part::bytes(bytes.to_vec())
        .file_name(filename.to_string())
        .mime_str("application/octet-stream")
        .map_err(|e| e.to_string())?;
    let form = reqwest::multipart::Form::new()
        .text("model_id", model.to_string())
        .part("file", part);

    let client = reqwest::Client::new();
    let response = client
        .post(format!("{ELEVEN_BASE}/speech-to-text"))
        .header("xi-api-key", key)
        .multipart(form)
        .send()
        .await
        .map_err(|e| format!("ElevenLabs unreachable ({e})."))?;
    if response.status().is_client_error() || response.status().is_server_error() {
        let status = response.status();
        let text = response.text().await.unwrap_or_default();
        return Err(format!(
            "ElevenLabs STT failed ({status}): {}",
            text.chars().take(300).collect::<String>()
        ));
    }
    let payload: Value = response
        .json()
        .await
        .map_err(|e| format!("Bad ElevenLabs response: {e}"))?;
    Ok(payload
        .get("text")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_string())
}

fn mime_for(filename: &str) -> &'static str {
    let lower = filename.to_ascii_lowercase();
    if lower.ends_with(".wav") {
        "audio/wav"
    } else if lower.ends_with(".mp3") {
        "audio/mpeg"
    } else if lower.ends_with(".m4a") {
        "audio/mp4"
    } else if lower.ends_with(".ogg") || lower.ends_with(".oga") {
        "audio/ogg"
    } else if lower.ends_with(".flac") {
        "audio/flac"
    } else {
        "audio/webm"
    }
}
