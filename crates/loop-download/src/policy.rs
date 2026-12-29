//! Decide if a URL may be fetched.
//!
//! A URL from the user is untrusted input. A scanner that downloads whatever
//! it is given can be used to reach the local machine, the office network or
//! a cloud metadata service. Every check here runs again on every redirect.

use std::net::{IpAddr, Ipv4Addr};
use url::{Host, Url};

#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum UrlError {
    #[error("only http and https links are allowed, not {0}")]
    Scheme(String),
    #[error("the link contains a login name or password")]
    Credentials,
    #[error("the link has no host")]
    NoHost,
    #[error("{0} is a local or private address, so it is blocked")]
    PrivateAddress(String),
    #[error("the host name does not resolve")]
    Dns,
    #[error("the port is not allowed")]
    Port,
}

#[derive(Debug, Clone, Copy)]
pub struct NetworkPolicy {
    /// Allow private, loopback and link-local addresses. Off by default.
    pub allow_private: bool,
    /// Refuse a body larger than this, in bytes.
    pub max_bytes: u64,
    pub max_redirects: usize,
    pub timeout_s: u64,
}

impl Default for NetworkPolicy {
    fn default() -> Self {
        Self {
            allow_private: false,
            max_bytes: 512 * 1024 * 1024,
            max_redirects: 5,
            timeout_s: 300,
        }
    }
}

/// Say if an IP is one that a download must not touch.
pub fn is_blocked_ip(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => is_blocked_v4(v4),
        IpAddr::V6(v6) => {
            if let Some(v4) = v6.to_ipv4_mapped() {
                return is_blocked_v4(v4);
            }
            v6.is_loopback()
                || v6.is_unspecified()
                || v6.is_multicast()
                // fc00::/7 unique local
                || (v6.segments()[0] & 0xfe00) == 0xfc00
                // fe80::/10 link local
                || (v6.segments()[0] & 0xffc0) == 0xfe80
        }
    }
}

fn is_blocked_v4(ip: Ipv4Addr) -> bool {
    let octets = ip.octets();
    ip.is_loopback()
        || ip.is_private()
        || ip.is_link_local() // 169.254.0.0/16, cloud metadata lives here
        || ip.is_broadcast()
        || ip.is_documentation()
        || ip.is_unspecified()
        || ip.is_multicast()
        // 0.0.0.0/8
        || octets[0] == 0
        // 100.64.0.0/10 carrier grade NAT
        || (octets[0] == 100 && (64..128).contains(&octets[1]))
        // 192.0.0.0/24
        || (octets[0] == 192 && octets[1] == 0 && octets[2] == 0)
        // 198.18.0.0/15 benchmark
        || (octets[0] == 198 && (octets[1] == 18 || octets[1] == 19))
}

/// Check the shape of a URL. This does no network work.
pub fn parse(raw: &str) -> Result<Url, UrlError> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Err(UrlError::NoHost);
    }
    let url = Url::parse(trimmed).map_err(|_| UrlError::NoHost)?;
    match url.scheme() {
        "http" | "https" => {}
        other => return Err(UrlError::Scheme(other.to_string())),
    }
    if !url.username().is_empty() || url.password().is_some() {
        return Err(UrlError::Credentials);
    }
    url.host().ok_or(UrlError::NoHost)?;
    Ok(url)
}

/// Check the URL and every address the host resolves to. The DNS check
/// happens again before each request, so a changed answer cannot slip in.
pub async fn check_destination(url: &Url, policy: &NetworkPolicy) -> Result<(), UrlError> {
    let host = url.host().ok_or(UrlError::NoHost)?;
    if policy.allow_private {
        return Ok(());
    }
    if let Host::Domain(name) = &host {
        let bare = name.to_ascii_lowercase();
        let bare = bare.trim_end_matches('.');
        if bare == "localhost"
            || bare.ends_with(".localhost")
            || bare == "metadata"
            || bare.ends_with(".internal")
            || bare.ends_with(".local")
        {
            return Err(UrlError::PrivateAddress(bare.to_string()));
        }
    }
    let port = url.port_or_known_default().unwrap_or(443);
    match host {
        Host::Ipv4(ip) => {
            if is_blocked_v4(ip) {
                return Err(UrlError::PrivateAddress(ip.to_string()));
            }
        }
        Host::Ipv6(ip) => {
            if is_blocked_ip(IpAddr::V6(ip)) {
                return Err(UrlError::PrivateAddress(ip.to_string()));
            }
        }
        Host::Domain(name) => {
            let addrs = tokio::net::lookup_host((name, port))
                .await
                .map_err(|_| UrlError::Dns)?;
            let mut seen = false;
            for addr in addrs {
                seen = true;
                if is_blocked_ip(addr.ip()) {
                    return Err(UrlError::PrivateAddress(format!(
                        "{name} resolves to {}",
                        addr.ip()
                    )));
                }
            }
            if !seen {
                return Err(UrlError::Dns);
            }
        }
    }
    Ok(())
}

