//! Minimal browser runtime over the Chrome DevTools Protocol.
//!
//! Used by `/computer run`, workflow browser steps, macro browser steps and
//! `/record replay`. It starts an installed Chrome or Edge in a temporary
//! profile and drives one page tab.

use base64::Engine as _;
use futures_util::{SinkExt, StreamExt};
use loop_core::LoopPaths;
use loop_storage::Store;
use serde_json::{json, Value};
use std::path::PathBuf;
use std::process::Stdio;
use std::time::Duration;
use tokio::process::{Child, Command};
use tokio_tungstenite::tungstenite::Message;
use tokio_tungstenite::{connect_async, MaybeTlsStream, WebSocketStream};

type Ws = WebSocketStream<MaybeTlsStream<tokio::net::TcpStream>>;

/// Browser action types that use the browser page.
const BROWSER_ACTIONS: [&str; 9] = [
    "navigate",
    "search",
    "click",
    "type",
    "press",
    "scroll",
    "wait",
    "screenshot",
    "verify",
];

/// One fabricated error message shared with the Python adapter.
const DISABLED_MESSAGE: &str = "Computer-use is disabled. Enable it with `/computer on` in the CLI, or GUI → Computer → Local.";

/// Coerce a loose action object to the normalized shape
/// `{type, target, value, description, sensitive}`.
pub fn normalize_action(action: &Value) -> Result<Value, String> {
    let Some(obj) = action.as_object() else {
        return Err("Computer action must be an object.".to_string());
    };
    let pick = |keys: &[&str]| -> String {
        keys.iter()
            .filter_map(|k| obj.get(*k))
            .find_map(|v| match v {
                Value::String(s) if !s.is_empty() => Some(s.clone()),
                Value::Number(n) => Some(n.to_string()),
                Value::Bool(b) => Some(b.to_string()),
                _ => None,
            })
            .unwrap_or_default()
    };
    let mut kind = pick(&["type", "action", "kind"])
        .trim()
        .to_ascii_lowercase();
    let target = pick(&[
        "target", "url", "href", "selector", "element", "app", "window",
    ]);
    let value = pick(&[
        "value", "text", "input", "key", "keys", "seconds", "amount", "pixels", "query", "x",
    ]);
    if kind.is_empty() {
        if !pick(&["url", "href"]).is_empty() {
            kind = "navigate".to_string();
        } else if !pick(&["selector"]).is_empty() {
            kind = "click".to_string();
        } else if !pick(&["app"]).is_empty() {
            kind = "open_app".to_string();
        } else {
            return Err(
                "Computer action has no type. Use e.g. {\"type\": \"navigate\", \"target\": \"https://example.com\"}."
                    .to_string(),
            );
        }
    }
    let description = pick(&["description", "detail", "label"]);
    let sensitive = obj
        .get("sensitive")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    Ok(json!({
        "type": kind,
        "target": target,
        "value": value,
        "description": description,
        "sensitive": sensitive,
    }))
}

/// Normalize a navigation target like `adapter._normalize_url`.
pub fn normalize_url(target: &str) -> String {
    let target = target
        .trim()
        .trim_matches(|c| c == '"' || c == '\'')
        .trim_end_matches(|c: char| ".,;)".contains(c));
    if target.is_empty() {
        return String::new();
    }
    let lower = target.to_ascii_lowercase();
    let has_scheme = lower
        .find("://")
        .map(|i| {
            let scheme = &lower[..i];
            !scheme.is_empty()
                && scheme
                    .chars()
                    .all(|c| c.is_ascii_alphanumeric() || c == '+' || c == '-' || c == '.')
        })
        .unwrap_or(false);
    if has_scheme {
        target.to_string()
    } else {
        format!("https://{target}")
    }
}

/// True for an absolute http(s) URL with a non-empty host.
pub fn is_public_url(url: &str) -> bool {
    let Some((scheme, rest)) = url.split_once("://") else {
        return false;
    };
    let scheme = scheme.to_ascii_lowercase();
    if scheme != "http" && scheme != "https" {
        return false;
    }
    !host_of(rest).is_empty()
}

fn host_of(url: &str) -> String {
    let rest = url.split_once("://").map(|(_, r)| r).unwrap_or(url);
    let authority = rest
        .split(['/', '?', '#'])
        .next()
        .unwrap_or("")
        .to_ascii_lowercase();
    let authority = authority.rsplit('@').next().unwrap_or(&authority);
    let host = if authority.starts_with('[') {
        authority
            .split(']')
            .next()
            .map(|h| format!("{h}]"))
            .unwrap_or_default()
    } else {
        authority.split(':').next().unwrap_or("").to_string()
    };
    host.strip_prefix("www.").unwrap_or(&host).to_string()
}

