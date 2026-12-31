//! `/schedule` — natural-language scheduled tasks.
//!
//! Ports `backend/scheduling/nl.py` (`parse_schedule`, `describe`,
//! `compute_next`) and `backend/scheduling/service.py` (the list / parse /
//! pause / resume / delete parts, `tick` and `_run`). The background loop runs
//! through `loop-rs scheduler` (or one pass with `/schedule tick`).
//! `/schedule run` executes `reminder`, `report`, `scan`, `workflow`
//! and `agent` tasks; other kinds say that they are not ported.

use chrono::{DateTime, Datelike, Duration, NaiveDate, NaiveDateTime, TimeZone, Timelike, Utc};
use chrono_tz::Tz;
use regex::Regex;

use crate::{db_now, new_hex_id, read_db, safe_id, sql_text, write_db};

const WEEKDAYS: [(&str, u32); 14] = [
    ("monday", 0),
    ("mon", 0),
    ("tuesday", 1),
    ("tue", 1),
    ("tues", 1),
    ("wednesday", 2),
    ("wed", 2),
    ("thursday", 3),
    ("thu", 3),
    ("thur", 3),
    ("thurs", 3),
    ("friday", 4),
    ("fri", 4),
    ("saturday", 5),
];
const MORE_WEEKDAYS: [(&str, u32); 3] = [("sat", 5), ("sunday", 6), ("sun", 6)];
const WEEKDAY_NAMES: [&str; 7] = [
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
];

const SENSITIVE_WORDS: [&str; 13] = [
    "send",
    "post",
    "publish",
    "delete",
    "remove",
    "move",
    "rename",
    "upload",
    "commit",
    "push",
    "write to",
    "modify",
    "edit the file",
];

const ACTION_RULES: [(&str, &[&str]); 3] = [
    ("scan", &["scan", "malware", "virus", "security check"]),
    (
        "report",
        &["report", "summary", "summarise", "summarize", "digest"],
    ),
    ("workflow", &["workflow"]),
];

/// A parsed schedule request, same shape as `ScheduleParse.to_dict()`.
pub struct Parsed {
    pub text: String,
    pub schedule: serde_json::Value,
    pub kind: String,
    pub name: String,
    pub timezone: String,
    pub needs_confirmation: bool,
    pub reason: String,
    pub sensitive: bool,
    pub when_text: String,
    pub notes: Vec<String>,
}

impl Parsed {
    fn to_json(&self) -> serde_json::Value {
        serde_json::json!({
            "text": self.text,
            "schedule": self.schedule,
            "kind": self.kind,
            "name": self.name,
            "timezone": self.timezone,
            "needs_confirmation": self.needs_confirmation,
            "reason": self.reason,
            "sensitive": self.sensitive,
            "when_text": self.when_text,
            "notes": self.notes,
        })
    }
}

fn re(pattern: &str) -> Regex {
    Regex::new(pattern).expect("valid schedule pattern")
}

fn tz(name: &str) -> (Tz, String) {
    if name.is_empty() {
        return (chrono_tz::UTC, "UTC".to_string());
    }
    match name.parse::<Tz>() {
        Ok(parsed) => (parsed, name.to_string()),
        Err(_) => (chrono_tz::UTC, "UTC".to_string()),
    }
}

/// Local datetime in `tz` as Python's `isoformat()` writes it.
fn iso_local(local: DateTime<Tz>) -> String {
    local.format("%Y-%m-%dT%H:%M:%S%:z").to_string()
}

fn extract_time(low: &str) -> Option<(u32, u32)> {
    let first = re(r"\b(?:at\s+|@\s*)?(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)\b");
    if let Some(c) = first.captures(low) {
        let mut hour = c[1].parse::<u32>().unwrap_or(0) % 12;
        let minute = c
            .get(2)
            .and_then(|m| m.as_str().parse::<u32>().ok())
            .unwrap_or(0);
        if c[3].starts_with('p') {
            hour += 12;
        }
        return Some((hour, minute));
    }
    let second = re(r"\b(?:at\s+|@\s*)(\d{1,2}):(\d{2})\b");
    if let Some(c) = second.captures(low) {
        let hour = c[1].parse::<u32>().unwrap_or(0) % 24;
        let minute = c[2].parse::<u32>().unwrap_or(0) % 60;
        return Some((hour, minute));
    }
    let third = re(r"\b(?:at\s+|@\s*)(\d{1,2})\b");
    if let Some(c) = third.captures(low) {
        let hour = c[1].parse::<u32>().unwrap_or(99);
        if hour <= 23 {
            return Some((hour, 0));
        }
    }
    None
}

fn default_kind(text: &str) -> String {
    let low = text.to_lowercase();
    for (kind, words) in ACTION_RULES {
        if words.iter().any(|w| low.contains(w)) {
            return kind.to_string();
        }
    }
    "reminder".to_string()
}

fn clean_name(text: &str) -> String {
    let prefix =
        re(r"(?i)^(please\s+)?(remind me to|remind me|remember to|schedule|set up|create)\s+");
    let tail = re(r"(?i)\s+(every|each|daily|weekly|monthly|on)\s+.*$");
    let trimmed = text.trim();
    let name = prefix.replace(trimmed, "");
    let name = tail.replace(&name, "");
    let name = name.trim_matches(|c: char| " .,;:".contains(c));
    let name = if name.is_empty() {
        trimmed.chars().take(80).collect::<String>()
    } else {
        name.to_string()
    };
    name.chars().take(120).collect()
}

