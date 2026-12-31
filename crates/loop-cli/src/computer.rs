//! `/computer` — local computer permissions, profiles and runtime.
//!
//! Ports `backend/computer/permissions.py`, `local_runtime.py`, the profile
//! part of `backend/operator/context.py` and the `status`, `permissions`, `on`,
//! `off`, `stop`, `url`, `app`, `folder`, `screenshots`, `applications`,
//! `profiles`, `windows`, `open`, `screenshot`, `local` and `inspect`
//! subcommands of `_cmd_computer`, plus `plan` (the deterministic browser
//! action planner from `adapter.py`). Browser runs need the Python browser
//! runtime; they are not ported.

use std::path::{Path, PathBuf};
use std::process::Command;

use loop_core::LoopPaths;

use crate::{db_now, json_setting, new_hex_id, read_db, sql_text, write_db};

const SECRET_WORDS: [&str; 12] = [
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "otp",
    "cvv",
    "card",
    "ssn",
    "credential",
    "private_key",
];

const APP_ALIASES: [(&str, &[&str]); 16] = [
    ("chrome", &["chrome", "Google Chrome"]),
    ("google chrome", &["chrome", "Google Chrome"]),
    ("edge", &["msedge", "Microsoft Edge"]),
    ("firefox", &["firefox", "Firefox"]),
    ("notepad", &["notepad", "Notepad"]),
    ("word", &["winword", "Microsoft Word"]),
    ("microsoft word", &["winword", "Microsoft Word"]),
    ("excel", &["excel", "Microsoft Excel"]),
    ("powerpoint", &["powerpnt", "Microsoft PowerPoint"]),
    ("calculator", &["calc", "Calculator"]),
    ("explorer", &["explorer", "File Explorer"]),
    ("vscode", &["code", "Visual Studio Code"]),
    ("vs code", &["code", "Visual Studio Code"]),
    ("terminal", &["wt", "Windows Terminal"]),
    ("cmd", &["cmd"]),
    ("paint", &["mspaint", "Paint"]),
];

const CAPTURE_PS1: &str = r#"param([string]$OutFile)
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$bounds = [System.Windows.Forms.SystemInformation]::VirtualScreen
$bmp = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height
$gfx = [System.Drawing.Graphics]::FromImage($bmp)
try {
    $gfx.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size)
    $bmp.Save($OutFile, [System.Drawing.Imaging.ImageFormat]::Png)
} finally {
    $gfx.Dispose()
    $bmp.Dispose()
}
"#;

const WINDOWS_PS1: &str = "Get-Process | Where-Object { $_.MainWindowTitle } | \
Select-Object Id,ProcessName,MainWindowTitle | ConvertTo-Json -Compress";

fn list_of(cfg: &serde_json::Map<String, serde_json::Value>, key: &str) -> Vec<String> {
    cfg.get(key)
        .and_then(|v| v.as_array())
        .map(|list| {
            list.iter()
                .map(|v| v.as_str().unwrap_or("").trim().to_string())
                .filter(|s| !s.is_empty())
                .collect()
        })
        .unwrap_or_default()
}

fn sorted_unique(mut items: Vec<String>) -> Vec<String> {
    items.sort();
    items.dedup();
    items
}

fn print_list(label: &str, items: &[String], empty: &str) {
    let text = if items.is_empty() {
        empty.to_string()
    } else {
        items.join(", ")
    };
    println!("{label}: {text}");
}

fn looks_secret(text: &str) -> bool {
    let low = text.to_ascii_lowercase();
    SECRET_WORDS.iter().any(|w| low.contains(w))
}

fn json_literal(value: &serde_json::Value) -> String {
    sql_text(&value.to_string())
}

pub(crate) async fn audit(
    store: &loop_storage::Store,
    actor: &str,
    action: &str,
    detail: &serde_json::Value,
) {
    let sql = format!(
        "insert into audit_log (id, actor, action, detail, created_at) values ({}, {}, {}, {}, {})",
        sql_text(&new_hex_id()),
        sql_text(actor),
        sql_text(action),
        json_literal(detail),
        sql_text(&db_now())
    );
    let _ = store.execute(&sql).await;
}

// ------------------------------------------------------------------ context

async fn load_context(store: &loop_storage::Store) -> serde_json::Map<String, serde_json::Value> {
    let mut merged = serde_json::Map::new();
    for (key, value) in [
        ("apps", serde_json::json!([])),
        ("folders", serde_json::json!([])),
        ("urls", serde_json::json!([])),
        ("browser", serde_json::json!("")),
        ("workspace", serde_json::json!("")),
        ("projects", serde_json::json!([])),
        ("patterns", serde_json::json!([])),
        ("notes", serde_json::json!([])),
    ] {
        merged.insert(key.into(), value);
    }
    for (key, value) in json_setting(store, "operator_context").await {
        merged.insert(key, value);
    }
    for key in ["apps", "folders", "urls", "projects", "patterns", "notes"] {
        let list: Vec<String> = merged
            .get(key)
            .and_then(|v| v.as_array())
            .map(|items| {
                items
                    .iter()
                    .map(|v| v.as_str().unwrap_or("").to_string())
                    .filter(|s| !s.trim().is_empty() && !looks_secret(s))
                    .collect()
            })
            .unwrap_or_default();
        merged.insert(key.into(), serde_json::json!(list));
    }
    for key in ["browser", "workspace"] {
        let mut text = merged
            .get(key)
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        if looks_secret(&text) {
            text.clear();
        }
        merged.insert(key.into(), serde_json::Value::String(text));
    }
    merged
}

async fn save_context(
    store: &loop_storage::Store,
    current: serde_json::Map<String, serde_json::Value>,
    values: &serde_json::Map<String, serde_json::Value>,
    audit_keys: &[String],
) -> Result<serde_json::Map<String, serde_json::Value>, String> {
    let mut next = current;
    for (key, value) in values {
        if ![
            "apps",
            "folders",
            "urls",
            "browser",
            "workspace",
            "projects",
            "patterns",
            "notes",
        ]
        .contains(&key.as_str())
        {
            continue;
        }
        if ["apps", "folders", "urls", "projects", "patterns", "notes"].contains(&key.as_str()) {
            let list: Vec<String> = value
                .as_array()
                .map(|items| {
                    items
                        .iter()
                        .map(|v| v.as_str().unwrap_or("").trim().to_string())
                        .filter(|s| !s.is_empty() && !looks_secret(s))
                        .collect()
                })
                .unwrap_or_default();
            next.insert(key.clone(), serde_json::json!(sorted_unique(list)));
        } else {
            let text = value.as_str().unwrap_or("").trim().to_string();
            if looks_secret(&text) {
                return Err("Refusing to store credential-like text in computer memory".into());
            }
            next.insert(key.clone(), serde_json::Value::String(text));
        }
    }
    let text = serde_json::Value::Object(next.clone()).to_string();
    store
        .set_setting("operator_context", &text)
        .await
        .map_err(|e| e.to_string())?;
    audit(
        store,
        "operator",
        "operator.context.update",
        &serde_json::json!({ "keys": audit_keys }),
    )
    .await;
    Ok(next)
}

// ----------------------------------------------------------------- profiles

struct Profile {
    id: String,
    name: String,
    kind: String,
    browser: String,
    workspace: String,
    apps: Vec<String>,
    folders: Vec<String>,
    urls: Vec<String>,
}

