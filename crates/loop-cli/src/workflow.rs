//! `/workflow` and `/workflows` — saved multi-step workflows.
//!
//! Ports `backend/workflows/service.py` and the workflow handlers in
//! `backend/commands.py`: list, show, create, delete, run, runs and resume.
//! Runs are saved in `workflow_runs` with a step log and the run context.
//! Supported step types: agent, scan, condition, approval, output, notify and
//! wait. Connector, browser, desktop and file_review steps fail with a clear
//! message because their Python runtimes are not ported yet.

use std::path::Path;
use std::time::Duration;

use chrono::Utc;
use loop_agent::Chat;
use loop_storage::Store;
use serde_json::{json, Map, Value};

use crate::{db_now, new_hex_id, read_db, sql_text, write_db};

const STEP_TYPES: [&str; 11] = [
    "agent",
    "connector",
    "scan",
    "condition",
    "approval",
    "output",
    "browser",
    "desktop",
    "notify",
    "wait",
    "file_review",
];

#[derive(Clone)]
struct Workflow {
    id: String,
    name: String,
    description: String,
    trigger: Value,
    steps: Vec<Value>,
    enabled: bool,
    created_at: String,
    updated_at: String,
}

impl Workflow {
    fn to_json(&self) -> Value {
        json!({
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "trigger": self.trigger,
            "steps": self.steps,
            "enabled": self.enabled,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        })
    }
}

struct RunRow {
    id: String,
    workflow_id: String,
    status: String,
    trigger: String,
    log: Vec<Value>,
    output: Value,
    error: String,
    started_at: String,
    finished_at: Option<String>,
}

impl RunRow {
    fn to_json(&self) -> Value {
        json!({
            "id": self.id,
            "workflow_id": self.workflow_id,
            "status": self.status,
            "trigger": self.trigger,
            "log": self.log,
            "output": self.output,
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        })
    }
}

fn short_id(id: &str) -> String {
    id.chars().take(8).collect()
}

fn take_chars(text: &str, max: usize) -> String {
    if text.chars().count() <= max {
        return text.to_string();
    }
    text.chars().take(max).collect()
}

/// Check the steps list the same way `WorkflowService._validate_steps` does.
pub fn validate_steps(steps: &[Value]) -> Result<Vec<Value>, String> {
    if steps.is_empty() {
        return Err("A workflow needs at least one step".to_string());
    }
    let mut clean = Vec::new();
    for (i, step) in steps.iter().enumerate() {
        let Some(obj) = step.as_object() else {
            return Err(format!("Step {} is not an object", i + 1));
        };
        let kind = obj.get("type").and_then(Value::as_str).unwrap_or("");
        if !STEP_TYPES.contains(&kind) {
            return Err(format!(
                "Step {}: unknown type '{}'. Use one of {}",
                i + 1,
                kind,
                STEP_TYPES.join(", ")
            ));
        }
        if kind == "agent"
            && obj
                .get("prompt")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .is_empty()
        {
            return Err(format!("Step {}: agent steps need a prompt", i + 1));
        }
        clean.push(step.clone());
    }
    Ok(clean)
}

fn parse_trigger(text: &str) -> Value {
    serde_json::from_str::<Value>(text)
        .ok()
        .filter(Value::is_object)
        .unwrap_or_else(|| json!({"type": "manual"}))
}

fn parse_steps(text: &str) -> Vec<Value> {
    serde_json::from_str::<Value>(text)
        .ok()
        .and_then(|v| v.as_array().cloned())
        .unwrap_or_default()
}

async fn load_workflows(store: &Store) -> Vec<Workflow> {
    let rows = store
        .query_text(
            "select id, name, coalesce(description,''), coalesce(trigger,''), \
             coalesce(steps,''), case when enabled then 1 else 0 end, \
             coalesce(created_at,''), coalesce(updated_at,'') \
             from workflows order by created_at desc",
        )
        .await
        .unwrap_or_default();
    rows.into_iter()
        .map(|row| Workflow {
            id: row.first().cloned().unwrap_or_default(),
            name: row.get(1).cloned().unwrap_or_default(),
            description: row.get(2).cloned().unwrap_or_default(),
            trigger: parse_trigger(row.get(3).map(String::as_str).unwrap_or("")),
            steps: parse_steps(row.get(4).map(String::as_str).unwrap_or("")),
            enabled: row.get(5).map(String::as_str) == Some("1"),
            created_at: row.get(6).cloned().unwrap_or_default(),
            updated_at: row.get(7).cloned().unwrap_or_default(),
        })
        .collect()
}

