//! `/plan` — deterministic execution plans.
//!
//! Ports `backend/operator/planner.py` (`build_plan`, `approve_steps`) and the
//! `show`, `approve` and create parts of `OperatorService.plan_task` /
//! `approve_plan`. It writes the same `operator_tasks`, `operator_task_events`
//! and `operator_notifications` rows. Approving a plan marks the steps
//! approved; it does not run them. Running an approved plan needs the operator
//! engine, which is not ported.

use regex::Regex;
use std::sync::OnceLock;

use crate::{db_now, json_setting, new_hex_id, read_db, safe_id, sql_text, write_db};

const APP_WORDS: [&str; 11] = [
    "vscode", "vs code", "chrome", "firefox", "edge", "terminal", "excel", "word", "notepad",
    "explorer", "browser",
];
const SENSITIVE: [&str; 14] = [
    "purchase",
    "buy",
    "pay",
    "delete",
    "remove",
    "send",
    "post",
    "publish",
    "upload",
    "install",
    "uninstall",
    "format",
    "overwrite",
    "submit",
];

struct Patterns {
    urls: Regex,
    files: Regex,
    analyze: Regex,
    build: Regex,
    login: Regex,
    login_step: Regex,
    filter: Regex,
    report: Regex,
}

fn patterns() -> &'static Patterns {
    static CELL: OnceLock<Patterns> = OnceLock::new();
    CELL.get_or_init(|| Patterns {
        urls: Regex::new(r#"https?://[^\s"'<>]+"#).expect("url pattern"),
        files: Regex::new(
            r#"(?:[A-Za-z]:[\\/][^\s"'<>]+|(?:\.{0,2}/)?[\w.-]+(?:[\\/][\w.-]+)+|[\w-]+\.(?:py|js|ts|json|md|txt|csv|xlsx|pdf|docx|zip))"#,
        )
        .expect("file pattern"),
        analyze: Regex::new(r"\b(analyz|inspect|review|report)\b").expect("analyze pattern"),
        build: Regex::new(r"\b(build|create|write|code)\b").expect("build pattern"),
        login: Regex::new(r"\b(log ?in|sign ?in|authenticate)\b").expect("login pattern"),
        login_step: Regex::new(r"\b(log ?in|sign ?in)\b").expect("login step pattern"),
        filter: Regex::new(r"\b(filter|apply filter|search)\b").expect("filter pattern"),
        report: Regex::new(r"\b(report|summary|summarize)\b").expect("report pattern"),
    })
}

fn clean_url(url: &str) -> String {
    url.trim_end_matches(|c: char| ").,;:!?".contains(c))
        .to_string()
}

