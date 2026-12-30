//! Read the encrypted LOOP secret vault.
//!
//! The Python app stores the vault master key in the OS credential store and
//! encrypts every secret with Fernet in `secrets.enc`. This module reads that
//! same file so the Rust CLI can use saved API keys without asking the user
//! again.

use loop_core::LoopPaths;
use std::collections::HashMap;

use aes::cipher::BlockModeDecrypt;
use aes::Aes128;
use base64::engine::general_purpose::URL_SAFE;
use base64::Engine as _;
use cbc::cipher::KeyIvInit;
use cbc::Decryptor;
use hmac::{Hmac, KeyInit, Mac};
use sha2::Sha256;

#[derive(Debug, Clone)]
pub struct Vault {
    cache: HashMap<String, String>,
}

impl Vault {
    /// Load the vault from `paths`. Returns `None` when the master key or
    /// the vault file cannot be read or checked.
    pub fn load(paths: &LoopPaths) -> Option<Self> {
        let key_text = read_master_key(paths)?;
        let key_bytes = URL_SAFE.decode(key_text.trim()).ok()?;
        if key_bytes.len() != 32 {
            return None;
        }
        let signing = &key_bytes[..16];
        let encryption = &key_bytes[16..];

        let data = std::fs::read(paths.root.join("secrets.enc")).ok()?;
        let token = String::from_utf8(data).ok()?;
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
        Some(Self { cache })
    }

    pub fn get(&self, name: &str) -> Option<String> {
        self.cache.get(name).cloned()
    }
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

// The rest of the crate refers to LoopPaths; keep a small alias here so this
// module does not need to import the type at the top.
