//! Wave 7-2 Grok store, hermetic rm, and BG-38/39/44/45 regressions.

use std::fs;
use std::path::Path;
use std::process::Command;
use std::sync::{Mutex, MutexGuard};
use std::time::{Duration, SystemTime};

use astore::audit::{format_tool, format_tool_markdown, is_milestone_text, opening_turns_banner, truthy_line};
use astore::reader::{format_minute_utc, resolve_session_path};
use astore::renderers::format_inline_md;
use astore::storage::deletion::delete_sessions;
use astore::storage::grok::{grok_session_id_from_fd_path, read_grok_sqlite_messages};
use astore::storage::primitives::parse_utc_to_epoch;
use rusqlite::Connection;
use serde_json::{json, Value};

fn env_lock() -> MutexGuard<'static, ()> {
    static LOCK: Mutex<()> = Mutex::new(());
    LOCK.lock().unwrap_or_else(|err| err.into_inner())
}

struct EnvGuard {
    saved: Vec<(String, Option<String>)>,
}

impl EnvGuard {
    fn set(pairs: &[(&str, &Path)]) -> Self {
        let saved = pairs
            .iter()
            .map(|(k, v)| {
                let prev = std::env::var(k).ok();
                std::env::set_var(k, v);
                ((*k).to_string(), prev)
            })
            .collect();
        Self { saved }
    }
}

impl Drop for EnvGuard {
    fn drop(&mut self) {
        for (k, prev) in self.saved.drain(..) {
            match prev {
                Some(v) => std::env::set_var(k, v),
                None => std::env::remove_var(k),
            }
        }
    }
}

fn touch_newer(path: &Path) {
    let later = SystemTime::now() + Duration::from_secs(30);
    filetime_set(path, later);
}

fn filetime_set(path: &Path, when: SystemTime) {
    let _ = fs::File::options().write(true).open(path).and_then(|f| f.set_modified(when));
}

fn goose_db(path: &Path, id: &str, name: &str, answer: &str) {
    let conn = Connection::open(path).expect("goose db");
    conn.execute_batch(
        "CREATE TABLE sessions (id TEXT PRIMARY KEY, name TEXT, working_dir TEXT, session_type TEXT, created_at TEXT, updated_at TEXT);
         CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, content_json TEXT, metadata_json TEXT, created_timestamp INTEGER);",
    )
    .expect("schema");
    conn.execute(
        "INSERT INTO sessions VALUES (?1, ?2, '/tmp', 'user', '2026-12-13 10:00:00', '2026-12-13 10:01:00')",
        [id, name],
    )
    .expect("session");
    let body = serde_json::to_string(&json!([{"type": "text", "text": answer}])).expect("body");
    conn.execute(
        "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp) VALUES (?1, 'assistant', ?2, '{}', 2)",
        [id, &body],
    )
    .expect("msg");
}

fn goose_count(path: &Path, id: &str) -> i64 {
    let conn = Connection::open(path).expect("open");
    conn.query_row("SELECT COUNT(*) FROM sessions WHERE id = ?1", [id], |r| r.get(0))
        .unwrap_or(0)
}

