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
const BROWSER_ACTIONS: [&str; 10] = [
    "navigate",
    "search",
    "click",
    "type",
    "press",
    "scroll",
    "wait",
    "screenshot",
    "verify",
    "fill_form",
];

/// Desktop action types that use the native desktop driver.
const DESKTOP_ACTIONS: [&str; 9] = [
    "switch_window",
    "focus_window",
    "desktop_click",
    "desktop_type",
    "desktop_press",
    "desktop_scroll",
    "save_document",
    "uia_invoke",
    "uia_set_value",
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

// ------------------------------------------------------------------ user profile

/// User profile fields used by `fill_form`, same order and aliases as
/// `backend/computer/profile.py`.
const PROFILE_FIELDS: [(&str, &str, &[&str]); 17] = [
    (
        "full_name",
        "Full name",
        &["name", "full name", "your name", "applicant name"],
    ),
    ("first_name", "First name", &["first name", "given name"]),
    (
        "last_name",
        "Last name",
        &["last name", "surname", "family name"],
    ),
    (
        "email",
        "Email",
        &["email", "e-mail", "email address", "mail"],
    ),
    (
        "phone",
        "Phone",
        &[
            "phone",
            "mobile",
            "telephone",
            "phone number",
            "contact number",
        ],
    ),
    (
        "address",
        "Address",
        &["address", "street address", "mailing address"],
    ),
    ("city", "City", &["city", "town"]),
    ("country", "Country", &["country", "nation"]),
    (
        "postal_code",
        "Postal code",
        &["postal code", "zip", "zip code", "pin code"],
    ),
    (
        "company",
        "Company",
        &["company", "organisation", "organization", "employer"],
    ),
    (
        "job_title",
        "Job title",
        &["job title", "role", "position", "designation"],
    ),
    (
        "education",
        "Education",
        &[
            "education",
            "degree",
            "qualification",
            "university",
            "college",
        ],
    ),
    (
        "portfolio",
        "Portfolio URL",
        &[
            "portfolio",
            "website",
            "portfolio website",
            "personal website",
        ],
    ),
    (
        "linkedin",
        "LinkedIn URL",
        &["linkedin", "linkedin profile"],
    ),
    ("github", "GitHub URL", &["github", "github profile"]),
    (
        "projects",
        "Projects",
        &["projects", "project information", "project details"],
    ),
    (
        "bio",
        "Professional summary",
        &[
            "bio",
            "summary",
            "about you",
            "professional summary",
            "about",
        ],
    ),
];

fn profile_tokens(text: &str) -> std::collections::HashSet<String> {
    text.to_lowercase()
        .split(|c: char| !c.is_ascii_alphanumeric())
        .filter(|t| t.len() > 1)
        .map(str::to_string)
        .collect()
}

/// Map a form label to a saved profile field with a value, same scoring as
/// `profile.match_field`.
pub fn match_profile_field(
    label: &str,
    profile: &std::collections::HashMap<String, String>,
) -> Option<String> {
    if label.is_empty() {
        return None;
    }
    let lowered = label.to_lowercase();
    let text = lowered.trim().trim_end_matches(['*', ':']).trim();
    let want = profile_tokens(text);
    let mut best_key: Option<String> = None;
    let mut best_score = 0usize;
    for (key, field_label, extra) in PROFILE_FIELDS {
        let has_value = profile.get(key).map(|v| !v.is_empty()).unwrap_or(false);
        if !has_value {
            continue;
        }
        let mut aliases = vec![key.replace('_', " "), field_label.to_lowercase()];
        aliases.extend(extra.iter().map(|s| (*s).to_string()));
        let mut score = 0usize;
        for alias in aliases {
            let alias_low = alias.to_lowercase();
            if text == alias_low {
                score = score.max(100);
            } else if alias_low.contains(text) || text.contains(&alias_low) {
                score = score.max(60);
            }
            let overlap = want.intersection(&profile_tokens(&alias_low)).count();
            score = score.max(overlap * 10);
        }
        if score > best_score {
            best_key = Some(key.to_string());
            best_score = score;
        }
    }
    if best_score >= 20 {
        best_key
    } else {
        None
    }
}

async fn load_user_profile(
    store: &Store,
) -> Result<std::collections::HashMap<String, String>, String> {
    let raw = store
        .get_setting("user_profile")
        .await
        .map_err(|e| format!("Could not read the saved user profile: {e}"))?;
    let value = raw
        .and_then(|text| serde_json::from_str::<Value>(&text).ok())
        .unwrap_or_else(|| json!({}));
    let obj = value.as_object();
    let mut profile = std::collections::HashMap::new();
    for (key, _, _) in PROFILE_FIELDS {
        let text = obj
            .and_then(|o| o.get(key))
            .map(|v| match v {
                Value::String(s) => s.clone(),
                Value::Number(n) => n.to_string(),
                Value::Bool(b) => b.to_string(),
                _ => String::new(),
            })
            .unwrap_or_default();
        profile.insert(key.to_string(), text);
    }
    Ok(profile)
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

const FILL_FIELDS_JS: &str = r#"(() => {
  const out = [];
  let i = 0;
  const labels = (el) => {
    const parts = [];
    if (el.labels) for (const l of el.labels) parts.push(l.innerText || l.textContent || '');
    if (el.getAttribute('aria-label')) parts.push(el.getAttribute('aria-label'));
    if (el.getAttribute('placeholder')) parts.push(el.getAttribute('placeholder'));
    if (el.getAttribute('name')) parts.push(el.getAttribute('name'));
    if (el.id) {
      const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (l) parts.push(l.innerText || l.textContent || '');
    }
    const parent = el.closest('label, .form-group, .field, div');
    if (parent && !parts.length) parts.push((parent.innerText || '').slice(0, 80));
    return parts.join(' ').replace(/\s+/g, ' ').trim();
  };
  document.querySelectorAll('input, textarea, select').forEach((el) => {
    const type = (el.getAttribute('type') || 'text').toLowerCase();
    const style = window.getComputedStyle(el);
    if (el.disabled || el.readOnly || type === 'hidden' || type === 'submit' || type === 'button' ||
        type === 'checkbox' || type === 'radio' || type === 'file' || style.display === 'none' ||
        style.visibility === 'hidden' || el.offsetParent === null) return;
    el.setAttribute('data-loop-field', String(i));
    out.push({ index: i, tag: el.tagName.toLowerCase(), type, label: labels(el),
               name: el.getAttribute('name') || '', id: el.id || '' });
    i++;
  });
  return out;
})()"#;