fn host_matches(target_url: &str, final_url: &str) -> bool {
    let want = host_of(target_url);
    let got = host_of(final_url);
    !want.is_empty() && !got.is_empty() && (got == want || got.ends_with(&format!(".{want}")))
}

fn encode_query(text: &str) -> String {
    let mut out = String::new();
    for b in text.as_bytes() {
        match *b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                out.push(*b as char)
            }
            b' ' => out.push('+'),
            _ => out.push_str(&format!("%{:02X}", b)),
        }
    }
    out
}

fn search_url(query: &str, engine: &str) -> String {
    let q = encode_query(query.trim());
    match engine.trim().to_ascii_lowercase().as_str() {
        "youtube" => format!("https://www.youtube.com/results?search_query={q}"),
        "bing" => format!("https://www.bing.com/search?q={q}"),
        _ => format!("https://www.google.com/search?q={q}"),
    }
}

fn is_browser_name(name: &str) -> bool {
    matches!(
        name.trim().to_ascii_lowercase().as_str(),
        "google chrome" | "chrome" | "microsoft edge" | "edge" | "firefox" | "browser"
    )
}

// ------------------------------------------------------------------ CDP client

struct Cdp {
    ws: Ws,
    next_id: u64,
}

impl Cdp {
    async fn send(&mut self, method: &str, params: Value) -> Result<Value, String> {
        self.next_id += 1;
        let id = self.next_id;
        let message = json!({ "id": id, "method": method, "params": params }).to_string();
        self.ws
            .send(Message::Text(message.into()))
            .await
            .map_err(|e| format!("Could not talk to the browser: {e}"))?;
        loop {
            let next = tokio::time::timeout(Duration::from_secs(30), self.ws.next())
                .await
                .map_err(|_| format!("Browser command timed out: {method}"))?;
            let Some(frame) = next else {
                return Err("Browser connection closed.".to_string());
            };
            let frame = frame.map_err(|e| format!("Browser connection error: {e}"))?;
            match frame {
                Message::Text(text) => {
                    let Ok(value) = serde_json::from_str::<Value>(text.as_str()) else {
                        continue;
                    };
                    if value.get("id").and_then(Value::as_u64) == Some(id) {
                        if let Some(err) = value.get("error") {
                            let msg = err
                                .get("message")
                                .and_then(Value::as_str)
                                .unwrap_or("unknown CDP error");
                            return Err(format!("Browser error: {msg}"));
                        }
                        return Ok(value.get("result").cloned().unwrap_or_else(|| json!({})));
                    }
                }
                Message::Close(_) => {
                    return Err("Browser connection closed.".to_string());
                }
                _ => {}
            }
        }
    }

    async fn evaluate(&mut self, expression: &str) -> Result<Value, String> {
        let result = self
            .send(
                "Runtime.evaluate",
                json!({
                    "expression": expression,
                    "returnByValue": true,
                    "awaitPromise": true,
                }),
            )
            .await?;
        if let Some(exc) = result.get("exceptionDetails") {
            let text = exc
                .get("exception")
                .and_then(|e| e.get("description"))
                .and_then(Value::as_str)
                .or_else(|| exc.get("text").and_then(Value::as_str))
                .unwrap_or("script error");
            return Err(format!("Browser script failed: {text}"));
        }
        Ok(result
            .get("result")
            .and_then(|r| r.get("value"))
            .cloned()
            .unwrap_or(Value::Null))
    }
}

struct Browser {
    child: Child,
    cdp: Cdp,
    profile_dir: PathBuf,
}

fn headless_enabled() -> bool {
    std::env::var("LOOP_COMPUTER_HEADLESS")
        .map(|v| {
            matches!(
                v.trim().to_ascii_lowercase().as_str(),
                "1" | "true" | "yes" | "on"
            )
        })
        .unwrap_or(false)
}

fn browser_candidates() -> Vec<String> {
    let mut list: Vec<String> = Vec::new();
    let mut push = |p: String| {
        if !p.trim().is_empty() && !list.contains(&p) {
            list.push(p);
        }
    };
    if let Ok(explicit) = std::env::var("LOOP_BROWSER_CHROME") {
        if !explicit.trim().is_empty() {
            return vec![explicit];
        }
    }
    #[cfg(windows)]
    {
        for key in ["PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"] {
            if let Ok(base) = std::env::var(key) {
                push(format!("{base}\\Google\\Chrome\\Application\\chrome.exe"));
                push(format!("{base}\\Microsoft\\Edge\\Application\\msedge.exe"));
            }
        }
        push("chrome.exe".to_string());
        push("msedge.exe".to_string());
    }
    #[cfg(target_os = "macos")]
    {
        push("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome".to_string());
        push("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge".to_string());
        push("/Applications/Chromium.app/Contents/MacOS/Chromium".to_string());
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        for name in [
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/usr/bin/microsoft-edge",
        ] {
            push(name.to_string());
        }
        push("google-chrome".to_string());
        push("chromium".to_string());
        push("chromium-browser".to_string());
        push("microsoft-edge".to_string());
    }
    list
}