/// Build a plan with the same rules and text as `planner.build_plan`.
pub fn build_plan(
    objective: &str,
    context_apps: &[String],
    context_workspace: &str,
    agent: &str,
) -> serde_json::Value {
    let p = patterns();
    let text = objective;
    let low = text.to_lowercase();
    let urls: Vec<String> = p
        .urls
        .find_iter(text)
        .map(|m| clean_url(m.as_str()))
        .filter(|u| !u.is_empty())
        .collect();
    let files: Vec<String> = p
        .files
        .find_iter(text)
        .map(|m| m.as_str().to_string())
        .filter(|f| f.chars().count() > 2)
        .collect();
    let mut apps: Vec<String> = context_apps
        .iter()
        .filter(|a| low.contains(&a.to_lowercase()))
        .cloned()
        .collect();
    if apps.is_empty() {
        apps = APP_WORDS
            .iter()
            .filter(|w| low.contains(**w))
            .map(|w| (*w).to_string())
            .collect();
    }

    let environment = if !urls.is_empty() {
        "browser"
    } else if !apps.is_empty() {
        "desktop"
    } else {
        "workspace"
    };
    let mut tools: Vec<String> = Vec::new();
    if !urls.is_empty() {
        tools.push("computer_plan".to_string());
        tools.push("computer_execute".to_string());
    }
    if p.analyze.is_match(&low) {
        tools.extend(
            ["list_directory", "read_file", "grep_files"]
                .iter()
                .map(|s| (*s).to_string()),
        );
    }
    if p.build.is_match(&low) {
        tools.extend(
            ["read_file", "write_file", "run_command"]
                .iter()
                .map(|s| (*s).to_string()),
        );
    }
    tools.sort();
    tools.dedup();

    let mut risks: Vec<String> = Vec::new();
    let mut approvals: Vec<String> = Vec::new();
    if p.login.is_match(&low) {
        risks.push(
            "The task touches a login. LOOP never stores or types passwords; use the redacted/manual path."
                .to_string(),
        );
        approvals.push("Account sign-in step".to_string());
    }
    if low.contains("download") {
        approvals.push("Downloading a file".to_string());
    }
    if SENSITIVE.iter().any(|w| low.contains(w)) {
        risks.push(
            "The request contains a possibly irreversible action. Review each step before approval."
                .to_string(),
        );
        approvals.push("Irreversible or outbound action".to_string());
    }
    if !urls.is_empty() {
        risks.push(
            "Web pages are untrusted input. Page text cannot change tool permissions.".to_string(),
        );
        approvals.push(format!("Browser navigation to: {}", urls.join(", ")));
    }
    if approvals.is_empty() {
        approvals.push("Execution of the generated steps".to_string());
    }

    let mut steps: Vec<serde_json::Value> = Vec::new();
    if !urls.is_empty() {
        steps.push(serde_json::json!({
            "title": format!("Open and inspect {}", urls[0]),
            "tool": "computer_execute",
            "detail": "Navigate, then capture the page state.",
            "requires_approval": true,
        }));
    }
    if p.login_step.is_match(&low) {
        steps.push(serde_json::json!({
            "title": "Complete the authorized sign-in",
            "tool": "computer_execute",
            "detail": "Use redacted input; ask the user for any secret.",
            "requires_approval": true,
        }));
    }
    if p.filter.is_match(&low) {
        steps.push(serde_json::json!({
            "title": "Apply the requested filters",
            "tool": "computer_execute",
            "detail": "Navigate the page controls with self-healing locators.",
            "requires_approval": false,
        }));
    }
    if low.contains("download") {
        steps.push(serde_json::json!({
            "title": "Download the requested file",
            "tool": "computer_execute",
            "detail": "Save into an approved folder only.",
            "requires_approval": true,
        }));
    }
    if p.report.is_match(&low) {
        steps.push(serde_json::json!({
            "title": "Produce the result report",
            "tool": "operator_report",
            "detail": "Summarize verified outputs.",
            "requires_approval": false,
        }));
    }
    if steps.is_empty() {
        let short: String = text.chars().take(120).collect();
        steps.push(serde_json::json!({
            "title": format!("Execute: {short}"),
            "tool": "agent",
            "detail": "Delegate to the selected agent.",
            "requires_approval": false,
        }));
    }
    for (i, step) in steps.iter_mut().enumerate() {
        if let Some(obj) = step.as_object_mut() {
            obj.insert("id".into(), serde_json::json!(format!("step-{}", i + 1)));
            obj.insert("status".into(), serde_json::json!("pending"));
            obj.insert("skipped".into(), serde_json::json!(false));
            if !obj.contains_key("requires_approval") {
                obj.insert("requires_approval".into(), serde_json::json!(false));
            }
        }
    }

    serde_json::json!({
        "objective": text,
        "agent": agent,
        "environment": environment,
        "applications": apps,
        "files": files,
        "urls": urls,
        "workspace": context_workspace,
        "tools": tools,
        "dependencies": [],
        "risks": risks,
        "approvals": approvals,
        "expected_output": "A verified task report with the real results of each step.",
        "steps": steps,
        "editable": true,
    })
}

/// Mark every step approved, same as `planner.approve_steps(plan, approve_all=True)`.
fn approve_steps(plan: &serde_json::Value) -> serde_json::Value {
    let mut steps = plan
        .get("steps")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    for step in &mut steps {
        if let Some(obj) = step.as_object_mut() {
            obj.insert("approved".into(), serde_json::json!(true));
            if obj.get("status").and_then(|v| v.as_str()) == Some("pending") {
                obj.insert("status".into(), serde_json::json!("approved"));
            }
        }
    }
    let mut next = plan.clone();
    if let Some(obj) = next.as_object_mut() {
        obj.insert("steps".into(), serde_json::Value::Array(steps));
    }
    next
}

