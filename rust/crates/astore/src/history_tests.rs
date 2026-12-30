#![cfg(test)]

use super::{blank_record, history_row, short_row_index, HistoryRecord};

fn row(idx: usize, id: &str) -> HistoryRecord {
    let mut rec = blank_record();
    rec.idx = idx;
    rec.canonical_id = id.to_string();
    rec
}

#[test]
fn one_based_row_index_lookup() {
    assert_eq!(short_row_index(""), None);
    assert_eq!(short_row_index("0"), None);
    assert_eq!(short_row_index("00"), None);
    assert_eq!(short_row_index("1"), Some(1));
    assert_eq!(short_row_index("12"), Some(12));
    assert_eq!(short_row_index("9999"), Some(9999));
    assert_eq!(short_row_index("10000"), None);
    assert_eq!(short_row_index("#1"), None);
    assert_eq!(short_row_index("1a"), None);
    assert_eq!(short_row_index(" 12 "), Some(12));
    assert_eq!(short_row_index(" 0 "), None);

    let records = vec![row(1, "first"), row(2, "second")];
    assert_eq!(history_row(&records, "1").map(|r| r.canonical_id.as_str()), Some("first"));
    assert_eq!(history_row(&records, " 2 ").map(|r| r.canonical_id.as_str()), Some("second"));
    assert!(history_row(&records, "3").is_none());
    assert!(history_row(&records, "0").is_none());

    let zero_based = vec![row(0, "bogus")];
    assert!(history_row(&zero_based, "0").is_none());

    let reversed = vec![row(2, "second"), row(1, "first")];
    assert_eq!(history_row(&reversed, "1").map(|r| r.canonical_id.as_str()), Some("first"));
    assert_eq!(history_row(&reversed, "2").map(|r| r.canonical_id.as_str()), Some("second"));
}

#[test]
fn list_metadata_drops_large_message_bodies() {
    use crate::reader::list_meta::LIST_QUERY_CAP;
    use crate::reader::{enrich_meta_from_transcript, get_goose_sessions_from_db};
    use serde_json::{Map, Value};

    let dir = tempfile::tempdir().expect("list payload dir");
    let db_path = dir.path().join("sessions.db");
    let conn = rusqlite::Connection::open(&db_path).expect("open db");
    conn.execute_batch(
        "CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            name TEXT,
            working_dir TEXT,
            session_type TEXT,
            created_at TEXT,
            updated_at TEXT,
            provider_name TEXT,
            model_config_json TEXT,
            extension_data TEXT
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
    .expect("schema");
    let filler = "Z".repeat(2_000_000);
    let hidden = format!(r#"[{{"type":"text","text":"hidden-bulk {filler}"}}]"#);
    let visible_bulk = format!(r#"[{{"type":"text","text":"bulk-prefix {filler}"}}]"#);
    conn.execute(
        "INSERT INTO sessions (id, name, working_dir, session_type, created_at, updated_at, provider_name, model_config_json, extension_data)
         VALUES ('20261211_1', 'kept-name', '/tmp/list', 'user', '2026-12-11T01:00:00Z', '2026-12-11T01:05:00Z', 'google', '{\"model_name\":\"gemini-4-hydrogen\"}', ?1)",
        [&filler],
    )
    .expect("session row");
    conn.execute(
        "INSERT INTO sessions (id, name, working_dir, session_type, created_at, updated_at, provider_name, model_config_json, extension_data)
         VALUES ('20261211_2', 'bulk-name', '/tmp/list', 'user', '2026-12-11T02:00:00Z', '2026-12-11T02:05:00Z', 'google', '{\"model_name\":\"gemini-4-hydrogen\"}', ?1)",
        [&filler],
    )
    .expect("bulk session");
    conn.execute(
        "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp) VALUES ('20261211_1', 'user', ?1, '{\"turnContext\":true}', 1)",
        [&hidden],
    )
    .expect("hidden message");
    conn.execute(
        "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp) VALUES ('20261211_1', 'user', '[{\"type\":\"text\",\"text\":\"visible-list-query\"}]', '{}', 2)",
        (),
    )
    .expect("visible message");
    conn.execute(
        "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp) VALUES ('20261211_2', 'user', ?1, '{}', 3)",
        [&visible_bulk],
    )
    .expect("bulk message");
    drop(conn);

    let sessions = get_goose_sessions_from_db(&db_path, true);
    let kept = sessions.iter().find(|g| g.id == "20261211_1").expect("kept session");
    assert_eq!(kept.first_query, "visible-list-query");
    assert_eq!(kept.name, "kept-name");
    assert_eq!(kept.model, "gemini-4-hydrogen");
    assert!(!kept.first_query.contains(&filler[..64]));

    let bulk = sessions.iter().find(|g| g.id == "20261211_2").expect("bulk session");
    assert!(bulk.first_query.starts_with("bulk-prefix "));
    assert!(bulk.first_query.chars().count() <= LIST_QUERY_CAP);
    assert!(!bulk.first_query.contains(&"Z".repeat(1000)));

    let transcript = dir.path().join("transcript.jsonl");
    let assistant = format!(
        "{{\"role\":\"assistant\",\"message\":{{\"content\":[{{\"type\":\"text\",\"text\":\"assistant-bulk {filler}\"}}]}}}}\n"
    );
    let user = format!(
        "{{\"role\":\"user\",\"message\":{{\"content\":[{{\"type\":\"text\",\"text\":\"cursor-visible {filler}\"}}]}}}}\n"
    );
    let mut body = String::new();
    body.push_str(&assistant);
    body.push_str("prefix <timestamp>2026-12-11T03:00:00Z</timestamp> ");
    body.push_str(&filler);
    body.push_str(" <timestamp>2026-12-11T03:05:00Z</timestamp>\n");
    body.push_str(&user);
    std::fs::write(&transcript, body).expect("transcript");

    let query = super::first_user_query(&transcript);
    assert!(query.starts_with("cursor-visible "));
    assert!(query.chars().count() <= LIST_QUERY_CAP);
    assert!(!query.contains(&"Z".repeat(1000)));

    let mut meta = Map::new();
    meta.insert("created_utc".into(), Value::String("N/A".into()));
    meta.insert("updated_utc".into(), Value::String("N/A".into()));
    meta.insert("duration".into(), Value::String("N/A".into()));
    let enriched = enrich_meta_from_transcript(&mut meta, &transcript.to_string_lossy());
    let created = enriched.get("created_ms").and_then(|v| v.as_i64()).expect("created");
    let updated = enriched.get("updated_ms").and_then(|v| v.as_i64()).expect("updated");
    assert!(updated > created);
    assert!(enriched.get("title").is_none());
}