fn list_profiles(rows: &[Vec<String>]) -> Vec<Profile> {
    let parse_list = |text: &str| -> Vec<String> {
        serde_json::from_str::<Vec<String>>(text).unwrap_or_default()
    };
    rows.iter()
        .map(|r| Profile {
            id: r.first().cloned().unwrap_or_default(),
            name: r.get(1).cloned().unwrap_or_default(),
            kind: r.get(2).cloned().unwrap_or_default(),
            browser: r.get(3).cloned().unwrap_or_default(),
            workspace: r.get(4).cloned().unwrap_or_default(),
            apps: parse_list(r.get(5).map(String::as_str).unwrap_or("[]")),
            folders: parse_list(r.get(6).map(String::as_str).unwrap_or("[]")),
            urls: parse_list(r.get(7).map(String::as_str).unwrap_or("[]")),
        })
        .collect()
}

async fn fetch_profiles(store: &loop_storage::Store) -> Vec<Profile> {
    let rows = store
        .query_text(
            "select id, name, kind, coalesce(browser,''), coalesce(workspace,''), \
             coalesce(apps,'[]'), coalesce(folders,'[]'), coalesce(urls,'[]') \
             from operator_profiles order by name",
        )
        .await
        .unwrap_or_default();
    list_profiles(&rows)
}

fn find_profile<'a>(profiles: &'a [Profile], reference: &str) -> Option<&'a Profile> {
    let low = reference.to_ascii_lowercase();
    profiles
        .iter()
        .find(|p| p.id == reference)
        .or_else(|| profiles.iter().find(|p| p.id.starts_with(reference)))
        .or_else(|| profiles.iter().find(|p| p.name.to_ascii_lowercase() == low))
}

// ------------------------------------------------------------ local runtime

pub(crate) fn find_in_path(name: &str) -> Option<PathBuf> {
    let path = std::env::var_os("PATH")?;
    let exts: Vec<String> = if cfg!(windows) {
        std::env::var("PATHEXT")
            .unwrap_or_else(|_| ".EXE;.CMD;.BAT;.COM".into())
            .split(';')
            .filter(|e| !e.is_empty())
            .map(|e| e.to_ascii_lowercase())
            .collect()
    } else {
        vec![String::new()]
    };
    for dir in std::env::split_paths(&path) {
        let candidate = dir.join(name);
        if candidate.is_file() {
            return Some(candidate);
        }
        for ext in &exts {
            let mut with_ext = candidate.clone().into_os_string();
            with_ext.push(ext);
            let with_ext = PathBuf::from(with_ext);
            if with_ext.is_file() {
                return Some(with_ext);
            }
        }
    }
    None
}

pub(crate) fn powershell() -> Option<PathBuf> {
    if cfg!(windows) {
        find_in_path("powershell.exe").or_else(|| find_in_path("powershell"))
    } else {
        find_in_path("pwsh")
    }
}

fn screenshot_backend() -> String {
    if powershell().is_some() {
        return "powershell".into();
    }
    for tool in ["scrot", "gnome-screenshot", "import", "grim"] {
        if find_in_path(tool).is_some() {
            return tool.into();
        }
    }
    String::new()
}

fn window_backend() -> String {
    if powershell().is_some() {
        return "powershell".into();
    }
    if find_in_path("wmctrl").is_some() {
        return "wmctrl".into();
    }
    String::new()
}

fn path_allowed(path: &Path, folders: &[String]) -> bool {
    let Ok(target) = std::fs::canonicalize(path) else {
        return false;
    };
    for folder in folders {
        let Ok(root) = std::fs::canonicalize(folder) else {
            continue;
        };
        if target == root || target.starts_with(&root) {
            return true;
        }
    }
    false
}

pub(crate) fn list_windows_raw() -> Result<Vec<(String, String, String)>, String> {
    if let Some(ps) = powershell() {
        let output = Command::new(ps)
            .args(["-NoProfile", "-Command", WINDOWS_PS1])
            .output()
            .map_err(|e| format!("Window listing failed: {e}"))?;
        if !output.status.success() {
            let err = String::from_utf8_lossy(&output.stderr);
            return Err(format!(
                "Window listing failed: {}",
                err.trim().chars().take(300).collect::<String>()
            ));
        }
        let raw = String::from_utf8_lossy(&output.stdout).trim().to_string();
        if raw.is_empty() {
            return Ok(Vec::new());
        }
        let value: serde_json::Value = serde_json::from_str(&raw).map_err(|_| {
            format!(
                "Window listing returned non-JSON output: {}",
                raw.chars().take(200).collect::<String>()
            )
        })?;
        let items: Vec<&serde_json::Value> = match &value {
            serde_json::Value::Array(list) => list.iter().collect(),
            other => vec![other],
        };
        return Ok(items
            .into_iter()
            .filter_map(|row| {
                let title = row
                    .get("MainWindowTitle")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
                if title.is_empty() {
                    return None;
                }
                let id = match row.get("Id") {
                    Some(serde_json::Value::Number(n)) => n.to_string(),
                    Some(serde_json::Value::String(s)) => s.clone(),
                    _ => String::new(),
                };
                let app = row
                    .get("ProcessName")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
                Some((id, app, title))
            })
            .collect());
    }
    if find_in_path("wmctrl").is_some() {
        let output = Command::new("wmctrl")
            .arg("-lp")
            .output()
            .map_err(|e| format!("Window listing failed: {e}"))?;
        if !output.status.success() {
            let err = String::from_utf8_lossy(&output.stderr);
            return Err(format!(
                "Window listing failed: {}",
                err.trim().chars().take(300).collect::<String>()
            ));
        }
        let text = String::from_utf8_lossy(&output.stdout);
        let mut rows = Vec::new();
        for line in text.lines() {
            let parts: Vec<&str> = line.splitn(4, char::is_whitespace).collect();
            if parts.len() == 4 {
                rows.push((
                    parts[0].to_string(),
                    parts[2].to_string(),
                    parts[3].trim().to_string(),
                ));
            }
        }
        return Ok(rows);
    }
    Err("No window-listing backend found. Install wmctrl (Linux) or run LOOP on Windows with PowerShell.".into())
}

fn open_with_shell(target: &str) -> Result<(), String> {
    let status = if cfg!(windows) {
        Command::new("cmd")
            .args(["/C", "start", "", target])
            .status()
    } else if find_in_path("xdg-open").is_some() {
        Command::new("xdg-open").arg(target).status()
    } else {
        return Err("No browser accepted the URL on this machine.".into());
    };
    match status {
        Ok(s) if s.success() => Ok(()),
        _ => Err("No browser accepted the URL on this machine.".into()),
    }
}