async fn find_workflow(store: &Store, reference: &str) -> Option<Workflow> {
    let reference = reference.trim();
    if reference.is_empty() {
        return None;
    }
    let flows = load_workflows(store).await;
    if let Some(flow) = flows.iter().find(|f| f.id == reference) {
        return Some(flow.clone());
    }
    flows
        .into_iter()
        .find(|flow| flow.id.starts_with(reference))
}

fn parse_run_row(row: &[String]) -> RunRow {
    let log = serde_json::from_str::<Value>(row.get(4).map(String::as_str).unwrap_or("[]"))
        .ok()
        .and_then(|v| v.as_array().cloned())
        .unwrap_or_default();
    let output = serde_json::from_str::<Value>(row.get(5).map(String::as_str).unwrap_or("{}"))
        .ok()
        .filter(Value::is_object)
        .unwrap_or_else(|| json!({"context": {}}));
    let finished = row.get(8).cloned().unwrap_or_default();
    RunRow {
        id: row.first().cloned().unwrap_or_default(),
        workflow_id: row.get(1).cloned().unwrap_or_default(),
        status: row.get(2).cloned().unwrap_or_default(),
        trigger: row.get(3).cloned().unwrap_or_default(),
        log,
        output,
        error: row.get(6).cloned().unwrap_or_default(),
        started_at: row.get(7).cloned().unwrap_or_default(),
        finished_at: if finished.is_empty() {
            None
        } else {
            Some(finished)
        },
    }
}

const RUN_COLUMNS: &str = "id, workflow_id, coalesce(status,''), coalesce(trigger,''), \
     coalesce(log,'[]'), coalesce(output,'{}'), coalesce(error,''), \
     coalesce(started_at,''), coalesce(finished_at,'')";

async fn load_runs(store: &Store, workflow_id: Option<&str>, limit: usize) -> Vec<RunRow> {
    let sql = match workflow_id {
        Some(id) => format!(
            "select {RUN_COLUMNS} from workflow_runs where workflow_id = {} order by started_at desc limit {limit}",
            sql_text(id)
        ),
        None => format!(
            "select {RUN_COLUMNS} from workflow_runs order by started_at desc limit {limit}"
        ),
    };
    store
        .query_text(&sql)
        .await
        .unwrap_or_default()
        .iter()
        .map(|row| parse_run_row(row))
        .collect()
}

fn condition_passes(step: &Value, context: &Map<String, Value>) -> (bool, String) {
    let needle = step
        .get("contains")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_lowercase();
    let text = context
        .get("last_output")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_lowercase();
    let passed = needle.is_empty() || text.contains(&needle);
    (passed, needle)
}

/// Create or refresh the scheduled task for a workflow with a schedule trigger.
async fn sync_trigger(store: &Store, workflow: &Workflow) {
    if workflow.trigger.get("type").and_then(Value::as_str) != Some("schedule") {
        return;
    }
    let Some(schedule) = workflow.trigger.get("schedule").filter(|v| v.is_object()) else {
        return;
    };
    let tz = workflow
        .trigger
        .get("timezone")
        .and_then(Value::as_str)
        .filter(|s| !s.trim().is_empty())
        .unwrap_or("UTC");
    let rows = store
        .query_text("select id, coalesce(params,'{}') from schedule_tasks where kind = 'workflow'")
        .await
        .unwrap_or_default();
    for row in rows {
        let params: Value = row
            .get(1)
            .and_then(|s| serde_json::from_str(s).ok())
            .unwrap_or(Value::Null);
        if params.get("workflow_id").and_then(Value::as_str) == Some(workflow.id.as_str()) {
            let Some(id) = row.first().and_then(|v| crate::safe_id(v)) else {
                return;
            };
            let next = crate::schedule::compute_next(schedule, Utc::now(), tz);
            let sql = format!(
                "update schedule_tasks set schedule = {}, timezone = {}, next_run = {}, \
                 enabled = 1, paused = 0, last_status = 'scheduled', updated_at = {} where id = {}",
                sql_text(&schedule.to_string()),
                sql_text(tz),
                sql_text(&crate::schedule::db_time(next)),
                sql_text(&db_now()),
                sql_text(id)
            );
            let _ = store.execute(&sql).await;
            return;
        }
    }
    let id = new_hex_id();
    let next = crate::schedule::compute_next(schedule, Utc::now(), tz);
    let text = format!("run workflow {} on schedule", workflow.name);
    let name = format!("Workflow: {}", workflow.name);
    let params = json!({"workflow_id": workflow.id});
    let now = db_now();
    let sql = format!(
        "insert into schedule_tasks (id, name, kind, prompt, schedule, params, timezone, enabled, paused, \
         requires_approval, approved, retries, retry_delay_s, retry_count, next_run, last_run, last_status, \
         last_error, created_at, updated_at) values ({}, {}, 'workflow', {}, {}, {}, {}, 1, 0, 0, 1, 2, 60, 0, \
         {}, null, 'scheduled', '', {}, {})",
        sql_text(&id),
        sql_text(&name),
        sql_text(&text),
        sql_text(&schedule.to_string()),
        sql_text(&params.to_string()),
        sql_text(tz),
        sql_text(&crate::schedule::db_time(next)),
        sql_text(&now),
        sql_text(&now),
    );
    let _ = store.execute(&sql).await;
}