/// Parse a natural-language scheduling request.
pub fn parse_schedule(text: &str, now_utc: DateTime<Utc>, timezone_name: &str) -> Parsed {
    let raw = text.trim().to_string();
    let low = raw.to_lowercase();
    let (tzinfo, tz_name) = tz(timezone_name);
    let local_now = now_utc.with_timezone(&tzinfo);
    let sensitive = SENSITIVE_WORDS.iter().any(|w| low.contains(w));
    let mut notes = Vec::new();
    if sensitive {
        notes.push("This action changes something outside LOOP, so it needs approval.".to_string());
    }
    let mut result = Parsed {
        text: raw.clone(),
        schedule: serde_json::Value::Null,
        kind: default_kind(&raw),
        name: clean_name(&raw),
        timezone: tz_name.clone(),
        needs_confirmation: false,
        reason: String::new(),
        sensitive,
        when_text: String::new(),
        notes,
    };

    let explicit_time = extract_time(&low);

    // Intervals: every 30 minutes / every 2 hours.
    let interval = re(r"\bevery\s+(\d+)\s*(minute|min|hour|hr)s?\b");
    if let Some(c) = interval.captures(&low) {
        let value = c[1].parse::<u32>().unwrap_or(1).max(1);
        let minutes = if c[2].starts_with("min") {
            value
        } else {
            value * 60
        };
        result.schedule = serde_json::json!({"type": "interval", "minutes": minutes});
        return result;
    }
    if re(r"\bevery\s+(minute|hour)\b").is_match(&low) {
        let minutes = if low.contains("hour") { 60 } else { 1 };
        result.schedule = serde_json::json!({"type": "interval", "minutes": minutes});
        return result;
    }

    // One-off: in N minutes / hours / days.
    let in_n = re(r"\bin\s+(\d+)\s*(minute|min|hour|hr|day)s?\b");
    if let Some(c) = in_n.captures(&low) {
        let value = c[1].parse::<i64>().unwrap_or(0);
        let unit = &c[2];
        let delta = if unit.starts_with("min") {
            Duration::minutes(value)
        } else if unit.starts_with("hour") || unit.starts_with("hr") {
            Duration::hours(value)
        } else {
            Duration::days(value)
        };
        let at = local_now + delta;
        let at = at
            .with_second(0)
            .and_then(|t| t.with_nanosecond(0))
            .unwrap_or(at);
        result.schedule = serde_json::json!({"type": "once", "at": iso_local(at), "tz": tz_name});
        return result;
    }

    // Monthly.
    if re(r"\b(monthly|every month|each month)\b").is_match(&low) {
        let day_match = re(r"\b(?:on\s+the|day|on)\s+(\d{1,2})(?:st|nd|rd|th)?\b");
        let day = day_match
            .captures(&low)
            .and_then(|c| c[1].parse::<u32>().ok())
            .unwrap_or(1)
            .clamp(1, 28);
        let (hour, minute) = explicit_time.unwrap_or((9, 0));
        result.schedule =
            serde_json::json!({"type": "monthly", "day": day, "hour": hour, "minute": minute});
        return result;
    }

    // Weekly.
    let mut weekdays: Vec<u32> = Vec::new();
    for (name, idx) in WEEKDAYS.iter().chain(MORE_WEEKDAYS.iter()) {
        let pat = format!(r"\b{name}\b");
        if re(&pat).is_match(&low) {
            weekdays.push(*idx);
        }
    }
    weekdays.sort_unstable();
    weekdays.dedup();
    if !weekdays.is_empty() || re(r"\b(weekly|every week|each week)\b").is_match(&low) {
        let (hour, minute) = explicit_time.unwrap_or((9, 0));
        if weekdays.is_empty() {
            result.schedule = serde_json::json!({"type": "weekly", "weekdays": [0], "hour": hour, "minute": minute});
            result.needs_confirmation = true;
            result.reason = "No weekday was named; Monday at 09:00 was assumed.".to_string();
            return result;
        }
        result.schedule = serde_json::json!({"type": "weekly", "weekdays": weekdays, "hour": hour, "minute": minute});
        return result;
    }

    // Daily.
    let daily_word = re(
        r"\b(every day|each day|daily|every morning|every evening|every night|every noon|every afternoon)\b",
    );
    if let Some(c) = daily_word.captures(&low) {
        let (hour, minute) = match explicit_time {
            Some(t) => t,
            None => {
                let hour = match &c[1] {
                    "every morning" => 8,
                    "every afternoon" => 14,
                    "every evening" => 18,
                    "every night" => 21,
                    "every noon" => 12,
                    _ => 9,
                };
                (hour, 0)
            }
        };
        result.schedule = serde_json::json!({"type": "daily", "hour": hour, "minute": minute});
        return result;
    }

    // One-off: today / tomorrow / explicit date.
    let date_value: Option<NaiveDate> = if low.contains("tomorrow") {
        Some((local_now + Duration::days(1)).date_naive())
    } else if low.contains("today") || low.contains("tonight") {
        Some(local_now.date_naive())
    } else {
        re(r"\b(\d{4})-(\d{2})-(\d{2})\b")
            .captures(&low)
            .and_then(|c| {
                let y = c[1].parse::<i32>().ok()?;
                let m = c[2].parse::<u32>().ok()?;
                let d = c[3].parse::<u32>().ok()?;
                NaiveDate::from_ymd_opt(y, m, d)
            })
    };
    if let Some(date) = date_value {
        let (hour, minute) = explicit_time.unwrap_or(if low.contains("tonight") {
            (21, 0)
        } else {
            (9, 0)
        });
        let naive = date.and_hms_opt(hour, minute, 0).unwrap_or_default();
        let at = tzinfo
            .from_local_datetime(&naive)
            .earliest()
            .unwrap_or(local_now);
        result.schedule = serde_json::json!({"type": "once", "at": iso_local(at), "tz": tz_name});
        if at <= local_now {
            result.needs_confirmation = true;
            result.reason = "The requested time is in the past.".to_string();
        }
        return result;
    }

    if let Some((hour, minute)) = explicit_time {
        let today = local_now.date_naive();
        let mut naive = today.and_hms_opt(hour, minute, 0).unwrap_or_default();
        let mut at = tzinfo
            .from_local_datetime(&naive)
            .earliest()
            .unwrap_or(local_now);
        if at <= local_now {
            let next = today + Duration::days(1);
            naive = next.and_hms_opt(hour, minute, 0).unwrap_or(naive);
            at = tzinfo
                .from_local_datetime(&naive)
                .earliest()
                .unwrap_or(local_now + Duration::days(1));
        }
        result.schedule = serde_json::json!({"type": "once", "at": iso_local(at), "tz": tz_name});
        result.needs_confirmation = true;
        result.reason = "No repeat pattern was given; a single run was assumed.".to_string();
        return result;
    }

    // Nothing recognizable: one run tomorrow at 09:00.
    let next = (local_now + Duration::days(1)).date_naive();
    let naive = next.and_hms_opt(9, 0, 0).unwrap_or_default();
    let at = tzinfo
        .from_local_datetime(&naive)
        .earliest()
        .unwrap_or(local_now);
    result.schedule = serde_json::json!({"type": "once", "at": iso_local(at), "tz": tz_name});
    result.needs_confirmation = true;
    result.reason = "No date or time was found; tomorrow at 09:00 was assumed.".to_string();
    result
}

fn u32_field(schedule: &serde_json::Value, key: &str, default: u32) -> u32 {
    schedule
        .get(key)
        .and_then(|v| v.as_u64())
        .map(|v| v as u32)
        .unwrap_or(default)
}

/// Short text for a schedule, same wording as `nl.describe`.
pub fn describe(schedule: &serde_json::Value) -> String {
    if schedule.is_null() || !schedule.is_object() {
        return "not scheduled".to_string();
    }
    match schedule.get("type").and_then(|v| v.as_str()).unwrap_or("") {
        "once" => format!(
            "once at {}",
            schedule.get("at").and_then(|v| v.as_str()).unwrap_or("")
        ),
        "interval" => {
            let minutes = u32_field(schedule, "minutes", 60) as i64;
            if minutes % 60 == 0 && minutes >= 60 {
                format!("every {} hour(s)", minutes / 60)
            } else {
                format!("every {minutes} minute(s)")
            }
        }
        "daily" => format!(
            "daily at {:02}:{:02}",
            u32_field(schedule, "hour", 9),
            u32_field(schedule, "minute", 0)
        ),
        "weekly" => {
            let days: Vec<u32> = match schedule.get("weekdays").and_then(|v| v.as_array()) {
                Some(list) => list
                    .iter()
                    .filter_map(|v| v.as_u64().map(|n| n as u32 % 7))
                    .collect(),
                None => schedule
                    .get("weekday")
                    .and_then(|v| v.as_u64())
                    .map(|n| vec![n as u32 % 7])
                    .unwrap_or_else(|| vec![0]),
            };
            let days = if days.is_empty() { vec![0] } else { days };
            let names: Vec<&str> = days
                .iter()
                .map(|d| WEEKDAY_NAMES[(*d % 7) as usize])
                .collect();
            format!(
                "weekly on {} at {:02}:{:02}",
                names.join(", "),
                u32_field(schedule, "hour", 9),
                u32_field(schedule, "minute", 0)
            )
        }
        "monthly" => format!(
            "monthly on day {} at {:02}:{:02}",
            u32_field(schedule, "day", 1),
            u32_field(schedule, "hour", 9),
            u32_field(schedule, "minute", 0)
        ),
        _ => schedule.to_string(),
    }
}

