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
