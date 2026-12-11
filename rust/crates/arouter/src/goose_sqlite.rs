//! Read-only SQLite helpers: `ValueRef` column affinity to owned strings.

use rusqlite::types::ValueRef;
use rusqlite::Connection;

pub fn value_ref_to_string(value: ValueRef<'_>) -> String {
    match value {
        ValueRef::Null => String::new(),
        ValueRef::Integer(n) => n.to_string(),
        ValueRef::Real(n) => format_real(n),
        ValueRef::Text(bytes) => String::from_utf8_lossy(bytes).into_owned(),
        ValueRef::Blob(bytes) => String::from_utf8_lossy(bytes).into_owned(),
    }
}

fn format_real(n: f64) -> String {
    if !n.is_finite() {
        return String::new();
    }
    let rounded = (n * 1_000_000.0).round() / 1_000_000.0;
    let text = format!("{rounded:.6}");
    let trimmed = text.trim_end_matches('0').trim_end_matches('.');
    if trimmed.is_empty() { "0".to_string() } else { trimmed.to_string() }
}

pub fn query_rows(conn: &Connection, sql: &str, params: &[&dyn rusqlite::ToSql]) -> Option<Vec<Vec<String>>> {
    let mut stmt = conn.prepare(sql).ok()?;
    let ncols = stmt.column_count();
    let mut rows = stmt.query(params).ok()?;
    let mut out = Vec::new();
    loop {
        let row = match rows.next() {
            Ok(Some(row)) => row,
            Ok(None) => break,
            Err(_) => return None,
        };
        let mut cols = Vec::with_capacity(ncols);
        for idx in 0..ncols {
            let value = row.get_ref(idx).ok()?;
            cols.push(value_ref_to_string(value));
        }
        out.push(cols);
    }
    Some(out)
}

#[cfg(test)]
mod tests {
    use std::fs;
    use std::thread;
    use std::time::{Duration, Instant};

    use rusqlite::Connection;

    use crate::empty_turn_guard::db_last_turn_empty_sig;
    use crate::session_cost_report::{analyze_goose_session, find_recent_session_id};
    use crate::test_lock::env_guard;

    const SCHEMA: &str = "
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            provider_name TEXT,
            accumulated_input_tokens INTEGER,
            accumulated_output_tokens INTEGER,
            accumulated_cache_read_tokens INTEGER,
            accumulated_cost REAL,
            model_config_json TEXT,
            working_dir TEXT,
            created_at TEXT
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY,
            session_id TEXT,
            role TEXT,
            content_json TEXT,
            metadata_json TEXT
        );
    ";

    fn fresh_db(name: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("arouter-sql-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir.join("sessions.db")
    }

    fn seed(path: &std::path::Path, sid: &str, msg_id: i64) {
        let conn = Connection::open(path).unwrap();
        conn.execute_batch(SCHEMA).unwrap();
        conn.execute(
            "INSERT INTO sessions (id, provider_name, accumulated_input_tokens, accumulated_output_tokens, accumulated_cache_read_tokens, accumulated_cost, model_config_json, working_dir, created_at) VALUES (?1, 'google', 10, 4, 2, 1.5, '{}', '', '2026-12-10 12:00:00')",
            [sid],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO messages (id, session_id, role, content_json, metadata_json) VALUES (?1, ?2, 'assistant', '[]', '{}')",
            rusqlite::params![msg_id, sid],
        )
        .unwrap();
    }

    #[test]
    fn empty_sig_reads_integer_id_and_rejects_injected_quotes() {
        let _g = env_guard();
        let path = fresh_db("empty");
        seed(&path, "20260101_1", 9);
        let conn = Connection::open(&path).unwrap();
        conn.execute(
            "INSERT INTO messages (id, session_id, role, content_json) VALUES (3, 'o''hara', 'assistant', '[]')",
            [],
        )
        .unwrap();
        drop(conn);
        std::env::set_var("GOOSE_SESSIONS_DB", &path);
        assert_eq!(db_last_turn_empty_sig(&path, "20260101_1").as_deref(), Some("db_empty:20260101_1:9"));
        assert_eq!(db_last_turn_empty_sig(&path, "o'hara").as_deref(), Some("db_empty:o'hara:3"));
        assert_eq!(db_last_turn_empty_sig(&path, "20260101_1' OR '1'='1"), None);
        assert_eq!(db_last_turn_empty_sig(&path, "20260101_1'; DROP TABLE messages; --"), None);
        assert_eq!(db_last_turn_empty_sig(&path, "20260101_1").as_deref(), Some("db_empty:20260101_1:9"));
        std::env::remove_var("GOOSE_SESSIONS_DB");
        let _ = fs::remove_dir_all(path.parent().unwrap());
    }

    #[test]
    fn analyze_and_find_wait_out_exclusive_lock() {
        let path = fresh_db("lock");
        seed(&path, "sid-lock", 4);
        let cat = path.parent().unwrap().join("cat.json");
        fs::write(&cat, "{}").unwrap();
        let held = path.clone();
        let (tx, rx) = std::sync::mpsc::channel();
        let worker = thread::spawn(move || {
            let conn = Connection::open(&held).unwrap();
            conn.execute_batch("BEGIN EXCLUSIVE").unwrap();
            tx.send(()).unwrap();
            thread::sleep(Duration::from_millis(350));
            conn.execute_batch("COMMIT").unwrap();
        });
        rx.recv().unwrap();
        let started = Instant::now();
        let report = analyze_goose_session("sid-lock", "google:gemini-3", &path, &cat);
        let recent = find_recent_session_id(0.0, None, &path);
        worker.join().unwrap();
        assert!(started.elapsed() >= Duration::from_millis(250), "readers returned before the exclusive lock cleared");
        let report = report.expect("analyze during exclusive lock");
        assert_eq!(report["session_id"], "sid-lock");
        assert_eq!(report["goose_raw_cost_usd"].as_f64().unwrap(), 1.5);
        assert_eq!(recent.as_deref(), Some("sid-lock"));
        let _ = fs::remove_dir_all(path.parent().unwrap());
    }

    #[test]
    fn quoted_session_id_cannot_inject_into_analyze() {
        let path = fresh_db("inject");
        seed(&path, "legit", 1);
        let cat = path.parent().unwrap().join("cat.json");
        fs::write(&cat, "{}").unwrap();
        let injected = "legit' OR '1'='1";
        assert!(analyze_goose_session(injected, "google:gemini-3", &path, &cat).is_none());
        assert!(analyze_goose_session("legit'; DROP TABLE sessions; --", "", &path, &cat).is_none());
        let ok = analyze_goose_session("legit", "google:gemini-3", &path, &cat).unwrap();
        assert_eq!(ok["input_tokens"].as_i64().unwrap(), 10);
        assert_eq!(ok["goose_raw_cost_usd"].as_f64().unwrap(), 1.5);
        let conn = Connection::open(&path).unwrap();
        let n: i64 = conn.query_row("SELECT COUNT(*) FROM sessions", [], |row| row.get(0)).unwrap();
        assert_eq!(n, 1);
        let _ = fs::remove_dir_all(path.parent().unwrap());
    }
}