/// Next UTC run time after `now`, same rules as `nl.compute_next`.
pub fn compute_next(
    schedule: &serde_json::Value,
    now: DateTime<Utc>,
    timezone_name: &str,
) -> DateTime<Utc> {
    let tz_name = schedule
        .get("tz")
        .and_then(|v| v.as_str())
        .filter(|s| !s.is_empty())
        .unwrap_or(timezone_name);
    let (tzinfo, _) = tz(tz_name);
    let local = now.with_timezone(&tzinfo);
    match schedule
        .get("type")
        .and_then(|v| v.as_str())
        .unwrap_or("interval")
    {
        "once" => {
            let at = schedule.get("at").and_then(|v| v.as_str()).unwrap_or("");
            if let Ok(parsed) = DateTime::parse_from_rfc3339(at) {
                return parsed.with_timezone(&Utc);
            }
            if let Ok(naive) = NaiveDateTime::parse_from_str(at, "%Y-%m-%dT%H:%M:%S%.f") {
                if let Some(local) = tzinfo.from_local_datetime(&naive).earliest() {
                    return local.with_timezone(&Utc);
                }
            }
            now + Duration::minutes(1)
        }
        "interval" => {
            let minutes = i64::from(u32_field(schedule, "minutes", 60).max(1));
            now + Duration::minutes(minutes)
        }
        "daily" => {
            let hour = u32_field(schedule, "hour", 9);
            let minute = u32_field(schedule, "minute", 0);
            let date = local.date_naive();
            let mut naive = date.and_hms_opt(hour, minute, 0).unwrap_or_default();
            let mut next = tzinfo
                .from_local_datetime(&naive)
                .earliest()
                .unwrap_or(local);
            if next <= local {
                naive = (date + Duration::days(1))
                    .and_hms_opt(hour, minute, 0)
                    .unwrap_or(naive);
                next = tzinfo
                    .from_local_datetime(&naive)
                    .earliest()
                    .unwrap_or(local + Duration::days(1));
            }
            next.with_timezone(&Utc)
        }
        "weekly" => {
            let hour = u32_field(schedule, "hour", 9);
            let minute = u32_field(schedule, "minute", 0);
            let days: Vec<u32> = match schedule.get("weekdays").and_then(|v| v.as_array()) {
                Some(list) => list
                    .iter()
                    .filter_map(|v| v.as_u64().map(|n| n as u32 % 7))
                    .collect(),
                None => vec![
                    schedule
                        .get("weekday")
                        .and_then(|v| v.as_u64())
                        .unwrap_or(0) as u32
                        % 7,
                ],
            };
            let mut days: Vec<u32> = days;
            days.sort_unstable();
            days.dedup();
            let mut best: Option<DateTime<Tz>> = None;
            for offset in 0..=7 {
                let date = local.date_naive() + Duration::days(offset);
                let naive = date.and_hms_opt(hour, minute, 0).unwrap_or_default();
                if let Some(candidate) = tzinfo.from_local_datetime(&naive).earliest() {
                    if days.contains(&candidate.weekday().num_days_from_monday())
                        && candidate > local
                    {
                        best = Some(candidate);
                        break;
                    }
                }
            }
            best.unwrap_or(local + Duration::days(7))
                .with_timezone(&Utc)
        }
        "monthly" => {
            let hour = u32_field(schedule, "hour", 9);
            let minute = u32_field(schedule, "minute", 0);
            let day = u32_field(schedule, "day", 1).clamp(1, 28);
            let mut year = local.year();
            let mut month = local.month();
            for _ in 0..=12 {
                if let Some(date) = NaiveDate::from_ymd_opt(year, month, day) {
                    let naive = date.and_hms_opt(hour, minute, 0).unwrap_or_default();
                    if let Some(candidate) = tzinfo.from_local_datetime(&naive).earliest() {
                        if candidate > local {
                            return candidate.with_timezone(&Utc);
                        }
                    }
                }
                month += 1;
                if month > 12 {
                    month = 1;
                    year += 1;
                }
            }
            local.with_timezone(&Utc) + Duration::days(28)
        }
        _ => now + Duration::hours(1),
    }
}

/// Timestamp text for a database column (`YYYY-MM-DD HH:MM:SS.ffffff`, UTC).
pub(crate) fn db_time(time: DateTime<Utc>) -> String {
    time.format("%Y-%m-%d %H:%M:%S%.6f").to_string()
}

fn task_rows_sql() -> &'static str {
    "select id, name, kind, prompt, schedule, timezone, case when paused then 1 else 0 end, \
     case when enabled then 1 else 0 end, case when requires_approval then 1 else 0 end, \
     case when approved then 1 else 0 end, coalesce(next_run,''), coalesce(last_run,''), \
     coalesce(last_status,''), coalesce(last_error,''), created_at \
     from schedule_tasks order by created_at desc"
}

/// Find a task by full id or unique prefix, same rule as Python `_match`.
async fn find_task(store: &loop_storage::Store, reference: &str) -> Option<Vec<String>> {
    let reference = reference.trim();
    if reference.is_empty() {
        return None;
    }
    let rows = store.query_text(task_rows_sql()).await.unwrap_or_default();
    if let Some(row) = rows
        .iter()
        .find(|r| r.first().map(String::as_str) == Some(reference))
    {
        return Some(row.clone());
    }
    rows.into_iter().find(|r| {
        r.first()
            .map(|id| id.starts_with(reference))
            .unwrap_or(false)
    })
}

fn state_label(row: &[String]) -> &'static str {
    if row.get(6).map(String::as_str) == Some("1") {
        "paused"
    } else if row.get(7).map(String::as_str) == Some("1") {
        "enabled"
    } else {
        "disabled"
    }
}

/// Quote and escape a setting value as JSON text.
fn json_literal(value: &serde_json::Value) -> String {
    sql_text(&value.to_string())
}

async fn audit(store: &loop_storage::Store, action: &str, detail: serde_json::Value) {
    let sql = format!(
        "insert into audit_log (id, actor, action, detail, created_at) values ({}, 'scheduler', {}, {}, {})",
        sql_text(&new_hex_id()),
        sql_text(action),
        json_literal(&detail),
        sql_text(&db_now())
    );
    let _ = store.execute(&sql).await;
}