fn free_port() -> Result<u16, String> {
    let listener = std::net::TcpListener::bind("127.0.0.1:0")
        .map_err(|e| format!("Could not reserve a browser debugging port: {e}"))?;
    listener
        .local_addr()
        .map(|addr| addr.port())
        .map_err(|e| format!("Could not read the browser debugging port: {e}"))
}

async fn wait_for_page_target(
    client: &reqwest::Client,
    port: u16,
    child: &mut Child,
) -> Result<String, String> {
    let list_url = format!("http://127.0.0.1:{port}/json/list");
    for _ in 0..100 {
        if let Ok(Some(status)) = child.try_wait() {
            return Err(format!(
                "The browser exited before it was ready ({status})."
            ));
        }
        if let Ok(resp) = client.get(&list_url).send().await {
            if let Ok(text) = resp.text().await {
                if let Ok(value) = serde_json::from_str::<Value>(&text) {
                    if let Some(list) = value.as_array() {
                        for item in list {
                            if item.get("type").and_then(Value::as_str) != Some("page") {
                                continue;
                            }
                            if let Some(ws) = item
                                .get("webSocketDebuggerUrl")
                                .and_then(Value::as_str)
                                .filter(|s| !s.is_empty())
                            {
                                return Ok(ws.to_string());
                            }
                        }
                    }
                }
            }
        }
        tokio::time::sleep(Duration::from_millis(150)).await;
    }
    Err("Timed out waiting for the browser to start.".to_string())
}

impl Browser {
    async fn launch() -> Result<Self, String> {
        let candidates = browser_candidates();
        if candidates.is_empty() {
            return Err(
                "Chrome or Edge is not installed. Install Chrome or Edge to run browser steps."
                    .to_string(),
            );
        }
        let client = reqwest::Client::builder()
            .no_proxy()
            .timeout(Duration::from_secs(2))
            .build()
            .map_err(|e| format!("Could not create the browser probe client: {e}"))?;
        let mut last_error = String::new();
        for program in candidates {
            let port = match free_port() {
                Ok(p) => p,
                Err(e) => {
                    last_error = e;
                    continue;
                }
            };
            let profile_dir = std::env::temp_dir().join(format!(
                "loop-browser-{}-{}",
                std::process::id(),
                crate::new_hex_id()
            ));
            if let Err(e) = std::fs::create_dir_all(&profile_dir) {
                last_error = format!("Could not create the browser profile folder: {e}");
                continue;
            }
            let mut cmd = Command::new(&program);
            cmd.arg(format!("--remote-debugging-port={port}"))
                .arg(format!("--user-data-dir={}", profile_dir.display()))
                .arg("--remote-allow-origins=*")
                .arg("--no-first-run")
                .arg("--no-default-browser-check")
                .arg("--disable-background-networking")
                .arg("--disable-component-update")
                .arg("--disable-sync")
                .arg("--disable-extensions")
                .arg("--disable-features=Translate")
                .arg("--window-size=1280,900")
                .arg("about:blank")
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null());
            if headless_enabled() {
                cmd.arg("--headless=new");
            }
            let mut child = match cmd.spawn() {
                Ok(c) => c,
                Err(e) => {
                    last_error = format!("Could not start the browser {program}: {e}");
                    let _ = std::fs::remove_dir_all(&profile_dir);
                    continue;
                }
            };
            let ws_url = match wait_for_page_target(&client, port, &mut child).await {
                Ok(url) => url,
                Err(e) => {
                    last_error = e;
                    let _ = child.kill().await;
                    let _ = child.wait().await;
                    let _ = std::fs::remove_dir_all(&profile_dir);
                    continue;
                }
            };
            let ws = match connect_async(ws_url.as_str()).await {
                Ok((ws, _)) => ws,
                Err(e) => {
                    last_error = format!("Could not connect to the browser: {e}");
                    let _ = child.kill().await;
                    let _ = child.wait().await;
                    let _ = std::fs::remove_dir_all(&profile_dir);
                    continue;
                }
            };
            let mut browser = Browser {
                child,
                cdp: Cdp { ws, next_id: 0 },
                profile_dir,
            };
            if let Err(e) = browser.cdp.send("Page.enable", json!({})).await {
                last_error = e;
                browser.close().await;
                continue;
            }
            if let Err(e) = browser.cdp.send("Runtime.enable", json!({})).await {
                last_error = e;
                browser.close().await;
                continue;
            }
            return Ok(browser);
        }
        Err(if last_error.is_empty() {
            "Could not start Chrome or Edge. Install one to run browser steps.".to_string()
        } else {
            last_error
        })
    }

    async fn close(mut self) {
        let _ = self.cdp.ws.close(None).await;
        let _ = self.child.kill().await;
        let _ = self.child.wait().await;
        let _ = std::fs::remove_dir_all(&self.profile_dir);
    }
}

