//! Read the encrypted LOOP secret vault.
//!
//! The Python app stores the vault master key in the OS credential store and
//! encrypts every secret with Fernet in `secrets.enc`. This module reads that
//! same file so the Rust CLI can use saved API keys without asking the user
//! again.

use loop_core::LoopPaths;
use std::collections::HashMap;

use aes::cipher::BlockModeDecrypt;
use aes::cipher::BlockModeEncrypt;
use aes::Aes128;
use base64::engine::general_purpose::URL_SAFE;
use base64::Engine as _;
use cbc::cipher::KeyIvInit;
use cbc::{Decryptor, Encryptor};
use hmac::{Hmac, KeyInit, Mac};
use sha2::Sha256;

#[derive(Debug, Clone)]
pub struct Vault {
    cache: HashMap<String, String>,
    paths: LoopPaths,
}

impl Vault {
    /// Load the vault from `paths`. Returns `None` when the master key or
    /// the vault file cannot be read or checked.
    pub fn load(paths: &LoopPaths) -> Option<Self> {
        let key_text = read_master_key(paths)?;
        let key_bytes = decode_key(&key_text)?;
        let data = std::fs::read(paths.root.join("secrets.enc")).ok()?;
        let token = String::from_utf8(data).ok()?;
        let cache = decode_entries(&key_bytes, token.trim())?;
        Some(Self {
            cache,
            paths: paths.clone(),
        })
    }

    pub fn get(&self, name: &str) -> Option<String> {
        self.cache.get(name).cloned()
    }

    /// Save or replace one secret in the vault this value was loaded from.
    pub fn save(&self, name: &str, value: &str) -> Result<(), String> {
        Self::set(&self.paths, name, value)
    }

    /// Save or replace one secret in the vault file (the same Fernet file
    /// the Python app reads). Returns an error when no master key exists.
    pub fn set(paths: &LoopPaths, name: &str, value: &str) -> Result<(), String> {
        let key_text = read_master_key(paths).ok_or_else(|| {
            "No vault master key found. Open the Python app once to create it.".to_string()
        })?;
        let key_bytes = decode_key(&key_text)
            .ok_or_else(|| "The vault master key is not valid.".to_string())?;
        let mut cache = read_entries(paths, &key_bytes)?;
        cache.insert(name.to_string(), value.to_string());
        write_entries(paths, &key_bytes, &cache)
    }

    /// Delete one secret. Returns true when the secret was present.
    pub fn delete(paths: &LoopPaths, name: &str) -> Result<bool, String> {
        let key_text = read_master_key(paths).ok_or_else(|| {
            "No vault master key found. Open the Python app once to create it.".to_string()
        })?;
        let key_bytes = decode_key(&key_text)
            .ok_or_else(|| "The vault master key is not valid.".to_string())?;
        let mut cache = read_entries(paths, &key_bytes)?;
        let existed = cache.remove(name).is_some();
        if existed {
            write_entries(paths, &key_bytes, &cache)?;
        }
        Ok(existed)
    }
}

fn decode_key(key_text: &str) -> Option<Vec<u8>> {
    let key_bytes = URL_SAFE.decode(key_text.trim()).ok()?;
    if key_bytes.len() != 32 {
        return None;
    }
    Some(key_bytes)
}

fn decode_entries(key_bytes: &[u8], token: &str) -> Option<HashMap<String, String>> {
    let signing = &key_bytes[..16];
    let encryption = &key_bytes[16..];
    let raw = URL_SAFE.decode(token.trim()).ok()?;
    if raw.len() < 1 + 8 + 16 + 32 {
        return None;
    }
    let hmac_start = raw.len() - 32;
    let message = &raw[..hmac_start];
    let mac_bytes = &raw[hmac_start..];

    let mut mac = Hmac::<Sha256>::new_from_slice(signing).ok()?;
    mac.update(message);
    mac.verify_slice(mac_bytes).ok()?;

    // version(1) + timestamp(8) + iv(16) + ciphertext
    if message.len() < 25 {
        return None;
    }
    let iv = &message[9..25];
    let ciphertext = &message[25..];

    let decryptor = Decryptor::<Aes128>::new_from_slices(encryption, iv).ok()?;
    let mut buffer = ciphertext.to_vec();
    let plaintext = decryptor
        .decrypt_padded::<cbc::cipher::block_padding::Pkcs7>(&mut buffer)
        .ok()?
        .to_vec();
    let json: serde_json::Value = serde_json::from_slice(&plaintext).ok()?;
    let mut cache = HashMap::new();
    if let Some(object) = json.as_object() {
        for (name, value) in object {
            if let Some(text) = value.as_str() {
                cache.insert(name.clone(), text.to_string());
            }
        }
    }
    Some(cache)
}

fn read_entries(paths: &LoopPaths, key_bytes: &[u8]) -> Result<HashMap<String, String>, String> {
    let file = paths.root.join("secrets.enc");
    if !file.exists() {
        return Ok(HashMap::new());
    }
    let data = std::fs::read(&file).map_err(|e| format!("Could not read the vault: {e}"))?;
    let token =
        String::from_utf8(data).map_err(|_| "The secret vault is not valid text.".to_string())?;
    decode_entries(key_bytes, token.trim())
        .ok_or_else(|| "The secret vault could not be decrypted (key mismatch?).".to_string())
}