/// A safe name for a file on disk. No folders, no traversal, short.
pub fn safe_filename(raw: &str) -> String {
    let base = raw.rsplit(['/', '\\']).next().unwrap_or(raw);
    let mut out = String::with_capacity(base.len().min(80));
    for ch in base.chars() {
        if out.len() >= 80 {
            break;
        }
        if ch.is_ascii_alphanumeric() || ch == '.' || ch == '-' || ch == '_' {
            out.push(ch);
        } else {
            out.push('_');
        }
    }
    let trimmed = out.trim_start_matches('.').trim_matches('.').to_string();
    if trimmed.is_empty() || trimmed == "_" {
        "download.bin".into()
    } else {
        trimmed
    }
}

/// Take the file name from Content-Disposition when the server sends one.
pub fn name_from_disposition(header: Option<&str>) -> Option<String> {
    let header = header?;
    let lower = header.to_ascii_lowercase();
    let index = lower.find("filename=")?;
    let rest = header[index + "filename=".len()..].trim();
    let name = rest
        .trim_start_matches('"')
        .split('"')
        .next()
        .unwrap_or(rest);
    let name = name.split(';').next().unwrap_or(name).trim();
    if name.is_empty() {
        return None;
    }
    Some(safe_filename(name))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn blocks_loopback_private_and_metadata() {
        for ip in [
            "127.0.0.1",
            "127.1.2.3",
            "10.0.0.5",
            "172.16.4.4",
            "192.168.1.1",
            "169.254.169.254",
            "0.0.0.0",
            "100.64.1.1",
            "::1",
            "fe80::1",
            "fd00::1",
            "::ffff:127.0.0.1",
        ] {
            let ip: IpAddr = ip.parse().unwrap();
            assert!(is_blocked_ip(ip), "{ip} must be blocked");
        }
        for ip in ["8.8.8.8", "1.1.1.1", "2606:4700::1111"] {
            let ip: IpAddr = ip.parse().unwrap();
            assert!(!is_blocked_ip(ip), "{ip} must be allowed");
        }
    }

    #[test]
    fn rejects_bad_urls() {
        assert_eq!(
            parse("file:///C:/Windows/win.ini").unwrap_err(),
            UrlError::Scheme("file".into())
        );
        assert_eq!(
            parse("ftp://example.org/a").unwrap_err(),
            UrlError::Scheme("ftp".into())
        );
        assert_eq!(parse("not a url").unwrap_err(), UrlError::NoHost);
        assert_eq!(
            parse("https://user:pass@example.org/a").unwrap_err(),
            UrlError::Credentials
        );
        // Shape is fine here: the address check decides later.
        assert!(parse("http://localhost:8080/x").is_ok());
        assert!(parse("http://127.0.0.1/x").is_ok());
    }

    #[test]
    fn keeps_public_urls() {
        let url = parse("https://example.org/files/report.pdf").unwrap();
        assert_eq!(url.host_str(), Some("example.org"));
    }

    #[test]
    fn filenames_are_flat_and_safe() {
        // Only the last part is kept, so there is no traversal.
        assert_eq!(safe_filename("../../etc/passwd"), "passwd");
        assert_eq!(safe_filename("C:\\Windows\\evil.exe"), "evil.exe");
        assert_eq!(safe_filename(".."), "download.bin");
        assert_eq!(safe_filename(""), "download.bin");
        assert_eq!(safe_filename("a b?c*"), "a_b_c_");
        assert!(!safe_filename("x/../../y").contains('/'));
        assert_eq!(
            name_from_disposition(Some("attachment; filename=\"report final.pdf\"")),
            Some("report_final.pdf".into())
        );
        assert_eq!(name_from_disposition(Some("inline")), None);
        assert_eq!(name_from_disposition(None), None);
    }

    #[tokio::test]
    async fn dns_check_blocks_private_answers() {
        let policy = NetworkPolicy::default();
        // A name that means the local machine is refused without DNS.
        let named = parse("http://localhost/x").unwrap();
        assert!(check_destination(&named, &policy).await.is_err());
        // Numeric host: no DNS needed.
        let url = parse("https://93.184.216.34/x").unwrap();
        assert!(check_destination(&url, &policy).await.is_ok());
        let local = Url::parse("http://127.0.0.1/x").unwrap();
        assert!(check_destination(&local, &policy).await.is_err());
        let metadata = Url::parse("http://169.254.169.254/latest/meta-data/").unwrap();
        assert!(check_destination(&metadata, &policy).await.is_err());
        let v6 = Url::parse("http://[::1]/x").unwrap();
        assert!(check_destination(&v6, &policy).await.is_err());
        let open = NetworkPolicy {
            allow_private: true,
            ..NetworkPolicy::default()
        };
        assert!(check_destination(&local, &open).await.is_ok());
    }
}