// ------------------------------------------------------------------ page helpers

async fn current_url(cdp: &mut Cdp) -> Result<String, String> {
    Ok(cdp
        .evaluate("window.location.href")
        .await?
        .as_str()
        .unwrap_or("")
        .to_string())
}

async fn page_title(cdp: &mut Cdp) -> Result<String, String> {
    Ok(cdp
        .evaluate("document.title")
        .await?
        .as_str()
        .unwrap_or("")
        .to_string())
}

async fn wait_ready(cdp: &mut Cdp) -> Result<(), String> {
    for _ in 0..100 {
        if let Ok(Value::String(state)) = cdp.evaluate("document.readyState").await {
            if state == "interactive" || state == "complete" {
                return Ok(());
            }
        }
        tokio::time::sleep(Duration::from_millis(200)).await;
    }
    Err("Timed out waiting for the page to load.".to_string())
}

async fn navigate_to(cdp: &mut Cdp, target: &str) -> Result<(String, String), String> {
    let url = normalize_url(target);
    if !is_public_url(&url) {
        return Err(format!(
            "Navigation target '{target}' must be a public http(s) address."
        ));
    }
    let mut last_error = String::new();
    for attempt in 0..2 {
        match cdp.send("Page.navigate", json!({ "url": url })).await {
            Ok(result) => {
                let error_text = result
                    .get("errorText")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string();
                if error_text.is_empty() {
                    last_error.clear();
                    break;
                }
                last_error = error_text;
            }
            Err(e) => last_error = e,
        }
        if attempt == 0 {
            tokio::time::sleep(Duration::from_millis(250)).await;
        }
    }
    if !last_error.is_empty() {
        return Err(last_error);
    }
    wait_ready(cdp).await?;
    let final_url = current_url(cdp).await.unwrap_or_default();
    let title = page_title(cdp).await.unwrap_or_default();
    Ok((final_url, title))
}

fn find_element_js() -> &'static str {
    r#"
const findEl = (t) => {
  const all = [...document.querySelectorAll('a,button,input,select,textarea,[role=button],[role=link],label')];
  const txt = (e) => ((e.innerText || e.textContent || e.value || e.getAttribute('aria-label') || '') + '').trim().toLowerCase();
  if (t.startsWith('text=')) {
    const want = t.slice(5).toLowerCase();
    return all.find(e => txt(e).includes(want)) || null;
  }
  if (t.startsWith('label=')) {
    const want = t.slice(6).toLowerCase();
    const labs = [...document.querySelectorAll('label')];
    const lab = labs.find(l => txt(l).includes(want));
    if (lab) { const c = lab.control || document.getElementById(lab.htmlFor); if (c) return c; }
    const fields = [...document.querySelectorAll('input,select,textarea')];
    return fields.find(e => ((e.getAttribute('aria-label')||'') + ' ' + (e.getAttribute('placeholder')||'') + ' ' + (e.name||'')).toLowerCase().includes(want)) || null;
  }
  try { const el = document.querySelector(t); if (el) return el; } catch (e) {}
  const want = t.toLowerCase();
  return all.find(e => txt(e) === want || (e.getAttribute('name')||'').toLowerCase() === want || (e.id||'').toLowerCase() === want) || null;
};
"#
}

fn js_string(value: &str) -> String {
    serde_json::to_string(value).unwrap_or_else(|_| "\"\"".to_string())
}

async fn click_target(cdp: &mut Cdp, target: &str) -> Result<(), String> {
    let script = format!(
        "(() => {{\n{}\nconst el = findEl({});\nif (!el) return 'not_found';\nif (el.scrollIntoView) el.scrollIntoView({{block:'center'}});\nel.click();\nreturn 'ok';\n}})()",
        find_element_js(),
        js_string(target)
    );
    let result = cdp.evaluate(&script).await?;
    match result.as_str() {
        Some("ok") => Ok(()),
        Some("not_found") => Err(format!("Element not found: {target}")),
        _ => Err(format!("Could not click element: {target}")),
    }
}