async fn list_workflows() {
    let Some(store) = read_db().await else {
        println!("Could not open the database.");
        return;
    };
    let flows = load_workflows(&store).await;
    if flows.is_empty() {
        println!("No workflows yet. Create one in GUI → Workflows.");
        return;
    }
    println!("Workflows");
    for flow in &flows {
        let trigger = flow
            .trigger
            .get("type")
            .and_then(Value::as_str)
            .unwrap_or("manual");
        println!(
            "- `{}` - {} - {} step(s) - trigger {trigger}",
            short_id(&flow.id),
            flow.name,
            flow.steps.len()
        );
    }
}

async fn list_library() {
    let Some(store) = read_db().await else {
        println!("Could not open the database.");
        return;
    };
    let flows = load_workflows(&store).await;
    if flows.is_empty() {
        println!("No saved workflows yet. Record one with `/record start`.");
        return;
    }
    println!("Workflow library");
    for flow in &flows {
        let tags: Vec<String> = flow
            .trigger
            .get("tags")
            .and_then(Value::as_array)
            .map(|items| {
                items
                    .iter()
                    .filter_map(|v| v.as_str().map(str::to_string))
                    .collect()
            })
            .unwrap_or_default();
        let runs = load_runs(&store, Some(&flow.id), 1).await;
        let last = runs
            .first()
            .map(|r| format!(" - last run {}", r.status))
            .unwrap_or_default();
        let tag_text = if tags.is_empty() {
            String::new()
        } else {
            format!(" - {}", tags.join(", "))
        };
        println!(
            "- `{}` - {} - {} step(s){tag_text}{last}",
            short_id(&flow.id),
            flow.name,
            flow.steps.len()
        );
    }
    println!("\nRun: /workflows run <id> --approve - details: /workflows show <id>.");
}

async fn create_command(raw: &str) {
    let payload = raw
        .split_once(char::is_whitespace)
        .map(|(_, rest)| rest.trim())
        .unwrap_or("");
    if payload.is_empty() {
        println!("Usage: /workflow create <json> with name, trigger and steps.");
        return;
    }
    let data: Value = match serde_json::from_str(payload) {
        Ok(value) => value,
        Err(e) => {
            println!("workflow failed: could not read JSON: {e}");
            return;
        }
    };
    if !data.is_object() {
        println!("workflow failed: the workflow JSON must be an object");
        return;
    }
    let steps_input = data
        .get("steps")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    let steps = match validate_steps(&steps_input) {
        Ok(steps) => steps,
        Err(e) => {
            println!("workflow failed: {e}");
            return;
        }
    };
    let raw_name = data
        .get("name")
        .and_then(Value::as_str)
        .unwrap_or("Untitled workflow");
    let name = if raw_name.is_empty() {
        "Untitled workflow".to_string()
    } else {
        raw_name.to_string()
    };
    let description = data
        .get("description")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    let trigger = data
        .get("trigger")
        .filter(|v| v.is_object())
        .cloned()
        .unwrap_or_else(|| json!({"type": "manual"}));
    let enabled = data.get("enabled").and_then(Value::as_bool).unwrap_or(true);
    let Some(store) = write_db().await else {
        println!("Could not open the database for writing.");
        return;
    };
    let id = new_hex_id();
    let now = db_now();
    let sql = format!(
        "insert into workflows (id, name, description, trigger, steps, enabled, created_at, updated_at) \
         values ({}, {}, {}, {}, {}, {}, {}, {})",
        sql_text(&id),
        sql_text(&name),
        sql_text(&description),
        sql_text(&trigger.to_string()),
        sql_text(&Value::Array(steps.clone()).to_string()),
        if enabled { 1 } else { 0 },
        sql_text(&now),
        sql_text(&now),
    );
    if let Err(e) = store.execute(&sql).await {
        println!("workflow failed: {e}");
        return;
    }
    let workflow = Workflow {
        id: id.clone(),
        name: name.clone(),
        description,
        trigger,
        steps,
        enabled,
        created_at: now.clone(),
        updated_at: now,
    };
    sync_trigger(&store, &workflow).await;
    println!("Created workflow `{}` ({name}).", short_id(&id));
}