#[test]
fn grok_sqlite_strips_user_query_and_skips_reminders() {
    let dir = tempfile::tempdir().expect("tmp");
    let db = dir.path().join("db.sqlite");
    let conn = Connection::open(&db).expect("db");
    conn.execute_batch("CREATE TABLE cursorDiskKV (rowid INTEGER PRIMARY KEY, value BLOB);")
        .expect("schema");
    let rows = [
        json!({"role": "user", "content": "<user_info>\nhost\n</user_info>"}),
        json!({"role": "user", "content": "<system_reminder>\nskip me\n</system_reminder>"}),
        json!({"role": "user", "content": "preamble\n<user_query>\nShip the port\n</user_query>\n"}),
        json!({"role": "assistant", "content": "ported"}),
    ];
    for (i, row) in rows.iter().enumerate() {
        conn.execute(
            "INSERT INTO cursorDiskKV (rowid, value) VALUES (?1, ?2)",
            rusqlite::params![i as i64, serde_json::to_vec(row).expect("bytes")],
        )
        .expect("insert");
    }
    let msgs = read_grok_sqlite_messages(&db);
    assert_eq!(msgs.len(), 2, "{msgs:?}");
    let user = msgs[0]["message"]["content"][0]["text"].as_str().unwrap_or("");
    assert_eq!(user, "Ship the port");
    assert!(!msgs.iter().any(|m| m.to_string().contains("skip me") || m.to_string().contains("user_info")));
    assert_eq!(
        grok_session_id_from_fd_path("/home/u/.grok/sessions/cwd-enc/sess-abc/db.sqlite").as_deref(),
        Some("sess-abc")
    );
    assert_eq!(
        grok_session_id_from_fd_path("/home/u/.grok/agent-host/session-writers/lease-9.lock").as_deref(),
        Some("lease-9")
    );
}

#[test]
fn rm_without_force_leaves_files_and_goose_rows() {
    let _lock = env_lock();
    let dir = tempfile::tempdir().expect("tmp");
    let root = dir.path().join("sessions");
    let sdir = root.join("sess-keep");
    fs::create_dir_all(&sdir).expect("sdir");
    fs::write(
        sdir.join("meta.json"),
        r#"{"id":"sess-keep","label":"keep-me","engine":"goose"}"#,
    )
    .expect("meta");
    fs::write(sdir.join("transcript.jsonl"), "{\"role\":\"user\"}\n").expect("tx");
    let db = dir.path().join("goose.db");
    goose_db(&db, "sess-keep", "keep-me", "STILL_HERE");
    let bin = env!("CARGO_BIN_EXE_asessions");
    let refused = Command::new(bin)
        .args(["rm", "sess-keep"])
        .env("HOME", dir.path())
        .env("ATOOLS_SESSIONS_ROOT", &root)
        .env("ATOOLS_CURSOR_HOME", dir.path())
        .env("GOOSE_SESSIONS_DB", &db)
        .env_remove("ATOOLS_SESSION_DIR")
        .output()
        .expect("rm");
    assert_eq!(refused.status.code(), Some(1), "{}", String::from_utf8_lossy(&refused.stdout));
    let refused_out = String::from_utf8_lossy(&refused.stdout);
    assert!(refused_out.contains("Refusing delete without --force"), "{refused_out}");
    assert!(sdir.join("meta.json").is_file(), "session files stay");
    assert_eq!(goose_count(&db, "sess-keep"), 1);
    let _env = EnvGuard::set(&[
        ("HOME", dir.path()),
        ("ATOOLS_SESSIONS_ROOT", &root),
        ("ATOOLS_CURSOR_HOME", dir.path()),
        ("GOOSE_SESSIONS_DB", &db),
    ]);
    std::env::remove_var("ATOOLS_SESSION_DIR");

    let forced = delete_sessions(&["sess-keep".into()], false, true);
    assert_eq!(forced, 0);
    assert!(!sdir.exists(), "force removes the session dir");
    assert_eq!(goose_count(&db, "sess-keep"), 0, "force removes the goose row");
}