async fn type_into(cdp: &mut Cdp, target: &str, text: &str) -> Result<String, String> {
    let script = format!(
        "(() => {{\n{}\nconst el = findEl({});\nif (!el) return 'not_found';\nif (el.focus) el.focus();\nconst value = {};\nif (el.isContentEditable) {{ el.innerText = value; }} else {{\n  const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;\n  const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;\n  if (setter) setter.call(el, value); else el.value = value;\n}}\nel.dispatchEvent(new Event('input', {{bubbles:true}}));\nel.dispatchEvent(new Event('change', {{bubbles:true}}));\nif (el.isContentEditable) return el.innerText === value ? 'verified' : 'may_differ';\nreturn el.value === value ? 'verified' : 'may_differ';\n}})()",
        find_element_js(),
        js_string(target),
        js_string(text)
    );
    let result = cdp.evaluate(&script).await?;
    match result.as_str() {
        Some("verified") => Ok("value verified".to_string()),
        Some("may_differ") => Ok("value may differ from the input".to_string()),
        Some("not_found") => Err(format!("Element not found: {target}")),
        _ => Err(format!("Could not type into element: {target}")),
    }
}

fn key_info(key: &str) -> (String, String, u32, Option<String>) {
    let trimmed = key.trim();
    let lower = trimmed.to_ascii_lowercase();
    match lower.as_str() {
        "enter" | "return" => (("Enter".into()), ("Enter".into()), 13, Some("\r".into())),
        "tab" => ("Tab".into(), "Tab".into(), 9, None),
        "escape" | "esc" => ("Escape".into(), "Escape".into(), 27, None),
        "backspace" => ("Backspace".into(), "Backspace".into(), 8, None),
        "delete" => ("Delete".into(), "Delete".into(), 46, None),
        "arrowup" | "up" => ("ArrowUp".into(), "ArrowUp".into(), 38, None),
        "arrowdown" | "down" => ("ArrowDown".into(), "ArrowDown".into(), 40, None),
        "arrowleft" | "left" => ("ArrowLeft".into(), "ArrowLeft".into(), 37, None),
        "arrowright" | "right" => ("ArrowRight".into(), "ArrowRight".into(), 39, None),
        "space" | " " => (" ".into(), "Space".into(), 32, Some(" ".into())),
        "home" => ("Home".into(), "Home".into(), 36, None),
        "end" => ("End".into(), "End".into(), 35, None),
        "pageup" => ("PageUp".into(), "PageUp".into(), 33, None),
        "pagedown" => ("PageDown".into(), "PageDown".into(), 34, None),
        _ => {
            if trimmed.chars().count() == 1 {
                let code = if trimmed.chars().all(|c| c.is_ascii_alphabetic()) {
                    format!("Key{}", trimmed.to_ascii_uppercase())
                } else if trimmed.chars().all(|c| c.is_ascii_digit()) {
                    format!("Digit{}", trimmed)
                } else {
                    String::new()
                };
                (trimmed.to_string(), code, 0, Some(trimmed.to_string()))
            } else {
                (trimmed.to_string(), String::new(), 0, None)
            }
        }
    }
}

async fn press_key(cdp: &mut Cdp, key: &str) -> Result<(), String> {
    let (name, code, vk, text) = key_info(key);
    let mut down = json!({
        "type": "keyDown",
        "key": name,
        "code": code,
        "windowsVirtualKeyCode": vk,
        "nativeVirtualKeyCode": vk,
    });
    if let Some(text) = &text {
        if let Some(obj) = down.as_object_mut() {
            obj.insert("text".into(), Value::String(text.clone()));
        }
    }
    cdp.send("Input.dispatchKeyEvent", down).await?;
    let up = json!({
        "type": "keyUp",
        "key": name,
        "code": code,
        "windowsVirtualKeyCode": vk,
        "nativeVirtualKeyCode": vk,
    });
    cdp.send("Input.dispatchKeyEvent", up).await?;
    Ok(())
}

async fn capture_screenshot(cdp: &mut Cdp) -> Result<String, String> {
    let result = cdp
        .send("Page.captureScreenshot", json!({ "format": "png" }))
        .await?;
    let data = result
        .get("data")
        .and_then(Value::as_str)
        .ok_or_else(|| "The browser returned no screenshot data.".to_string())?;
    let bytes = base64::engine::general_purpose::STANDARD
        .decode(data)
        .map_err(|e| format!("Could not decode the screenshot: {e}"))?;
    let dir = LoopPaths::discover().root.join("reports");
    std::fs::create_dir_all(&dir)
        .map_err(|e| format!("Could not create the reports folder: {e}"))?;
    let path = dir.join(format!(
        "screenshot_{}.png",
        chrono::Utc::now().timestamp_millis()
    ));
    std::fs::write(&path, bytes).map_err(|e| format!("Could not save the screenshot: {e}"))?;
    Ok(path.to_string_lossy().to_string())
}

