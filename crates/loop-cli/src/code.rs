//! `/code` — coding agent workspace.
//!
//! Ports `backend/coding/service.py` and the `/code` handler in
//! `backend/commands.py`: analyze a folder, plan changes with the active model,
//! preview diffs, apply files after approval (with a backup) and run one
//! command after approval. Plans live in the `code_plans` setting and apply and
//! run actions write `audit_log` rows.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::time::Duration;

use loop_core::LoopPaths;
use loop_providers::{ChatMessage, ChatRequest};
use loop_storage::Store;
use serde_json::{json, Value};

use crate::vault::Vault;
use crate::{build_client, db_now, new_hex_id, read_db, sql_text, write_db};

const SKIP_DIRS: [&str; 13] = [
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    ".next",
    ".idea",
    ".pytest_cache",
    "target",
    ".mypy_cache",
    ".ruff_cache",
];
const MANIFESTS: [&str; 13] = [
    "package.json",
    "pyproject.toml",
    "requirements.txt",
    "Cargo.toml",
    "go.mod",
    "pom.xml",
    "build.gradle",
    "composer.json",
    "Gemfile",
    "package-lock.json",
    "Dockerfile",
    "yarn.lock",
    "pnpm-lock.yaml",
];
const MAX_FILES: u64 = 4000;

const PLAN_SYSTEM: &str = r#"You are a coding agent that plans file changes for a project.
Reply with ONLY valid JSON, no prose, no code fences:
{"summary": "short plan", "files": [{"path": "relative/path", "action": "create|update", "content": "full file content"}], "commands": ["optional shell command"], "tests": ["optional test command"]}
Rules: paths are relative to the project root, never absolute and never contain '..'.
Generate complete, runnable file contents. Keep the plan as small as the request allows."#;

fn language_of(ext: &str) -> Option<&'static str> {
    Some(match ext {
        "py" => "Python",
        "js" | "mjs" | "cjs" | "jsx" => "JavaScript",
        "ts" | "tsx" => "TypeScript",
        "java" => "Java",
        "go" => "Go",
        "rs" => "Rust",
        "rb" => "Ruby",
        "php" => "PHP",
        "cs" => "C#",
        "c" | "h" => "C",
        "cpp" | "hpp" => "C++",
        "swift" => "Swift",
        "kt" => "Kotlin",
        "html" => "HTML",
        "css" => "CSS",
        "scss" => "SCSS",
        "sql" => "SQL",
        "sh" => "Shell",
        "ps1" => "PowerShell",
        "md" => "Markdown",
        "json" => "JSON",
        "yaml" | "yml" => "YAML",
        _ => return None,
    })
}