async fn delete_command(tokens: &[&str]) {
    let Some(reference) = tokens.get(1).copied().filter(|s| !s.is_empty()) else {
        println!("Usage: /workflow [list | show <id> | create <json> | delete <id> | run <id> [--approve] | runs [id] | resume <run>]");
        return;
    };
    let Some(store) = write_db().await else {
        println!("Could not open the database for writing.");
        return;
    };
    let Some(workflow) = find_workflow(&store, reference).await else {
        println!("Workflow not found.");
        return;
    };
    let id = sql_text(&workflow.id);
    let _ = store
        .execute(&format!(
            "delete from workflow_runs where workflow_id = {id}"
        ))
        .await;
    if let Err(e) = store
        .execute(&format!("delete from workflows where id = {id}"))
        .await
    {
        println!("workflow failed: {e}");
        return;
    }
    println!("Deleted workflow `{}`.", workflow.name);
}

async fn show_command(tokens: &[&str]) {
    let Some(reference) = tokens.get(1).copied().filter(|s| !s.is_empty()) else {
        println!("Usage: /workflow [list | show <id> | create <json> | delete <id> | run <id> [--approve] | runs [id] | resume <run>]");
        return;
    };
    let Some(store) = read_db().await else {
        println!("Could not open the database.");
        return;
    };
    let Some(workflow) = find_workflow(&store, reference).await else {
        println!("Workflow not found.");
        return;
    };
    match serde_json::to_string_pretty(&workflow.to_json()) {
        Ok(text) => println!("{}", take_chars(&text, 8000)),
        Err(e) => println!("workflow failed: {e}"),
    }
}

async fn runs_command(tokens: &[&str]) {
    let Some(store) = read_db().await else {
        println!("Could not open the database.");
        return;
    };
    let workflow_id = match tokens.get(1).copied().filter(|s| !s.is_empty()) {
        Some(reference) => find_workflow(&store, reference)
            .await
            .map(|flow| flow.id)
            .or_else(|| Some(reference.to_string())),
        None => None,
    };
    let runs = load_runs(&store, workflow_id.as_deref(), 30).await;
    if runs.is_empty() {
        println!("No workflow runs yet.");
        return;
    }
    for run in &runs {
        println!(
            "- {} - {} - {} step(s)",
            run.started_at,
            run.status,
            run.log.len()
        );
    }
}

async fn run_command(raw: &str, tokens: &[&str]) {
    let Some(reference) = tokens.get(1).copied().filter(|s| !s.is_empty()) else {
        println!("Usage: /workflow [list | show <id> | create <json> | delete <id> | run <id> [--approve] | runs [id] | resume <run>]");
        return;
    };
    let Some(store) = write_db().await else {
        println!("Could not open the database for writing.");
        return;
    };
    let Some(workflow) = find_workflow(&store, reference).await else {
        println!("Workflow not found.");
        return;
    };
    let approved = raw.split_whitespace().any(|token| token == "--approve");
    let db_path = loop_core::LoopPaths::discover().database();
    match run_by_id(&store, &db_path, &workflow.id, "cli", approved).await {
        Ok(run) => {
            let id = run.get("id").and_then(Value::as_str).unwrap_or("");
            let status = run.get("status").and_then(Value::as_str).unwrap_or("");
            println!("Run `{}`: {status}.", short_id(id));
            let error = run.get("error").and_then(Value::as_str).unwrap_or("");
            if !error.is_empty() {
                println!("error: {error}");
            }
            if status == "awaiting_approval" {
                println!("Resume with: /workflow resume {} --approve", short_id(id));
            }
        }
        Err(e) => println!("workflow failed: {e}"),
    }
}

