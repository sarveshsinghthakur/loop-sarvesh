//! `/computer` — saved computer permissions.
//!
//! Ports the permission part of `backend/computer/permissions.py` and the
//! `status`, `permissions`, `on`, `off`, `stop`, `url`, `app`, `folder`,
//! `screenshots` and `applications` subcommands of `_cmd_computer`.
//! Screenshots, window listing, opening apps, browser runs and saved profiles
//! need the Python computer runtime; they are not ported.

use crate::{json_setting, read_db, write_db};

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

/// Save one or more fields of `computer_permissions` and print a summary.
async fn update(args: &[&str], values: serde_json::Map<String, serde_json::Value>, message: &str) {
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
    let _ = args;
}

/// Handle `/computer [status | on [site...] | off | stop | url <site> | app <name> | folder <path> | screenshots on|off | permissions | applications]`.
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
            println!("- Screenshot backend: not checked by the Rust CLI");
            println!("- Window backend: not checked by the Rust CLI");
            println!("- Browser automation: needs the Python computer runtime; not ported to Rust yet");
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
            let message = format!(
                "Local computer enabled. Trusted sites: {sites}\nBrowser runs stay off until the Python computer runtime runs; computer use in Rust is not ported yet."
            );
            update(&tokens, values, &message).await;
        }
        "off" | "disable" => {
            let mut values = serde_json::Map::new();
            values.insert("enabled".into(), serde_json::Value::Bool(false));
            update(&tokens, values, "Local computer disabled.").await;
        }
        "stop" => {
            let mut values = serde_json::Map::new();
            values.insert("enabled".into(), serde_json::Value::Bool(false));
            update(
                &tokens,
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
                &tokens,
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
                &tokens,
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
            let list = sorted_unique(apps);
            println!("Authorized applications");
            if list.is_empty() {
                println!("No applications authorized yet.");
            } else {
                for app in &list {
                    println!("- `{app}`");
                }
            }
            println!();
            println!("Add one with `/computer app <name>`. Profile apps are not read by the Rust CLI.");
        }
        "screenshot" | "windows" | "open" | "profiles" | "inspect" | "plan" | "run" | "local" => {
            println!("/computer {sub} needs the Python computer runtime; not ported to the Rust CLI yet. The Python app still has it.");
        }
        other => println!(
            "Unknown /computer subcommand `{other}`. Try status, on, off, stop, url, app, folder, screenshots, permissions or applications."
        ),
    }
}
