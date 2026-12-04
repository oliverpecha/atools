use rusqlite::Connection;
use serde_json::Value;
use std::fs;
use std::path::Path;
use std::process::{Command, Output};
use tempfile::TempDir;

fn run_internal_storage(root: &Path, args: &[&str]) -> Output {
    let bin = env!("CARGO_BIN_EXE_asessions");
    Command::new(bin)
        .arg("internal-storage")
        .args(args)
        .env("ATOOLS_SESSIONS_ROOT", root)
        .env_remove("ATOOLS_SESSION_DIR")
        .output()
        .expect("failed to execute asessions binary")
}

fn create_goose_db(db_path: &Path, sessions: &[(&str, &str, &str, &str, &str)]) {
    let conn = Connection::open(db_path).expect("open sqlite");
    conn.execute_batch(
        "CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            name TEXT,
            working_dir TEXT,
            session_type TEXT DEFAULT 'user',
            created_at TEXT,
            updated_at TEXT
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content_json TEXT NOT NULL,
            metadata_json TEXT,
            created_timestamp INTEGER
        );",
    )
    .expect("create schema");

    for (id, name, cwd, created_at, stype) in sessions {
        conn.execute(
            "INSERT INTO sessions (id, name, working_dir, session_type, created_at, updated_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?5)",
            [id, name, cwd, stype, created_at],
        )
        .expect("insert session");
        conn.execute(
            "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp)
             VALUES (?1, 'user', '[{\"type\":\"text\",\"text\":\"hello wave1a\"}]', '{}', 1764830000)",
            [id],
        )
        .expect("insert user msg");
        conn.execute(
            "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp)
             VALUES (?1, 'assistant', '[{\"type\":\"text\",\"text\":\"done wave1a\"}]', '{}', 1764830005)",
            [id],
        )
        .expect("insert assistant msg");
    }
}

fn read_meta(root: &Path, cid: &str) -> Value {
    let p = root.join(cid).join("meta.json");
    let raw = fs::read_to_string(&p).unwrap_or_else(|e| panic!("read {:?}: {}", p, e));
    serde_json::from_str(&raw).expect("valid meta.json")
}

#[test]
fn parity_init_verify_bind_and_record_exit() {
    let tmp = TempDir::new().unwrap();
    let root = tmp.path().join("sessions");
    let db = tmp.path().join("sessions.db");
    create_goose_db(
        &db,
        &[(
            "20261204_001",
            "w1a-test",
            "/tmp/work",
            "2026-12-04T08:00:00Z",
            "user",
        )],
    );

    let out = run_internal_storage(
        &root,
        &[
            "init-session",
            "--label",
            "w1a-test",
            "--engine",
            "goose",
            "--model",
            "nvidia:moonshotai/kimi-k3.1-pro",
            "--cwd",
            "/tmp/work",
        ],
    );
    assert!(out.status.success(), "stderr: {}", String::from_utf8_lossy(&out.stderr));
    let cid = String::from_utf8_lossy(&out.stdout).trim().to_string();
    assert_eq!(cid.len(), 32, "expected 32-hex canonical id, got {:?}", cid);
    assert!(cid.chars().all(|c| c.is_ascii_hexdigit()));
    assert!(root.join(&cid).join("console.log").is_file());

    let meta = read_meta(&root, &cid);
    assert_eq!(meta["id"], cid);
    assert_eq!(meta["label"], "w1a-test");
    assert_eq!(meta["engine"], "goose");
    assert_eq!(meta["status"], "running");

    // Not bound yet -> exit 1
    let vb0 = run_internal_storage(&root, &["verify-native-bound", "--canonical-id", &cid]);
    assert_eq!(vb0.status.code(), Some(1));

    // Bind native ID + export transcript
    let bind = run_internal_storage(
        &root,
        &[
            "bind-native-id",
            "--canonical-id",
            &cid,
            "--engine-session-id",
            "20261204_001",
            "--db-path",
            db.to_str().unwrap(),
        ],
    );
    assert!(bind.status.success(), "stderr: {}", String::from_utf8_lossy(&bind.stderr));

    let vb1 = run_internal_storage(&root, &["verify-native-bound", "--canonical-id", &cid]);
    assert!(vb1.status.success());
    assert_eq!(String::from_utf8_lossy(&vb1.stdout).trim(), "20261204_001");

    let meta_b = read_meta(&root, &cid);
    assert_eq!(meta_b["engine_session_id"], "20261204_001");
    assert_eq!(meta_b["artifacts"]["binding_state"], "verified");
    assert_eq!(meta_b["artifacts"]["transcript_state"], "exported");
    let tx = fs::read_to_string(root.join(&cid).join("transcript.jsonl")).expect("transcript.jsonl");
    assert!(tx.contains("hello wave1a") && tx.contains("done wave1a"));

    // Record exit 0 -> completed
    let ex = run_internal_storage(
        &root,
        &["record-exit", "--canonical-id", &cid, "--exit-code", "0"],
    );
    assert!(ex.status.success());
    let meta_e = read_meta(&root, &cid);
    assert_eq!(meta_e["exit_code"], 0);
    assert_eq!(meta_e["status"], "completed");
}