/// Handle `/schedule [list | tick | parse <text> | <natural language> [--confirm] | pause|resume|delete|run <id>]`.
pub async fn schedule_command(args: &str) {
    let raw = args.trim();
    let tokens: Vec<&str> = raw.split_whitespace().collect();
    let lower = tokens
        .first()
        .map(|t| t.to_ascii_lowercase())
        .unwrap_or_default();
    let confirmed = tokens.iter().any(|t| t.eq_ignore_ascii_case("--confirm"));
    let mut timezone_name = "UTC".to_string();
    for (i, token) in tokens.iter().enumerate() {
        if *token == "--tz" {
            if let Some(next) = tokens.get(i + 1) {
                timezone_name = (*next).to_string();
            }
        }
    }

    if raw.is_empty() || lower == "list" || lower == "ls" {
        let Some(store) = read_db().await else {
            println!("Could not open the database.");
            return;
        };
        let rows = store.query_text(task_rows_sql()).await.unwrap_or_default();
        if rows.is_empty() {
            println!(
                "No scheduled tasks. Try `/schedule remind me to check my email every morning at 9`."
            );
            return;
        }
        println!("Scheduled tasks  {}", rows.len());
        for row in &rows {
            let id: String = row
                .first()
                .map(|s| s.chars().take(8).collect())
                .unwrap_or_default();
            let schedule: serde_json::Value = row
                .get(4)
                .and_then(|s| serde_json::from_str(s).ok())
                .unwrap_or(serde_json::Value::Null);
            let next_raw = row.get(10).cloned().unwrap_or_default();
            let next = if next_raw.is_empty() {
                "—"
            } else {
                next_raw.as_str()
            };
            println!(
                "  {id} · {} · {} · {} · {} · next {next}",
                row.get(1).cloned().unwrap_or_default(),
                describe(&schedule),
                row.get(2).cloned().unwrap_or_default(),
                state_label(row)
            );
        }
        return;
    }

    if lower == "parse" {
        let text = raw[tokens[0].len()..].trim();
        let parsed = parse_schedule(text, Utc::now(), &timezone_name);
        let mut value = parsed.to_json();
        if value["when_text"].as_str() == Some("") {
            value["when_text"] = serde_json::Value::String(describe(&parsed.schedule));
        }
        match serde_json::to_string_pretty(&value) {
            Ok(text) => println!("{text}"),
            Err(e) => println!("error: {e}"),
        }
        return;
    }

    if lower == "tick" {
        let Some(store) = write_db().await else {
            println!("Could not open the database for writing.");
            return;
        };
        let results = run_due(&store, Utc::now()).await;
        if results.is_empty() {
            println!("No scheduled tasks are due.");
            return;
        }
        for (name, ok, message) in results {
            if ok {
                println!(
                    "Ran `{name}`: ok - {}",
                    message.chars().take(200).collect::<String>()
                );
            } else {
                println!("`{name}` failed: {message}");
            }
        }
        return;
    }

    if matches!(lower.as_str(), "pause" | "resume" | "delete" | "rm" | "run") {
        if tokens.len() >= 2 {
            let Some(store) = write_db().await else {
                println!("Could not open the database for writing.");
                return;
            };
            let Some(row) = find_task(&store, tokens[1]).await else {
                println!("No scheduled task matches `{}`.", tokens[1]);
                return;
            };
            let Some(id) = row.first().and_then(|i| safe_id(i)).map(str::to_string) else {
                println!("Task id is not valid.");
                return;
            };
            let name = row.get(1).cloned().unwrap_or_default();
            let schedule: serde_json::Value = row
                .get(4)
                .and_then(|s| serde_json::from_str(s).ok())
                .unwrap_or(serde_json::Value::Null);
            let task_tz = row.get(5).cloned().unwrap_or_else(|| "UTC".to_string());
            let state = task_action(
                &store,
                &id,
                &name,
                &schedule,
                &task_tz,
                row.get(8).map(String::as_str) == Some("1"),
                row.get(9).map(String::as_str) == Some("1"),
                &row.get(3).cloned().unwrap_or_default(),
                &lower,
            )
            .await;
            println!("{state}");
        } else {
            println!("Usage: /schedule {lower} <id>");
        }
        return;
    }

    // Create from natural language.
    let mut text = raw.to_string();
    for flag in ["--confirm", "--tz"] {
        text = text.replace(flag, " ");
    }
    if timezone_name != "UTC" {
        text = text.replace(&timezone_name, " ");
    }
    let text = text.trim().to_string();
    let parsed = parse_schedule(&text, Utc::now(), &timezone_name);
    if parsed.schedule.is_null() || (parsed.needs_confirmation && !confirmed) {
        let reason = if parsed.reason.is_empty() {
            "The schedule is ambiguous. Confirm or add a time.".to_string()
        } else {
            parsed.reason.clone()
        };
        let when = if parsed.when_text.is_empty() {
            describe(&parsed.schedule)
        } else {
            parsed.when_text.clone()
        };
        println!("I need one confirmation before I schedule this.");
        println!("- {reason}");
        println!("- Understood: {when}");
        println!("- Action: {} ({})", parsed.name, parsed.kind);
        println!();
        println!("Run `/schedule {text} --confirm` to save it.");
        return;
    }
    let Some(store) = write_db().await else {
        println!("Could not open the database for writing.");
        return;
    };
    let now = Utc::now();
    let next_run = compute_next(&parsed.schedule, now, &parsed.timezone);
    let needs_approval = parsed.sensitive;
    let id = new_hex_id();
    let name = if parsed.name.is_empty() {
        text.chars().take(80).collect::<String>()
    } else {
        parsed.name.clone()
    };
    let enabled = !needs_approval;
    let next_text = if enabled {
        sql_text(&db_time(next_run))
    } else {
        "null".to_string()
    };
    let status = if needs_approval {
        "pending_approval"
    } else {
        "scheduled"
    };
    let now_text = db_time(now);
    let sql = format!(
        "insert into schedule_tasks (id, name, kind, prompt, schedule, params, timezone, enabled, paused, \
         requires_approval, approved, retries, retry_delay_s, retry_count, next_run, last_run, last_status, \
         last_error, created_at, updated_at) values ({}, {}, {}, {}, {}, '{{}}', {}, {}, 0, {}, {}, 2, 60, 0, \
         {next_text}, null, {}, '', {}, {})",
        sql_text(&id),
        sql_text(&name),
        sql_text(&parsed.kind),
        sql_text(&text),
        json_literal(&parsed.schedule),
        sql_text(&parsed.timezone),
        if enabled { 1 } else { 0 },
        if needs_approval { 1 } else { 0 },
        if needs_approval { 0 } else { 1 },
        sql_text(status),
        sql_text(&now_text),
        sql_text(&now_text),
    );
    if let Err(e) = store.execute(&sql).await {
        println!("error: {e}");
        return;
    }
    audit(
        &store,
        "schedule.create",
        serde_json::json!({"id": id, "name": name, "when": describe(&parsed.schedule)}),
    )
    .await;
    let note = if needs_approval {
        " It is disabled until you approve it."
    } else {
        ""
    };
    println!(
        "Scheduled `{name}` — {} ({}).{note}",
        describe(&parsed.schedule),
        parsed.timezone
    );
}