fn pending_approval(steps: &[serde_json::Value]) -> bool {
    steps.iter().any(|s| {
        let approved = s.get("approved").and_then(|v| v.as_bool()).unwrap_or(false);
        let skipped = s.get("skipped").and_then(|v| v.as_bool()).unwrap_or(false);
        !approved && !skipped
    })
}

pub(crate) async fn add_event(
    store: &loop_storage::Store,
    task_id: &str,
    kind: &str,
    message: &str,
    status: &str,
    detail: serde_json::Value,
) {
    let last = store
        .query_text(&format!(
            "select coalesce(max(seq), 0) from operator_task_events where task_id = {}",
            sql_text(task_id)
        ))
        .await
        .unwrap_or_default()
        .first()
        .and_then(|r| r.first().and_then(|v| v.parse::<i64>().ok()))
        .unwrap_or(0);
    let seq = last + 1;
    let message: String = message.chars().take(4000).collect();
    let sql = format!(
        "insert into operator_task_events (id, task_id, seq, kind, status, message, detail, created_at) values ({}, {}, {seq}, {}, {}, {}, {}, {})",
        sql_text(&new_hex_id()),
        sql_text(task_id),
        sql_text(kind),
        sql_text(status),
        sql_text(&message),
        sql_text(&detail.to_string()),
        sql_text(&db_now())
    );
    let _ = store.execute(&sql).await;
}

async fn task_row(store: &loop_storage::Store, reference: &str) -> Option<Vec<String>> {
    let reference = reference.trim();
    if reference.is_empty() || safe_id(reference).is_none() {
        return None;
    }
    let rows = store
        .query_text(&format!(
            "select id, name, objective, status, steps from operator_tasks where kind = 'plan' and (id = {} or id like {}) order by created_at desc limit 5",
            sql_text(reference),
            sql_text(&format!("{reference}%"))
        ))
        .await
        .unwrap_or_default();
    if let Some(exact) = rows
        .iter()
        .find(|r| r.first().map(String::as_str) == Some(reference))
    {
        return Some(exact.clone());
    }
    store
        .query_text(&format!(
            "select id, name, objective, status, steps from operator_tasks where kind = 'plan' and id like {} order by created_at desc limit 1",
            sql_text(&format!("{reference}%"))
        ))
        .await
        .unwrap_or_default()
        .into_iter()
        .next()
}

fn print_plan(task_id: &str, plan: &serde_json::Value) {
    let objective = plan.get("objective").and_then(|v| v.as_str()).unwrap_or("");
    println!("Plan `{}` — {objective}", &task_id[..task_id.len().min(8)]);
    let env = plan
        .get("environment")
        .and_then(|v| v.as_str())
        .unwrap_or("");
    let tools: Vec<&str> = plan
        .get("tools")
        .and_then(|v| v.as_array())
        .map(|list| list.iter().filter_map(|v| v.as_str()).collect())
        .unwrap_or_default();
    let tools_text = if tools.is_empty() {
        "—".to_string()
    } else {
        tools.join(", ")
    };
    println!("- Environment: {env} · tools: {tools_text}");
    println!();
    for (i, step) in plan
        .get("steps")
        .and_then(|v| v.as_array())
        .into_iter()
        .flatten()
        .enumerate()
    {
        let title = step.get("title").and_then(|v| v.as_str()).unwrap_or("");
        let approval = if step
            .get("requires_approval")
            .and_then(|v| v.as_bool())
            .unwrap_or(false)
        {
            "approval"
        } else {
            "auto"
        };
        println!("{}. {title} · {approval}", i + 1);
    }
    let risks: Vec<&str> = plan
        .get("risks")
        .and_then(|v| v.as_array())
        .map(|list| list.iter().filter_map(|v| v.as_str()).collect())
        .unwrap_or_default();
    if !risks.is_empty() {
        println!();
        println!("Risks");
        for r in risks {
            println!("- {r}");
        }
    }
    let approvals: Vec<&str> = plan
        .get("approvals")
        .and_then(|v| v.as_array())
        .map(|list| list.iter().filter_map(|v| v.as_str()).collect())
        .unwrap_or_default();
    if !approvals.is_empty() {
        println!();
        println!("Approvals needed");
        for a in approvals {
            println!("- {a}");
        }
    }
    println!();
    println!("Approve all: `/plan approve {task_id}` · show: `/plan show {task_id}`.");
}