fn resolve_app(raw: &str) -> Result<String, String> {
    let raw = raw.trim().trim_matches('"').trim_matches('\'').to_string();
    if raw.is_empty() {
        return Err("An application name is required".into());
    }
    if Path::new(&raw).is_file() {
        return Ok(raw);
    }
    let candidates: Vec<&str> = APP_ALIASES
        .iter()
        .find(|(key, _)| *key == raw.to_ascii_lowercase())
        .map(|(_, list)| list.to_vec())
        .unwrap_or_else(|| vec![raw.as_str()]);
    for candidate in &candidates {
        if let Some(exe) = find_in_path(candidate) {
            return Ok(exe.display().to_string());
        }
    }
    if cfg!(windows) {
        let local = std::env::var("LOCALAPPDATA").unwrap_or_default();
        let program = std::env::var("PROGRAMFILES").unwrap_or_default();
        let program86 = std::env::var("PROGRAMFILES(X86)").unwrap_or_default();
        let windir = std::env::var("WINDIR").unwrap_or_else(|_| "C:/Windows".into());
        let known: [(&str, Vec<String>); 8] = [
            (
                "chrome",
                vec![
                    format!("{program}/Google/Chrome/Application/chrome.exe"),
                    format!("{program86}/Google/Chrome/Application/chrome.exe"),
                    format!("{local}/Google/Chrome/Application/chrome.exe"),
                ],
            ),
            (
                "edge",
                vec![
                    format!("{program86}/Microsoft/Edge/Application/msedge.exe"),
                    format!("{program}/Microsoft/Edge/Application/msedge.exe"),
                ],
            ),
            (
                "firefox",
                vec![
                    format!("{program}/Mozilla Firefox/firefox.exe"),
                    format!("{program86}/Mozilla Firefox/firefox.exe"),
                ],
            ),
            (
                "word",
                vec![
                    format!("{program}/Microsoft Office/root/Office16/WINWORD.EXE"),
                    format!("{program86}/Microsoft Office/root/Office16/WINWORD.EXE"),
                ],
            ),
            (
                "excel",
                vec![
                    format!("{program}/Microsoft Office/root/Office16/EXCEL.EXE"),
                    format!("{program86}/Microsoft Office/root/Office16/EXCEL.EXE"),
                ],
            ),
            (
                "powerpoint",
                vec![
                    format!("{program}/Microsoft Office/root/Office16/POWERPNT.EXE"),
                    format!("{program86}/Microsoft Office/root/Office16/POWERPNT.EXE"),
                ],
            ),
            ("notepad", vec![format!("{windir}/System32/notepad.exe")]),
            (
                "vscode",
                vec![
                    format!("{local}/Programs/Microsoft VS Code/Code.exe"),
                    format!("{program}/Microsoft VS Code/Code.exe"),
                ],
            ),
        ];
        let lower_candidates: Vec<String> =
            candidates.iter().map(|c| c.to_ascii_lowercase()).collect();
        for (key, paths) in &known {
            if raw.to_ascii_lowercase() == *key || lower_candidates.iter().any(|c| c == key) {
                for path in paths {
                    if Path::new(path).is_file() {
                        return Ok(path.clone());
                    }
                }
            }
        }
    }
    Err(format!(
        "Application '{raw}' was not found. Install it or use its full path."
    ))
}

pub(crate) fn take_screenshot(destination: &Path) -> Result<String, String> {
    let backend = screenshot_backend();
    if backend == "powershell" {
        let ps = powershell().ok_or_else(|| "PowerShell is not available.".to_string())?;
        let script = std::env::temp_dir().join(format!("loop-capture-{}.ps1", new_hex_id()));
        std::fs::write(&script, CAPTURE_PS1).map_err(|e| format!("Screenshot failed: {e}"))?;
        let output = Command::new(ps)
            .args(["-NoProfile", "-ExecutionPolicy", "Bypass", "-File"])
            .arg(&script)
            .arg("-OutFile")
            .arg(destination)
            .output();
        let _ = std::fs::remove_file(&script);
        let output = output.map_err(|e| format!("Screenshot failed: {e}"))?;
        if !output.status.success() || !destination.is_file() {
            let stderr = String::from_utf8_lossy(&output.stderr);
            let stdout = String::from_utf8_lossy(&output.stdout);
            let text = if !stderr.trim().is_empty() {
                stderr.trim().to_string()
            } else {
                stdout.trim().to_string()
            };
            return Err(format!(
                "Screenshot failed: {}",
                text.chars().take(300).collect::<String>()
            ));
        }
        return Ok(backend);
    }
    let mut command = match backend.as_str() {
        "scrot" => {
            let mut c = Command::new("scrot");
            c.args(["-o"]);
            c
        }
        "gnome-screenshot" => {
            let mut c = Command::new("gnome-screenshot");
            c.args(["-f"]);
            c
        }
        "import" => {
            let mut c = Command::new("import");
            c.args(["-window", "root"]);
            c
        }
        "grim" => Command::new("grim"),
        _ => {
            return Err(
                "No screenshot backend found. Install scrot, gnome-screenshot, ImageMagick or grim (Linux), or run LOOP on Windows with PowerShell."
                    .into(),
            )
        }
    };
    let output = command
        .arg(destination)
        .output()
        .map_err(|e| format!("Screenshot failed: {e}"))?;
    if !output.status.success() || !destination.is_file() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(format!(
            "Screenshot failed: {}",
            stderr.trim().chars().take(300).collect::<String>()
        ));
    }
    Ok(backend)
}

// ---------------------------------------------------------------- browser plan

const BROWSER_ACTION_TYPES: [&str; 10] = [
    "navigate",
    "search",
    "click",
    "type",
    "screenshot",
    "scroll",
    "wait",
    "press",
    "fill_form",
    "verify",
];

struct PlanPatterns {
    url: regex::Regex,
    bare_domain: regex::Regex,
    bare_domain_plain: regex::Regex,
    app: regex::Regex,
    browser: regex::Regex,
    search: regex::Regex,
    content: regex::Regex,
    content_fallback: regex::Regex,
    save: regex::Regex,
    fill_form: regex::Regex,
    fill_using: regex::Regex,
    click_quoted: regex::Regex,
    click_label: regex::Regex,
    type_into: regex::Regex,
    press: regex::Regex,
    wait: regex::Regex,
    scroll: regex::Regex,
    sensitive: regex::Regex,
}