#[allow(clippy::too_many_arguments)]
async fn task_action(
    store: &loop_storage::Store,
    id: &str,
    name: &str,
    schedule: &serde_json::Value,
    task_tz: &str,
    requires_approval: bool,
    approved: bool,
    prompt: &str,
    action: &str,
) -> String {
    let id_lit = sql_text(id);
    let now_text = db_now();
    match action {
        "pause" => {
            let sql = format!(
                "update schedule_tasks set paused = 1, enabled = 0, next_run = null, last_status = 'paused', updated_at = {} where id = {id_lit}",
                sql_text(&now_text)
            );
            match store.execute(&sql).await {
                Ok(_) => {
                    audit(store, "schedule.pause", serde_json::json!({"id": id})).await;
                    format!("Paused `{name}`.")
                }
                Err(e) => format!("pause failed: {e}"),
            }
        }
        "resume" => {
            if requires_approval && !approved {
                return "resume failed: This task needs approval before it can run.".to_string();
            }
            let next_run = compute_next(schedule, Utc::now(), task_tz);
            let sql = format!(
                "update schedule_tasks set paused = 0, enabled = 1, next_run = {}, last_status = 'scheduled', updated_at = {} where id = {id_lit}",
                sql_text(&db_time(next_run)),
                sql_text(&now_text)
            );
            match store.execute(&sql).await {
                Ok(_) => {
                    audit(store, "schedule.resume", serde_json::json!({"id": id})).await;
                    format!("Resumed `{name}`.")
                }
                Err(e) => format!("resume failed: {e}"),
            }
        }
        "delete" | "rm" => {
            let runs = format!("delete from schedule_runs where task_id = {id_lit}");
            if let Err(e) = store.execute(&runs).await {
                return format!("delete failed: {e}");
            }
            let task = format!("delete from schedule_tasks where id = {id_lit}");
            match store.execute(&task).await {
                Ok(_) => {
                    audit(store, "schedule.delete", serde_json::json!({"id": id})).await;
                    format!("Deleted `{name}`.")
                }
                Err(e) => format!("delete failed: {e}"),
            }
        }
        _ => {
            match run_task(
                store,
                id,
                name,
                schedule,
                task_tz,
                requires_approval,
                approved,
                prompt,
                true,
            )
            .await
            {
                Ok(_) => format!("Ran `{name}`: ok"),
                Err(e) => format!("run failed: {e}"),
            }
        }
    }
}

/// Count the saved security rows, like `ScanEngine.dashboard()`.
async fn security_dashboard(store: &loop_storage::Store) -> String {
    use std::collections::BTreeMap;
    let scans = store
        .query_text("select created_at, coalesce(stats,'{}') from scans order by created_at desc")
        .await
        .unwrap_or_default();
    let total_scans = scans.len();
    let latest = scans
        .first()
        .and_then(|r| r.first().cloned())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "None".to_string());
    let mut files_scanned: i64 = 0;
    let mut by_severity: BTreeMap<String, i64> =
        ["Critical", "High", "Medium", "Low", "Informational"]
            .iter()
            .map(|s| ((*s).to_string(), 0))
            .collect();
    for row in &scans {
        if let Ok(stats) = serde_json::from_str::<serde_json::Value>(
            row.get(1).map(String::as_str).unwrap_or("{}"),
        ) {
            files_scanned += stats.get("scanned").and_then(|v| v.as_i64()).unwrap_or(0);
            if let Some(map) = stats.get("by_severity").and_then(|v| v.as_object()) {
                for (sev, count) in map {
                    *by_severity.entry(sev.clone()).or_insert(0) += count.as_i64().unwrap_or(0);
                }
            }
        }
    }
    let statuses = store
        .query_text("select detection_status, count(*) from findings group by detection_status")
        .await
        .unwrap_or_default();
    let count_status = |name: &str| -> i64 {
        statuses
            .iter()
            .find(|r| r.first().map(String::as_str) == Some(name))
            .and_then(|r| r.get(1))
            .and_then(|v| v.parse::<i64>().ok())
            .unwrap_or(0)
    };
    let suspicious = count_status("suspicious");
    let confirmed = count_status("confirmed");
    let vulnerabilities = count_status("vulnerability");
    let quarantined = store
        .query_text("select count(*) from quarantine where restored = 0")
        .await
        .unwrap_or_default()
        .first()
        .and_then(|r| r.first())
        .and_then(|v| v.parse::<i64>().ok())
        .unwrap_or(0);
    let remediated = store
        .query_text("select count(*) from remediations where status in ('applied','verified')")
        .await
        .unwrap_or_default()
        .first()
        .and_then(|r| r.first())
        .and_then(|v| v.parse::<i64>().ok())
        .unwrap_or(0);
    let sev_text: Vec<String> = by_severity
        .iter()
        .map(|(k, v)| format!("'{k}': {v}"))
        .collect();
    format!(
        "Security dashboard: total_files_scanned={files_scanned}, total_scans={total_scans}, suspicious_files={suspicious}, confirmed_detections={confirmed}, vulnerabilities={vulnerabilities}, files_quarantined={quarantined}, files_remediated={remediated}, latest_scan={latest}, severity_distribution={{{}}}",
        sev_text.join(", ")
    )
}

fn severity_label(severity: loop_security::Severity) -> &'static str {
    match severity {
        loop_security::Severity::Info => "Informational",
        loop_security::Severity::Low => "Low",
        loop_security::Severity::Medium => "Medium",
        loop_security::Severity::High => "High",
        loop_security::Severity::Critical => "Critical",
    }
}

fn collect_files(
    root: &std::path::Path,
    recursive: bool,
) -> Result<Vec<std::path::PathBuf>, String> {
    if root.is_file() {
        return Ok(vec![root.to_path_buf()]);
    }
    let real_root = std::fs::canonicalize(root).unwrap_or_else(|_| root.to_path_buf());
    let mut out = Vec::new();
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let entries =
            std::fs::read_dir(&dir).map_err(|e| format!("cannot read {}: {e}", dir.display()))?;
        let mut paths: Vec<std::path::PathBuf> =
            entries.filter_map(|e| e.ok().map(|e| e.path())).collect();
        paths.sort();
        let mut subdirs = Vec::new();
        for path in paths {
            let Ok(meta) = std::fs::symlink_metadata(&path) else {
                continue;
            };
            if meta.file_type().is_symlink() {
                let Ok(target) = std::fs::canonicalize(&path) else {
                    continue;
                };
                if target.starts_with(&real_root) && target.is_file() {
                    out.push(path);
                }
                continue;
            }
            if meta.is_dir() {
                if recursive {
                    subdirs.push(path);
                }
            } else if meta.is_file() {
                out.push(path);
            }
        }
        for sub in subdirs.into_iter().rev() {
            stack.push(sub);
        }
    }
    Ok(out)
}

