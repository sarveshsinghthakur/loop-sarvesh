//! Download a file from a URL into quarantine, with checks on every hop.
//!
//! Rules: only http and https, no local or private address, no more than
//! `max_redirects` hops, a size limit, and a new file name. The bytes land in
//! a quarantine folder with a random name, and are hashed as they arrive.

pub mod policy;

pub use policy::{check_destination, is_blocked_ip, parse, safe_filename, NetworkPolicy, UrlError};

use futures_util::StreamExt;
use sha2::{Digest, Sha256};
use std::io::ErrorKind;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

#[derive(Debug, thiserror::Error)]
pub enum DownloadError {
    #[error("{0}")]
    Url(#[from] UrlError),
    #[error("the server answered {0}")]
    Http(u16),
    #[error("network error: {0}")]
    Network(String),
    #[error("the file is larger than the limit of {0} bytes")]
    TooLarge(u64),
    #[error("the download was cancelled")]
    Cancelled,
    #[error("too many redirects")]
    RedirectLimit,
    #[error("the redirect has no usable target")]
    BadRedirect,
    #[error("disk error: {0}")]
    Io(String),
}

impl From<std::io::Error> for DownloadError {
    fn from(e: std::io::Error) -> Self {
        DownloadError::Io(e.to_string())
    }
}

#[derive(Debug, Clone)]
pub struct Download {
    /// The URL the user gave.
    pub source_url: String,
    /// The last URL after redirects.
    pub final_url: String,
    /// The file on disk, inside the quarantine folder.
    pub path: PathBuf,
    /// A safe name to show the user.
    pub file_name: String,
    pub size: u64,
    pub sha256: String,
    pub content_type: Option<String>,
}

impl Download {
    /// A copy with the user's name, placed in the output folder.
    pub fn copy_to(&self, dir: &Path, name: &str) -> Result<PathBuf, DownloadError> {
        std::fs::create_dir_all(dir)?;
        let target = dir.join(policy::safe_filename(name));
        std::fs::copy(&self.path, &target)?;
        Ok(target)
    }
}

pub struct Downloader {
    policy: NetworkPolicy,
    http: reqwest::Client,
}

impl Downloader {
    pub fn new(policy: NetworkPolicy) -> Result<Self, DownloadError> {
        let http = reqwest::Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(policy.timeout_s.clamp(5, 3600)))
            // No cookies and no proxy: the request goes where the policy says.
            .user_agent(format!("LOOP/{}", env!("CARGO_PKG_VERSION")))
            .build()
            .map_err(|e| DownloadError::Network(e.to_string()))?;
        Ok(Self { policy, http })
    }

    pub fn policy(&self) -> &NetworkPolicy {
        &self.policy
    }

    /// Fetch a URL and write it into `dir`. `cancel` stops the transfer.
    pub async fn fetch(
        &self,
        raw_url: &str,
        dir: &Path,
        cancel: &AtomicBool,
    ) -> Result<Download, DownloadError> {
        let mut url = parse(raw_url)?;
        check_destination(&url, &self.policy).await?;
        let source_url = url.to_string();
        let mut hops = 0;

        let response = loop {
            if cancel.load(Ordering::SeqCst) {
                return Err(DownloadError::Cancelled);
            }
            let response = self
                .http
                .get(url.clone())
                .send()
                .await
                .map_err(|e| DownloadError::Network(short(&e.to_string())))?;
            let status = response.status();
            if status.is_redirection() {
                hops += 1;
                if hops > self.policy.max_redirects {
                    return Err(DownloadError::RedirectLimit);
                }
                let location = response
                    .headers()
                    .get(reqwest::header::LOCATION)
                    .and_then(|v| v.to_str().ok())
                    .ok_or(DownloadError::BadRedirect)?;
                let next = url.join(location).map_err(|_| DownloadError::BadRedirect)?;
                // A redirect is a new destination, so check it as a new URL.
                url = parse(next.as_str())?;
                check_destination(&url, &self.policy).await?;
                continue;
            }
            if !status.is_success() {
                return Err(DownloadError::Http(status.as_u16()));
            }
            break response;
        };

        if let Some(length) = response.content_length() {
            if length > self.policy.max_bytes {
                return Err(DownloadError::TooLarge(self.policy.max_bytes));
            }
        }

        let content_type = response
            .headers()
            .get(reqwest::header::CONTENT_TYPE)
            .and_then(|v| v.to_str().ok())
            .map(str::to_string);
        let file_name = policy::name_from_disposition(
            response
                .headers()
                .get(reqwest::header::CONTENT_DISPOSITION)
                .and_then(|v| v.to_str().ok()),
        )
        .unwrap_or_else(|| {
            // A link to a folder has no file name. `index.html` is the usual
            // answer; the real type is still checked from the bytes.
            let last = url
                .path_segments()
                .and_then(|mut s| s.next_back())
                .filter(|s| !s.is_empty())
                .unwrap_or("index.html");
            policy::safe_filename(last)
        });

        tokio::fs::create_dir_all(dir).await?;
        let stem = uuid::Uuid::new_v4().simple().to_string();
        let path = dir.join(format!("{stem}.part"));
        let mut file = tokio::fs::File::create(&path).await?;

        let mut hasher = Sha256::new();
        let mut size: u64 = 0;
        let mut body = response.bytes_stream();
        let mut too_large = false;
        while let Some(chunk) = body.next().await {
            if cancel.load(Ordering::SeqCst) {
                drop(file);
                let _ = tokio::fs::remove_file(&path).await;
                return Err(DownloadError::Cancelled);
            }
            let chunk = chunk.map_err(|e| DownloadError::Network(short(&e.to_string())))?;
            size += chunk.len() as u64;
            if size > self.policy.max_bytes {
                too_large = true;
                break;
            }
            hasher.update(&chunk);
            if let Err(e) = tokio::io::AsyncWriteExt::write_all(&mut file, &chunk).await {
                drop(file);
                let _ = tokio::fs::remove_file(&path).await;
                return Err(DownloadError::from(e));
            }
        }
        drop(file);
        if too_large {
            let _ = tokio::fs::remove_file(&path).await;
            return Err(DownloadError::TooLarge(self.policy.max_bytes));
        }

        // The quarantine name keeps the extension, never the server's path.
        let mut final_path = path.with_extension("");
        let extension = Path::new(&file_name)
            .extension()
            .and_then(|e| e.to_str())
            .unwrap_or("");
        final_path.set_extension(if extension.is_empty() {
            "bin".to_string()
        } else {
            policy::safe_filename(extension)
        });
        tokio::fs::rename(&path, &final_path)
            .await
            .map_err(|e| match e.kind() {
                ErrorKind::AlreadyExists => DownloadError::Io("name clash".into()),
                _ => DownloadError::Io(e.to_string()),
            })?;

        Ok(Download {
            source_url,
            final_url: url.to_string(),
            path: final_path,
            file_name,
            size,
            sha256: hex(&hasher.finalize()),
            content_type,
        })
    }
}

fn short(message: &str) -> String {
    const CAP: usize = 200;
    if message.len() <= CAP {
        return message.to_string();
    }
    let mut end = CAP;
    while !message.is_char_boundary(end) {
        end -= 1;
    }
    format!("{}…", &message[..end])
}

fn hex(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        out.push_str(&format!("{byte:02x}"));
    }
    out
}

#[cfg(test)]
mod tests;
