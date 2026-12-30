//! Voice helpers for the Rust CLI.
//!
//! These mirror `backend/voice/service.py` and the microphone part of
//! `backend/voice/record.py`: `cpal` records mono 16-bit PCM as a 16 kHz WAV,
//! then the same OpenAI-style HTTP path transcribes a file or those bytes.

use std::path::Path;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use crate::vault::Vault;
use base64::Engine as _;
use loop_core::LoopPaths;
use loop_storage::Store;
use serde_json::Value;

const GEMINI_BASE: &str = "https://generativelanguage.googleapis.com/v1beta";
const ELEVEN_BASE: &str = "https://api.elevenlabs.io/v1";
const RECORD_RATE: u32 = 16_000;

/// Audio recorded from the default microphone, ready to transcribe.
pub struct RecordedAudio {
    pub wav: Vec<u8>,
    pub filename: String,
    pub duration: u32,
}

pub async fn transcribe_file(paths: &LoopPaths, audio_path: &Path) -> Result<String, String> {
    let bytes = std::fs::read(audio_path).map_err(|e| format!("Could not read audio file: {e}"))?;
    let filename = audio_path
        .file_name()
        .and_then(|name| name.to_str())
        .unwrap_or("audio.webm");
    transcribe_bytes(paths, &bytes, filename).await
}

pub async fn transcribe_bytes(
    paths: &LoopPaths,
    bytes: &[u8],
    filename: &str,
) -> Result<String, String> {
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

    let mime = mime_for(filename);

    match provider.as_str() {
        "gemini" => gemini_stt(&base_url, &stt_model, &key, bytes, filename, mime).await,
        "elevenlabs" => eleven_stt(&stt_model, &key, bytes, filename).await,
        other => Err(format!("Unsupported voice provider '{other}'.")),
    }
}

/// Record the default microphone for `seconds` seconds.
///
/// The duration is clamped to 0.5..=120 s like the Python recorder. The result
/// is always mono 16-bit PCM in a 16 kHz WAV file called `microphone.wav`.
pub fn record_microphone(seconds: f64) -> Result<RecordedAudio, String> {
    use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};

    let seconds = seconds.clamp(0.5, 120.0);
    let host = cpal::default_host();
    let device = host
        .default_input_device()
        .ok_or_else(|| "No microphone input device was found.".to_string())?;
    let supported = device
        .default_input_config()
        .map_err(|e| format!("The microphone is not available: {e}"))?;
    let format = supported.sample_format();
    let channels = supported.channels() as usize;
    let source_rate = supported.sample_rate();
    let config: cpal::StreamConfig = supported.config();

    let captured: Arc<Mutex<Vec<f32>>> = Arc::new(Mutex::new(Vec::new()));
    let failure: Arc<Mutex<Option<String>>> = Arc::new(Mutex::new(None));
    let stream = match format {
        cpal::SampleFormat::F32 => open_mic::<f32>(&device, &config, channels, &captured, &failure),
        cpal::SampleFormat::I16 => open_mic::<i16>(&device, &config, channels, &captured, &failure),
        cpal::SampleFormat::U16 => open_mic::<u16>(&device, &config, channels, &captured, &failure),
        cpal::SampleFormat::I32 => open_mic::<i32>(&device, &config, channels, &captured, &failure),
        cpal::SampleFormat::U32 => open_mic::<u32>(&device, &config, channels, &captured, &failure),
        cpal::SampleFormat::I8 => open_mic::<i8>(&device, &config, channels, &captured, &failure),
        cpal::SampleFormat::U8 => open_mic::<u8>(&device, &config, channels, &captured, &failure),
        cpal::SampleFormat::F64 => open_mic::<f64>(&device, &config, channels, &captured, &failure),
        cpal::SampleFormat::I64 => open_mic::<i64>(&device, &config, channels, &captured, &failure),
        cpal::SampleFormat::U64 => open_mic::<u64>(&device, &config, channels, &captured, &failure),
        other => return Err(format!("Unsupported microphone sample format: {other}")),
    }?;
    stream
        .play()
        .map_err(|e| format!("Could not start the microphone: {e}"))?;
    std::thread::sleep(Duration::from_secs_f64(seconds));
    drop(stream);

    if let Some(error) = failure.lock().ok().and_then(|mut slot| slot.take()) {
        return Err(format!("Microphone recording failed: {error}"));
    }
    let samples = captured.lock().map(|list| list.clone()).unwrap_or_default();
    let resampled = resample(&samples, source_rate, RECORD_RATE);
    let wav = encode_wav(&resampled, RECORD_RATE);
    Ok(RecordedAudio {
        wav,
        filename: "microphone.wav".to_string(),
        duration: seconds as u32,
    })
}

