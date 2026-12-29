//! Tests use a temporary folder and small files.

use super::*;

fn temp_root(tag: &str) -> PathBuf {
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let dir = std::env::temp_dir().join(format!("loop-verify-{tag}-{nanos}"));
    std::fs::create_dir_all(&dir).unwrap();
    dir.canonicalize().unwrap()
}

fn criterion(id: &str, method: &str) -> AcceptanceCriterion {
    AcceptanceCriterion::new(id, "the file is right", method)
}

#[test]
fn the_method_text_becomes_a_check() {
    assert_eq!(
        parse_method("file src/main.rs"),
        Check::FileExists(PathBuf::from("src/main.rs"))
    );
    assert_eq!(
        parse_method("text README.md contains hello world"),
        Check::TextContains {
            path: PathBuf::from("README.md"),
            needle: "hello world".into()
        }
    );
    assert_eq!(
        parse_method("hash out.bin is ABC123"),
        Check::Hash {
            path: PathBuf::from("out.bin"),
            sha256: "abc123".into()
        }
    );
    assert!(matches!(parse_method("cargo test"), Check::Unsupported(_)));
    assert!(matches!(parse_method("text only"), Check::Unsupported(_)));
}

#[test]
fn a_file_that_is_there_passes_with_evidence() {
    let root = temp_root("file");
    std::fs::write(root.join("hello.txt"), b"hi").unwrap();
    let mut item = criterion("c1", "file hello.txt");
    assert_eq!(verify_one(&root, &mut item), CriterionStatus::Passed);
    assert!(item.is_verified());
    assert!(item.evidence.unwrap().contains("hello.txt"));
    std::fs::remove_dir_all(&root).ok();
}

#[test]
fn a_missing_file_fails() {
    let root = temp_root("missing");
    let mut item = criterion("c1", "file nope.txt");
    assert_eq!(verify_one(&root, &mut item), CriterionStatus::Failed);
    assert!(!item.is_verified());
    assert!(item.evidence.is_some());
    std::fs::remove_dir_all(&root).ok();
}

#[test]
fn text_is_found_or_not_found() {
    let root = temp_root("text");
    std::fs::write(root.join("notes.md"), b"the quick brown fox").unwrap();
    let mut hit = criterion("c1", "text notes.md contains quick brown");
    assert_eq!(verify_one(&root, &mut hit), CriterionStatus::Passed);
    let mut miss = criterion("c2", "text notes.md contains slow green");
    assert_eq!(verify_one(&root, &mut miss), CriterionStatus::Failed);
    assert!(miss.actual.unwrap().contains("not in"));
    std::fs::remove_dir_all(&root).ok();
}

#[test]
fn a_hash_match_passes_and_a_hash_miss_fails() {
    let root = temp_root("hash");
    std::fs::write(root.join("a.txt"), b"abc").unwrap();
    // SHA-256 of "abc".
    let mut hit = criterion(
        "c1",
        "hash a.txt is ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
    );
    assert_eq!(verify_one(&root, &mut hit), CriterionStatus::Passed);
    let mut miss = criterion("c2", "hash a.txt is 0000");
    assert_eq!(verify_one(&root, &mut miss), CriterionStatus::Failed);
    assert!(miss.actual.unwrap().contains("ba7816bf"));
    std::fs::remove_dir_all(&root).ok();
}

#[test]
fn a_path_that_leaves_the_workspace_is_blocked() {
    let root = temp_root("escape");
    let mut up = criterion("c1", "file ../secret.txt");
    assert_eq!(verify_one(&root, &mut up), CriterionStatus::Blocked);
    assert!(up.evidence.is_none());

    let outside = std::env::temp_dir().join("loop-verify-outside.txt");
    std::fs::write(&outside, b"x").unwrap();
    let mut absolute = AcceptanceCriterion::new(
        "c2",
        "the outside file",
        format!("file {}", outside.display()),
    );
    assert_eq!(verify_one(&root, &mut absolute), CriterionStatus::Blocked);
    assert!(absolute.evidence.is_none());
    std::fs::remove_file(&outside).ok();
    std::fs::remove_dir_all(&root).ok();
}

