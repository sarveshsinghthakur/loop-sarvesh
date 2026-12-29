use super::diff::diff_lines;
use super::permissions::{ApprovalRequest, Approver, Decision, Policy, Risk};
use super::shell::CommandSpec;
use super::{ToolError, Tools};
use loop_core::LoopError;
use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

fn temp_root(name: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!(
        "loop-tools-{}-{}-{}",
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

struct Counting {
    answer: Decision,
    asked: Arc<AtomicUsize>,
}

impl Approver for Counting {
    fn approve(&self, _r: &ApprovalRequest) -> Decision {
        self.asked.fetch_add(1, Ordering::SeqCst);
        self.answer
    }
}

#[test]
fn policy_asks_only_for_sensitive_tools() {
    let asked = Arc::new(AtomicUsize::new(0));
    let policy = Policy::new(Box::new(Counting {
        answer: Decision::AllowForSession,
        asked: asked.clone(),
    }));
    let read = ApprovalRequest {
        tool: "read_file".into(),
        risk: Risk::Read,
        detail: "x".into(),
        preview: None,
    };
    let write = ApprovalRequest {
        tool: "write_file".into(),
        risk: Risk::Write,
        detail: "x".into(),
        preview: None,
    };
    assert!(policy.check(&read).is_ok());
    assert_eq!(asked.load(Ordering::SeqCst), 0);
    assert!(policy.check(&write).is_ok());
    assert!(policy.check(&write).is_ok());
    // Asked once, then allowed for the session.
    assert_eq!(asked.load(Ordering::SeqCst), 1);
    assert_eq!(policy.granted_for_session(), vec!["write_file".to_string()]);
}

#[test]
fn deny_policy_blocks_write_and_delete() {
    let root = temp_root("deny");
    let tools = Tools::guarded(&root);
    let err = tools.files().write_file("a.txt", "hello").unwrap_err();
    assert!(matches!(err, LoopError::PermissionDenied(_)), "{err}");
    std::fs::write(root.join("a.txt"), "keep").unwrap();
    let err = tools.files().delete_path("a.txt").unwrap_err();
    assert!(matches!(err, LoopError::PermissionDenied(_)), "{err}");
    assert!(root.join("a.txt").exists());
    std::fs::remove_dir_all(&root).ok();
}

#[test]
fn path_outside_root_is_denied() {
    let root = temp_root("escape");
    let tools = Tools::unguarded(&root);
    for bad in [
        "../outside.txt",
        "..\\outside.txt",
        "C:\\Windows\\win.ini",
        "/etc/passwd",
    ] {
        let err = tools.files().read_file(bad, None).unwrap_err();
        assert!(
            matches!(err, LoopError::PermissionDenied(_)),
            "{bad}: {err}"
        );
    }
    std::fs::remove_dir_all(&root).ok();
}

#[test]
fn write_read_edit_search_and_diff() {
    let root = temp_root("roundtrip");
    let tools = Tools::unguarded(&root);

    let created = tools
        .files()
        .write_file("src/lib.rs", "fn a() {}\nfn b() {}\n")
        .unwrap();
    assert!(created.summary.starts_with("created"));
    assert_eq!(
        std::fs::read_to_string(root.join("src/lib.rs")).unwrap(),
        "fn a() {}\nfn b() {}\n"
    );

    let read = tools.files().read_file("src/lib.rs", None).unwrap();
    assert!(read.output.contains("fn b() {}"));

    let edited = tools
        .files()
        .edit_file("src/lib.rs", "fn b() {}", "fn b() { 1 }")
        .unwrap();
    assert!(edited.output.contains("- fn b() {}"));
    assert!(edited.output.contains("+ fn b() { 1 }"));

    // Found more than once, or not found at all: both fail.
    let err = tools
        .files()
        .edit_file("src/lib.rs", "fn", "fn c")
        .unwrap_err();
    assert!(matches!(err, LoopError::Invalid(_)), "{err}");
    assert!(tools
        .files()
        .edit_file("src/lib.rs", "missing", "x")
        .is_err());

    let found = tools.files().search("b() { 1 }", ".").unwrap();
    assert!(found.output.contains("src/lib.rs:2"), "{}", found.output);
    assert_eq!(found.summary, "1 matches for b() { 1 }");

    let listed = tools.files().list_dir("src").unwrap();
    assert!(listed.output.contains("lib.rs"));

    tools
        .files()
        .copy_path("src/lib.rs", "src/copy.rs", false)
        .unwrap();
    assert!(root.join("src/copy.rs").exists());
    assert!(tools
        .files()
        .copy_path("src/lib.rs", "src/copy.rs", false)
        .is_err());
    tools
        .files()
        .move_path("src/copy.rs", "src/moved.rs")
        .unwrap();
    assert!(!root.join("src/copy.rs").exists());
    tools.files().delete_path("src/moved.rs").unwrap();
    assert!(!root.join("src/moved.rs").exists());

    std::fs::remove_dir_all(&root).ok();
}

#[test]
fn overlapping_write_asks_before_replace() {
    let root = temp_root("overwrite");
    std::fs::write(root.join("notes.md"), "old\n").unwrap();
    let tools = Tools::guarded(&root);
    let err = tools.files().write_file("notes.md", "new\n").unwrap_err();
    assert!(matches!(err, LoopError::PermissionDenied(_)), "{err}");
    assert_eq!(
        std::fs::read_to_string(root.join("notes.md")).unwrap(),
        "old\n"
    );
    let free = Tools::unguarded(&root);
    assert!(free.files().write_file("notes.md", "new\n").is_ok());
    assert_eq!(
        std::fs::read_to_string(root.join("notes.md")).unwrap(),
        "new\n"
    );
    std::fs::remove_dir_all(&root).ok();
}

#[tokio::test]
async fn command_runs_with_args_and_needs_approval() {
    let root = temp_root("shell");
    let denied = Tools::guarded(&root)
        .shell()
        .run(&CommandSpec::new(
            "cmd",
            vec!["/C".into(), "echo hi".into()],
        ))
        .await;
    assert!(denied.is_err(), "guarded shell must be denied");

    let tools = Tools::unguarded(&root);
    let out = tools
        .shell()
        .run(&CommandSpec::new(
            "cmd",
            vec!["/C".into(), "echo hi".into()],
        ))
        .await
        .unwrap();
    assert!(
        out.output.to_ascii_lowercase().contains("hi"),
        "{}",
        out.output
    );
    assert!(out.summary.contains("exited 0"), "{}", out.summary);

    // A failing program reports its exit code, it does not hide it.
    let fail = tools
        .shell()
        .run(&CommandSpec::new("cmd", vec!["/C".into(), "exit 3".into()]))
        .await
        .unwrap();
    assert!(fail.summary.contains("exited 3"), "{}", fail.summary);

    // A working folder outside the workspace is refused.
    let outside = tools
        .shell()
        .run(&CommandSpec {
            program: "cmd".into(),
            args: vec!["/C".into(), "echo hi".into()],
            cwd: Some("../..".into()),
            timeout_s: 10,
        })
        .await;
    assert!(outside.is_err(), "{outside:?}");

    // A missing program is an error, not a crash.
    let missing = tools
        .shell()
        .run(&CommandSpec::new("no-such-program-xyz", vec![]))
        .await;
    assert!(matches!(missing, Err(LoopError::Tool(_))), "{missing:?}");

    std::fs::remove_dir_all(&root).ok();
}

#[tokio::test]
async fn invoke_dispatches_by_json() {
    let root = temp_root("invoke");
    let tools = Tools::unguarded(&root);
    let out = tools
        .invoke(
            "write_file",
            &serde_json::json!({"path":"x.txt","content":"abc"}),
        )
        .await
        .unwrap();
    assert!(out.summary.contains("x.txt"));
    let out = tools
        .invoke("read_file", &serde_json::json!({"path":"x.txt"}))
        .await
        .unwrap();
    assert_eq!(out.output, "abc");
    let err = tools
        .invoke("nope", &serde_json::json!({}))
        .await
        .unwrap_err();
    assert!(matches!(err, LoopError::Invalid(_)), "{err}");
    let err = tools
        .invoke("read_file", &serde_json::json!({}))
        .await
        .unwrap_err();
    assert!(matches!(err, LoopError::Invalid(_)), "{err}");
    std::fs::remove_dir_all(&root).ok();
}

#[test]
fn diff_shows_only_changes() {
    assert_eq!(diff_lines("a\nb\n", "a\nb\n"), "no change");
    let d = diff_lines("a\nb\nc\n", "a\nx\nc\n");
    assert!(
        d.contains("- b") && d.contains("+ x") && d.contains("  a"),
        "{d}"
    );
    let _ = ToolError::Invalid(String::new());
}