#[test]
fn bg38_l2_transcript_is_not_hijacked_by_host_goose() {
    let _lock = env_lock();
    let dir = tempfile::tempdir().expect("tmp");
    let root = dir.path().join("sessions");
    let cid = "cidl2keep000000000000000000000001";
    let sdir = root.join(cid);
    fs::create_dir_all(&sdir).expect("sdir");
    let meta = json!({
        "id": cid,
        "canonical_id": cid,
        "label": "worker-L2",
        "engine": "goose",
        "execution_class": "L2",
        "engine_session_id": "20261213_1",
        "session_id": cid
    });
    fs::write(sdir.join("meta.json"), serde_json::to_string(&meta).expect("meta")).expect("write");
    fs::write(
        sdir.join("transcript.jsonl"),
        "{\"role\":\"assistant\",\"message\":{\"content\":[{\"type\":\"text\",\"text\":\"L2_POD_ANSWER\"}]}}\n",
    )
    .expect("tx");
    let host = dir.path().join("host.db");
    goose_db(&host, "20261213_1", "host-l1", "WRONG_L1_HOST_ANSWER");
    touch_newer(&host);
    let cursor = dir.path().join("cursor");
    fs::create_dir_all(&cursor).expect("cursor");
    let _env = EnvGuard::set(&[
        ("HOME", dir.path()),
        ("ATOOLS_SESSIONS_ROOT", &root),
        ("ATOOLS_CURSOR_HOME", &cursor),
        ("GOOSE_SESSIONS_DB", &host),
    ]);
    let (path, _) = resolve_session_path("worker-L2", false).expect("resolve").expect("hit");
    assert!(path.ends_with("transcript.jsonl"), "{path}");
    let body = fs::read_to_string(&path).expect("read");
    assert!(body.contains("L2_POD_ANSWER"), "{body}");
    assert!(!body.contains("WRONG_L1_HOST_ANSWER"));

    let mock = root.join("cidmock000000000000000000000002");
    fs::create_dir_all(&mock).expect("mock");
    fs::write(
        mock.join("meta.json"),
        json!({"id":"cidmock000000000000000000000002","label":"mock-L2","engine":"goose","execution_class":"L2","engine_session_id":null,"session_id":"cidmock000000000000000000000002"}).to_string(),
    )
    .expect("mock meta");
    fs::write(mock.join("authoritative.log"), "RUNNER_LOG_BODY\n").expect("log");
    let (log_path, _) = resolve_session_path("mock-L2", false).expect("mock").expect("mock hit");
    assert!(log_path.ends_with("authoritative.log"), "{log_path}");
}

#[test]
fn bg39_prefix_mmdd_and_latest_resolve() {
    let _lock = env_lock();
    let dir = tempfile::tempdir().expect("tmp");
    let root = dir.path().join("sessions");
    fs::create_dir_all(&root).expect("root");
    let cursor = dir.path().join("cursor");
    let uuid = "a1b2c3d4-1111-2222-3333-444444444444";
    let tdir = cursor.join("projects").join("p").join("agent-transcripts").join(uuid);
    fs::create_dir_all(&tdir).expect("tdir");
    fs::write(tdir.join(format!("{uuid}.jsonl")), "{\"role\":\"user\",\"message\":{\"content\":[{\"type\":\"text\",\"text\":\"cursor-turn\"}]}}\n")
        .expect("jsonl");
    let cur_year: u32 = astore::storage::primitives::utc_now_iso()[..4]
        .parse()
        .expect("utc year");
    let prev_id = format!("{:04}1213_42", cur_year - 1);
    let db = dir.path().join("goose.db");
    goose_db(&db, &prev_id, "goose-short", "GOOSE_SHORT_OK");
    let _env = EnvGuard::set(&[
        ("HOME", dir.path()),
        ("ATOOLS_SESSIONS_ROOT", &root),
        ("ATOOLS_CURSOR_HOME", &cursor),
        ("GOOSE_SESSIONS_DB", &db),
    ]);
    std::env::remove_var("ATOOLS_TRANSCRIPTS_GLOB");
    let (prefix, _) = resolve_session_path("a1b2c3d4", false).expect("prefix").expect("prefix hit");
    assert!(prefix.contains("a1b2c3d4"), "{prefix}");
    let (latest, _) = resolve_session_path("latest", false).expect("latest").expect("latest hit");
    assert!(latest.contains("a1b2c3d4"), "{latest}");
    let (short, id) = resolve_session_path("1213_42", false).expect("mmdd").expect("mmdd hit");
    assert_eq!(id, prev_id, "{short}");
    assert!(short.starts_with("goose:"), "{short}");

    // Also confirm current-year MMDD resolves cleanly.
    let cur_id = format!("{cur_year:04}0101_07");
    let cur_db = dir.path().join("goose_cur.db");
    goose_db(&cur_db, &cur_id, "goose-cur", "GOOSE_CUR_OK");
    let _env2 = EnvGuard::set(&[("GOOSE_SESSIONS_DB", &cur_db)]);
    let (cur_short, got_cur) = resolve_session_path("0101_07", false).expect("mmdd cur").expect("mmdd cur hit");
    assert_eq!(got_cur, cur_id, "{cur_short}");
    assert!(cur_short.starts_with("goose:"), "{cur_short}");
}

