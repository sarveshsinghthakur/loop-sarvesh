use super::*;
use std::io::Write;
use std::sync::atomic::AtomicBool;

/// A small HTTP server on 127.0.0.1. It answers one request per connection.
fn serve(
    handler: impl Fn(&str) -> Vec<u8> + Send + 'static,
) -> (String, std::thread::JoinHandle<()>) {
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();
    let handle = std::thread::spawn(move || {
        for stream in listener.incoming().take(4) {
            let Ok(mut stream) = stream else { continue };
            let mut buf = [0u8; 4096];
            let read = std::io::Read::read(&mut stream, &mut buf).unwrap_or(0);
            let request = String::from_utf8_lossy(&buf[..read]).to_string();
            let path = request.split(' ').nth(1).unwrap_or("/").to_string();
            let response = handler(&path);
            let _ = stream.write_all(&response);
            let _ = stream.flush();
        }
    });
    (format!("http://127.0.0.1:{port}"), handle)
}

fn ok(body: &str) -> Vec<u8> {
    format!(
        "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nContent-Type: text/plain\r\n\r\n{}",
        body.len(),
        body
    )
    .into_bytes()
}

fn with_header(status: &str, extra: &str, body: &str) -> Vec<u8> {
    format!(
        "HTTP/1.1 {status}\r\nContent-Length: {}\r\n{extra}\r\n{body}",
        body.len()
    )
    .into_bytes()
}

fn local_policy() -> NetworkPolicy {
    NetworkPolicy {
        allow_private: true,
        max_bytes: 1024 * 1024,
        max_redirects: 3,
        timeout_s: 10,
    }
}

fn temp_dir(name: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!(
        "loop-download-{}-{}-{}",
        name,
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    ));
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

#[tokio::test]
async fn downloads_bytes_and_hashes_them() {
    let (base, _hi) = serve(|_| ok("hello loop"));
    let dir = temp_dir("ok");
    let downloader = Downloader::new(local_policy()).unwrap();
    let got = downloader
        .fetch(&format!("{base}/file.txt"), &dir, &AtomicBool::new(false))
        .await
        .unwrap();
    assert_eq!(got.size, 10);
    assert_eq!(std::fs::read_to_string(&got.path).unwrap(), "hello loop");
    use sha2::Digest;
    let expected = format!("{:x}", sha2::Sha256::digest(b"hello loop"));
    assert_eq!(got.sha256, expected);
    assert_eq!(got.sha256.len(), 64);
    assert!(got.file_name.ends_with(".txt"), "{}", got.file_name);
    assert!(got.path.starts_with(&dir));
    assert_ne!(got.path, dir.join(&got.file_name));
    std::fs::remove_dir_all(&dir).ok();
}

#[tokio::test]
async fn follows_a_redirect() {
    let (base, _hi) = serve(|path| {
        if path == "/start" {
            with_header("302 Found", "Location: /final\r\n", "")
        } else {
            ok("done")
        }
    });
    let dir = temp_dir("redirect");
    let downloader = Downloader::new(local_policy()).unwrap();
    let got = downloader
        .fetch(&format!("{base}/start"), &dir, &AtomicBool::new(false))
        .await
        .unwrap();
    assert!(got.final_url.ends_with("/final"), "{}", got.final_url);
    assert_eq!(std::fs::read_to_string(&got.path).unwrap(), "done");
    std::fs::remove_dir_all(&dir).ok();
}

#[tokio::test]
async fn redirect_to_a_bad_scheme_is_refused() {
    let (base, _hi) =
        serve(|_| with_header("302 Found", "Location: file:///C:/Windows/win.ini\r\n", ""));
    let dir = temp_dir("badredirect");
    let downloader = Downloader::new(local_policy()).unwrap();
    let err = downloader
        .fetch(&format!("{base}/x"), &dir, &AtomicBool::new(false))
        .await
        .unwrap_err();
    assert!(
        matches!(err, DownloadError::Url(UrlError::Scheme(_))),
        "{err}"
    );
    std::fs::remove_dir_all(&dir).ok();
}

#[tokio::test]
async fn private_destination_is_refused_by_default() {
    let dir = temp_dir("private");
    let downloader = Downloader::new(NetworkPolicy::default()).unwrap();
    let err = downloader
        .fetch("http://127.0.0.1:9/x", &dir, &AtomicBool::new(false))
        .await
        .unwrap_err();
    assert!(
        matches!(err, DownloadError::Url(UrlError::PrivateAddress(_))),
        "{err}"
    );
    let err = downloader
        .fetch(
            "http://169.254.169.254/latest/meta-data/",
            &dir,
            &AtomicBool::new(false),
        )
        .await
        .unwrap_err();
    assert!(matches!(err, DownloadError::Url(_)), "{err}");
    std::fs::remove_dir_all(&dir).ok();
}

#[tokio::test]
async fn a_body_over_the_limit_leaves_no_file() {
    let body = "x".repeat(200);
    let (base, _hi) = serve(move |_| ok(&body));
    let dir = temp_dir("toolarge");
    let policy = NetworkPolicy {
        max_bytes: 64,
        ..local_policy()
    };
    let downloader = Downloader::new(policy).unwrap();
    let err = downloader
        .fetch(&format!("{base}/big"), &dir, &AtomicBool::new(false))
        .await
        .unwrap_err();
    assert!(matches!(err, DownloadError::TooLarge(_)), "{err}");
    let left: Vec<_> = std::fs::read_dir(&dir).unwrap().flatten().collect();
    assert!(left.is_empty(), "a refused download must leave nothing");
    std::fs::remove_dir_all(&dir).ok();
}

#[tokio::test]
async fn cancel_stops_the_download() {
    let (base, _hi) = serve(|_| ok("data"));
    let dir = temp_dir("cancel");
    let downloader = Downloader::new(local_policy()).unwrap();
    let cancel = AtomicBool::new(true);
    let err = downloader
        .fetch(&format!("{base}/x"), &dir, &cancel)
        .await
        .unwrap_err();
    assert!(matches!(err, DownloadError::Cancelled), "{err}");
    std::fs::remove_dir_all(&dir).ok();
}

#[tokio::test]
async fn a_missing_page_reports_its_status() {
    let (base, _hi) = serve(|_| with_header("404 Not Found", "", "no"));
    let dir = temp_dir("missing");
    let downloader = Downloader::new(local_policy()).unwrap();
    let err = downloader
        .fetch(&format!("{base}/x"), &dir, &AtomicBool::new(false))
        .await
        .unwrap_err();
    assert!(matches!(err, DownloadError::Http(404)), "{err}");
    std::fs::remove_dir_all(&dir).ok();
}