struct Analysis {
    root: PathBuf,
    file_count: u64,
    dir_count: u64,
    total_bytes: u64,
    languages: Vec<(&'static str, u64)>,
    manifests: Vec<String>,
    sample_files: Vec<String>,
    truncated: bool,
    git: Value,
}

/// Run `git <args>` inside `base`. Failures become a JSON error object.
async fn git_output(base: &Path, args: &[&str]) -> Value {
    let mut cmd = tokio::process::Command::new("git");
    cmd.args(args)
        .current_dir(base)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .kill_on_drop(true);
    match tokio::time::timeout(Duration::from_secs(30), cmd.output()).await {
        Ok(Ok(output)) => {
            let stdout = String::from_utf8_lossy(&output.stdout).to_string();
            let stderr = String::from_utf8_lossy(&output.stderr).to_string();
            json!({
                "ok": output.status.success(),
                "stdout": last_chars(&stdout, 8000),
                "stderr": last_chars(&stderr, 2000),
            })
        }
        Ok(Err(e)) => json!({"ok": false, "error": e.to_string()}),
        Err(_) => json!({"ok": false, "error": "git timed out after 30s"}),
    }
}

async fn analyze_workspace(root: &str) -> Result<Analysis, String> {
    let base = workspace(root)?;
    let mut counts: BTreeMap<&'static str, u64> = BTreeMap::new();
    let mut total_bytes = 0u64;
    let mut file_count = 0u64;
    let mut dirs = 0u64;
    let mut samples: Vec<String> = Vec::new();
    let mut truncated = false;
    let mut stack = vec![base.clone()];
    while let Some(dir) = stack.pop() {
        let Ok(read) = std::fs::read_dir(&dir) else {
            continue;
        };
        for entry in read.filter_map(|e| e.ok()) {
            let Ok(kind) = entry.file_type() else {
                continue;
            };
            let name = entry.file_name().to_string_lossy().to_string();
            if kind.is_dir() {
                if SKIP_DIRS.contains(&name.as_str()) {
                    continue;
                }
                dirs += 1;
                stack.push(entry.path());
            } else if kind.is_file() {
                if file_count >= MAX_FILES {
                    truncated = true;
                    break;
                }
                let Ok(meta) = entry.metadata() else {
                    continue;
                };
                file_count += 1;
                total_bytes += meta.len();
                let ext = Path::new(&name)
                    .extension()
                    .and_then(|e| e.to_str())
                    .unwrap_or("")
                    .to_ascii_lowercase();
                let lang = match language_of(&ext) {
                    Some(lang) => lang,
                    None if ext.is_empty() => "No extension",
                    None => "Other",
                };
                *counts.entry(lang).or_insert(0) += 1;
                if samples.len() < 60 && language_of(&ext).is_some() {
                    if let Ok(rel) = entry.path().strip_prefix(&base) {
                        samples.push(rel.to_string_lossy().replace('\\', "/"));
                    }
                }
            }
        }
    }
    let mut languages: Vec<(&'static str, u64)> = counts.into_iter().collect();
    languages.sort_by(|a, b| b.1.cmp(&a.1).then(a.0.cmp(b.0)));
    let manifests: Vec<String> = MANIFESTS
        .iter()
        .filter(|name| base.join(name).is_file())
        .map(|name| (*name).to_string())
        .collect();
    let git = git_output(&base, &["status", "--porcelain"]).await;
    Ok(Analysis {
        root: base,
        file_count,
        dir_count: dirs,
        total_bytes,
        languages,
        manifests,
        sample_files: samples,
        truncated,
        git,
    })
}

fn workspace(root: &str) -> Result<PathBuf, String> {
    let path = Path::new(root);
    if !path.is_dir() {
        return Err(format!("Not a folder: {root}"));
    }
    Ok(std::fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf()))
}

fn take_chars(text: &str, max: usize) -> String {
    if text.chars().count() <= max {
        return text.to_string();
    }
    text.chars().take(max).collect()
}

fn last_chars(text: &str, max: usize) -> String {
    let count = text.chars().count();
    if count <= max {
        return text.to_string();
    }
    text.chars().skip(count - max).collect()
}

/// A relative path that stays under the workspace: no drive, no root, no `..`.
pub fn safe_rel(path: &str) -> bool {
    if path.is_empty() || path.contains('\0') {
        return false;
    }
    if path.starts_with('/') || path.starts_with('\\') || path.contains(':') {
        return false;
    }
    let normalized = path.replace('\\', "/");
    normalized
        .split('/')
        .all(|part| !part.is_empty() && part != "." && part != "..")
}

/// Join a safe relative path to the base and refuse symlink escapes.
fn resolve_within(base: &Path, rel: &str) -> Option<PathBuf> {
    if !safe_rel(rel) {
        return None;
    }
    let joined = base.join(rel);
    if joined.exists() {
        let target = std::fs::canonicalize(&joined).ok()?;
        return target.starts_with(base).then_some(target);
    }
    // Walk up to the nearest folder that exists and check that it is inside.
    let mut probe = joined.as_path();
    let mut tail: Vec<std::ffi::OsString> = Vec::new();
    while !probe.exists() {
        let parent = probe.parent()?;
        tail.push(probe.file_name()?.to_os_string());
        probe = parent;
    }
    let mut real = std::fs::canonicalize(probe).ok()?;
    if !real.starts_with(base) {
        return None;
    }
    for part in tail.iter().rev() {
        real.push(part);
    }
    Some(real)
}

fn common_prefix(a: &[&str], b: &[&str]) -> usize {
    a.iter().zip(b).take_while(|(x, y)| x == y).count()
}

fn common_suffix(a: &[&str], b: &[&str]) -> usize {
    a.iter()
        .rev()
        .zip(b.iter().rev())
        .take_while(|(x, y)| x == y)
        .count()
}

/// Unified diff of before and after, with three lines of context.
pub fn make_diff(path: &str, before: &str, after: &str) -> String {
    let old: Vec<&str> = before.lines().collect();
    let new: Vec<&str> = after.lines().collect();
    if old == new {
        return String::new();
    }
    let prefix = common_prefix(&old, &new);
    let suffix = common_suffix(&old[prefix..], &new[prefix..]);
    let ctx = 3usize;
    let old_change_end = old.len() - suffix;
    let new_change_end = new.len() - suffix;
    let start = prefix.saturating_sub(ctx);
    let end_old = (old_change_end + ctx).min(old.len());
    let end_new = (new_change_end + ctx).min(new.len());
    let mut out = format!("--- a/{path}\n+++ b/{path}\n");
    out.push_str(&format!(
        "@@ -{},{} +{},{} @@\n",
        start + 1,
        end_old - start,
        start + 1,
        end_new - start
    ));
    for line in &old[start..prefix] {
        out.push(' ');
        out.push_str(line);
        out.push('\n');
    }
    for line in &old[prefix..old_change_end] {
        out.push('-');
        out.push_str(line);
        out.push('\n');
    }
    for line in &new[prefix..new_change_end] {
        out.push('+');
        out.push_str(line);
        out.push('\n');
    }
    for line in &old[old_change_end..end_old] {
        out.push(' ');
        out.push_str(line);
        out.push('\n');
    }
    out
}

/// Parse the JSON plan the model returns.
pub fn parse_plan(text: &str) -> Result<Value, String> {
    let mut raw = text.trim().to_string();
    if raw.starts_with("```") {
        if let Some(parts) = raw.split("```").nth(1) {
            raw = parts.to_string();
        }
        let trimmed = raw.trim_start();
        if let Some(stripped) = trimmed.strip_prefix("json") {
            raw = stripped.to_string();
        }
    }
    let start = raw.find('{');
    let end = raw.rfind('}');
    let (Some(start), Some(end)) = (start, end) else {
        return Err("The model did not return valid JSON".to_string());
    };
    if end <= start {
        return Err("The model did not return valid JSON".to_string());
    }
    let data: Value = serde_json::from_str(&raw[start..=end])
        .map_err(|e| format!("The model did not return valid JSON: {e}"))?;
    if !data.is_object() || !data.get("files").map(Value::is_array).unwrap_or(true) {
        return Err("The model returned an unexpected plan format.".to_string());
    }
    let mut files = Vec::new();
    for item in data
        .get("files")
        .and_then(Value::as_array)
        .map(Vec::as_slice)
        .unwrap_or(&[])
        .iter()
        .take(60)
    {
        let Some(path) = item.get("path").and_then(Value::as_str) else {
            continue;
        };
        if path.is_empty() {
            continue;
        }
        files.push(json!({
            "path": path.replace('\\', "/"),
            "action": item.get("action").and_then(Value::as_str).unwrap_or("create"),
            "content": item.get("content").and_then(Value::as_str).unwrap_or(""),
        }));
    }
    let text_list = |key: &str| -> Vec<String> {
        data.get(key)
            .and_then(Value::as_array)
            .map(|items| {
                items
                    .iter()
                    .take(10)
                    .map(|v| match v {
                        Value::String(s) => s.clone(),
                        other => other.to_string(),
                    })
                    .collect()
            })
            .unwrap_or_default()
    };
    Ok(json!({
        "summary": data.get("summary").and_then(Value::as_str).unwrap_or(""),
        "files": files,
        "commands": text_list("commands"),
        "tests": text_list("tests"),
    }))
}

/// Which enabled provider is active and which model it uses.
async fn resolve_selection(store: &Store) -> Option<(loop_storage::ProviderRow, String)> {
    let providers = store.list_providers().await.ok()?;
    let enabled: Vec<_> = providers.into_iter().filter(|p| p.enabled).collect();
    let raw: Value = store
        .get_setting("active_selection")
        .await
        .ok()
        .flatten()
        .and_then(|text| serde_json::from_str(&text).ok())
        .unwrap_or(Value::Null);
    let raw_id = raw.get("provider_id").and_then(Value::as_str).unwrap_or("");
    let raw_name = raw
        .get("provider_name")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_ascii_lowercase();
    let raw_model = raw.get("model").and_then(Value::as_str).unwrap_or("");
    let target = enabled
        .iter()
        .find(|p| p.id == raw_id)
        .or_else(|| {
            if raw_name.is_empty() {
                None
            } else {
                enabled.iter().find(|p| {
                    p.name.to_ascii_lowercase() == raw_name
                        || p.kind.to_ascii_lowercase() == raw_name
                        || p.id.starts_with(&raw_name)
                })
            }
        })
        .or_else(|| enabled.first())?;
    let model = if target.id == raw_id {
        raw_model.to_string()
    } else {
        target.default_model.clone().unwrap_or_default()
    };
    let row = store.get_provider(&target.id).await.ok()?;
    Some((row, model))
}

/// Build a client for the active provider with its vault key and a model.
pub(crate) async fn provider_client(
    db_path: &Path,
    store: &Store,
    model_override: Option<&str>,
) -> Result<(loop_providers::Client, String), String> {
    let Some((row, selected_model)) = resolve_selection(store).await else {
        return Err("No AI provider configured. Add one under Settings → AI Models.".to_string());
    };
    if !row.enabled {
        return Err(format!(
            "Provider {} is disabled. Enable it under Settings → AI Models.",
            row.name
        ));
    }
    let key = Vault::load(&LoopPaths::discover())
        .and_then(|v| v.get(&format!("provider:{}", row.id)))
        .unwrap_or_default();
    let key_opt = (!key.trim().is_empty()).then_some(key.as_str());
    let requested = model_override
        .map(str::trim)
        .filter(|m| !m.is_empty())
        .map(str::to_string)
        .unwrap_or(selected_model);
    let model_opt = (!requested.trim().is_empty()).then_some(requested.as_str());
    let client = build_client(db_path, Some(&row.id), None, "openai", key_opt, model_opt)
        .await
        .map_err(|e| e.to_string())?;
    let mut model = client.config().model_or(model_opt);
    if model.trim().is_empty() {
        let missing = || {
            format!(
                "No model selected for provider {}. Set a default model under Settings → AI Models.",
                row.name
            )
        };
        let models = client.list_models().await.map_err(|_| missing())?;
        model = models.into_iter().next().ok_or_else(missing)?;
    }
    Ok((client, model))
}

async fn chat_plan(
    db_path: &Path,
    store: &Store,
    context: &Value,
) -> Result<(Value, String), String> {
    let (client, model) = provider_client(db_path, store, None).await?;
    let mut messages = vec![
        ChatMessage::system(PLAN_SYSTEM),
        ChatMessage::user(serde_json::to_string_pretty(context).unwrap_or_default()),
    ];
    let mut last_error = String::from("The model did not return a valid JSON plan.");
    for attempt in 0..2 {
        let mut request = ChatRequest::new(model.clone(), messages.clone());
        request.temperature = client.config().temperature;
        request.max_tokens = client.config().max_tokens;
        let result = client.chat(&request).await.map_err(|e| e.to_string())?;
        match parse_plan(&result.text) {
            Ok(plan) => return Ok((plan, model)),
            Err(e) => {
                last_error = e.clone();
                if attempt == 0 {
                    messages.push(ChatMessage::new(
                        loop_core::Role::Assistant,
                        result.text.clone(),
                    ));
                    messages.push(ChatMessage::user(format!(
                        "Your previous reply could not be parsed ({e}). Return ONLY valid JSON matching the schema."
                    )));
                }
            }
        }
    }
    Err(last_error)
}

async fn load_plans(store: &Store) -> serde_json::Map<String, Value> {
    store
        .get_setting("code_plans")
        .await
        .ok()
        .flatten()
        .and_then(|text| serde_json::from_str::<Value>(&text).ok())
        .and_then(|v| v.as_object().cloned())
        .unwrap_or_default()
}

/// Save one plan, keeping the newest 20.
async fn save_plan(store: &Store, plan: &Value) -> Result<(), String> {
    let mut plans = load_plans(store).await;
    let id = plan
        .get("id")
        .and_then(Value::as_str)
        .ok_or("plan id is missing")?
        .to_string();
    plans.insert(id, plan.clone());
    if plans.len() > 20 {
        let mut keys: Vec<(String, f64)> = plans
            .iter()
            .map(|(key, value)| {
                (
                    key.clone(),
                    value
                        .get("created_at")
                        .and_then(Value::as_f64)
                        .unwrap_or(0.0),
                )
            })
            .collect();
        keys.sort_by(|a, b| a.1.total_cmp(&b.1));
        let remove = keys.len() - 20;
        for (key, _) in keys.into_iter().take(remove) {
            plans.remove(&key);
        }
    }
    let text = serde_json::to_string(&Value::Object(plans)).map_err(|e| e.to_string())?;
    store
        .set_setting("code_plans", &text)
        .await
        .map_err(|e| e.to_string())
}

async fn store_plan(plan: &Value) -> Result<(), String> {
    let Some(store) = write_db().await else {
        return Err("Could not open the database for writing.".to_string());
    };
    save_plan(&store, plan).await
}

async fn get_plan(store: &Store, reference: &str) -> Option<Value> {
    let reference = reference.trim();
    if reference.is_empty() {
        return None;
    }
    let plans = load_plans(store).await;
    if let Some(plan) = plans.get(reference) {
        return Some(plan.clone());
    }
    let matches: Vec<&Value> = plans
        .iter()
        .filter(|(key, _)| key.starts_with(reference))
        .map(|(_, value)| value)
        .collect();
    if matches.len() == 1 {
        Some(matches[0].clone())
    } else {
        None
    }
}

async fn audit(store: &Store, action: &str, detail: Value) {
    let sql = format!(
        "insert into audit_log (id, actor, action, detail, created_at) values ({}, 'agent', {}, {}, {})",
        sql_text(&new_hex_id()),
        sql_text(action),
        sql_text(&detail.to_string()),
        sql_text(&db_now())
    );
    let _ = store.execute(&sql).await;
}

async fn plan_command(db_path: &Path, raw: &str) {
    let Some((root, instruction)) = raw.split_once("::") else {
        println!("Usage: /code plan <root> :: <instruction>");
        return;
    };
    let root = root.trim();
    let instruction = instruction.trim();
    if instruction.is_empty() {
        println!("code failed: Instruction is empty");
        return;
    }
    let analysis = match analyze_workspace(root).await {
        Ok(info) => info,
        Err(e) => {
            println!("code failed: {e}");
            return;
        }
    };
    let Some(store) = read_db().await else {
        println!("code failed: Could not open the database.");
        return;
    };
    let languages: serde_json::Map<String, Value> = analysis
        .languages
        .iter()
        .map(|(name, count)| ((*name).to_string(), json!(count)))
        .collect();
    let context = json!({
        "root": analysis.root.to_string_lossy(),
        "instruction": instruction,
        "analysis": {
            "file_count": analysis.file_count,
            "languages": languages,
            "manifests": analysis.manifests,
            "sample_files": analysis.sample_files,
            "git": analysis.git,
        },
    });
    let (mut plan, model) = match chat_plan(db_path, &store, &context).await {
        Ok(result) => result,
        Err(e) => {
            println!("code failed: {e}");
            return;
        }
    };
    let plan_id = new_hex_id();
    let created = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0);
    if let Some(obj) = plan.as_object_mut() {
        obj.insert("id".into(), json!(plan_id));
        obj.insert("instruction".into(), json!(instruction));
        obj.insert("root".into(), json!(analysis.root.to_string_lossy()));
        obj.insert("model".into(), json!(model));
        obj.insert("created_at".into(), json!(created));
        obj.insert("applied".into(), json!(false));
    }
    if let Some(files) = plan.get("files").and_then(Value::as_array) {
        let kept: Vec<Value> = files
            .iter()
            .filter(|f| {
                f.get("path")
                    .and_then(Value::as_str)
                    .map(safe_rel)
                    .unwrap_or(false)
            })
            .cloned()
            .collect();
        if let Some(obj) = plan.as_object_mut() {
            obj.insert("files".into(), Value::Array(kept));
        }
    }
    if let Err(e) = store_plan(&plan).await {
        println!("code failed: {e}");
        return;
    }
    println!(
        "Plan {} — {}",
        &plan_id[..8],
        plan.get("summary").and_then(Value::as_str).unwrap_or("")
    );
    for file in plan
        .get("files")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        println!(
            "- {}: {}",
            file.get("action")
                .and_then(Value::as_str)
                .unwrap_or("create"),
            file.get("path").and_then(Value::as_str).unwrap_or("")
        );
    }
    for command in plan
        .get("commands")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        println!("- command: {}", command.as_str().unwrap_or(""));
    }
    for test in plan
        .get("tests")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        println!("- test: {}", test.as_str().unwrap_or(""));
    }
    println!(
        "\nPreview: /code preview {} · Apply: /code apply {} --approve",
        &plan_id[..8],
        &plan_id[..8]
    );
}