#[test]
fn bg44_last_synonyms_and_banner() {
    assert_eq!(opening_turns_banner(1, 2, false), "Showing last 1 of 2 user turns.");
    assert_eq!(opening_turns_banner(2, 2, false), "Showing all 2 user turns.");
    assert_eq!(opening_turns_banner(0, 0, true), "Opening 0 of 0 user turns.");
    let bin = env!("CARGO_BIN_EXE_asessions");
    let out = Command::new(bin)
        .args(["missing-session-id", "--last", "full"])
        .env("HOME", "/tmp")
        .env("ATOOLS_SESSIONS_ROOT", "/tmp/asessions-w7-empty-root")
        .env("ATOOLS_CURSOR_HOME", "/tmp/asessions-w7-empty-cursor")
        .env("ATOOLS_TRANSCRIPTS_GLOB", "/tmp/asessions-w7-none*")
        .output()
        .expect("run");
    let stderr = String::from_utf8_lossy(&out.stderr);
    let stdout = String::from_utf8_lossy(&out.stdout);
    assert!(!stderr.contains("invalid --last"), "{stderr}");
    assert!(!stdout.contains("invalid --last"), "{stdout}");
    assert!(!stdout.contains("Unknown option"), "{stdout}");
    let resume = Command::new(bin)
        .args(["--resume", "missing-session-id"])
        .env("HOME", "/tmp")
        .env("ATOOLS_SESSIONS_ROOT", "/tmp/asessions-w7-empty-root")
        .env("ATOOLS_CURSOR_HOME", "/tmp/asessions-w7-empty-cursor")
        .env("ATOOLS_TRANSCRIPTS_GLOB", "/tmp/asessions-w7-none*")
        .output()
        .expect("resume");
    let resume_out = String::from_utf8_lossy(&resume.stdout);
    assert!(!resume_out.contains("Unknown option"), "{resume_out}");
}

#[test]
fn bg45_render_truthy_and_minute_clock() {
    let italic = format_inline_md("* bullet one\n* bullet two");
    assert!(italic.contains("* bullet one"), "{italic}");
    assert!(!italic.contains("\u{1b}[3m"), "{italic}");
    let read = format_tool("Read", &json!({"path": "a.rs", "start_line": 10, "end_line": null}));
    assert!(read.contains("line 10+"), "{read}");
    assert!(!read.contains("null"), "{read}");
    let md = format_tool_markdown("Search", &json!({"query": "rust parity", "ok": true, "missing": null}));
    assert!(md.contains("query='rust parity'"), "{md}");
    assert!(md.contains("ok=True"), "{md}");
    assert!(md.contains("missing=None"), "{md}");
    assert!(truthy_line(&Value::Bool(false)).is_none());
    assert_eq!(truthy_line(&Value::Bool(true)).as_deref(), Some("True"));
    assert!(is_milestone_text("🚀plan: body"));
    assert!(!is_milestone_text("a🚀bc plan: z"));
    assert!(parse_utc_to_epoch(Some(&json!("2026-12-11T00:00:🚀"))).is_none());
    let neg = parse_utc_to_epoch(Some(&json!(-1_700_000_000_000.0))).expect("neg ms");
    assert!(neg.abs() < 1e11, "{neg}");
    let pretty = format_minute_utc(Some(1_765_454_353_000));
    assert!(!pretty.contains(":13"), "{pretty}");
    assert!(pretty.contains(":"), "{pretty}");
}