#[test]
fn an_unknown_method_is_blocked_not_passed() {
    let root = temp_root("unknown");
    let mut item = criterion("c1", "cargo test");
    assert_eq!(verify_one(&root, &mut item), CriterionStatus::Blocked);
    assert!(!item.is_verified());
    assert!(item.actual.unwrap().contains("no check"));
    std::fs::remove_dir_all(&root).ok();
}

fn pass_command() -> (String, Vec<String>) {
    if cfg!(windows) {
        ("cmd".into(), vec!["/C".into(), "echo done".into()])
    } else {
        ("sh".into(), vec!["-c".into(), "echo done".into()])
    }
}

fn fail_command() -> (String, Vec<String>) {
    if cfg!(windows) {
        ("cmd".into(), vec!["/C".into(), "exit 3".into()])
    } else {
        ("sh".into(), vec!["-c".into(), "exit 3".into()])
    }
}

#[test]
fn a_command_runs_only_after_approval() {
    let root = temp_root("command");
    let (program, args) = pass_command();
    let method = format!("command {program} {}", args.join(" "));

    let mut denied = criterion("c1", &method);
    let mut asked: Vec<String> = Vec::new();
    let status = verify_one_approved(&root, &mut denied, &mut |program, _args| {
        asked.push(program.to_string());
        false
    });
    assert_eq!(status, CriterionStatus::Blocked);
    assert_eq!(asked, vec![program.clone()]);
    assert!(denied.evidence.is_none());

    let mut allowed = criterion("c2", &method);
    let status = verify_one_approved(&root, &mut allowed, &mut |_, _| true);
    assert_eq!(status, CriterionStatus::Passed);
    assert!(allowed.is_verified());
    assert!(allowed.evidence.unwrap().contains("exited 0"));
    std::fs::remove_dir_all(&root).ok();
}

#[test]
fn a_command_that_fails_makes_the_criterion_fail() {
    let root = temp_root("command-fail");
    let (program, args) = fail_command();
    let mut item = criterion("c1", &format!("command {program} {}", args.join(" ")));
    assert_eq!(
        verify_one_approved(&root, &mut item, &mut |_, _| true),
        CriterionStatus::Failed
    );
    assert!(item.actual.unwrap().contains("exited 3"));
    std::fs::remove_dir_all(&root).ok();
}

#[test]
fn a_command_without_an_approver_is_blocked() {
    let root = temp_root("command-deny");
    let (program, args) = pass_command();
    let mut item = criterion("c1", &format!("command {program} {}", args.join(" ")));
    assert_eq!(verify_one(&root, &mut item), CriterionStatus::Blocked);
    std::fs::remove_dir_all(&root).ok();
}

#[test]
fn a_command_line_splits_with_quotes() {
    assert_eq!(
        split_words("program \"two words\" three"),
        vec![
            "program".to_string(),
            "two words".to_string(),
            "three".to_string()
        ]
    );
    assert_eq!(
        parse_method("command cargo test --workspace"),
        Check::Command {
            program: "cargo".into(),
            args: vec!["test".into(), "--workspace".into()]
        }
    );
}

#[test]
fn the_report_uses_the_worst_result() {
    let root = temp_root("report");
    std::fs::write(root.join("a.txt"), b"x").unwrap();
    let ok = criterion("c1", "file a.txt");
    let bad = criterion("c2", "file b.txt");
    let unknown = criterion("c3", "cargo test");

    let failed = report("task-1", 2, &root, vec![ok.clone(), bad.clone()]);
    assert_eq!(failed.status, VerificationStatus::Failed);
    assert_eq!(failed.criteria.len(), 2);

    let blocked = report("task-1", 1, &root, vec![ok.clone(), unknown.clone()]);
    assert_eq!(blocked.status, VerificationStatus::Blocked);

    let passed = report("task-1", 1, &root, vec![ok]);
    assert_eq!(passed.status, VerificationStatus::Passed);

    // A criterion without evidence is not verified, even when it "passed".
    let mut bare = criterion("c4", "file a.txt");
    bare.status = CriterionStatus::Passed;
    assert!(!bare.is_verified());
    std::fs::remove_dir_all(&root).ok();
}