async fn run_one(cdp: &mut Cdp, action: &Value) -> Result<Value, String> {
    let kind = action.get("type").and_then(Value::as_str).unwrap_or("");
    let target = action.get("target").and_then(Value::as_str).unwrap_or("");
    let value = action.get("value").and_then(Value::as_str).unwrap_or("");
    match kind {
        "navigate" => {
            let url = normalize_url(target);
            if !is_public_url(&url) {
                return Err(format!(
                    "Navigation target '{target}' must be a public http(s) address."
                ));
            }
            let (final_url, title) = navigate_to(cdp, target).await?;
            let ok = !final_url.is_empty() && final_url != "about:blank";
            let verified = host_matches(&url, &final_url);
            let mut result = json!({
                "action": "navigate",
                "ok": ok,
                "url": final_url,
                "title": title,
                "verification": if verified { "opened" } else { "url_changed" },
                "host_matched": verified,
            });
            if !ok {
                if let Some(obj) = result.as_object_mut() {
                    obj.insert(
                        "error".into(),
                        Value::String("The page did not load.".into()),
                    );
                }
            }
            Ok(result)
        }
        "search" => {
            let engine = if value.trim().is_empty() {
                "google"
            } else {
                value
            };
            let url = search_url(target, engine);
            let (final_url, title) = navigate_to(cdp, &url).await?;
            let ok = !final_url.is_empty() && final_url != "about:blank";
            let mut result = json!({
                "action": "search",
                "ok": ok,
                "engine": engine.to_ascii_lowercase(),
                "query": target,
                "url": final_url,
                "title": title,
                "verification": if ok { "results page opened" } else { "no page" },
            });
            if !ok {
                if let Some(obj) = result.as_object_mut() {
                    obj.insert(
                        "error".into(),
                        Value::String("The search page did not load.".into()),
                    );
                }
            }
            Ok(result)
        }
        "click" => {
            click_target(cdp, target).await?;
            tokio::time::sleep(Duration::from_millis(200)).await;
            let url = current_url(cdp).await.unwrap_or_default();
            Ok(json!({
                "action": "click",
                "target": target,
                "ok": true,
                "url": url,
                "verification": "clicked",
            }))
        }
        "type" => {
            let verification = type_into(cdp, target, value).await?;
            Ok(json!({
                "action": "type",
                "target": target,
                "ok": true,
                "verification": verification,
            }))
        }
        "press" => {
            let key = if value.trim().is_empty() {
                target
            } else {
                value
            };
            press_key(cdp, key).await?;
            tokio::time::sleep(Duration::from_millis(150)).await;
            let url = current_url(cdp).await.unwrap_or_default();
            Ok(json!({
                "action": "press",
                "key": key,
                "ok": true,
                "url": url,
                "verification": "pressed",
            }))
        }
        "scroll" => {
            let dy: i64 = value.trim().parse().unwrap_or(600);
            cdp.evaluate(&format!("window.scrollBy(0, {dy}); true"))
                .await?;
            tokio::time::sleep(Duration::from_millis(150)).await;
            let y = cdp
                .evaluate("Math.round(window.scrollY || 0)")
                .await
                .ok()
                .and_then(|v| v.as_f64())
                .unwrap_or(0.0);
            Ok(json!({
                "action": "scroll",
                "by": dy,
                "ok": true,
                "scroll_y": y,
                "verification": "scrolled",
            }))
        }
        "wait" => {
            let secs = value.trim().parse::<f64>().unwrap_or(1.0).clamp(0.0, 30.0);
            tokio::time::sleep(Duration::from_secs_f64(secs)).await;
            Ok(json!({
                "action": "wait",
                "seconds": secs,
                "ok": true,
                "verification": "waited",
            }))
        }
        "screenshot" => {
            let path = capture_screenshot(cdp).await?;
            Ok(json!({
                "action": "screenshot",
                "ok": true,
                "path": path,
                "verification": "file written",
            }))
        }
        "verify" => {
            let url = current_url(cdp).await.unwrap_or_default();
            let title = page_title(cdp).await.unwrap_or_default();
            let ok = !url.is_empty() && url != "about:blank";
            let mut result = json!({
                "action": "verify",
                "ok": ok,
                "url": url,
                "title": title,
                "verification": if ok { "page open" } else { "no page" },
            });
            if !ok {
                if let Some(obj) = result.as_object_mut() {
                    obj.insert("error".into(), Value::String("No page is open.".into()));
                }
            }
            Ok(result)
        }
        other => Err(format!("Unsupported computer action: {other}")),
    }
}