async fn resume_command(tokens: &[&str]) {
    let Some(reference) = tokens.get(1).copied().filter(|s| !s.is_empty()) else {
        println!("Usage: /workflow [list | show <id> | create <json> | delete <id> | run <id> [--approve] | runs [id] | resume <run>]");
        return;
    };
    let Some(store) = write_db().await else {
        println!("Could not open the database for writing.");
        return;
    };
    let db_path = loop_core::LoopPaths::discover().database();
    match resume_run(&store, &db_path, reference).await {
        Ok(run) => {
            let status = run.get("status").and_then(Value::as_str).unwrap_or("");
            println!("Resumed: {status}.");
            let error = run.get("error").and_then(Value::as_str).unwrap_or("");
            if !error.is_empty() {
                println!("error: {error}");
            }
        }
        Err(e) => println!("workflow failed: {e}"),
    }
}

/// Create a run row and execute the workflow from the first step.
pub(crate) async fn run_by_id(
    store: &Store,
    db_path: &Path,
    workflow_id: &str,
    trigger: &str,
    approved: bool,
) -> Result<Value, String> {
    let Some(workflow) = find_workflow(store, workflow_id).await else {
        return Err("Workflow not found".to_string());
    };
    let run_id = new_hex_id();
    let sql = format!(
        "insert into workflow_runs (id, workflow_id, status, trigger, log, output, error, started_at, finished_at) \
         values ({}, {}, 'running', {}, '[]', '{{\"context\":{{}}}}', '', {}, null)",
        sql_text(&run_id),
        sql_text(&workflow.id),
        sql_text(trigger),
        sql_text(&db_now()),
    );
    store.execute(&sql).await.map_err(|e| e.to_string())?;
    execute(store, db_path, &workflow, &run_id, approved, 0, Map::new()).await
}

/// Continue one run from the step that was waiting for approval.
async fn resume_run(store: &Store, db_path: &Path, reference: &str) -> Result<Value, String> {
    let runs = load_runs(store, None, 500).await;
    let run = runs
        .iter()
        .find(|r| r.id == reference)
        .or_else(|| runs.iter().find(|r| r.id.starts_with(reference)))
        .ok_or_else(|| "Workflow run not found".to_string())?;
    if run.status != "awaiting_approval" {
        return Err("This run is not waiting for approval".to_string());
    }
    let context = run
        .output
        .get("context")
        .and_then(Value::as_object)
        .cloned()
        .unwrap_or_default();
    let start_index = run
        .output
        .get("next_index")
        .and_then(Value::as_u64)
        .unwrap_or(0) as usize;
    let Some(workflow) = find_workflow(store, &run.workflow_id).await else {
        return Err("Workflow not found".to_string());
    };
    let sql = format!(
        "update workflow_runs set status = 'running', output = {}, finished_at = null where id = {}",
        sql_text(&json!({"context": context}).to_string()),
        sql_text(&run.id),
    );
    store.execute(&sql).await.map_err(|e| e.to_string())?;
    execute(
        store,
        db_path,
        &workflow,
        &run.id,
        true,
        start_index,
        context,
    )
    .await
}