#[test]
fn parity_poll_l1_resolve_pod_and_binding_incomplete() {
    let tmp = TempDir::new().unwrap();
    let root = tmp.path().join("sessions");
    let db = tmp.path().join("sessions.db");

    let init = run_internal_storage(
        &root,
        &["init-session", "--label", "poll-lbl", "--cwd", "/tmp/poll-cwd"],
    );
    assert!(init.status.success());
    let cid = String::from_utf8_lossy(&init.stdout).trim().to_string();

    create_goose_db(
        &db,
        &[(
            "20261204_009",
            &cid,
            "/tmp/poll-cwd",
            "2026-12-04T08:10:00Z",
            "user",
        )],
    );

    // Explicit missing sid -> exit 2
    let miss = run_internal_storage(
        &root,
        &[
            "poll-l1-native-id",
            "--canonical-id",
            &cid,
            "--db-path",
            db.to_str().unwrap(),
            "--cwd",
            "/tmp/poll-cwd",
            "--spawn-epoch",
            "1764835800",
            "--explicit-sid",
            "20261204_999",
        ],
    );
    assert_eq!(miss.status.code(), Some(2));

    // Exact name == canonical_id match -> exit 0 and binds
    let hit = run_internal_storage(
        &root,
        &[
            "poll-l1-native-id",
            "--canonical-id",
            &cid,
            "--db-path",
            db.to_str().unwrap(),
            "--cwd",
            "/tmp/poll-cwd",
            "--spawn-epoch",
            "1764835800",
        ],
    );
    assert!(hit.status.success(), "stderr: {}", String::from_utf8_lossy(&hit.stderr));
    assert_eq!(String::from_utf8_lossy(&hit.stdout).trim(), "20261204_009");

    // resolve-pod-sid via canonical-id -> 0
    let pod = run_internal_storage(
        &root,
        &[
            "resolve-pod-sid",
            "--db-path",
            db.to_str().unwrap(),
            "--label",
            "poll-lbl",
            "--canonical-id",
            &cid,
        ],
    );
    assert!(pod.status.success());
    assert_eq!(String::from_utf8_lossy(&pod.stdout).trim(), "20261204_009");

    // record-binding-incomplete on a second session
    let init2 = run_internal_storage(&root, &["init-session", "--label", "incomplete-lbl"]);
    let cid2 = String::from_utf8_lossy(&init2.stdout).trim().to_string();
    let inc = run_internal_storage(
        &root,
        &[
            "record-binding-incomplete",
            "--canonical-id",
            &cid2,
            "--exit-code",
            "78",
        ],
    );
    assert!(inc.status.success());
    let m2 = read_meta(&root, &cid2);
    assert_eq!(m2["status"], "failed");
    assert_eq!(m2["exit_code"], 78);
    assert_eq!(m2["artifacts"]["binding_state"], "failed_unverified");
    assert_eq!(m2["artifacts"]["transcript_state"], "unavailable_unverified_binding");
}

#[test]
fn parity_publish_l2_verified_and_incomplete() {
    let tmp = TempDir::new().unwrap();
    let root = tmp.path().join("sessions");
    let db = tmp.path().join("pod.db");

    let init = run_internal_storage(&root, &["init-session", "--label", "l2-ok"]);
    let cid = String::from_utf8_lossy(&init.stdout).trim().to_string();
    create_goose_db(
        &db,
        &[(
            "20261204_077",
            &cid,
            "/tmp/l2",
            "2026-12-04T08:20:00Z",
            "user",
        )],
    );

    let dfile = tmp.path().join("digest.txt");
    let rlog = tmp.path().join("runner.log");
    let vlog = tmp.path().join("verify.log");
    fs::write(&dfile, "L2 digest summary\n").unwrap();
    fs::write(&rlog, "runner output line\n").unwrap();
    fs::write(&vlog, "verifier passed\n").unwrap();

    let pub_ok = run_internal_storage(
        &root,
        &[
            "publish-l2",
            "--canonical-id",
            &cid,
            "--label",
            "l2-ok",
            "--runner-exit",
            "0",
            "--verifier-exit",
            "0",
            "--final-exit",
            "0",
            "--digest-file",
            dfile.to_str().unwrap(),
            "--runner-log",
            rlog.to_str().unwrap(),
            "--verify-log",
            vlog.to_str().unwrap(),
            "--pod-db",
            db.to_str().unwrap(),
        ],
    );
    assert!(pub_ok.status.success(), "stderr: {}", String::from_utf8_lossy(&pub_ok.stderr));
    let m = read_meta(&root, &cid);
    assert_eq!(m["artifacts"]["publication_state"], "verified");
    assert_eq!(m["artifacts"]["transcript_state"], "exported");
    assert_eq!(m["engine_session_id"], "20261204_077");
    let auth_log = fs::read_to_string(root.join(&cid).join("authoritative.log")).unwrap();
    assert!(auth_log.contains("runner output line"));
    assert!(auth_log.contains("--- VERIFIER LOG ---"));
    assert!(auth_log.contains("verifier passed"));

    // Missing digest -> exit 78 & incomplete_missing_evidence_or_native_id
    let init_bad = run_internal_storage(&root, &["init-session", "--label", "l2-bad"]);
    let cid_bad = String::from_utf8_lossy(&init_bad.stdout).trim().to_string();
    let missing_d = tmp.path().join("missing.txt");
    let pub_bad = run_internal_storage(
        &root,
        &[
            "publish-l2",
            "--canonical-id",
            &cid_bad,
            "--label",
            "l2-bad",
            "--runner-exit",
            "0",
            "--verifier-exit",
            "0",
            "--final-exit",
            "0",
            "--digest-file",
            missing_d.to_str().unwrap(),
            "--runner-log",
            rlog.to_str().unwrap(),
            "--verify-log",
            vlog.to_str().unwrap(),
        ],
    );
    assert_eq!(pub_bad.status.code(), Some(78));
    let m_bad = read_meta(&root, &cid_bad);
    assert_eq!(
        m_bad["artifacts"]["publication_state"],
        "incomplete_missing_evidence_or_native_id"
    );
    assert_eq!(m_bad["status"], "failed");
}