/// Run a `scan` task: scan every file under params.path and save the rows.
pub(crate) async fn run_scan(
    store: &loop_storage::Store,
    params: &serde_json::Value,
) -> Result<String, String> {
    let path = params
        .get("path")
        .and_then(|v| v.as_str())
        .map(str::trim)
        .unwrap_or("");
    if path.is_empty() {
        return Err("scan task needs params.path".into());
    }
    let recursive = params
        .get("recursive")
        .and_then(|v| v.as_bool())
        .unwrap_or(true);
    let root = std::path::PathBuf::from(path);
    if !root.exists() {
        return Err(format!("Path does not exist: {path}"));
    }
    let files = collect_files(&root, recursive)?;
    let scan_id = new_hex_id();
    let started = Utc::now();
    let run_sql = format!(
        "insert into scans (id, task_id, root, recursive, source, status, stats, created_at, finished_at) \
         values ({}, null, {}, {}, 'local', 'running', '{{}}', {}, null)",
        sql_text(&scan_id),
        sql_text(path),
        if recursive { 1 } else { 0 },
        sql_text(&db_time(started))
    );
    store.execute(&run_sql).await.map_err(|e| e.to_string())?;
    let mut by_severity = serde_json::json!({
        "Critical": 0, "High": 0, "Medium": 0, "Low": 0, "Informational": 0
    });
    let mut errors: Vec<serde_json::Value> = Vec::new();
    let mut findings_count: i64 = 0;
    let mut scanned: i64 = 0;
    for file in &files {
        let report = match loop_security::scan_file_auto(file) {
            Ok(report) => report,
            Err(e) => {
                errors.push(serde_json::json!({
                    "file": file.display().to_string(),
                    "error": e.to_string(),
                }));
                scanned += 1;
                continue;
            }
        };
        let status = if report.verdict == loop_security::Verdict::MaliciousDetected {
            "confirmed"
        } else {
            "suspicious"
        };
        for finding in &report.findings {
            let severity = severity_label(finding.severity);
            if let Some(slot) = by_severity.get_mut(severity) {
                *slot = serde_json::json!(slot.as_i64().unwrap_or(0) + 1);
            }
            findings_count += 1;
            let evidence =
                serde_json::json!([{ "location": finding.id, "snippet": finding.detail }]);
            let sql = format!(
                "insert into findings (id, scan_id, file_path, file_name, file_type, file_size, sha256, \
                 scanner, detection_status, threat_category, severity, confidence, evidence, explanation, \
                 remediation, auto_remediable, created_at) values ({}, {}, {}, {}, {}, {}, {}, 'loop-rust', {}, {}, {}, 'medium', {}, {}, '', 0, {})",
                sql_text(&new_hex_id()),
                sql_text(&scan_id),
                sql_text(&report.path),
                sql_text(&report.name),
                sql_text(&report.kind_name),
                report.size,
                sql_text(&report.sha256),
                sql_text(status),
                sql_text(&finding.title),
                sql_text(severity),
                sql_text(&evidence.to_string()),
                sql_text(&finding.detail),
                sql_text(&db_time(Utc::now()))
            );
            let _ = store.execute(&sql).await;
        }
        scanned += 1;
    }
    let duration = (Utc::now() - started).num_milliseconds() as f64 / 1000.0;
    let stats = serde_json::json!({
        "total_files": files.len(),
        "scanned": scanned,
        "findings": findings_count,
        "by_severity": by_severity,
        "scanners_unavailable": {},
        "errors": errors,
        "duration_s": duration,
    });
    let finish_sql = format!(
        "update scans set stats = {}, status = 'done', finished_at = {} where id = {}",
        sql_text(&stats.to_string()),
        sql_text(&db_time(Utc::now())),
        sql_text(&scan_id)
    );
    store
        .execute(&finish_sql)
        .await
        .map_err(|e| e.to_string())?;
    Ok(format!("Scan {scan_id} finished: {stats}"))
}