async fn execute(
    store: &Store,
    db_path: &Path,
    workflow: &Workflow,
    run_id: &str,
    approved: bool,
    start_index: usize,
    mut context: Map<String, Value>,
) -> Result<Value, String> {
    let mut log: Vec<Value> = Vec::new();
    let mut status = "done".to_string();
    let mut pending_index: Option<usize> = None;
    for (index, step) in workflow.steps.iter().enumerate().skip(start_index) {
        let kind = step
            .get("type")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        let mut entry = json!({
            "index": index,
            "type": kind,
            "status": "running",
            "ts": Utc::now().to_rfc3339(),
        });
        if kind == "approval" {
            if !approved {
                entry["status"] = json!("awaiting_approval");
                entry["message"] = json!(step
                    .get("message")
                    .and_then(Value::as_str)
                    .unwrap_or("Approval required"));
                log.push(entry);
                status = "awaiting_approval".to_string();
                pending_index = Some(index);
                break;
            }
            entry["status"] = json!("approved");
            log.push(entry);
            continue;
        }
        if kind == "condition" {
            let (passed, needle) = condition_passes(step, &context);
            entry["status"] = json!(if passed { "passed" } else { "skipped" });
            entry["contains"] = json!(needle);
            log.push(entry);
            if !passed {
                continue;
            }
            continue;
        }
        match run_step(store, db_path, step, &context, approved).await {
            Ok(output) => {
                context.insert("last_output".into(), json!(output));
                let record = json!({"step": index, "type": kind, "output": output});
                match context.get_mut("outputs").and_then(Value::as_array_mut) {
                    Some(items) => items.push(record),
                    None => {
                        context.insert("outputs".into(), json!([record]));
                    }
                }
                entry["status"] = json!("done");
                entry["output"] = json!(take_chars(&output, 4000));
                log.push(entry);
            }
            Err(e) => {
                entry["status"] = json!("error");
                entry["error"] = json!(e);
                log.push(entry);
                status = "error".to_string();
                context.insert("error".into(), json!(e));
                break;
            }
        }
    }
    let mut output = Map::new();
    output.insert("context".into(), Value::Object(context.clone()));
    if let Some(index) = pending_index {
        output.insert("next_index".into(), json!(index));
    }
    let error_text = context
        .get("error")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    let previous: Vec<Value> = store
        .query_text(&format!(
            "select coalesce(log,'[]') from workflow_runs where id = {}",
            sql_text(run_id)
        ))
        .await
        .unwrap_or_default()
        .first()
        .and_then(|row| row.first())
        .and_then(|text| serde_json::from_str::<Value>(text).ok())
        .and_then(|v| v.as_array().cloned())
        .unwrap_or_default();
    let mut full_log = previous;
    full_log.extend(log);
    let finished = if status == "awaiting_approval" {
        "null".to_string()
    } else {
        sql_text(&db_now())
    };
    let update = format!(
        "update workflow_runs set log = {}, status = {}, error = {}, output = {}, finished_at = {finished} where id = {}",
        sql_text(&Value::Array(full_log).to_string()),
        sql_text(&status),
        sql_text(&error_text),
        sql_text(&Value::Object(output).to_string()),
        sql_text(run_id),
    );
    store.execute(&update).await.map_err(|e| e.to_string())?;
    let rows = store
        .query_text(&format!(
            "select {RUN_COLUMNS} from workflow_runs where id = {} limit 1",
            sql_text(run_id)
        ))
        .await
        .unwrap_or_default();
    match rows.first() {
        Some(row) => Ok(parse_run_row(row).to_json()),
        None => Ok(json!({
            "id": run_id,
            "status": status,
            "error": error_text,
        })),
    }
}