async fn computer_enabled(store: &Store) -> Result<bool, String> {
    let raw = store
        .get_setting("computer_permissions")
        .await
        .map_err(|e| format!("Could not read computer permissions: {e}"))?;
    let value = raw
        .and_then(|text| serde_json::from_str::<Value>(&text).ok())
        .unwrap_or_else(|| json!({}));
    Ok(value
        .get("enabled")
        .and_then(Value::as_bool)
        .unwrap_or(false))
}

/// Execute a list of browser actions, matching the result shape used by the
/// Python computer adapter.
pub async fn run(store: &Store, actions: &[Value], approved: bool) -> Result<Vec<Value>, String> {
    let mut normalized = Vec::with_capacity(actions.len());
    for action in actions {
        normalized.push(normalize_action(action)?);
    }
    if !computer_enabled(store).await? {
        return Err(DISABLED_MESSAGE.to_string());
    }
    for action in &normalized {
        let kind = action.get("type").and_then(Value::as_str).unwrap_or("");
        let supported = kind == "open_app" || BROWSER_ACTIONS.contains(&kind);
        if !supported {
            return Err(format!("Unsupported computer action: {kind}"));
        }
        if kind == "navigate" {
            let target = action.get("target").and_then(Value::as_str).unwrap_or("");
            if !is_public_url(&normalize_url(target)) {
                return Err(format!(
                    "Navigation target '{target}' must be a public http(s) address."
                ));
            }
        }
        let sensitive = action
            .get("sensitive")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        if sensitive && !approved {
            let description = action
                .get("description")
                .and_then(Value::as_str)
                .filter(|s| !s.trim().is_empty())
                .unwrap_or(kind);
            return Err(format!("Sensitive action requires approval: {description}"));
        }
    }
    if normalized.is_empty() {
        return Ok(Vec::new());
    }
    let needs_browser = normalized.iter().any(|a| {
        let kind = a.get("type").and_then(Value::as_str).unwrap_or("");
        if kind == "open_app" {
            let target = a.get("target").and_then(Value::as_str).unwrap_or("");
            is_browser_name(target)
        } else {
            true
        }
    });
    let mut session = if needs_browser {
        Some(Browser::launch().await?)
    } else {
        None
    };
    let mut results = Vec::with_capacity(normalized.len());
    for action in &normalized {
        let kind = action.get("type").and_then(Value::as_str).unwrap_or("");
        if kind == "open_app" {
            let target = action.get("target").and_then(Value::as_str).unwrap_or("");
            if is_browser_name(target) {
                results.push(json!({
                    "action": "open_app",
                    "target": target,
                    "ok": true,
                    "verification": "browser window is open",
                }));
                continue;
            }
            match crate::computer::open_target(store, target, approved).await {
                Ok(value) => results.push(json!({
                    "action": "open_app",
                    "target": target,
                    "ok": true,
                    "result": value,
                    "verification": "opened",
                })),
                Err(error) => {
                    results.push(json!({
                        "action": "open_app",
                        "target": target,
                        "ok": false,
                        "error": error,
                    }));
                    break;
                }
            }
            continue;
        }
        let Some(browser) = session.as_mut() else {
            results.push(json!({
                "action": kind,
                "ok": false,
                "error": "The browser is not running.",
            }));
            break;
        };
        match run_one(&mut browser.cdp, action).await {
            Ok(result) => {
                let ok = result.get("ok").and_then(Value::as_bool).unwrap_or(true);
                results.push(result);
                if !ok {
                    break;
                }
            }
            Err(error) => {
                results.push(json!({
                    "action": kind,
                    "ok": false,
                    "error": error,
                }));
                break;
            }
        }
    }
    if let Some(browser) = session {
        browser.close().await;
    }
    Ok(results)
}