/// Handle `/plan <objective> | /plan show <task-id> | /plan approve <task-id>`.
pub async fn plan_command(args: &str) {
    let raw = args.trim();
    let tokens: Vec<&str> = raw.split_whitespace().collect();
    if raw.is_empty() {
        println!("Usage: `/plan <objective>` · `/plan show <task-id>` · `/plan approve <task-id>`");
        return;
    }
    let sub = tokens[0].to_ascii_lowercase();
    if matches!(sub.as_str(), "show" | "approve") && tokens.len() > 1 {
        let reference = tokens[1];
        if sub == "show" {
            let Some(store) = read_db().await else {
                println!("Could not open the database.");
                return;
            };
            let Some(row) = task_row(&store, reference).await else {
                println!("Plan not found.");
                return;
            };
            let id = row.first().cloned().unwrap_or_default();
            let steps: Vec<serde_json::Value> = row
                .get(4)
                .and_then(|s| serde_json::from_str(s).ok())
                .unwrap_or_default();
            println!("Plan for: {}", row.get(2).cloned().unwrap_or_default());
            println!();
            for (i, step) in steps.iter().enumerate() {
                let title = step.get("title").and_then(|v| v.as_str()).unwrap_or("");
                let approval = if step
                    .get("requires_approval")
                    .and_then(|v| v.as_bool())
                    .unwrap_or(false)
                {
                    "yes"
                } else {
                    "no"
                };
                let status = step
                    .get("status")
                    .and_then(|v| v.as_str())
                    .unwrap_or("pending");
                println!("{}. {title} · approval {approval} · {status}", i + 1);
            }
            println!();
            println!("Approve all: `/plan approve {id}`.");
            return;
        }
        let Some(store) = write_db().await else {
            println!("Could not open the database for writing.");
            return;
        };
        let Some(row) = task_row(&store, reference).await else {
            println!("Plan not found.");
            return;
        };
        let id = row.first().cloned().unwrap_or_default();
        let Some(safe) = safe_id(&id) else {
            println!("Task id is not valid.");
            return;
        };
        let status = row.get(3).cloned().unwrap_or_default();
        let steps: Vec<serde_json::Value> = row
            .get(4)
            .and_then(|s| serde_json::from_str(s).ok())
            .unwrap_or_default();
        let plan = serde_json::json!({"objective": row.get(2), "steps": steps, "editable": true});
        let next_plan = approve_steps(&plan);
        let next_steps = next_plan
            .get("steps")
            .cloned()
            .unwrap_or_else(|| serde_json::json!([]));
        let count = next_steps.as_array().map(Vec::len).unwrap_or(0);
        let update = format!(
            "update operator_tasks set steps = {} where id = {}",
            sql_text(&next_steps.to_string()),
            sql_text(safe)
        );
        if let Err(e) = store.execute(&update).await {
            println!("plan failed: {e}");
            return;
        }
        add_event(
            &store,
            safe,
            "approval",
            "Plan approved",
            &status,
            serde_json::json!({}),
        )
        .await;
        let mut final_status = status;
        if final_status == "WAITING_FOR_APPROVAL" {
            let list = next_steps.as_array().cloned().unwrap_or_default();
            if !pending_approval(&list) {
                let set = format!(
                    "update operator_tasks set status = 'PENDING' where id = {}",
                    sql_text(safe)
                );
                let _ = store.execute(&set).await;
                add_event(
                    &store,
                    safe,
                    "status",
                    "All steps approved; ready to execute",
                    "PENDING",
                    serde_json::json!({}),
                )
                .await;
                final_status = "PENDING".to_string();
            }
        }
        println!("Plan approved ({count} step(s)). Task is {final_status}.");
        return;
    }

    // Create a new plan.
    let Some(store) = write_db().await else {
        println!("Could not open the database for writing.");
        return;
    };
    let ctx = json_setting(&store, "operator_context").await;
    let context_apps: Vec<String> = ctx
        .get("apps")
        .and_then(|v| v.as_array())
        .map(|list| {
            list.iter()
                .filter_map(|v| v.as_str().map(str::to_string))
                .collect()
        })
        .unwrap_or_default();
    let context_workspace = ctx
        .get("workspace")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let plan = build_plan(raw, &context_apps, &context_workspace, "");
    let id = new_hex_id();
    let short: String = raw.chars().take(80).collect();
    let name = format!("Plan: {short}");
    let environment = plan
        .get("environment")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let steps = plan
        .get("steps")
        .cloned()
        .unwrap_or_else(|| serde_json::json!([]));
    let now = db_now();
    let insert = format!(
        "insert into operator_tasks (id, name, objective, kind, status, agent, environment, steps, current_step, retries, paused, cancelled, checkpoint, result, error, created_at, started_at, finished_at) values ({}, {}, {}, 'plan', 'PENDING', '', {}, {}, 0, 0, 0, 0, '{{}}', '{{}}', '', {}, null, null)",
        sql_text(&id),
        sql_text(&name),
        sql_text(raw),
        sql_text(&environment),
        sql_text(&steps.to_string()),
        sql_text(&now)
    );
    if let Err(e) = store.execute(&insert).await {
        println!("plan failed: {e}");
        return;
    }
    add_event(
        &store,
        &id,
        "created",
        &format!("Task created: {name}"),
        "PENDING",
        serde_json::json!({}),
    )
    .await;
    let risks = plan
        .get("risks")
        .cloned()
        .unwrap_or_else(|| serde_json::json!([]));
    let update = format!(
        "update operator_tasks set status = 'WAITING_FOR_APPROVAL' where id = {}",
        sql_text(&id)
    );
    let _ = store.execute(&update).await;
    add_event(
        &store,
        &id,
        "status",
        "Plan ready for review",
        "WAITING_FOR_APPROVAL",
        serde_json::json!({"risks": risks}),
    )
    .await;
    let body: String = raw.chars().take(300).collect();
    let notification = format!(
        "insert into operator_notifications (id, kind, title, body, level, source, read, created_at) values ({}, 'approval', 'Plan ready for approval', {}, 'info', 'planner', 0, {})",
        sql_text(&new_hex_id()),
        sql_text(&body),
        sql_text(&db_now())
    );
    let _ = store.execute(&notification).await;
    print_plan(&id, &plan);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn builds_the_same_plan_shape() {
        let plan = build_plan("open https://example.com and report a summary", &[], "", "");
        assert_eq!(plan["environment"], "browser");
        assert_eq!(plan["urls"], serde_json::json!(["https://example.com"]));
        let tools = plan["tools"].as_array().expect("tools");
        assert!(tools.iter().any(|t| t == "computer_plan"));
        assert!(tools.iter().any(|t| t == "computer_execute"));
        assert!(tools.iter().any(|t| t == "read_file"));
        assert_eq!(
            plan["steps"][0]["title"],
            "Open and inspect https://example.com"
        );
        assert_eq!(plan["steps"][0]["requires_approval"], true);
        assert_eq!(plan["steps"][1]["tool"], "operator_report");
        assert_eq!(
            plan["approvals"][0],
            "Browser navigation to: https://example.com"
        );
    }

    #[test]
    fn approves_all_steps() {
        let plan = build_plan("write the readme", &[], "", "");
        let next = approve_steps(&plan);
        let steps = next["steps"].as_array().expect("steps");
        assert!(steps.iter().all(|s| s["approved"] == true));
        assert!(!pending_approval(steps));
    }
}