async fn preview_command(store: &Store, reference: Option<&str>) {
    let plan = match reference {
        Some(reference) => get_plan(store, reference).await,
        None => None,
    };
    let Some(plan) = plan else {
        println!("Plan not found. Create one with `/code plan`.");
        return;
    };
    let plan_id = plan.get("id").and_then(Value::as_str).unwrap_or("");
    let root = plan.get("root").and_then(Value::as_str).unwrap_or("");
    let base = match workspace(root) {
        Ok(base) => base,
        Err(e) => {
            println!("code failed: {e}");
            return;
        }
    };
    println!("Preview of {}", &plan_id[..plan_id.len().min(8)]);
    for item in plan
        .get("files")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        let rel = item.get("path").and_then(Value::as_str).unwrap_or("");
        let mut before = String::new();
        if let Some(target) = resolve_within(&base, rel) {
            if target.is_file() {
                before = std::fs::read(&target)
                    .map(|bytes| String::from_utf8_lossy(&bytes).to_string())
                    .unwrap_or_default();
            }
        }
        let after = item.get("content").and_then(Value::as_str).unwrap_or("");
        let action = if before.is_empty() {
            "create"
        } else {
            "update"
        };
        let diff = if before.is_empty() {
            take_chars(after, 12000)
        } else {
            make_diff(rel, &before, after)
        };
        println!("\n`{rel}` ({action})\n{diff}");
    }
}

