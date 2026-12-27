use std::fs;
use std::path::Path;
use std::process::{Command, Output};
use std::sync::Mutex;

use asessions::history::{explorer_is_sub_depth, get_all_history_records};
use serde_json::Value;
use tempfile::TempDir;

fn env_lock() -> std::sync::MutexGuard<'static, ()> {
    static LOCK: Mutex<()> = Mutex::new(());
    LOCK.lock().unwrap_or_else(|e| e.into_inner())
}

fn run_asessions(root: &Path, home: &Path, args: &[&str]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_asessions"))
        .args(args)
        .env("ATOOLS_SESSIONS_ROOT", root)
        .env("HOME", home)
        .env("ATOOLS_LEGACY_META_DIRS", "")
        .env("NO_COLOR", "1")
        .env_remove("ATOOLS_SESSION_DIR")
        .env_remove("ATOOLS_ROLE")
        .output()
        .expect("asessions")
}

fn seed_session(root: &Path, cid: &str, label: &str, role: Option<&str>, exec: &str, query: &str) {
    let sdir = root.join(cid);
    fs::create_dir_all(&sdir).expect("session dir");
    let mut meta = serde_json::json!({
        "id": cid,
        "canonical_id": cid,
        "label": label,
        "session": label,
        "name": label,
        "engine": "grok",
        "model": "native:grok",
        "cwd": "/tmp/role-work",
        "created_at": "2026-12-26T10:00:00Z",
        "updated_at": "2026-12-26T10:05:00Z",
        "status": "completed",
        "exit_code": 0,
        "prompt": query,
        "execution_class": exec
    });
    if let Some(role) = role {
        meta["role"] = Value::String(role.to_string());
    }
    fs::write(sdir.join("meta.json"), serde_json::to_string_pretty(&meta).expect("meta")).expect("write meta");
    fs::write(
        sdir.join("transcript.jsonl"),
        format!("{{\"role\":\"user\",\"message\":{{\"content\":[{{\"type\":\"text\",\"text\":\"{query}\"}}]}}}}\n"),
    )
    .expect("transcript");
}

#[test]
fn canonical_init_persists_atools_role() {
    let tmp = TempDir::new().unwrap();
    let root = tmp.path().join("sessions");
    fs::create_dir_all(&root).unwrap();
    let out = Command::new(env!("CARGO_BIN_EXE_asessions"))
        .args([
            "internal-storage",
            "init-session",
            "--label",
            "role-impl",
            "--engine",
            "grok",
            "--cwd",
            "/tmp/role-work",
        ])
        .env("ATOOLS_SESSIONS_ROOT", &root)
        .env("ATOOLS_ROLE", "  implementer  ")
        .env_remove("ATOOLS_SESSION_DIR")
        .output()
        .expect("init-session");
    assert!(out.status.success(), "init failed: {}", String::from_utf8_lossy(&out.stderr));
    let cid = String::from_utf8_lossy(&out.stdout).trim().to_string();
    assert!(!cid.is_empty(), "init-session printed no canonical id");
    let raw = fs::read_to_string(root.join(&cid).join("meta.json")).expect("meta.json");
    let meta: Value = serde_json::from_str(&raw).expect("parse meta");
    assert_eq!(meta.get("role").and_then(|v| v.as_str()), Some("implementer"));
}