fn short_chars(text: &str, limit: usize) -> String {
    text.chars().take(limit).collect()
}

async fn fill_form(cdp: &mut Cdp, store: &Store) -> Result<(Vec<Value>, Vec<Value>), String> {
    let profile = load_user_profile(store).await?;
    let fields_value = cdp
        .evaluate(FILL_FIELDS_JS)
        .await
        .map_err(|e| format!("Could not read form fields: {e}"))?;
    let fields = fields_value.as_array().cloned().unwrap_or_default();
    let mut filled: Vec<Value> = Vec::new();
    let mut missing: Vec<Value> = Vec::new();
    for field in &fields {
        let pick = |key: &str| -> String {
            field
                .get(key)
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .unwrap_or("")
                .to_string()
        };
        let label = [pick("label"), pick("name"), pick("id")]
            .into_iter()
            .find(|s| !s.is_empty())
            .unwrap_or_default();
        let label_short = short_chars(&label, 100);
        let Some(key) = match_profile_field(&label, &profile) else {
            missing.push(json!({ "label": label_short }));
            continue;
        };
        let value = profile.get(&key).cloned().unwrap_or_default();
        let index = field.get("index").and_then(Value::as_u64).unwrap_or(0);
        let selector = format!("[data-loop-field=\"{index}\"]");
        let tag = field.get("tag").and_then(Value::as_str).unwrap_or("");
        let result = if tag == "select" {
            let script = format!(
                "(() => {{ const el = document.querySelector({}); if (!el) return 'not_found'; const want = {}; const low = want.toLowerCase(); const opts = [...el.options]; const opt = opts.find(o => (o.textContent || '').trim() === want) || opts.find(o => (o.textContent || '').trim().toLowerCase() === low) || opts.find(o => o.value === want); if (!opt) return 'no_option'; el.value = opt.value; el.dispatchEvent(new Event('input', {{bubbles:true}})); el.dispatchEvent(new Event('change', {{bubbles:true}})); return 'ok'; }})()",
                js_string(&selector),
                js_string(&value)
            );
            match cdp.evaluate(&script).await {
                Ok(Value::String(state)) if state == "ok" => Ok(()),
                Ok(Value::String(state)) => Err(state),
                Ok(_) => Err("unexpected result".to_string()),
                Err(e) => Err(e),
            }
        } else {
            type_into(cdp, &selector, &value).await.map(|_| ())
        };
        match result {
            Ok(()) => {
                let preview = if key == "phone" || key == "postal_code" {
                    let mut text = short_chars(&value, 3);
                    text.push('…');
                    text
                } else {
                    short_chars(&value, 80)
                };
                filled.push(json!({
                    "field": label_short,
                    "profile_key": key,
                    "value_preview": preview,
                }));
            }
            Err(error) => missing.push(json!({
                "label": label_short,
                "error": short_chars(&error, 120),
            })),
        }
    }
    Ok((filled, missing))
}