fn plan_patterns() -> &'static PlanPatterns {
    static CELL: std::sync::OnceLock<PlanPatterns> = std::sync::OnceLock::new();
    CELL.get_or_init(|| {
        let build = |pattern: &str| regex::Regex::new(pattern).expect("plan pattern");
        PlanPatterns {
            url: build(r#"https?://[^\s\"'<>]+"#),
            bare_domain: build(
                r#"(?i)(?:^|\b)(?:go\s+to|open|visit|navigate\s+to|browse\s+to|load)\s+(?:the\s+)?(?:website\s+|site\s+|page\s+)?((?:[a-z0-9-]+\.)+[a-z]{2,})(/[^\s\"'<>]*)?"#,
            ),
            bare_domain_plain: build(
                r#"(?i)(?:^|\s)((?:[a-z0-9-]+\.)+(?:com|org|net|io|dev|ai|app|co|in|edu|gov|me|info|xyz)(/[^\s\"'<>]*)?)"#,
            ),
            app: build(
                r#"(?i)\b(?:open|launch|start)\s+(?:the\s+)?(microsoft word|word|microsoft excel|excel|powerpoint|notepad|calculator|paint|explorer|file explorer|vs code|vscode|visual studio code|outlook|teams)\b"#,
            ),
            browser: build(
                r#"(?i)\b(?:open|launch|start)\s+(?:the\s+)?(google chrome|chrome|microsoft edge|edge|firefox|browser)\b"#,
            ),
            search: build(
                r#"(?i)\bsearch(?:\s+(?:for|about))?\s+[\"']?(.+?)[\"']?(?:\s+on\s+(google|youtube|bing))?\s*$"#,
            ),
            content: build(r#"(?i)(?:with|containing|saying|that says|text)\s+[\"']([^\"']+)[\"']"#),
            content_fallback: build(
                r#"(?i)(?:create|make|write|new)\s+(?:a\s+)?(?:new\s+)?(?:document|file|note)\s*(?:with|containing|saying)?\s*[:\-]?\s*(.+?)(?:\s+and\s+save|\s+in\s+|$)"#,
            ),
            save: build(
                r#"(?i)(?:save\s+(?:it\s+)?(?:as|to)\s+|file\s+name\s+)[\"']?([^\s\"']+)[\"']?"#,
            ),
            fill_form: build(r"\b(fill|complete|populate)\b"),
            fill_using: build(r"\bfill\b.*\busing my\b"),
            click_quoted: build(r#"(?i)click(?:\s+on)?\s+[\"'`]([^\"'`]+)[\"'`]"#),
            click_label: build(
                r#"(?i)click\s+(?:the\s+)?(?:button\s+|link\s+)?([A-Za-z][A-Za-z0-9 ]{1,40}?)(?:\s+button|\s+link)?(?:\s*$|,|\.)"#,
            ),
            type_into: build(
                r#"(?i)type\s+[\"'`]([^\"'`]*)[\"'`]\s+(?:into|in)\s+[\"'`]([^\"'`]+)[\"'`]"#,
            ),
            press: build(r#"(?i)press\s+[\"'`]([^\"'`]+)[\"'`]"#),
            wait: build(r#"(?i)\bwait\s+(\d+(?:\.\d+)?)\s*(?:s|sec|secs|second|seconds)?\b"#),
            scroll: build(r#"(?i)\bscroll\s+(down|up)(?:\s+(\d+))?"#),
            sensitive: build(
                r#"(?i)\b(submit|send|pay|buy|purchase|delete|remove|install|checkout|order|confirm booking)\b"#,
            ),
        }
    })
}

fn plan_action(kind: &str, target: &str, value: &str, description: &str) -> serde_json::Value {
    serde_json::json!({
        "type": kind,
        "target": target,
        "value": value,
        "description": description,
        "sensitive": false,
    })
}

fn with_sensitive(mut action: serde_json::Value, sensitive: bool) -> serde_json::Value {
    if let Some(obj) = action.as_object_mut() {
        obj.insert("sensitive".into(), serde_json::Value::Bool(sensitive));
    }
    action
}

fn format_number(value: f64) -> String {
    if (value.fract()).abs() < f64::EPSILON {
        format!("{}", value as i64)
    } else {
        let text = format!("{value}");
        text.trim_end_matches('0').trim_end_matches('.').to_string()
    }
}

/// Turn a plain-language instruction into browser actions, using the same
/// deterministic rules as `PlaywrightAdapter.plan` in `adapter.py`.
pub fn plan_browser_actions(instruction: &str) -> Vec<serde_json::Value> {
    let p = plan_patterns();
    let text = instruction.trim();
    let low = text.to_lowercase();
    let mut actions: Vec<serde_json::Value> = Vec::new();

    let mut url = String::new();
    if let Some(m) = p.url.find(text) {
        url = m
            .as_str()
            .trim_end_matches(|c: char| ").,;".contains(c))
            .to_string();
    } else if let Some(c) = p.bare_domain.captures(text) {
        let host = c
            .get(1)
            .map(|m| m.as_str().to_lowercase())
            .unwrap_or_default();
        let path = c.get(2).map(|m| m.as_str()).unwrap_or("");
        url = format!("https://{host}{path}");
    } else if let Some(c) = p.bare_domain_plain.captures(text) {
        let skip_words = ["word", "excel", "notepad", "document", "file", "folder"];
        let blocked = skip_words.iter().any(|w| low.contains(w));
        if !blocked {
            let host = c
                .get(1)
                .map(|m| m.as_str().to_lowercase())
                .unwrap_or_default();
            let path = c.get(2).map(|m| m.as_str()).unwrap_or("");
            url = format!("https://{host}{path}");
        }
    }

    let app_match = p.app.captures(text);
    let browser_match = p.browser.captures(text);

    if let Some(c) = &browser_match {
        if url.is_empty() {
            let name = c
                .get(1)
                .map(|m| m.as_str().to_lowercase())
                .unwrap_or_default();
            let description = format!("Open {}", c.get(1).map(|m| m.as_str()).unwrap_or(""));
            actions.push(plan_action("open_app", &name, "", &description));
        }
    }

    if let Some(c) = &app_match {
        if url.is_empty() {
            let raw_app = c.get(1).map(|m| m.as_str()).unwrap_or("");
            let lower_app = raw_app.to_lowercase();
            let key = match lower_app.as_str() {
                "word" | "microsoft word" => "word",
                "excel" | "microsoft excel" => "excel",
                "explorer" | "file explorer" => "explorer",
                "vs code" | "vscode" | "visual studio code" => "vscode",
                other => other,
            };
            actions.push(plan_action("open_app", key, "", &format!("Open {raw_app}")));
        }
    }

    if let Some(c) = p.search.captures(text) {
        let query = c
            .get(1)
            .map(|m| m.as_str().trim().trim_end_matches('.').to_string())
            .unwrap_or_default();
        let engine = c
            .get(2)
            .map(|m| m.as_str().to_lowercase())
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| "google".to_string());
        if !query.is_empty() && !query.to_lowercase().starts_with("http") {
            let mut title = engine.clone();
            if let Some(first) = title.get_mut(0..1) {
                first.make_ascii_uppercase();
            }
            actions.push(plan_action(
                "search",
                &query,
                &engine,
                &format!("Search {title} for: {query}"),
            ));
            url.clear();
        }
    }

    if !url.is_empty() {
        actions.push(plan_action(
            "navigate",
            &url,
            "",
            &format!("Navigate to {url}"),
        ));
    }

    if app_match.is_some() && url.is_empty() && !low.contains("search") {
        let mut content = String::new();
        if let Some(c) = p.content.captures(text) {
            content = c.get(1).map(|m| m.as_str()).unwrap_or("").to_string();
        }
        if content.is_empty() {
            if let Some(c) = p.content_fallback.captures(text) {
                content = c
                    .get(1)
                    .map(|m| {
                        m.as_str()
                            .trim()
                            .trim_matches('"')
                            .trim_matches('\'')
                            .to_string()
                    })
                    .unwrap_or_default();
            }
        }
        if !content.is_empty() {
            actions.push(plan_action(
                "desktop_type",
                "",
                &content,
                "Write the document content",
            ));
        }
        if low.contains("save") {
            let path = p
                .save
                .captures(text)
                .and_then(|c| c.get(1))
                .map(|m| m.as_str().to_string())
                .unwrap_or_else(|| {
                    let reports = LoopPaths::discover().root.join("reports");
                    let stamp = chrono::Utc::now().format("%Y%m%d_%H%M%S");
                    reports
                        .join(format!("loop_document_{stamp}.txt"))
                        .display()
                        .to_string()
                });
            actions.push(plan_action(
                "save_document",
                "",
                &path,
                &format!("Save the document to {path}"),
            ));
        }
    }

    let fill_context = p.fill_form.is_match(&low)
        && (low.contains("form")
            || low.contains("document")
            || low.contains("application")
            || low.contains("field"))
        && (low.contains("profile")
            || low.contains("saved")
            || low.contains("my information")
            || low.contains("my details")
            || low.contains("my info")
            || low.contains("my data")
            || low.contains("approved"));
    if fill_context || p.fill_using.is_match(&low) {
        actions.push(plan_action(
            "fill_form",
            "",
            "",
            "Fill the form fields from the saved user profile",
        ));
    }

    for c in p.click_quoted.captures_iter(text) {
        let selector = c.get(1).map(|m| m.as_str().trim()).unwrap_or("");
        if !selector.is_empty() {
            let action = plan_action("click", selector, "", &format!("Click {selector}"));
            let sensitive = p.sensitive.is_match(selector);
            actions.push(with_sensitive(action, sensitive));
        }
    }

    for c in p.click_label.captures_iter(text) {
        let label = c.get(1).map(|m| m.as_str().trim()).unwrap_or("");
        if label.is_empty()
            || ["on", "the", "a", "an"].contains(&label.to_lowercase().as_str())
            || label.starts_with(['#', '.', '['])
        {
            continue;
        }
        if !label.contains(['#', '.', '[', '=']) {
            let already = actions.iter().any(|a| {
                a.get("type").and_then(|v| v.as_str()) == Some("click")
                    && a.get("target").and_then(|v| v.as_str()) == Some(label)
            });
            if !already {
                let target = format!("text={label}");
                let action = plan_action("click", &target, "", &format!("Click {label}"));
                let sensitive = p.sensitive.is_match(label);
                actions.push(with_sensitive(action, sensitive));
            }
        }
    }

    for c in p.type_into.captures_iter(text) {
        let value = c.get(1).map(|m| m.as_str()).unwrap_or("");
        let selector = c.get(2).map(|m| m.as_str().trim()).unwrap_or("");
        actions.push(plan_action(
            "type",
            selector,
            value,
            &format!("Type into {selector}"),
        ));
    }

    for c in p.press.captures_iter(text) {
        let key = c.get(1).map(|m| m.as_str().trim()).unwrap_or("");
        if !key.is_empty() {
            actions.push(plan_action("press", "", key, &format!("Press {key}")));
        }
    }

    if let Some(c) = p.wait.captures(text) {
        if let Some(secs) = c.get(1).and_then(|m| m.as_str().parse::<f64>().ok()) {
            let secs = secs.min(30.0);
            actions.push(plan_action(
                "wait",
                "",
                &format_number(secs),
                &format!("Wait {}s", format_number(secs)),
            ));
        }
    }

    if let Some(c) = p.scroll.captures(text) {
        let direction = c
            .get(1)
            .map(|m| m.as_str().to_lowercase())
            .unwrap_or_default();
        let px: i64 = c
            .get(2)
            .and_then(|m| m.as_str().parse::<i64>().ok())
            .unwrap_or(600);
        let value = if direction == "down" { px } else { -px };
        actions.push(plan_action(
            "scroll",
            "",
            &value.to_string(),
            &format!("Scroll {direction} {px}px"),
        ));
    }

    let has_browser = actions.iter().any(|a| {
        a.get("type")
            .and_then(|v| v.as_str())
            .map(|kind| BROWSER_ACTION_TYPES.contains(&kind))
            .unwrap_or(false)
    });
    if has_browser {
        actions.push(plan_action("screenshot", "", "", "Capture the page"));
    }
    if actions.is_empty() {
        actions.push(plan_action(
            "screenshot",
            "",
            "",
            "Capture the current page",
        ));
    }
    actions
}

async fn computer_plan(raw: &str, tokens: &[&str]) {
    let instruction = raw[tokens[0].len()..].trim();
    if instruction.is_empty() {
        println!("Usage: `/computer plan <instruction>`");
        return;
    }
    let actions = plan_browser_actions(instruction);
    println!("Browser plan");
    println!();
    for (i, action) in actions.iter().enumerate() {
        let kind = action.get("type").and_then(|v| v.as_str()).unwrap_or("");
        let target = action.get("target").and_then(|v| v.as_str()).unwrap_or("");
        let value = action.get("value").and_then(|v| v.as_str()).unwrap_or("");
        let detail = if !target.is_empty() { target } else { value };
        let description = action
            .get("description")
            .and_then(|v| v.as_str())
            .unwrap_or("");
        println!("{}. {kind} · {detail} · {description}", i + 1);
    }
    println!();
    println!("Run it with `/computer run <same instruction> --approve`.");
}

// ------------------------------------------------------------------ command

/// Save one or more fields of `computer_permissions` and print a summary.
async fn update(values: serde_json::Map<String, serde_json::Value>, message: &str) {
    let Some(store) = write_db().await else {
        println!("Could not open the database for writing.");
        return;
    };
    let mut cfg = json_setting(&store, "computer_permissions").await;
    for (key, value) in values {
        cfg.insert(key, value);
    }
    for key in ["apps", "folders", "urls"] {
        let list = sorted_unique(list_of(&cfg, key));
        cfg.insert(key.into(), serde_json::json!(list));
    }
    let text = serde_json::Value::Object(cfg).to_string();
    match store.set_setting("computer_permissions", &text).await {
        Ok(()) => println!("{message}"),
        Err(e) => println!("error: {e}"),
    }
}

/// Handle `/computer [status | on [site...] | off | stop | url <site> | app <name> | folder <path> | screenshots on|off | permissions | applications | profiles ... | windows | open <target> --approve | screenshot | local | inspect]`.
pub async fn computer_command(args: &str) {
    let raw = args.trim();
    let tokens: Vec<&str> = raw.split_whitespace().collect();
    let sub = tokens
        .first()
        .map(|t| t.to_ascii_lowercase())
        .unwrap_or_else(|| "status".to_string());
    let Some(store) = read_db().await else {
        println!("Could not open the database.");
        return;
    };
    let cfg = json_setting(&store, "computer_permissions").await;
    let enabled = cfg
        .get("enabled")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    let screenshots = cfg
        .get("allow_screenshots")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    let apps = list_of(&cfg, "apps");
    let folders = list_of(&cfg, "folders");
    let urls = list_of(&cfg, "urls");

    match sub.as_str() {
        "status" => {
            println!("Local computer");
            println!("- Enabled: {}", if enabled { "yes" } else { "no" });
            println!(
                "- Screen capture allowed: {}",
                if screenshots { "yes" } else { "no" }
            );
            print_list("- App allowlist", &apps, "—");
            print_list("- Folder allowlist", &folders, "—");
            print_list("- URL trusted sites (optional)", &urls, "any (no restriction)");
            let shot = screenshot_backend();
            let win = window_backend();
            println!(
                "- Screenshot backend: {}",
                if shot.is_empty() { "not available" } else { &shot }
            );
            println!(
                "- Window backend: {}",
                if win.is_empty() { "not available" } else { &win }
            );
            println!("- Browser automation: Chrome or Edge through the DevTools protocol (set LOOP_COMPUTER_HEADLESS=1 to hide the window)");
            println!();
            println!("Enable with `/computer on` (optionally followed by trusted sites) · add apps with `/computer app <name>` · allow screenshots with `/computer screenshots on`.");
        }
        "permissions" => {
            let value = serde_json::json!({
                "enabled": enabled,
                "apps": apps,
                "folders": folders,
                "urls": urls,
                "allow_screenshots": screenshots,
            });
            match serde_json::to_string_pretty(&value) {
                Ok(text) => println!("{text}"),
                Err(e) => println!("error: {e}"),
            }
        }
        "local" => {
            let shot = screenshot_backend();
            let win = window_backend();
            let paths = LoopPaths::discover();
            let value = serde_json::json!({
                "adapter": "local",
                "platform": if cfg!(windows) { "win32" } else { std::env::consts::OS },
                "permissions": {
                    "enabled": enabled,
                    "apps": apps,
                    "folders": folders,
                    "urls": urls,
                    "allow_screenshots": screenshots,
                },
                "capabilities": {
                    "screenshot": shot,
                    "windows": win,
                    "platform": if cfg!(windows) { "win32" } else { std::env::consts::OS },
                    "available": !shot.is_empty() || !win.is_empty(),
                },
                "available": !shot.is_empty() || !win.is_empty(),
                "screenshots_dir": paths.root.join("screenshots").display().to_string(),
            });
            match serde_json::to_string_pretty(&value) {
                Ok(text) => println!("{text}"),
                Err(e) => println!("error: {e}"),
            }
        }
        "inspect" => {
            let shot = screenshot_backend();
            let win = window_backend();
            let context = load_context(&store).await;
            let mut windows: Vec<(String, String, String)> = Vec::new();
            let mut windows_error = String::new();
            if enabled {
                match list_windows_raw() {
                    Ok(rows) => windows = rows,
                    Err(e) => windows_error = e,
                }
            }
            println!("Computer state");
            println!("- Enabled: {}", if enabled { "yes" } else { "no" });
            println!("- Browser runs: off · allowlist: {}", {
                let list = sorted_unique(urls.clone());
                if list.is_empty() {
                    "—".to_string()
                } else {
                    list.join(", ")
                }
            });
            println!(
                "- Screenshot backend: {}",
                if shot.is_empty() { "unavailable" } else { &shot }
            );
            println!(
                "- Window backend: {}",
                if win.is_empty() { "unavailable" } else { &win }
            );
            if windows_error.is_empty() {
                println!("- Windows: {}", windows.len());
            } else {
                println!("- Windows: unavailable ({windows_error})");
            }
            let workspace = context
                .get("workspace")
                .and_then(|v| v.as_str())
                .unwrap_or("");
            let browser = context
                .get("browser")
                .and_then(|v| v.as_str())
                .unwrap_or("");
            println!(
                "- Workspace: {}",
                if workspace.is_empty() { "—" } else { workspace }
            );
            println!(
                "- Browser: {}",
                if browser.is_empty() { "—" } else { browser }
            );
            for (_, app, title) in windows.iter().take(15) {
                println!("  - `{app}` · {title}");
            }
        }
        "on" | "enable" => {
            let mut next_urls = urls.clone();
            for target in tokens.iter().skip(1).filter(|t| !t.starts_with("--")) {
                next_urls.push((*target).to_string());
            }
            next_urls = sorted_unique(next_urls);
            let mut values = serde_json::Map::new();
            values.insert("enabled".into(), serde_json::Value::Bool(true));
            values.insert("urls".into(), serde_json::json!(next_urls));
            let sites = if next_urls.is_empty() {
                "any (no restriction)".to_string()
            } else {
                next_urls.join(", ")
            };
            let message = format!("Local computer enabled. Trusted sites: {sites}");
            update(values, &message).await;
        }
        "off" | "disable" => {
            let mut values = serde_json::Map::new();
            values.insert("enabled".into(), serde_json::Value::Bool(false));
            update(values, "Local computer disabled.").await;
        }
        "stop" => {
            let mut values = serde_json::Map::new();
            values.insert("enabled".into(), serde_json::Value::Bool(false));
            update(
                values,
                "Emergency stop active. Computer use is disabled.",
            )
            .await;
        }
        "url" | "app" | "folder" => {
            if tokens.len() < 2 {
                println!("Usage: /computer {sub} <value>");
                return;
            }
            let key = match sub.as_str() {
                "url" => "urls",
                "app" => "apps",
                _ => "folders",
            };
            let value = raw[tokens[0].len()..]
                .trim()
                .trim_matches('"')
                .trim_matches('\'')
                .to_string();
            let mut current = match key {
                "urls" => urls,
                "apps" => apps,
                _ => folders,
            };
            current.push(value.clone());
            let mut values = serde_json::Map::new();
            values.insert(key.into(), serde_json::json!(sorted_unique(current)));
            let extra = if key == "urls" {
                " Browser runs use this URL list."
            } else {
                ""
            };
            update(
                values,
                &format!("Added `{value}` to the {sub} allowlist.{extra}"),
            )
            .await;
        }
        "screenshots" => {
            if tokens.len() < 2 {
                println!("Usage: /computer screenshots on|off");
                return;
            }
            let on = matches!(
                tokens[1].to_ascii_lowercase().as_str(),
                "on" | "yes" | "true" | "1"
            );
            let mut values = serde_json::Map::new();
            values.insert("allow_screenshots".into(), serde_json::Value::Bool(on));
            update(
                values,
                if on {
                    "Screen capture allowed."
                } else {
                    "Screen capture blocked."
                },
            )
            .await;
        }
        "applications" => {
            let context = load_context(&store).await;
            let context_apps = list_of(&context, "apps");
            let mut list = apps.clone();
            list.extend(context_apps);
            let list = sorted_unique(list);
            println!("Authorized applications");
            if list.is_empty() {
                println!("No applications authorized yet.");
            } else {
                for app in &list {
                    println!("- `{app}`");
                }
            }
            println!();
            println!("Add one with `/computer app <name>`. Context apps come from saved profiles.");
        }
        "profiles" => {
            computer_profiles(&store, raw, &tokens).await;
        }
        "windows" => {
            if !enabled {
                println!("Local computer use is off. Enable it with `/computer on` first.");
                return;
            }
            match list_windows_raw() {
                Ok(rows) => {
                    let detail = serde_json::json!({ "count": rows.len(), "ok": true });
                    audit(&store, "computer", "local.windows", &detail).await;
                    if rows.is_empty() {
                        println!("No visible windows.");
                    } else {
                        println!("Visible windows");
                        for (_, app, title) in &rows {
                            println!("- `{app}` · {title}");
                        }
                    }
                }
                Err(e) => println!("{e}"),
            }
        }
        "open" => {
            computer_open(&store, raw, &tokens, enabled).await;
        }
        "screenshot" => {
            computer_screenshot(&store, enabled, screenshots).await;
        }
        "plan" => {
            computer_plan(raw, &tokens).await;
        }
        "run" => {
            let instruction = raw[tokens[0].len()..].replace("--approve", "");
            let instruction = instruction.trim();
            if instruction.is_empty() {
                println!("Usage: `/computer run <instruction> --approve`");
                return;
            }
            let approved = raw.split_whitespace().any(|token| token == "--approve");
            let actions = plan_browser_actions(instruction);
            match crate::browser::run(&store, &actions, approved).await {
                Ok(results) => {
                    for result in &results {
                        let kind = result
                            .get("action")
                            .and_then(|v| v.as_str())
                            .unwrap_or("action");
                        if result.get("ok").and_then(|v| v.as_bool()).unwrap_or(false) {
                            let mut line = format!("- {kind}: ok");
                            if let Some(path) = result.get("path").and_then(|v| v.as_str()) {
                                line.push_str(&format!(" → {path}"));
                            }
                            println!("{line}");
                        } else {
                            let error = result
                                .get("error")
                                .and_then(|v| v.as_str())
                                .unwrap_or("failed");
                            println!("- {kind}: {error}");
                        }
                    }
                }
                Err(error) => println!("{error}"),
            }
        }
        other => println!(
            "Unknown /computer subcommand `{other}`. Try status, on, off, stop, url, app, folder, screenshots, permissions, applications, profiles, windows, open, screenshot, local, inspect, plan or run."
        ),
    }
}

async fn computer_profiles(store: &loop_storage::Store, raw: &str, tokens: &[&str]) {
    let action = tokens
        .get(1)
        .map(|t| t.to_ascii_lowercase())
        .unwrap_or_else(|| "list".to_string());
    match action.as_str() {
        "list" => {
            let profiles = fetch_profiles(store).await;
            if profiles.is_empty() {
                println!("No computer profiles saved.");
                return;
            }
            println!("Computer profiles");
            for p in &profiles {
                let short: String = p.id.chars().take(8).collect();
                println!(
                    "- `{short}` · {} ({}) · apps {} · urls {}",
                    p.name,
                    p.kind,
                    p.apps.len(),
                    p.urls.len()
                );
            }
            println!();
            println!("Create: `/computer profiles create <name> [:: kind]` · activate: `/computer profiles use <id>`.");
        }
        "create" => {
            if tokens.len() <= 2 {
                println!("Usage: `/computer profiles [list | create <name> [:: kind] | use <id> | show <id> | delete <id>]`");
                return;
            }
            let rest_name = raw.splitn(3, char::is_whitespace).nth(2).unwrap_or("");
            let (name, kind) = match rest_name.split_once("::") {
                Some((name, kind)) => (name.trim(), {
                    let k = kind.trim();
                    if k.is_empty() {
                        "custom"
                    } else {
                        k
                    }
                }),
                None => (rest_name.trim(), "custom"),
            };
            if name.is_empty() {
                println!("Profile create failed: A profile needs a name");
                return;
            }
            if !["development", "research", "testing", "custom"].contains(&kind) {
                println!("Profile create failed: kind must be development, research, testing or custom");
                return;
            }
            if looks_secret(name) {
                println!("Profile create failed: Refusing to store credential-like text in a profile");
                return;
            }
            let Some(write_store) = write_db().await else {
                println!("Could not open the database for writing.");
                return;
            };
            let id = new_hex_id();
            let now = db_now();
            let sql = format!(
                "insert into operator_profiles (id, name, kind, browser, workspace, apps, folders, urls, settings, created_at, updated_at) values ({}, {}, {}, '', '', '[]', '[]', '[]', '{{}}', {}, {})",
                sql_text(&id),
                sql_text(name),
                sql_text(kind),
                sql_text(&now),
                sql_text(&now)
            );
            match write_store.execute(&sql).await {
                Ok(_) => {
                    audit(
                        &write_store,
                        "operator",
                        "operator.profile.create",
                        &serde_json::json!({ "id": id, "name": name }),
                    )
                    .await;
                    let short: String = id.chars().take(8).collect();
                    println!(
                        "Created profile `{short}` ({name}). Add apps and URLs in GUI → Computer → Profiles."
                    );
                }
                Err(e) => println!("Profile create failed: {e}"),
            }
        }
        "use" | "show" | "delete" => {
            if tokens.len() <= 2 {
                println!("Usage: `/computer profiles [list | create <name> [:: kind] | use <id> | show <id> | delete <id>]`");
                return;
            }
            let reference = tokens[2];
            let profiles = fetch_profiles(store).await;
            let Some(profile) = find_profile(&profiles, reference) else {
                println!("Profile not found.");
                return;
            };
            match action.as_str() {
                "show" => {
                    let value = serde_json::json!({
                        "id": profile.id,
                        "name": profile.name,
                        "kind": profile.kind,
                        "browser": profile.browser,
                        "workspace": profile.workspace,
                        "apps": profile.apps,
                        "folders": profile.folders,
                        "urls": profile.urls,
                    });
                    match serde_json::to_string_pretty(&value) {
                        Ok(text) => println!("{text}"),
                        Err(e) => println!("error: {e}"),
                    }
                }
                "delete" => {
                    let Some(write_store) = write_db().await else {
                        println!("Could not open the database for writing.");
                        return;
                    };
                    let sql = format!(
                        "delete from operator_profiles where id = {}",
                        sql_text(&profile.id)
                    );
                    match write_store.execute(&sql).await {
                        Ok(_) => {
                            audit(
                                &write_store,
                                "operator",
                                "operator.profile.delete",
                                &serde_json::json!({ "id": profile.id }),
                            )
                            .await;
                            println!("Deleted profile `{}`.", profile.name);
                        }
                        Err(e) => println!("Profile delete failed: {e}"),
                    }
                }
                _ => {
                    let Some(write_store) = write_db().await else {
                        println!("Could not open the database for writing.");
                        return;
                    };
                    let current = load_context(&write_store).await;
                    let mut values = serde_json::Map::new();
                    let union = |key: &str, extra: &[String]| {
                        let mut list = list_of(&current, key);
                        list.extend(extra.iter().cloned());
                        sorted_unique(list)
                    };
                    values.insert(
                        "apps".into(),
                        serde_json::json!(union("apps", &profile.apps)),
                    );
                    values.insert(
                        "folders".into(),
                        serde_json::json!(union("folders", &profile.folders)),
                    );
                    values.insert(
                        "urls".into(),
                        serde_json::json!(union("urls", &profile.urls)),
                    );
                    values.insert(
                        "browser".into(),
                        serde_json::Value::String(profile.browser.clone()),
                    );
                    values.insert(
                        "workspace".into(),
                        serde_json::Value::String(profile.workspace.clone()),
                    );
                    let keys: Vec<String> = values.keys().cloned().collect();
                    match save_context(&write_store, current, &values, &keys).await {
                        Ok(_) => {
                            println!("Activated profile `{}`.", profile.name);
                            if !profile.apps.is_empty() || !profile.urls.is_empty() {
                                println!("Nothing was opened. Use `/computer open <target> --approve` to restore an app or URL.");
                            }
                        }
                        Err(e) => println!("Profile activate failed: {e}"),
                    }
                }
            }
        }
        _ => println!("Usage: `/computer profiles [list | create <name> [:: kind] | use <id> | show <id> | delete <id>]`"),
    }
}

/// Open a URL or app target, same rules as `LocalRuntime.open_target`.
/// Needs local computer use enabled and explicit approval.
pub(crate) async fn open_target(
    store: &loop_storage::Store,
    target: &str,
    approved: bool,
) -> Result<serde_json::Value, String> {
    let cfg = json_setting(store, "computer_permissions").await;
    let enabled = cfg
        .get("enabled")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    if !enabled {
        return Err("Local computer use is off. Enable it with `/computer on` first.".to_string());
    }
    let folders = list_of(&cfg, "folders");
    let target = target
        .trim()
        .trim_matches('"')
        .trim_matches('\'')
        .to_string();
    if target.is_empty() {
        return Err("Nothing to open".to_string());
    }
    if !approved {
        return Err(format!(
            "Approval needed: Opening `{target}` needs explicit approval."
        ));
    }
    let lower = target.to_ascii_lowercase();
    if lower.starts_with("http://") || lower.starts_with("https://") {
        let rest = target.split_once("://").map(|(_, r)| r).unwrap_or("");
        let host = rest
            .split(['/', '?', '#'])
            .next()
            .unwrap_or("")
            .trim()
            .to_string();
        if host.is_empty() {
            return Err("The URL has no host name".to_string());
        }
        match open_with_shell(&target) {
            Ok(()) => {
                audit(
                    store,
                    "computer",
                    "local.open_url",
                    &serde_json::json!({ "target": target, "ok": true }),
                )
                .await;
                Ok(serde_json::json!({ "ok": true, "kind": "url", "target": target }))
            }
            Err(e) => {
                audit(
                    store,
                    "computer",
                    "local.open_url",
                    &serde_json::json!({ "target": target, "ok": false }),
                )
                .await;
                Err(e)
            }
        }
    } else {
        let path = Path::new(&target);
        let exe = if path.is_file() {
            if !path_allowed(path, &folders) {
                return Err(format!("'{target}' is outside the allowlisted folders."));
            }
            target.clone()
        } else {
            resolve_app(&target)?
        };
        let started = if cfg!(windows) && !path.is_file() && !Path::new(&exe).is_file() {
            // A resolved command on PATH (for example `notepad`).
            Command::new(&exe)
                .spawn()
                .map(|_| ())
                .map_err(|e| e.to_string())
        } else {
            open_with_shell(&exe)
        };
        match started {
            Ok(()) => {
                audit(
                    store,
                    "computer",
                    "local.open_app",
                    &serde_json::json!({ "target": target, "exe": exe }),
                )
                .await;
                Ok(serde_json::json!({
                    "ok": true,
                    "kind": "app",
                    "target": target,
                    "exe": exe
                }))
            }
            Err(e) => Err(format!("Could not start '{exe}': {e}")),
        }
    }
}

async fn computer_open(store: &loop_storage::Store, raw: &str, tokens: &[&str], enabled: bool) {
    if tokens.len() < 2 {
        println!("Usage: /computer open <target> --approve");
        return;
    }
    if !enabled {
        println!("Local computer use is off. Enable it with `/computer on` first.");
        return;
    }
    let approved = tokens.contains(&"--approve");
    let target = raw[tokens[0].len()..]
        .replace("--approve", "")
        .trim()
        .trim_matches('"')
        .trim_matches('\'')
        .to_string();
    if target.is_empty() {
        println!("Nothing to open");
        return;
    }
    if !approved {
        println!("**Approval needed.** Opening `{target}` needs explicit approval.\n\nRun `/computer open {target} --approve` to open it.");
        return;
    }
    match open_target(store, &target, approved).await {
        Ok(_) => println!("Opened `{target}`."),
        Err(e) => println!("{e}"),
    }
}

async fn computer_screenshot(store: &loop_storage::Store, enabled: bool, screenshots: bool) {
    if !enabled {
        println!("Local computer use is off. Enable it with `/computer on` first.");
        return;
    }
    if !screenshots {
        println!(
            "Screen capture is not allowed. Turn on `allow_screenshots` in computer permissions."
        );
        return;
    }
    let paths = LoopPaths::discover();
    let folder = paths.root.join("screenshots");
    if let Err(e) = std::fs::create_dir_all(&folder) {
        println!("Screenshot failed: {e}");
        return;
    }
    let stamp = chrono::Utc::now().format("%Y%m%d_%H%M%S_%6f");
    let target = folder.join(format!("screen_{stamp}.png"));
    match take_screenshot(&target) {
        Ok(backend) => {
            audit(
                store,
                "computer",
                "local.screenshot",
                &serde_json::json!({
                    "path": target.display().to_string(),
                    "backend": backend,
                    "ok": true,
                }),
            )
            .await;
            println!("Screenshot saved to `{}` ({backend}).", target.display());
        }
        Err(e) => println!("{e}"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn kinds(actions: &[serde_json::Value]) -> Vec<String> {
        actions
            .iter()
            .map(|a| a["type"].as_str().unwrap_or("").to_string())
            .collect()
    }

    #[test]
    fn plans_navigation_and_screenshot() {
        let actions = plan_browser_actions("open https://example.com and report a summary");
        assert_eq!(kinds(&actions), vec!["navigate", "screenshot"]);
        assert_eq!(actions[0]["target"], "https://example.com");
        assert_eq!(actions[0]["description"], "Navigate to https://example.com");
        assert_eq!(actions[1]["description"], "Capture the page");
    }

    #[test]
    fn plans_a_search_instead_of_navigation() {
        let actions = plan_browser_actions("search for fastapi docs on google");
        assert_eq!(kinds(&actions), vec!["search", "screenshot"]);
        assert_eq!(actions[0]["target"], "fastapi docs");
        assert_eq!(actions[0]["value"], "google");
        assert_eq!(actions[0]["description"], "Search Google for: fastapi docs");
    }

    #[test]
    fn plans_bare_domains() {
        let actions = plan_browser_actions("go to google.com");
        assert_eq!(actions[0]["type"], "navigate");
        assert_eq!(actions[0]["target"], "https://google.com");
    }

    #[test]
    fn plans_desktop_document_creation() {
        let actions = plan_browser_actions(
            "open word and create a document with \"hello world\" and save as report.txt",
        );
        let found: Vec<String> = kinds(&actions);
        assert!(found.contains(&"open_app".to_string()), "{found:?}");
        assert!(found.contains(&"desktop_type".to_string()), "{found:?}");
        assert!(found.contains(&"save_document".to_string()), "{found:?}");
        let typed = actions
            .iter()
            .find(|a| a["type"] == "desktop_type")
            .unwrap();
        assert_eq!(typed["value"], "hello world");
        let saved = actions
            .iter()
            .find(|a| a["type"] == "save_document")
            .unwrap();
        assert_eq!(saved["value"], "report.txt");
    }

    #[test]
    fn plans_click_type_press_wait_and_marks_sensitive_clicks() {
        let actions = plan_browser_actions(
            "click \"Submit\" and type \"hi\" into \"#q\" and press \"Enter\" then wait 5s",
        );
        let found = kinds(&actions);
        assert!(found.contains(&"click".to_string()));
        assert!(found.contains(&"type".to_string()));
        assert!(found.contains(&"press".to_string()));
        assert!(found.contains(&"wait".to_string()));
        assert_eq!(found.last().map(String::as_str), Some("screenshot"));
        let click = actions.iter().find(|a| a["type"] == "click").unwrap();
        assert_eq!(click["target"], "Submit");
        assert_eq!(click["sensitive"], true);
        let typed = actions.iter().find(|a| a["type"] == "type").unwrap();
        assert_eq!(typed["target"], "#q");
        assert_eq!(typed["value"], "hi");
        let pressed = actions.iter().find(|a| a["type"] == "press").unwrap();
        assert_eq!(pressed["value"], "Enter");
        let waited = actions.iter().find(|a| a["type"] == "wait").unwrap();
        assert_eq!(waited["value"], "5");
        assert_eq!(waited["description"], "Wait 5s");
    }

    #[test]
    fn empty_plan_captures_the_current_page() {
        let actions = plan_browser_actions("something vague");
        assert_eq!(kinds(&actions), vec!["screenshot"]);
        assert_eq!(actions[0]["description"], "Capture the current page");
    }
}