async fn apply_command(store: &Store, raw: &str) {
    let parts: Vec<&str> = raw.split_whitespace().collect();
    let Some(reference) = parts.first().copied().filter(|s| !s.is_empty()) else {
        println!("Usage: /code apply <plan_id> --approve");
        return;
    };
    let approved = parts.contains(&"--approve");
    let Some(mut plan) = get_plan(store, reference).await else {
        println!("Plan not found. Create one with `/code plan`.");
        return;
    };
    if !approved {
        println!("code failed: Applying code changes needs approval.");
        return;
    }
    let plan_id = plan
        .get("id")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    let root = plan.get("root").and_then(Value::as_str).unwrap_or("");
    let base = match workspace(root) {
        Ok(base) => base,
        Err(e) => {
            println!("code failed: {e}");
            return;
        }
    };
    let paths = LoopPaths::discover();
    let timestamp = chrono::Local::now().format("%Y%m%d-%H%M%S").to_string();
    let backup_dir = paths
        .root
        .join("backups")
        .join(format!("{timestamp}-{}", &plan_id[..plan_id.len().min(8)]));
    let mut results: Vec<(String, bool, Option<String>)> = Vec::new();
    if let Err(e) = std::fs::create_dir_all(&backup_dir) {
        println!("code failed: could not create backup folder: {e}");
        return;
    }
    for item in plan
        .get("files")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        let rel = item.get("path").and_then(Value::as_str).unwrap_or("");
        if !safe_rel(rel) {
            results.push((rel.to_string(), false, Some("Unsafe path rejected".into())));
            continue;
        }
        let Some(target) = resolve_within(&base, rel) else {
            results.push((
                rel.to_string(),
                false,
                Some("Path escapes the workspace".into()),
            ));
            continue;
        };
        let existed = target.is_file();
        if existed {
            let dest = backup_dir.join(rel);
            if !dest.starts_with(&backup_dir) {
                results.push((
                    rel.to_string(),
                    false,
                    Some("Backup path escapes backup directory".into()),
                ));
                continue;
            }
            if let Some(parent) = dest.parent() {
                if let Err(e) = std::fs::create_dir_all(parent) {
                    results.push((rel.to_string(), false, Some(format!("Backup failed: {e}"))));
                    continue;
                }
            }
            if let Err(e) = std::fs::copy(&target, &dest) {
                results.push((rel.to_string(), false, Some(format!("Backup failed: {e}"))));
                continue;
            }
        }
        let after = item.get("content").and_then(Value::as_str).unwrap_or("");
        if let Some(parent) = target.parent() {
            if let Err(e) = std::fs::create_dir_all(parent) {
                results.push((rel.to_string(), false, Some(format!("Write failed: {e}"))));
                continue;
            }
        }
        if let Err(e) = std::fs::write(&target, after) {
            results.push((rel.to_string(), false, Some(format!("Write failed: {e}"))));
            continue;
        }
        results.push((rel.to_string(), true, None));
    }
    if let Some(obj) = plan.as_object_mut() {
        obj.insert("applied".into(), json!(true));
    }
    if let Err(e) = save_plan(store, &plan).await {
        println!("code failed: could not save the plan: {e}");
    }
    let ok_paths: Vec<String> = results
        .iter()
        .filter(|(_, ok, _)| *ok)
        .map(|(path, _, _)| path.clone())
        .collect();
    audit(
        store,
        "coding.apply",
        json!({"plan_id": plan_id, "files": ok_paths}),
    )
    .await;
    let applied = ok_paths.len();
    println!(
        "Applied {applied} file(s). Backup: `{}`",
        backup_dir.display()
    );
    for (path, ok, error) in &results {
        if !ok {
            println!(
                "- failed `{path}`: {}",
                error.as_deref().unwrap_or("unknown error")
            );
        }
    }
}