#[test]
fn list_role_filter_and_summary_badge() {
    let tmp = TempDir::new().unwrap();
    let root = tmp.path().join("sessions");
    let home = tmp.path().join("home");
    fs::create_dir_all(&root).unwrap();
    fs::create_dir_all(&home).unwrap();
    let impl_id = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    let curator_id = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
    let plain_id = "cccccccccccccccccccccccccccccccc";
    seed_session(&root, impl_id, "impl-job", Some("implementer"), "L1", "implement the role ui");
    seed_session(&root, curator_id, "curate-job", Some("curator"), "L1", "curate the notes");
    seed_session(&root, plain_id, "plain-job", None, "L1", "untagged work");

    let filtered = run_asessions(&root, &home, &["--list", "--role", "implementer"]);
    let filtered_out = String::from_utf8_lossy(&filtered.stdout);
    assert!(filtered.status.success(), "filtered list failed: {}", String::from_utf8_lossy(&filtered.stderr));
    assert!(filtered_out.contains("impl-job"), "missing implementer session:\n{filtered_out}");
    assert!(filtered_out.contains("[role:implementer]"), "missing role badge:\n{filtered_out}");
    assert!(!filtered_out.contains("curate-job"), "curator leaked into implementer filter:\n{filtered_out}");
    assert!(!filtered_out.contains("plain-job"), "untagged leaked into implementer filter:\n{filtered_out}");

    let eq_form = run_asessions(&root, &home, &["--list", "--role=IMPLEMENTER"]);
    let eq_out = String::from_utf8_lossy(&eq_form.stdout);
    assert!(eq_form.status.success());
    assert!(eq_out.contains("impl-job"), "case-insensitive --role= failed:\n{eq_out}");
    assert!(!eq_out.contains("curate-job"));

    let unfiltered = run_asessions(&root, &home, &["--list"]);
    let unfiltered_out = String::from_utf8_lossy(&unfiltered.stdout);
    assert!(unfiltered_out.contains("plain-job"));
    assert!(!unfiltered_out.contains("[role:]"), "empty role should not render a badge:\n{unfiltered_out}");

    let summary = run_asessions(&root, &home, &[impl_id, "--summary"]);
    let summary_out = String::from_utf8_lossy(&summary.stdout);
    assert!(summary.status.success(), "summary failed: {}", String::from_utf8_lossy(&summary.stderr));
    assert!(summary_out.contains("[role:implementer]"), "summary missing role:\n{summary_out}");

    let plain_summary = run_asessions(&root, &home, &[plain_id, "--summary"]);
    let plain_out = String::from_utf8_lossy(&plain_summary.stdout);
    assert!(plain_summary.status.success());
    assert!(!plain_out.contains("[role:"), "untagged summary should stay unchanged:\n{plain_out}");
}

#[test]
fn subworker_role_classifies_as_sub_session() {
    let _guard = env_lock();
    let tmp = TempDir::new().unwrap();
    let root = tmp.path().join("sessions");
    fs::create_dir_all(&root).unwrap();
    let prev_root = std::env::var("ATOOLS_SESSIONS_ROOT").ok();
    let prev_dir = std::env::var("ATOOLS_SESSION_DIR").ok();
    std::env::set_var("ATOOLS_SESSIONS_ROOT", &root);
    std::env::remove_var("ATOOLS_SESSION_DIR");
    let sub_id = "dddddddddddddddddddddddddddddddd";
    let l2_id = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee";
    let main_id = "ffffffffffffffffffffffffffffffff";
    seed_session(&root, sub_id, "helper-job", Some("subworker"), "L1", "subworker task");
    seed_session(&root, l2_id, "pod-job", None, "L2", "l2 task");
    seed_session(&root, main_id, "main-job", Some("implementer"), "L1", "main task");

    let records = get_all_history_records(None, false).expect("history");
    let sub = records.iter().find(|r| r.canonical_id == sub_id).expect("subworker row");
    let l2 = records.iter().find(|r| r.canonical_id == l2_id).expect("L2 row");
    let main = records.iter().find(|r| r.canonical_id == main_id).expect("main row");
    assert!(explorer_is_sub_depth(sub), "role=subworker should classify as sub-session");
    assert!(explorer_is_sub_depth(l2), "execution_class=L2 should classify as sub-session");
    assert!(!explorer_is_sub_depth(main), "implementer L1 should remain a main session");

    match prev_root {
        Some(v) => std::env::set_var("ATOOLS_SESSIONS_ROOT", v),
        None => std::env::remove_var("ATOOLS_SESSIONS_ROOT"),
    }
    match prev_dir {
        Some(v) => std::env::set_var("ATOOLS_SESSION_DIR", v),
        None => std::env::remove_var("ATOOLS_SESSION_DIR"),
    }
}
