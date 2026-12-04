use rusqlite::Connection;
use std::fs;
use std::path::Path;
use std::process::{Command, Output};
use tempfile::TempDir;

fn run_asessions(root: &Path, db: &Path, home: &Path, args: &[&str]) -> Output {
    let bin = env!("CARGO_BIN_EXE_asessions");
    Command::new(bin)
        .args(args)
        .env("ATOOLS_SESSIONS_ROOT", root)
        .env("GOOSE_SESSIONS_DB", db)
        .env("HOME", home)
        .env("ATOOLS_LEGACY_META_DIRS", "")
        .env("NO_COLOR", "1")
        .env("COLUMNS", "100")
        .env_remove("ATOOLS_SESSION_DIR")
        .output()
        .expect("failed to execute asessions binary")
}

fn seed_goose_db(db_path: &Path) {
    let conn = Connection::open(db_path).expect("open sqlite");
    conn.execute_batch(
        "CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            name TEXT,
            working_dir TEXT,
            session_type TEXT DEFAULT 'user',
            created_at TEXT,
            updated_at TEXT,
            provider_name TEXT,
            model_config_json TEXT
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

    conn.execute(
        "INSERT INTO sessions (id, name, working_dir, session_type, created_at, updated_at, provider_name, model_config_json)
         VALUES (?1, ?2, ?3, 'user', ?4, ?5, 'google', ?6)",
        [
            "20261204_101",
            "w1b-alpha",
            "/tmp/w1b-work",
            "2026-12-04T10:00:00Z",
            "2026-12-04T10:05:00Z",
            r#"{"model_name":"gemini-4-hydrogen"}"#,
        ],
    )
    .expect("insert alpha session");

    conn.execute(
        "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp)
         VALUES (?1, 'user', ?2, '{}', 1764842400)",
        [
            "20261204_101",
            r#"[{"type":"text","text":"Audit wave1b parity fixtures please"}]"#,
        ],
    )
    .expect("insert user turn 1");

    conn.execute(
        "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp)
         VALUES (?1, 'assistant', ?2, '{}', 1764842410)",
        [
            "20261204_101",
            r#"[{"type":"text","text":"Wave1b fixture audit complete."},{"type":"toolRequest","id":"call_1","toolCall":{"status":"success","value":{"name":"developer__shell","arguments":{"command":"echo ok"}}}}]"#,
        ],
    )
    .expect("insert assistant turn 1");

    conn.execute(
        "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp)
         VALUES (?1, 'user', ?2, '{}', 1764842460)",
        [
            "20261204_101",
            r#"[{"type":"text","text":"Follow up turn two"}]"#,
        ],
    )
    .expect("insert user turn 2");

    conn.execute(
        "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp)
         VALUES (?1, 'assistant', ?2, '{}', 1764842470)",
        [
            "20261204_101",
            r#"[{"type":"text","text":"Turn two response verified."}]"#,
        ],
    )
    .expect("insert assistant turn 2");
}

fn seed_canonical_session(root: &Path, cid: &str, label: &str, native_id: &str) {
    let sdir = root.join(cid);
    fs::create_dir_all(&sdir).expect("create session dir");
    let meta = serde_json::json!({
        "canonical_id": cid,
        "session_name": label,
        "engine": "goose",
        "model": "google:gemini-4-hydrogen",
        "native_session_id": native_id,
        "cwd": "/tmp/w1b-work",
        "created_at": "2026-12-04T10:00:00Z",
        "updated_at": "2026-12-04T10:05:00Z",
        "status": "completed",
        "exit_code": 0
    });
    fs::write(
        sdir.join("meta.json"),
        serde_json::to_string_pretty(&meta).expect("serialize meta"),
    )
    .expect("write meta.json");
}

#[test]
fn parity_w1b_list_and_help() {
    let tmp = TempDir::new().unwrap();
    let root = tmp.path().join("sessions");
    let db = tmp.path().join("sessions.db");
    let home = tmp.path().join("home");
    fs::create_dir_all(&home).unwrap();
    seed_goose_db(&db);
    seed_canonical_session(&root, "11111111111141118111111111111111", "w1b-alpha", "20261204_101");

    let help = run_asessions(&root, &db, &home, &["--help"]);
    assert!(help.status.success(), "help failed: {:?}", String::from_utf8_lossy(&help.stderr));

    let list = run_asessions(&root, &db, &home, &["--list"]);
    let stdout = String::from_utf8_lossy(&list.stdout);
    assert!(list.status.success(), "list failed: {}", String::from_utf8_lossy(&list.stderr));
    assert!(stdout.contains("w1b-alpha"), "expected w1b-alpha in --list output:\n{}", stdout);
}

#[test]
fn parity_w1b_show_summary_and_markdown() {
    let tmp = TempDir::new().unwrap();
    let root = tmp.path().join("sessions");
    let db = tmp.path().join("sessions.db");
    let home = tmp.path().join("home");
    fs::create_dir_all(&home).unwrap();
    seed_goose_db(&db);
    let cid = "11111111111141118111111111111111";
    seed_canonical_session(&root, cid, "w1b-alpha", "20261204_101");

    let summary = run_asessions(&root, &db, &home, &[cid, "--summary"]);
    let sum_out = String::from_utf8_lossy(&summary.stdout);
    assert!(summary.status.success(), "summary failed: {}", String::from_utf8_lossy(&summary.stderr));
    assert!(sum_out.contains("SESSION AUDIT:"), "missing SESSION AUDIT header:\n{}", sum_out);
    assert!(sum_out.contains("Operational Telemetry"), "missing Operational Telemetry:\n{}", sum_out);
    assert!(sum_out.contains("Turn Accounting:"), "missing Turn Accounting:\n{}", sum_out);

    let md = run_asessions(&root, &db, &home, &["--label", "w1b-alpha", "--markdown"]);
    let md_out = String::from_utf8_lossy(&md.stdout);
    assert!(md.status.success(), "markdown failed: {}", String::from_utf8_lossy(&md.stderr));
    assert!(md_out.contains("Audit wave1b parity fixtures please"), "missing user turn in markdown:\n{}", md_out);
    assert!(md_out.contains("Turn two response verified."), "missing assistant turn 2 in markdown:\n{}", md_out);

    let md_last = run_asessions(&root, &db, &home, &[cid, "--markdown", "--last", "1"]);
    let last_out = String::from_utf8_lossy(&md_last.stdout);
    assert!(md_last.status.success(), "--last 1 failed: {}", String::from_utf8_lossy(&md_last.stderr));
    assert!(last_out.contains("Turn two response verified."), "missing latest turn in --last 1:\n{}", last_out);
}

#[test]
fn parity_w1b_cli_error_guards() {
    let tmp = TempDir::new().unwrap();
    let root = tmp.path().join("sessions");
    let db = tmp.path().join("sessions.db");
    let home = tmp.path().join("home");
    fs::create_dir_all(&root).unwrap();
    fs::create_dir_all(&home).unwrap();
    seed_goose_db(&db);

    let bad_flag = run_asessions(&root, &db, &home, &["--no-such-flag"]);
    assert!(!bad_flag.status.success(), "unknown flag should exit non-zero");

    let missing_lbl = run_asessions(&root, &db, &home, &["--label"]);
    assert!(!missing_lbl.status.success(), "missing --label arg should exit non-zero");
}