async fn run_one(store: &Store, cdp: &mut Cdp, action: &Value) -> Result<Value, String> {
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
        "fill_form" => {
            let (filled, missing) = fill_form(cdp, store).await?;
            let count = filled.len();
            Ok(json!({
                "action": "fill_form",
                "ok": true,
                "filled": filled,
                "missing": missing,
                "verification": format!(
                    "{count} field(s) filled from the saved profile; not submitted"
                ),
                "review_required": true,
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
        let supported = kind == "open_app"
            || kind == "desktop_screenshot"
            || BROWSER_ACTIONS.contains(&kind)
            || DESKTOP_ACTIONS.contains(&kind);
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
            BROWSER_ACTIONS.contains(&kind)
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
        if kind == "desktop_screenshot" {
            let dir = LoopPaths::discover().root.join("reports");
            if let Err(error) = std::fs::create_dir_all(&dir) {
                results.push(json!({
                    "action": "desktop_screenshot",
                    "ok": false,
                    "error": format!("Could not create the reports folder: {error}"),
                }));
                break;
            }
            let path = dir.join(format!(
                "desktop_{}.png",
                chrono::Utc::now().timestamp_millis()
            ));
            match crate::computer::take_screenshot(&path) {
                Ok(_) => results.push(json!({
                    "action": "desktop_screenshot",
                    "ok": true,
                    "path": path.to_string_lossy().to_string(),
                    "verification": "file written",
                })),
                Err(error) => {
                    results.push(json!({
                        "action": "desktop_screenshot",
                        "ok": false,
                        "error": error,
                    }));
                    break;
                }
            }
            continue;
        }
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
        if DESKTOP_ACTIONS.contains(&kind) {
            let target = action.get("target").and_then(Value::as_str).unwrap_or("");
            let value = action.get("value").and_then(Value::as_str).unwrap_or("");
            let description = action
                .get("description")
                .and_then(Value::as_str)
                .unwrap_or("");
            let outcome = match kind {
                "switch_window" | "focus_window" => {
                    crate::desktop::focus_window(if target.is_empty() { value } else { target })
                        .map(|res| {
                            with_fields(json!({"action": kind, "target": target, "ok": true}), &res)
                        })
                }
                "desktop_click" => crate::desktop::parse_xy(target, value)
                    .and_then(|(x, y)| {
                        crate::desktop::click(
                            x,
                            y,
                            description.to_ascii_lowercase().contains("double"),
                            "left",
                        )
                    })
                    .map(|res| {
                        let mut out =
                            with_fields(json!({"action": "desktop_click", "ok": true}), &res);
                        out["verification"] = json!("click sent");
                        out
                    }),
                "desktop_type" => crate::desktop::type_text(value).map(|res| {
                    let mut out = with_fields(json!({"action": "desktop_type", "ok": true}), &res);
                    out["verification"] = json!("text typed");
                    out
                }),
                "desktop_press" => crate::desktop::press(value).map(|res| {
                    let mut out = with_fields(json!({"action": "desktop_press", "ok": true}), &res);
                    out["verification"] = json!("keys sent");
                    out
                }),
                "desktop_scroll" => crate::desktop::parse_scroll_amount(value)
                    .and_then(crate::desktop::scroll)
                    .map(|res| with_fields(json!({"action": "desktop_scroll", "ok": true}), &res)),
                "save_document" => crate::desktop::save_document(value)
                    .map(|res| with_fields(json!({"action": "save_document", "ok": true}), &res)),
                "uia_invoke" => {
                    crate::desktop::uia_invoke(if target.is_empty() { value } else { target }).map(
                        |res| {
                            let mut out =
                                with_fields(json!({"action": "uia_invoke", "ok": true}), &res);
                            out["verification"] = json!("UI element invoked");
                            out
                        },
                    )
                }
                "uia_set_value" => crate::desktop::uia_set_value(target, value).map(|res| {
                    let mut out = with_fields(json!({"action": "uia_set_value", "ok": true}), &res);
                    out["verification"] = json!("UI value set");
                    out
                }),
                _ => Err(format!("Unsupported computer action: {kind}")),
            };
            match outcome {
                Ok(result) => results.push(result),
                Err(error) => {
                    results.push(json!({
                        "action": kind,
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
        match run_one(store, &mut browser.cdp, action).await {
            Ok(result) => {
                let ok = result.get("ok").and_then(Value::as_bool).unwrap_or(true);
                results.push(result);
                if !ok || kind == "fill_form" {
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

/// Merge the fields of `extra` into `base`.
fn with_fields(mut base: Value, extra: &Value) -> Value {
    if let (Some(map), Some(extra_map)) = (base.as_object_mut(), extra.as_object()) {
        for (key, value) in extra_map {
            map.insert(key.clone(), value.clone());
        }
    }
    base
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
    fn matches_profile_fields_like_python() {
        let mut profile = std::collections::HashMap::new();
        profile.insert("full_name".to_string(), "Ada Lovelace".to_string());
        profile.insert("email".to_string(), "ada@example.com".to_string());
        profile.insert("phone".to_string(), "123456".to_string());
        assert_eq!(
            match_profile_field("Full name", &profile).as_deref(),
            Some("full_name")
        );
        assert_eq!(
            match_profile_field("Email address *", &profile).as_deref(),
            Some("email")
        );
        assert_eq!(
            match_profile_field("Phone number", &profile).as_deref(),
            Some("phone")
        );
        assert_eq!(match_profile_field("Favorite color", &profile), None);
        assert_eq!(match_profile_field("", &profile), None);
        profile.insert("full_name".to_string(), String::new());
        assert_eq!(match_profile_field("Name", &profile), None);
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
                let body = r#"<!doctype html><html><head><title>Loop browser test</title></head><body style="height:2000px"><input id="name"><input id="email" placeholder="Email address"><input id="color" placeholder="Favorite color"><button id="go" onclick="document.getElementById('out').textContent=document.getElementById('name').value">Go</button><div id="out"></div><a id="next" href="/next">Next</a></body></html>"#;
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

        // Fill visible form fields from the saved user profile.
        store
            .set_setting(
                "user_profile",
                &json!({
                    "full_name": "Ada Lovelace",
                    "email": "ada@example.com",
                    "phone": "1234567890"
                })
                .to_string(),
            )
            .await
            .unwrap();
        let fill_actions = vec![
            json!({"type": "navigate", "target": format!("http://{addr}/")}),
            json!({"type": "fill_form"}),
        ];
        let fill_results = run(&store, &fill_actions, false).await.unwrap();
        assert_eq!(fill_results.len(), 2, "{fill_results:?}");
        let fill = &fill_results[1];
        assert_eq!(fill["ok"], true, "{fill:?}");
        assert_eq!(fill["review_required"], true);
        let filled = fill["filled"].as_array().unwrap();
        assert_eq!(filled.len(), 2, "{fill:?}");
        assert_eq!(filled[0]["profile_key"], "full_name");
        assert_eq!(filled[0]["value_preview"], "Ada Lovelace");
        assert_eq!(filled[1]["profile_key"], "email");
        let missing = fill["missing"].as_array().unwrap();
        assert_eq!(missing.len(), 1, "{fill:?}");
        assert_eq!(missing[0]["label"], "Favorite color");
        server.abort();
        let _ = std::fs::remove_dir_all(&data_dir);
    }
}