async fn run_command(store: &Store, raw: &str) {
    let approved = raw.split_whitespace().any(|token| token == "--approve");
    let Some((root, command)) = raw.split_once("::") else {
        println!("Usage: /code run <root> :: <command> --approve");
        return;
    };
    let root = root.trim();
    let command: String = command
        .split_whitespace()
        .filter(|token| *token != "--approve")
        .collect::<Vec<_>>()
        .join(" ");
    if !approved {
        println!("code failed: Running a command needs approval.");
        return;
    }
    let base = match workspace(root) {
        Ok(base) => base,
        Err(e) => {
            println!("code failed: {e}");
            return;
        }
    };
    if command.trim().is_empty() {
        println!("code failed: Command is empty");
        return;
    }
    let secret_tags = [
        "API_KEY",
        "TOKEN",
        "SECRET",
        "PASSWORD",
        "PASSWD",
        "CREDENTIAL",
        "PRIVATE_KEY",
        "ACCESS_KEY",
    ];
    let secret_prefixes = [
        "LOOP_",
        "OPENAI",
        "ANTHROPIC",
        "GEMINI",
        "GOOGLE",
        "ELEVENLABS",
        "HF_",
        "AZURE_",
        "AWS_SECRET",
        "GITHUB_TOKEN",
        "SLACK_TOKEN",
    ];
    let mut cmd = if cfg!(windows) {
        let mut c = tokio::process::Command::new("cmd");
        c.arg("/C").arg(&command);
        c
    } else {
        let mut c = tokio::process::Command::new("sh");
        c.arg("-c").arg(&command);
        c
    };
    cmd.current_dir(&base)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .kill_on_drop(true)
        .env_clear();
    for (key, value) in std::env::vars() {
        let upper = key.to_ascii_uppercase();
        if secret_tags.iter().any(|tag| upper.contains(tag))
            || secret_prefixes
                .iter()
                .any(|prefix| upper.starts_with(prefix))
        {
            continue;
        }
        cmd.env(key, value);
    }
    let timeout_s = 120u64;
    let outcome = tokio::time::timeout(Duration::from_secs(timeout_s), cmd.output()).await;
    let output = match outcome {
        Ok(Ok(output)) => output,
        Ok(Err(e)) => {
            println!("code failed: could not start command: {e}");
            return;
        }
        Err(_) => {
            println!("code failed: Command timed out after {timeout_s}s");
            return;
        }
    };
    let exit_code = output.status.code().unwrap_or(-1);
    let stdout = String::from_utf8_lossy(&output.stdout).to_string();
    let stderr = String::from_utf8_lossy(&output.stderr).to_string();
    audit(
        store,
        "coding.run",
        json!({
            "root": base.to_string_lossy(),
            "command": command,
            "exit": exit_code,
        }),
    )
    .await;
    println!("exit {exit_code}");
    let shown = if !stdout.trim().is_empty() {
        last_chars(&stdout, 4000)
    } else if !stderr.trim().is_empty() {
        last_chars(&stderr, 4000)
    } else {
        String::new()
    };
    if !shown.is_empty() {
        println!("{shown}");
    }
    if !stdout.trim().is_empty() && !stderr.trim().is_empty() {
        println!("stderr:\n{}", last_chars(&stderr, 4000));
    }
}