async fn run_step(
    store: &Store,
    db_path: &Path,
    step: &Value,
    context: &Map<String, Value>,
    approved: bool,
) -> Result<String, String> {
    let kind = step.get("type").and_then(Value::as_str).unwrap_or("");
    match kind {
        "agent" => {
            let mut prompt = step
                .get("prompt")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            let previous = context
                .get("last_output")
                .and_then(Value::as_str)
                .unwrap_or("");
            let include_previous = step
                .get("include_previous")
                .and_then(Value::as_bool)
                .unwrap_or(true);
            if !previous.is_empty() && include_previous {
                prompt = format!(
                    "{prompt}\n\nPrevious step output:\n{}",
                    take_chars(previous, 6000)
                );
            }
            let profile = step
                .get("agent")
                .and_then(Value::as_str)
                .filter(|s| !s.trim().is_empty())
                .unwrap_or("assistant");
            ask_agent(store, db_path, profile, &prompt).await
        }
        "scan" => {
            let path = step
                .get("path")
                .and_then(Value::as_str)
                .filter(|s| !s.trim().is_empty())
                .ok_or_else(|| "Scan step needs a path".to_string())?;
            let recursive = step
                .get("recursive")
                .and_then(Value::as_bool)
                .unwrap_or(true);
            crate::schedule::run_scan(store, &json!({"path": path, "recursive": recursive})).await
        }
        "connector" => {
            if !approved {
                return Err("Connector steps need approval".to_string());
            }
            let account_id = step.get("account_id").and_then(Value::as_str).unwrap_or("");
            let action = step.get("action").and_then(Value::as_str).unwrap_or("");
            if account_id.is_empty() || action.is_empty() {
                return Err("Connector step needs account_id and action".to_string());
            }
            Err("connector steps need the Python connectors runtime; not ported to the Rust CLI yet"
                .to_string())
        }
        "output" => {
            let label = step
                .get("label")
                .and_then(Value::as_str)
                .unwrap_or("result");
            let last = context
                .get("last_output")
                .and_then(Value::as_str)
                .unwrap_or("");
            Ok(format!("{label}: {last}"))
        }
        "browser" => {
            if !approved {
                return Err("Browser steps need approval".to_string());
            }
            Err("browser steps need computer use; not ported to the Rust CLI yet".to_string())
        }
        "desktop" => {
            if !approved {
                return Err("Desktop steps need approval".to_string());
            }
            let target = step.get("target").and_then(Value::as_str).unwrap_or("");
            if target.trim().is_empty() {
                return Err("Desktop step needs a target".to_string());
            }
            Err(
                "desktop steps need the local computer runtime; not ported to the Rust CLI yet"
                    .to_string(),
            )
        }
        "notify" => {
            let title = take_chars(
                step.get("title")
                    .and_then(Value::as_str)
                    .unwrap_or("Workflow notification"),
                300,
            );
            let body = take_chars(step.get("body").and_then(Value::as_str).unwrap_or(""), 8000);
            let level = match step.get("level").and_then(Value::as_str).unwrap_or("info") {
                "success" => "success",
                "warning" => "warning",
                "error" => "error",
                _ => "info",
            };
            let id = new_hex_id();
            let now = db_now();
            let sql = format!(
                "insert into operator_notifications (id, kind, title, body, level, source, read, created_at) \
                 values ({}, 'workflow', {}, {}, {}, 'workflow', 0, {})",
                sql_text(&id),
                sql_text(&title),
                sql_text(&body),
                sql_text(level),
                sql_text(&now),
            );
            store.execute(&sql).await.map_err(|e| e.to_string())?;
            Ok(json!({
                "id": id,
                "kind": "workflow",
                "title": title,
                "body": body,
                "level": level,
                "source": "workflow",
                "read": false,
                "created_at": now,
            })
            .to_string())
        }
        "wait" => {
            let seconds = step
                .get("seconds")
                .and_then(Value::as_f64)
                .unwrap_or(1.0)
                .clamp(0.0, 300.0);
            tokio::time::sleep(Duration::from_secs_f64(seconds)).await;
            Ok("waited".to_string())
        }
        "file_review" => Err("file_review steps are not ported to the Rust CLI yet".to_string()),
        other => Err(format!("Unsupported step type: {other}")),
    }
}

/// Run one prompt on an agent profile through `loop-agent` and the active provider.
async fn ask_agent(
    store: &Store,
    db_path: &Path,
    profile: &str,
    prompt: &str,
) -> Result<String, String> {
    let rows = store
        .query_text(&format!(
            "select coalesce(instructions,''), coalesce(model,'') from agent_profiles where id = {}",
            sql_text(profile)
        ))
        .await
        .unwrap_or_default();
    let (instructions, model) = match rows.first() {
        Some(row) => (
            row.first().cloned().unwrap_or_default(),
            row.get(1).cloned().unwrap_or_default(),
        ),
        None => (String::new(), String::new()),
    };
    let model = model.trim().to_string();
    let model_opt = (!model.is_empty()).then_some(model.as_str());
    let (client, chosen) = crate::code::provider_client(db_path, store, model_opt).await?;
    let system = if instructions.trim().is_empty() {
        format!("You are LOOP's {profile} specialist.")
    } else {
        instructions
    };
    let mut chat = Chat::new(client, Some(chosen), system);
    chat.send(prompt, |_| {}).await.map_err(|e| e.to_string())
}