fn open_mic<T>(
    device: &cpal::Device,
    config: &cpal::StreamConfig,
    channels: usize,
    captured: &Arc<Mutex<Vec<f32>>>,
    failure: &Arc<Mutex<Option<String>>>,
) -> Result<cpal::Stream, String>
where
    T: cpal::SizedSample + Send + 'static,
    f32: cpal::FromSample<T>,
{
    use cpal::traits::DeviceTrait;
    use cpal::Sample as _;
    let sink = captured.clone();
    let fail = failure.clone();
    device
        .build_input_stream::<T, _, _>(
            *config,
            move |data, _info| {
                if let Ok(mut list) = sink.lock() {
                    for frame in data.chunks(channels.max(1)) {
                        let sum: f32 = frame.iter().map(|sample| f32::from_sample(*sample)).sum();
                        list.push(sum / frame.len().max(1) as f32);
                    }
                }
            },
            move |error| {
                if let Ok(mut slot) = fail.lock() {
                    *slot = Some(error.to_string());
                }
            },
            None,
        )
        .map_err(|e| format!("Could not open the microphone: {e}"))
}

/// Resample mono samples with linear interpolation.
fn resample(samples: &[f32], source_rate: u32, target_rate: u32) -> Vec<f32> {
    if samples.is_empty() || source_rate == 0 || source_rate == target_rate {
        return samples.to_vec();
    }
    let ratio = source_rate as f64 / target_rate as f64;
    let count = ((samples.len() as f64) / ratio).floor() as usize;
    let mut out = Vec::with_capacity(count);
    for i in 0..count {
        let pos = i as f64 * ratio;
        let left = pos.floor() as usize;
        let frac = (pos - left as f64) as f32;
        let a = samples[left.min(samples.len() - 1)];
        let b = samples[(left + 1).min(samples.len() - 1)];
        out.push(a + (b - a) * frac);
    }
    out
}

/// Write mono 16-bit PCM samples into a RIFF/WAVE file.
fn encode_wav(samples: &[f32], sample_rate: u32) -> Vec<u8> {
    let data_len = (samples.len() * 2) as u32;
    let mut out = Vec::with_capacity(44 + data_len as usize);
    out.extend_from_slice(b"RIFF");
    out.extend_from_slice(&(36 + data_len).to_le_bytes());
    out.extend_from_slice(b"WAVE");
    out.extend_from_slice(b"fmt ");
    out.extend_from_slice(&16u32.to_le_bytes());
    out.extend_from_slice(&1u16.to_le_bytes()); // PCM
    out.extend_from_slice(&1u16.to_le_bytes()); // mono
    out.extend_from_slice(&sample_rate.to_le_bytes());
    out.extend_from_slice(&(sample_rate * 2).to_le_bytes());
    out.extend_from_slice(&2u16.to_le_bytes());
    out.extend_from_slice(&16u16.to_le_bytes());
    out.extend_from_slice(b"data");
    out.extend_from_slice(&data_len.to_le_bytes());
    for sample in samples {
        let value = (sample.clamp(-1.0, 1.0) * i16::MAX as f32) as i16;
        out.extend_from_slice(&value.to_le_bytes());
    }
    out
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