async fn git_command(root: &str) {
    let root = root.trim();
    if root.is_empty() {
        println!("Usage: /code git <root>");
        return;
    }
    let base = match workspace(root) {
        Ok(base) => base,
        Err(e) => {
            println!("code failed: {e}");
            return;
        }
    };
    let result = git_output(&base, &["status", "--short", "--branch"]).await;
    if result.get("ok").and_then(Value::as_bool) == Some(true) {
        let stdout = result.get("stdout").and_then(Value::as_str).unwrap_or("");
        if stdout.trim().is_empty() {
            println!("git: clean");
        } else {
            print!("{stdout}");
        }
    } else {
        let error = result
            .get("error")
            .and_then(Value::as_str)
            .or_else(|| result.get("stderr").and_then(Value::as_str))
            .unwrap_or("git failed");
        println!("code failed: {}", error.trim());
    }
}

/// Handle `/code analyze|plan|preview|apply|run|git`.
pub async fn code_command(args: &str) {
    let raw = args.trim();
    if raw.is_empty() {
        println!("Usage: /code analyze <root> · /code plan <root> :: <instruction> · /code preview <plan> · /code apply <plan> --approve · /code run <root> :: <command> --approve · /code git <root>");
        return;
    }
    let (sub, rest) = match raw.split_once(char::is_whitespace) {
        Some((sub, rest)) => (sub.to_ascii_lowercase(), rest.trim()),
        None => (raw.to_ascii_lowercase(), ""),
    };
    match sub.as_str() {
        "analyze" => {
            if rest.is_empty() {
                println!("Usage: /code analyze <root>");
                return;
            }
            let info = match analyze_workspace(rest).await {
                Ok(info) => info,
                Err(e) => {
                    println!("code failed: {e}");
                    return;
                }
            };
            println!("root      {}", info.root.display());
            println!("files     {}", info.file_count);
            println!("folders   {}", info.dir_count);
            println!("size      {} bytes", info.total_bytes);
            if info.languages.is_empty() {
                println!("languages none");
            } else {
                let text: Vec<String> = info
                    .languages
                    .iter()
                    .map(|(lang, n)| format!("{lang} {n}"))
                    .collect();
                println!("languages {}", text.join(", "));
            }
            if info.manifests.is_empty() {
                println!("manifests none");
            } else {
                println!("manifests {}", info.manifests.join(", "));
            }
            if info.truncated {
                println!("note      stopped after {MAX_FILES} files");
            }
        }
        "plan" => {
            let db_path = LoopPaths::discover().database();
            plan_command(&db_path, rest).await;
        }
        "preview" => {
            let Some(store) = read_db().await else {
                println!("Could not open the database.");
                return;
            };
            let reference = rest.split_whitespace().next();
            preview_command(&store, reference).await;
        }
        "apply" => {
            let Some(store) = write_db().await else {
                println!("Could not open the database for writing.");
                return;
            };
            apply_command(&store, rest).await;
        }
        "run" => {
            let Some(store) = write_db().await else {
                println!("Could not open the database for writing.");
                return;
            };
            run_command(&store, rest).await;
        }
        "git" => git_command(rest).await,
        _ => println!(
            "Unknown /code subcommand `{sub}`. Try analyze, plan, preview, apply, run or git."
        ),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_plan_from_fenced_json() {
        let text = "```json\n{\"summary\": \"add file\", \"files\": [{\"path\": \"src\\\\a.rs\", \"action\": \"update\", \"content\": \"hi\"}], \"commands\": [\"cargo test\"]}\n```";
        let plan = parse_plan(text).unwrap();
        assert_eq!(plan["summary"], "add file");
        assert_eq!(plan["files"][0]["path"], "src/a.rs");
        assert_eq!(plan["files"][0]["action"], "update");
        assert_eq!(plan["commands"][0], "cargo test");
        assert!(plan["tests"].as_array().unwrap().is_empty());
    }

    #[test]
    fn rejects_plan_without_json() {
        assert!(parse_plan("no json here").is_err());
        assert!(parse_plan("{\"files\": \"nope\"}").is_err());
    }

    #[test]
    fn safe_rel_blocks_traversal_and_roots() {
        assert!(safe_rel("src/main.rs"));
        assert!(!safe_rel(""));
        assert!(!safe_rel("..\\secret.txt"));
        assert!(!safe_rel("a/../b"));
        assert!(!safe_rel("/etc/passwd"));
        assert!(!safe_rel("C:/Windows/a.txt"));
        assert!(!safe_rel("a//b"));
    }

    #[test]
    fn diff_shows_changed_lines_with_headers() {
        let diff = make_diff("a.txt", "one\ntwo\nthree\n", "one\nTWO\nthree\n");
        assert!(diff.starts_with("--- a/a.txt\n+++ b/a.txt\n@@"));
        assert!(diff.contains("-two"));
        assert!(diff.contains("+TWO"));
        assert!(diff.contains(" three"));
        assert_eq!(make_diff("a.txt", "same", "same"), "");
    }

    #[test]
    fn resolve_within_blocks_escape() {
        let base = std::fs::canonicalize(std::env::temp_dir()).unwrap();
        assert!(resolve_within(&base, "../outside.txt").is_none());
        assert!(resolve_within(&base, "inside.txt").is_some());
    }
}