/// Run one scheduled agent task on the named agent profile through
/// `loop-agent` and the active provider, and save the turn as a conversation.
async fn run_agent_task(
    store: &loop_storage::Store,
    params: &serde_json::Value,
    prompt: &str,
) -> Result<String, String> {
    let agent = params
        .get("agent")
        .and_then(|v| v.as_str())
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .unwrap_or("scheduling");
    let rows = store
        .query_text(&format!(
            "select coalesce(instructions,''), coalesce(model,'') from agent_profiles where id = {}",
            sql_text(agent)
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
    let db_path = loop_core::LoopPaths::discover().database();
    let (client, chosen) = crate::code::provider_client(&db_path, store, model_opt).await?;
    let system = if instructions.trim().is_empty() {
        format!("You are LOOP's {agent} specialist.")
    } else {
        instructions
    };
    let conversation = store
        .create_conversation(
            &prompt.chars().take(60).collect::<String>(),
            agent,
            &chosen,
            None,
        )
        .await
        .ok();
    if let Some(id) = conversation.as_deref() {
        let _ = store
            .append_message(id, loop_core::Role::User, prompt, Some(&chosen))
            .await;
    }
    let mut chat = loop_agent::Chat::new(client, Some(chosen.clone()), system);
    let answer = chat.send(prompt, |_| {}).await.map_err(|e| e.to_string())?;
    if let Some(id) = conversation.as_deref() {
        let _ = store
            .append_message(id, loop_core::Role::Assistant, &answer, Some(&chosen))
            .await;
    }
    Ok(answer)
}

/// Parse a stored timestamp (`YYYY-MM-DD HH:MM:SS.ffffff`, UTC, or ISO text).
fn parse_db_time(text: &str) -> Option<DateTime<Utc>> {
    let text = text.trim();
    if text.is_empty() {
        return None;
    }
    if let Ok(parsed) = DateTime::parse_from_rfc3339(text) {
        return Some(parsed.with_timezone(&Utc));
    }
    for fmt in [
        "%Y-%m-%d %H:%M:%S%.f",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S%.f",
        "%Y-%m-%dT%H:%M:%S",
    ] {
        if let Ok(naive) = NaiveDateTime::parse_from_str(text, fmt) {
            return Some(naive.and_utc());
        }
    }
    None
}

/// Enabled, approved, unpaused tasks whose next run time has come, like
/// `SchedulingService.tick`.
pub(crate) async fn due_tasks(store: &loop_storage::Store, now: DateTime<Utc>) -> Vec<Vec<String>> {
    let rows = store.query_text(task_rows_sql()).await.unwrap_or_default();
    rows.into_iter()
        .filter(|row| {
            row.get(6).map(String::as_str) == Some("0")
                && row.get(7).map(String::as_str) == Some("1")
                && row.get(9).map(String::as_str) == Some("1")
        })
        .filter(|row| {
            row.get(10)
                .and_then(|text| parse_db_time(text))
                .map(|next| next <= now)
                .unwrap_or(false)
        })
        .collect()
}

/// Run every task whose time has come, like one `tick` of the Python loop.
/// Returns `(name, ok, message)` for each task that ran.
pub(crate) async fn run_due(
    store: &loop_storage::Store,
    now: DateTime<Utc>,
) -> Vec<(String, bool, String)> {
    let mut results = Vec::new();
    for row in due_tasks(store, now).await {
        let id = row.first().cloned().unwrap_or_default();
        let name = row.get(1).cloned().unwrap_or_default();
        let prompt = row.get(3).cloned().unwrap_or_default();
        let schedule: serde_json::Value = row
            .get(4)
            .and_then(|text| serde_json::from_str(text).ok())
            .unwrap_or(serde_json::Value::Null);
        let task_tz = row.get(5).cloned().unwrap_or_else(|| "UTC".to_string());
        let requires_approval = row.get(8).map(String::as_str) == Some("1");
        let approved = row.get(9).map(String::as_str) == Some("1");
        let task_name = name.clone();
        match run_task(
            store,
            &id,
            &name,
            &schedule,
            &task_tz,
            requires_approval,
            approved,
            &prompt,
            false,
        )
        .await
        {
            Ok(output) => results.push((task_name, true, output)),
            Err(e) => results.push((task_name, false, e)),
        }
    }
    results
}

/// Run one task, like `SchedulingService._run`. `manual` is true for
/// `/schedule run`; the background loop uses `manual = false`. It records a
/// `schedule_runs` row, handles retries and moves `next_run` for scheduled
/// runs. `reminder`, `report`, `scan`, `workflow` and `agent` run in Rust;
/// other kinds fail with a clear message.
#[allow(clippy::too_many_arguments)]
async fn run_task(
    store: &loop_storage::Store,
    id: &str,
    _name: &str,
    schedule: &serde_json::Value,
    task_tz: &str,
    requires_approval: bool,
    approved: bool,
    prompt: &str,
    manual: bool,
) -> Result<String, String> {
    if requires_approval && !approved {
        return Err("Task is not approved yet".to_string());
    }
    let row = store
        .query_text(&format!(
            "select kind, coalesce(params,'{{}}') from schedule_tasks where id = {}",
            sql_text(id)
        ))
        .await
        .unwrap_or_default()
        .into_iter()
        .next()
        .unwrap_or_default();
    let kind = row.first().cloned().unwrap_or_default();
    let params: serde_json::Value = row
        .get(1)
        .and_then(|raw| serde_json::from_str(raw).ok())
        .unwrap_or(serde_json::Value::Null);
    let run_id = new_hex_id();
    let started = db_time(Utc::now());
    let insert_run = format!(
        "insert into schedule_runs (id, task_id, status, attempt, output, error, started_at, finished_at) \
         values ({}, {}, 'running', 1, '', '', {}, null)",
        sql_text(&run_id),
        sql_text(id),
        sql_text(&started)
    );
    if let Err(e) = store.execute(&insert_run).await {
        return Err(e.to_string());
    }
    let _ = store
        .execute(&format!(
            "update schedule_tasks set last_status = 'running' where id = {}",
            sql_text(id)
        ))
        .await;
    let result = match kind.as_str() {
        "reminder" => Ok(format!("Reminder: {prompt}")),
        "report" => Ok(security_dashboard(store).await),
        "scan" => run_scan(store, &params).await,
        "workflow" => match params.get("workflow_id").and_then(|v| v.as_str()) {
            Some(workflow_id) => {
                let db_path = loop_core::LoopPaths::discover().database();
                match crate::workflow::run_by_id(store, &db_path, workflow_id, "schedule", true)
                    .await
                {
                    Ok(run) => {
                        let run_id = run.get("id").and_then(|v| v.as_str()).unwrap_or("");
                        let status = run.get("status").and_then(|v| v.as_str()).unwrap_or("");
                        Ok(format!("Workflow run {run_id}: {status}"))
                    }
                    Err(e) => Err(e),
                }
            }
            None => Err("workflow task needs params.workflow_id".to_string()),
        },
        "agent" => run_agent_task(store, &params, prompt).await,
        other => Err(format!(
            "scheduled task kind `{other}` needs the Python scheduler engine; not ported to Rust yet. Nothing was run."
        )),
    };
    let now = Utc::now();
    let now_text = db_time(now);
    let error = result.clone().err().unwrap_or_default();
    let output = result.as_deref().unwrap_or("");
    let run_status = if error.is_empty() { "done" } else { "error" };
    let run_update = format!(
        "update schedule_runs set status = {}, output = {}, error = {}, finished_at = {} where id = {}",
        sql_text(run_status),
        sql_text(output),
        sql_text(&error),
        sql_text(&now_text),
        sql_text(&run_id)
    );
    let _ = store.execute(&run_update).await;
    let counts = store
        .query_text(&format!(
            "select coalesce(retries,0), coalesce(retry_delay_s,0), coalesce(retry_count,0) \
             from schedule_tasks where id = {}",
            sql_text(id)
        ))
        .await
        .unwrap_or_default();
    let count_row = counts.first().cloned().unwrap_or_default();
    let retries: i64 = count_row.first().and_then(|v| v.parse().ok()).unwrap_or(0);
    let retry_delay: i64 = count_row.get(1).and_then(|v| v.parse().ok()).unwrap_or(0);
    let retry_count: i64 = count_row.get(2).and_then(|v| v.parse().ok()).unwrap_or(0);
    let once = schedule.get("type").and_then(|v| v.as_str()) == Some("once");
    let mut sets = vec![format!("last_run = {}", sql_text(&now_text))];
    sets.push(format!("last_error = {}", sql_text(&error)));
    if !error.is_empty() && retries > retry_count {
        sets.push(format!("retry_count = {}", retry_count + 1));
        sets.push("last_status = 'retrying'".to_string());
        let next = now + Duration::seconds(retry_delay.max(1));
        sets.push(format!("next_run = {}", sql_text(&db_time(next))));
    } else {
        sets.push(format!(
            "last_status = '{}'",
            if error.is_empty() { "done" } else { "error" }
        ));
        sets.push("retry_count = 0".to_string());
        if once && error.is_empty() {
            sets.push("enabled = 0".to_string());
            sets.push("next_run = null".to_string());
        } else if !manual {
            let next = compute_next(schedule, now, task_tz);
            sets.push(format!("next_run = {}", sql_text(&db_time(next))));
        }
    }
    sets.push(format!("updated_at = {}", sql_text(&now_text)));
    let task_sql = format!(
        "update schedule_tasks set {} where id = {}",
        sets.join(", "),
        sql_text(id)
    );
    let _ = store.execute(&task_sql).await;
    audit(
        store,
        "schedule.run",
        serde_json::json!({"task_id": id, "ok": error.is_empty(), "manual": manual}),
    )
    .await;
    if error.is_empty() {
        Ok(output.to_string())
    } else {
        Err(error)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn at(text: &str) -> DateTime<Utc> {
        DateTime::parse_from_rfc3339(text)
            .expect("time")
            .with_timezone(&Utc)
    }

    #[test]
    fn parses_daily_morning() {
        let now = at("2026-12-30T10:00:00Z");
        let p = parse_schedule("remind me to check my email every morning at 9", now, "UTC");
        assert_eq!(p.kind, "reminder");
        assert_eq!(p.name, "check my email");
        assert_eq!(p.schedule["type"], "daily");
        assert_eq!(p.schedule["hour"], 9);
        assert_eq!(p.schedule["minute"], 0);
        assert_eq!(describe(&p.schedule), "daily at 09:00");
        assert!(!p.needs_confirmation);
    }

    #[test]
    fn parses_intervals_and_weekly_and_confirm() {
        let now = at("2026-12-30T10:00:00Z");
        let p = parse_schedule("run a scan every 30 minutes", now, "UTC");
        assert_eq!(p.kind, "scan");
        assert_eq!(p.schedule["type"], "interval");
        assert_eq!(p.schedule["minutes"], 30);
        let p = parse_schedule("standup every monday at 9:30 am", now, "UTC");
        assert_eq!(p.schedule["type"], "weekly");
        assert_eq!(p.schedule["weekdays"], serde_json::json!([0]));
        assert_eq!(p.schedule["hour"], 9);
        assert_eq!(p.schedule["minute"], 30);
        let p = parse_schedule("backup weekly", now, "UTC");
        assert!(p.needs_confirmation);
        let p = parse_schedule("send the report every day", now, "UTC");
        assert!(p.sensitive);
        assert_eq!(p.kind, "report");
    }

    #[test]
    fn computes_next_times() {
        let now = at("2026-12-30T10:00:00Z");
        let daily = serde_json::json!({"type": "daily", "hour": 9, "minute": 0});
        let next = compute_next(&daily, now, "UTC");
        assert_eq!(next.to_rfc3339(), "2026-12-31T09:00:00+00:00");
        let weekly = serde_json::json!({"type": "weekly", "weekdays": [0], "hour": 9, "minute": 0});
        // 2026-12-30 is a Wednesday; next Monday is 2027-01-04.
        let next = compute_next(&weekly, now, "UTC");
        assert_eq!(next.to_rfc3339(), "2027-01-04T09:00:00+00:00");
        let interval = serde_json::json!({"type": "interval", "minutes": 90});
        assert_eq!(
            compute_next(&interval, now, "UTC"),
            now + Duration::minutes(90)
        );
        let monthly = serde_json::json!({"type": "monthly", "day": 5, "hour": 8, "minute": 15});
        assert_eq!(
            compute_next(&monthly, now, "UTC").to_rfc3339(),
            "2027-01-05T08:15:00+00:00"
        );
    }

    #[test]
    fn timezone_shifts_local_time() {
        let now = at("2026-12-30T10:00:00Z");
        let p = parse_schedule("check every morning at 9", now, "Asia/Kolkata");
        assert_eq!(p.timezone, "Asia/Kolkata");
        assert_eq!(p.schedule["hour"], 9);
        let next = compute_next(&p.schedule, now, &p.timezone);
        // 10:00 UTC is 15:30 in Kolkata, so the next 09:00 local time is tomorrow.
        assert_eq!(next.to_rfc3339(), "2026-12-31T03:30:00+00:00");
    }

    #[allow(clippy::too_many_arguments)]
    async fn insert_task(
        store: &loop_storage::Store,
        id: &str,
        kind: &str,
        prompt: &str,
        schedule: &str,
        approved: bool,
        retries: i64,
        retry_delay_s: i64,
        next_offset_s: i64,
    ) {
        let created = db_time(Utc::now());
        let next_run = db_time(Utc::now() + Duration::seconds(next_offset_s));
        let sql = format!(
            "insert into schedule_tasks (id, name, kind, prompt, schedule, params, timezone, enabled, paused, \
             requires_approval, approved, retries, retry_delay_s, retry_count, next_run, last_run, last_status, \
             last_error, created_at, updated_at) values ({}, {}, {}, {}, {}, '{{}}', 'UTC', 1, 0, {}, {}, {}, {}, 0, {}, null, '', '', {}, {})",
            sql_text(id),
            sql_text(id),
            sql_text(kind),
            sql_text(prompt),
            sql_text(schedule),
            if approved { 0 } else { 1 },
            if approved { 1 } else { 0 },
            retries,
            retry_delay_s,
            sql_text(&next_run),
            sql_text(&created),
            sql_text(&created),
        );
        store.execute(&sql).await.unwrap();
    }

    #[tokio::test]
    async fn due_tasks_run_only_approved_due_tasks() {
        let store = loop_storage::Store::open_for_tests().await.unwrap();
        let interval = r#"{"type":"interval","minutes":30}"#;
        insert_task(
            &store,
            "taskdue",
            "reminder",
            "check email",
            interval,
            true,
            0,
            0,
            -3600,
        )
        .await;
        insert_task(
            &store,
            "taskfuture",
            "reminder",
            "later",
            interval,
            true,
            0,
            0,
            3600,
        )
        .await;
        insert_task(
            &store,
            "taskunapproved",
            "reminder",
            "no",
            interval,
            false,
            0,
            0,
            -3600,
        )
        .await;
        let now = Utc::now();
        let due = due_tasks(&store, now).await;
        assert_eq!(due.len(), 1);
        assert_eq!(due[0][0], "taskdue");
        let results = run_due(&store, now).await;
        assert_eq!(results.len(), 1);
        assert!(results[0].1);
        assert_eq!(results[0].2, "Reminder: check email");
        let runs = store
            .query_text("select task_id, status, output from schedule_runs")
            .await
            .unwrap();
        assert_eq!(runs[0][0], "taskdue");
        assert_eq!(runs[0][1], "done");
        assert_eq!(runs[0][2], "Reminder: check email");
        let task = store
            .query_text("select last_status, next_run from schedule_tasks where id = 'taskdue'")
            .await
            .unwrap();
        assert_eq!(task[0][0], "done");
        let next = parse_db_time(&task[0][1]).unwrap();
        assert!(next > now + Duration::minutes(29));
        let audits = store
            .query_text("select detail from audit_log where action = 'schedule.run'")
            .await
            .unwrap();
        assert!(audits[0][0].contains("\"manual\":false"));
    }

    #[tokio::test]
    async fn failed_task_retries_with_delay() {
        let store = loop_storage::Store::open_for_tests().await.unwrap();
        let interval = r#"{"type":"interval","minutes":30}"#;
        insert_task(
            &store,
            "taskfail",
            "unknownkind",
            "x",
            interval,
            true,
            2,
            60,
            -10,
        )
        .await;
        let now = Utc::now();
        let results = run_due(&store, now).await;
        assert_eq!(results.len(), 1);
        assert!(!results[0].1);
        assert!(results[0].2.contains("not ported"));
        let runs = store
            .query_text("select status, error from schedule_runs")
            .await
            .unwrap();
        assert_eq!(runs[0][0], "error");
        assert!(runs[0][1].contains("not ported"));
        let task = store
            .query_text("select last_status, retry_count, next_run from schedule_tasks where id = 'taskfail'")
            .await
            .unwrap();
        assert_eq!(task[0][0], "retrying");
        assert_eq!(task[0][1], "1");
        let next = parse_db_time(&task[0][2]).unwrap();
        assert!(next >= now + Duration::seconds(59));
    }

    #[tokio::test]
    async fn once_task_disables_after_success() {
        let store = loop_storage::Store::open_for_tests().await.unwrap();
        insert_task(
            &store,
            "taskonce",
            "reminder",
            "one time",
            r#"{"type":"once"}"#,
            true,
            0,
            0,
            -10,
        )
        .await;
        let results = run_due(&store, Utc::now()).await;
        assert_eq!(results.len(), 1);
        assert!(results[0].1);
        let task = store
            .query_text("select enabled, next_run from schedule_tasks where id = 'taskonce'")
            .await
            .unwrap();
        assert_eq!(task[0][0], "0");
        assert_eq!(task[0][1], "");
    }
}