/// Run actions and turn a failed result into an error string.
pub async fn run_checked(
    store: &Store,
    actions: &[Value],
    approved: bool,
) -> Result<Vec<Value>, String> {
    let results = run(store, actions, approved).await?;
    if let Some(failed) = results
        .iter()
        .find(|r| !r.get("ok").and_then(Value::as_bool).unwrap_or(true))
    {
        let error = failed
            .get("error")
            .and_then(Value::as_str)
            .unwrap_or("browser run failed");
        return Err(error.to_string());
    }
    Ok(results)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalizes_urls_like_python() {
        assert_eq!(normalize_url("example.com"), "https://example.com");
        assert_eq!(
            normalize_url(" https://example.com/a). "),
            "https://example.com/a"
        );
        assert_eq!(normalize_url("'"), "");
        assert!(is_public_url("https://example.com"));
        assert!(is_public_url("http://localhost:8080/x"));
        assert!(!is_public_url("file:///etc/passwd"));
        assert!(!is_public_url("https://"));
    }

    #[test]
    fn host_matching_accepts_subdomains() {
        assert!(host_matches(
            "https://example.com/a",
            "https://www.example.com/b"
        ));
        assert!(host_matches("https://example.com", "https://example.com"));
        assert!(!host_matches("https://example.com", "https://other.com"));
    }

    #[test]
    fn coerces_loose_actions() {
        let action = normalize_action(&json!({"action": "click", "selector": "#go"})).unwrap();
        assert_eq!(action["type"], "click");
        assert_eq!(action["target"], "#go");
        let inferred = normalize_action(&json!({"url": "example.com"})).unwrap();
        assert_eq!(inferred["type"], "navigate");
        assert!(normalize_action(&json!({})).is_err());
        let sensitive =
            normalize_action(&json!({"type": "click", "target": "#delete", "sensitive": true}))
                .unwrap();
        assert_eq!(sensitive["sensitive"], true);
    }

    #[test]
    fn builds_search_urls() {
        assert_eq!(
            search_url("rust lang", "google"),
            "https://www.google.com/search?q=rust+lang"
        );
        assert_eq!(
            search_url("cats", "youtube"),
            "https://www.youtube.com/results?search_query=cats"
        );
        assert_eq!(
            search_url("a&b", "bing"),
            "https://www.bing.com/search?q=a%26b"
        );
    }

    #[test]
    fn maps_keys_and_browser_names() {
        assert_eq!(key_info("Enter").2, 13);
        assert_eq!(key_info("a").1, "KeyA");
        assert_eq!(key_info("Space").0, " ");
        assert!(is_browser_name("Google Chrome"));
        assert!(!is_browser_name("msedge"));
        assert!(!is_browser_name("notepad"));
    }

    #[tokio::test]
    #[ignore = "starts a real Chrome/Edge window (set LOOP_COMPUTER_HEADLESS=1 to hide it)"]
    async fn live_browser_smoke() {
        use tokio::io::{AsyncReadExt, AsyncWriteExt};
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let server = tokio::spawn(async move {
            loop {
                let Ok((mut stream, _)) = listener.accept().await else {
                    break;
                };
                let body = r#"<!doctype html><html><head><title>Loop browser test</title></head><body style="height:2000px"><input id="name"><button id="go" onclick="document.getElementById('out').textContent=document.getElementById('name').value">Go</button><div id="out"></div><a id="next" href="/next">Next</a></body></html>"#;
                let response = format!(
                    "HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                );
                tokio::spawn(async move {
                    let mut buf = [0u8; 2048];
                    let _ = stream.read(&mut buf).await;
                    let _ = stream.write_all(response.as_bytes()).await;
                    let _ = stream.shutdown().await;
                });
            }
        });
        let data_dir =
            std::env::temp_dir().join(format!("loop-browser-test-{}", crate::new_hex_id()));
        std::fs::create_dir_all(&data_dir).unwrap();
        std::env::set_var("LOOP_DATA_DIR", &data_dir);
        std::env::set_var("LOOP_COMPUTER_HEADLESS", "1");
        let store = Store::open_for_tests().await.unwrap();
        store
            .set_setting(
                "computer_permissions",
                &json!({"enabled": true}).to_string(),
            )
            .await
            .unwrap();
        let url = format!("http://{addr}/");
        let actions = vec![
            json!({"type": "navigate", "target": url}),
            json!({"type": "type", "target": "#name", "value": "Ada"}),
            json!({"type": "click", "target": "#go"}),
            json!({"type": "wait", "value": "0.1"}),
            json!({"type": "scroll", "value": "100"}),
            json!({"type": "click", "target": "#next"}),
            json!({"type": "wait", "value": "0.2"}),
            json!({"type": "screenshot"}),
            json!({"type": "verify"}),
        ];
        let results = run(&store, &actions, false).await.unwrap();
        assert_eq!(results.len(), actions.len(), "{results:?}");
        for result in &results {
            assert_eq!(result["ok"], true, "{result:?}");
        }
        assert_eq!(results[0]["host_matched"], true);
        assert!(results[1]["verification"]
            .as_str()
            .unwrap()
            .contains("verified"));
        assert!(
            results[8]["url"].as_str().unwrap().contains("/next"),
            "{}",
            results[8]
        );
        let shot = results[7]["path"].as_str().unwrap();
        assert!(std::path::Path::new(shot).exists());
        server.abort();
        let _ = std::fs::remove_dir_all(&data_dir);
    }
}