/// Handle `/workflow` and `/workflows`.
pub async fn workflow_command(args: &str, library_alias: bool) {
    let raw = args.trim();
    let tokens: Vec<&str> = raw.split_whitespace().collect();
    let sub = tokens
        .first()
        .copied()
        .unwrap_or("list")
        .to_ascii_lowercase();
    if library_alias
        && (raw.is_empty() || sub == "list" || !matches!(sub.as_str(), "run" | "show" | "runs"))
    {
        list_library().await;
        return;
    }
    match sub.as_str() {
        "list" => list_workflows().await,
        "create" => create_command(raw).await,
        "delete" => delete_command(&tokens).await,
        "show" => show_command(&tokens).await,
        "run" => run_command(raw, &tokens).await,
        "runs" => runs_command(&tokens).await,
        "resume" => resume_command(&tokens).await,
        _ => println!(
            "Usage: /workflow [list | show <id> | create <json> | delete <id> | run <id> [--approve] | runs [id] | resume <run>]"
        ),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validates_workflow_steps() {
        assert!(validate_steps(&[]).is_err());
        let unknown = vec![json!({"type": "teleport"})];
        assert!(validate_steps(&unknown)
            .unwrap_err()
            .contains("unknown type"));
        let no_prompt = vec![json!({"type": "agent"})];
        assert!(validate_steps(&no_prompt)
            .unwrap_err()
            .contains("need a prompt"));
        let good = vec![
            json!({"type": "agent", "prompt": "say hi"}),
            json!({"type": "wait", "seconds": 0}),
        ];
        assert_eq!(validate_steps(&good).unwrap().len(), 2);
    }

    #[test]
    fn condition_matches_last_output() {
        let step = json!({"type": "condition", "contains": "ERROR"});
        let mut context = Map::new();
        context.insert("last_output".into(), json!("An error happened"));
        let (passed, needle) = condition_passes(&step, &context);
        assert!(passed);
        assert_eq!(needle, "error");
        context.insert("last_output".into(), json!("all good"));
        assert!(!condition_passes(&step, &context).0);
        let empty = json!({"type": "condition"});
        assert!(condition_passes(&empty, &context).0);
    }

    #[test]
    fn trigger_and_steps_parse_with_defaults() {
        assert_eq!(parse_trigger("not json")["type"], "manual");
        assert_eq!(parse_trigger("{\"type\":\"manual\"}")["type"], "manual");
        assert!(parse_steps("[]").is_empty());
        assert_eq!(parse_steps("{\"a\":1}").len(), 0);
    }

    async fn insert_workflow(store: &Store, id: &str, steps: Value) {
        let now = db_now();
        let sql = format!(
            "insert into workflows (id, name, description, trigger, steps, enabled, created_at, updated_at) \
             values ({}, 'Test workflow', '', '{{\"type\":\"manual\"}}', {}, 1, {}, {})",
            sql_text(id),
            sql_text(&steps.to_string()),
            sql_text(&now),
            sql_text(&now),
        );
        store.execute(&sql).await.unwrap();
    }

    #[tokio::test]
    async fn run_stops_at_approval_and_resumes() {
        let store = Store::open_for_tests().await.unwrap();
        let workflow_id = "wfapproval00000000000000000001";
        insert_workflow(
            &store,
            workflow_id,
            json!([
                {"type": "output", "label": "start"},
                {"type": "notify", "title": "hello"},
                {"type": "approval", "message": "ok?"},
                {"type": "output", "label": "end"},
            ]),
        )
        .await;
        let run = run_by_id(&store, Path::new("."), workflow_id, "cli", false)
            .await
            .unwrap();
        assert_eq!(run["status"], "awaiting_approval");
        assert_eq!(run["output"]["next_index"], 2);
        assert_eq!(run["log"].as_array().unwrap().len(), 3);
        let notes = store
            .query_text("select title from operator_notifications")
            .await
            .unwrap();
        assert_eq!(notes[0][0], "hello");
        let run_id = run["id"].as_str().unwrap();
        let resumed = resume_run(&store, Path::new("."), &run_id[..8])
            .await
            .unwrap();
        assert_eq!(resumed["status"], "done");
        assert_eq!(resumed["log"].as_array().unwrap().len(), 5);
        assert_eq!(resumed["log"][3]["status"], "approved");
        assert!(resumed["output"]["context"]["last_output"]
            .as_str()
            .unwrap()
            .contains("end:"));
    }

    #[tokio::test]
    async fn browser_step_reports_not_ported() {
        let store = Store::open_for_tests().await.unwrap();
        let workflow_id = "wfbrowser000000000000000000001";
        insert_workflow(
            &store,
            workflow_id,
            json!([{"type": "browser", "actions": [{"type": "navigate", "target": "https://example.com"}]}]),
        )
        .await;
        let run = run_by_id(&store, Path::new("."), workflow_id, "cli", true)
            .await
            .unwrap();
        assert_eq!(run["status"], "error");
        assert!(run["error"].as_str().unwrap().contains("not ported"));
        assert_eq!(run["log"][0]["status"], "error");
    }
}