fn write_entries(
    paths: &LoopPaths,
    key_bytes: &[u8],
    cache: &HashMap<String, String>,
) -> Result<(), String> {
    let signing = &key_bytes[..16];
    let encryption = &key_bytes[16..];
    let json = serde_json::to_string(cache).map_err(|e| e.to_string())?;
    let iv = *uuid::Uuid::new_v4().as_bytes();
    let encryptor = Encryptor::<Aes128>::new_from_slices(encryption, &iv)
        .map_err(|e| format!("Could not encrypt the vault: {e}"))?;
    let mut buffer = vec![0u8; json.len() + 16];
    buffer[..json.len()].copy_from_slice(json.as_bytes());
    let ciphertext = encryptor
        .encrypt_padded::<cbc::cipher::block_padding::Pkcs7>(&mut buffer, json.len())
        .map_err(|e| format!("Could not encrypt the vault: {e}"))?
        .to_vec();
    let timestamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let mut message = Vec::with_capacity(25 + ciphertext.len());
    message.push(0x80);
    message.extend_from_slice(&timestamp.to_be_bytes());
    message.extend_from_slice(&iv);
    message.extend_from_slice(&ciphertext);
    let mut mac = Hmac::<Sha256>::new_from_slice(signing).map_err(|e| e.to_string())?;
    mac.update(&message);
    message.extend_from_slice(&mac.finalize().into_bytes());
    let token = URL_SAFE.encode(&message);
    std::fs::create_dir_all(&paths.root).map_err(|e| format!("Could not write the vault: {e}"))?;
    let target = paths.root.join("secrets.enc");
    let temp = paths.root.join("secrets.tmp");
    std::fs::write(&temp, token.as_bytes())
        .map_err(|e| format!("Could not write the vault: {e}"))?;
    std::fs::rename(&temp, &target).map_err(|e| format!("Could not write the vault: {e}"))?;
    Ok(())
}

fn read_master_key(paths: &LoopPaths) -> Option<String> {
    #[cfg(windows)]
    {
        use windows::core::PCWSTR;
        use windows::Win32::Security::Credentials::{
            CredFree, CredReadW, CREDENTIALW, CRED_TYPE_GENERIC,
        };

        let target: Vec<u16> = "LOOP-vault\0".encode_utf16().collect();
        let mut credential: *mut CREDENTIALW = std::ptr::null_mut();
        unsafe {
            if CredReadW(
                PCWSTR(target.as_ptr()),
                CRED_TYPE_GENERIC,
                None,
                &mut credential,
            )
            .is_ok()
                && !credential.is_null()
            {
                let record = &*credential;
                let bytes = std::slice::from_raw_parts(
                    record.CredentialBlob,
                    record.CredentialBlobSize as usize,
                );
                let value = decode_credential_blob(bytes);
                CredFree(credential as *const core::ffi::c_void);
                if let Some(value) = value {
                    return Some(value);
                }
            }
        }
    }

    let key_file = paths.root.join(".vault_key");
    if key_file.exists() {
        if let Ok(text) = std::fs::read_to_string(&key_file) {
            let text = text.trim().to_string();
            if !text.is_empty() {
                return Some(text);
            }
        }
        if let Ok(bytes) = std::fs::read(&key_file) {
            if let Ok(text) = String::from_utf8(bytes) {
                let text = text.trim().to_string();
                if !text.is_empty() {
                    return Some(text);
                }
            }
        }
    }
    None
}

fn decode_credential_blob(bytes: &[u8]) -> Option<String> {
    if bytes.is_empty() {
        return None;
    }
    if bytes.len() % 2 == 0 {
        let (chunks, _) = bytes.as_chunks::<2>();
        let utf16: Vec<u16> = chunks
            .iter()
            .map(|chunk| u16::from_le_bytes(*chunk))
            .collect();
        if let Ok(text) = String::from_utf16(&utf16) {
            let text = text.trim_matches('\0').trim().to_string();
            if !text.is_empty() {
                return Some(text);
            }
        }
    }
    String::from_utf8(bytes.to_vec())
        .ok()
        .map(|text| text.trim_matches('\0').trim().to_string())
        .filter(|text| !text.is_empty())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn encrypts_and_decrypts_entries() {
        let dir = std::env::temp_dir().join(format!("loop-vault-{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&dir).unwrap();
        let paths = LoopPaths::at(&dir);
        let key = [7u8; 32];
        let mut cache = HashMap::new();
        cache.insert("github:abc:secret".to_string(), "ghp_test".to_string());
        cache.insert("provider:one".to_string(), "sk-test".to_string());
        super::write_entries(&paths, &key, &cache).unwrap();
        let read = super::read_entries(&paths, &key).unwrap();
        assert_eq!(read, cache);
        // A different key must not decrypt it.
        assert!(super::read_entries(&paths, &[9u8; 32]).is_err());
        let _ = std::fs::remove_dir_all(&dir);
    }
}

// The rest of the crate refers to LoopPaths; keep a small alias here so this
// module does not need to import the type at the top.
