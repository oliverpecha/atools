//! Goose SQLite transcript.jsonl export.

use std::path::Path;
use std::time::Duration;

use rusqlite::types::Value as SqlValue;
use rusqlite::{Connection, OpenFlags};
use serde_json::{json, Map, Value};

use crate::storage::primitives::{
    atomic_write_text, is_regular_non_symlink_file, scrub_sensitive_text,
};

pub fn open_sqlite_readonly(db_path: &Path) -> Result<Connection, rusqlite::Error> {
    let conn = Connection::open_with_flags(db_path, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    conn.busy_timeout(Duration::from_millis(5000))?;
    Ok(conn)
}

pub fn sql_value_to_string(v: &SqlValue) -> String {
    match v {
        SqlValue::Null => String::new(),
        SqlValue::Integer(i) => i.to_string(),
        SqlValue::Real(f) => f.to_string(),
        SqlValue::Text(s) => s.clone(),
        SqlValue::Blob(b) => String::from_utf8_lossy(b).into_owned(),
    }
}

pub fn sql_value_to_json(v: SqlValue) -> Value {
    match v {
        SqlValue::Null => Value::Null,
        SqlValue::Integer(i) => json!(i),
        SqlValue::Real(f) => json!(f),
        SqlValue::Text(s) => json!(s),
        SqlValue::Blob(b) => json!(String::from_utf8_lossy(&b).into_owned()),
    }
}

fn is_truthy(val: Option<&Value>) -> bool {
    match val {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64().is_some_and(|f| f != 0.0),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
    }
}

fn value_as_non_empty_string(val: Option<&Value>) -> String {
    match val {
        None | Some(Value::Null) => String::new(),
        Some(Value::String(s)) => s.clone(),
        Some(Value::Number(n)) => n.to_string(),
        Some(Value::Bool(b)) => b.to_string(),
        Some(other) => other.to_string(),
    }
}

pub fn export_goose_sqlite_to_transcript_jsonl(
    db_path: &Path,
    engine_session_id: &str,
    dest_jsonl: &Path,
    canonical_id: &str,
    provenance_source: &str,
) -> bool {
    if is_regular_non_symlink_file(db_path).is_none() || engine_session_id.is_empty() {
        return false;
    }

    let conn = match open_sqlite_readonly(db_path) {
        Ok(c) => c,
        Err(_) => return false,
    };

    let has_session = conn
        .query_row(
            "SELECT id FROM sessions WHERE id = ?1 LIMIT 1",
            [engine_session_id],
            |row| row.get::<_, SqlValue>(0),
        )
        .ok()
        .is_some();
    if !has_session {
        return false;
    }

    let mut stmt = match conn.prepare(
        "SELECT id, role, content_json, metadata_json, created_timestamp \
         FROM messages WHERE session_id = ?1 ORDER BY id ASC",
    ) {
        Ok(s) => s,
        Err(_) => return false,
    };

    let rows_iter = match stmt.query_map([engine_session_id], |row| {
        let id_val: SqlValue = row.get(0)?;
        let role_val: SqlValue = row.get(1)?;
        let content_val: SqlValue = row.get(2)?;
        let meta_val: SqlValue = row.get(3)?;
        Ok((id_val, role_val, content_val, meta_val))
    }) {
        Ok(it) => it,
        Err(_) => return false,
    };

    let mut rows: Vec<(SqlValue, SqlValue, SqlValue, SqlValue)> = Vec::new();
    for r in rows_iter {
        match r {
            Ok(item) => rows.push(item),
            Err(_) => return false,
        }
    }

    let mut lines: Vec<String> = Vec::new();
    for (id_val, role_val, content_val, meta_val) in rows {
        let meta_str = sql_value_to_string(&meta_val);
        let meta_j: Value = if !meta_str.is_empty() {
            serde_json::from_str(&meta_str).unwrap_or_else(|_| json!({}))
        } else {
            json!({})
        };

        if let Some(meta_obj) = meta_j.as_object() {
            if is_truthy(meta_obj.get("turnContext"))
                || meta_obj.get("userVisible") == Some(&Value::Bool(false))
            {
                continue;
            }
        }

        let role_str = sql_value_to_string(&role_val).to_lowercase();
        let content_str = sql_value_to_string(&content_val);
        let blocks: Value = if !content_str.is_empty() {
            serde_json::from_str(&content_str).unwrap_or_else(|_| json!([]))
        } else {
            json!([])
        };

        let mut norm_blocks: Vec<Value> = Vec::new();
        if let Some(arr) = blocks.as_array() {
            for b in arr {
                let Some(b_obj) = b.as_object() else {
                    continue;
                };
                let btype = b_obj
                    .get("type")
                    .and_then(|v| v.as_str())
                    .unwrap_or("");
                if btype == "text" {
                    let raw_text = value_as_non_empty_string(b_obj.get("text"));
                    if !raw_text.trim().is_empty() {
                        let mut nb = Map::new();
                        nb.insert("type".to_string(), json!("text"));
                        nb.insert("text".to_string(), json!(raw_text));
                        norm_blocks.push(Value::Object(nb));
                    }
                } else if matches!(btype, "thinking" | "reasoning" | "thought") {
                    let candidate = [
                        b_obj.get("thinking"),
                        b_obj.get("text"),
                        b_obj.get("content"),
                    ]
                    .into_iter()
                    .find(|v| is_truthy(*v))
                    .flatten();
                    let raw_th = value_as_non_empty_string(candidate).trim().to_string();
                    if !raw_th.is_empty() {
                        let mut nb = Map::new();
                        nb.insert("type".to_string(), json!("thinking"));
                        nb.insert("thinking".to_string(), json!(raw_th));
                        norm_blocks.push(Value::Object(nb));
                    }
                } else if matches!(btype, "toolRequest" | "tool_use" | "tool_call") {
                    let mut tc = b_obj.get("toolCall").unwrap_or(b);
                    if let Some(tc_obj) = tc.as_object() {
                        if let Some(inner) = tc_obj.get("value") {
                            tc = inner;
                        }
                    }
                    let (t_name, t_in) = if let Some(tc_obj) = tc.as_object() {
                        let name = tc_obj
                            .get("name")
                            .cloned()
                            .unwrap_or_else(|| json!("Tool"));
                        let input = tc_obj
                            .get("arguments")
                            .or_else(|| tc_obj.get("input"))
                            .cloned()
                            .unwrap_or_else(|| json!({}));
                        (name, input)
                    } else {
                        (json!("Tool"), json!({}))
                    };
                    let mut nb = Map::new();
                    nb.insert("type".to_string(), json!("tool_use"));
                    nb.insert("name".to_string(), t_name);
                    nb.insert("input".to_string(), t_in);
                    norm_blocks.push(Value::Object(nb));
                }
            }
        }

        if norm_blocks.is_empty() {
            continue;
        }

        let norm_role = if role_str == "user" || role_str == "human" {
            "user"
        } else {
            "assistant"
        };

        let mut msg_map = Map::new();
        msg_map.insert("content".to_string(), Value::Array(norm_blocks));

        let mut prov_map = Map::new();
        prov_map.insert("canonical_id".to_string(), json!(canonical_id));
        prov_map.insert("engine".to_string(), json!("goose"));
        prov_map.insert("engine_session_id".to_string(), json!(engine_session_id));
        prov_map.insert("source_db".to_string(), json!(provenance_source));
        prov_map.insert("message_id".to_string(), sql_value_to_json(id_val));

        let mut entry = Map::new();
        entry.insert("role".to_string(), json!(norm_role));
        entry.insert("message".to_string(), Value::Object(msg_map));
        entry.insert("provenance".to_string(), Value::Object(prov_map));

        if let Ok(line) = serde_json::to_string(&Value::Object(entry)) {
            lines.push(line);
        }
    }

    let body = if lines.is_empty() {
        String::new()
    } else {
        format!("{}\n", lines.join("\n"))
    };
    let scrubbed = scrub_sensitive_text(&body);
    atomic_write_text(dest_jsonl, &scrubbed, 0o600).is_ok()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use tempfile::TempDir;

    #[test]
    fn test_export_goose_sqlite_blocks_and_filtering() {
        let dir = TempDir::new().unwrap();
        let db = dir.path().join("sessions.db");
        let conn = Connection::open(&db).unwrap();
        conn.execute_batch(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, name TEXT, working_dir TEXT, created_at TEXT, updated_at TEXT);
             CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, role TEXT NOT NULL, content_json TEXT NOT NULL, metadata_json TEXT, created_timestamp INTEGER);",
        )
        .unwrap();
        conn.execute(
            "INSERT INTO sessions (id, name, working_dir, created_at, updated_at) VALUES ('s1', 'n1', '/tmp', '2026-12-04T00:00:00Z', '2026-12-04T00:00:00Z')",
            [],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp) VALUES ('s1', 'user', '[{\"type\":\"text\",\"text\":\"hidden\"}]', '{\"turnContext\":true}', 1)",
            [],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp) VALUES ('s1', 'assistant', '[{\"type\":\"thinking\",\"thinking\":\"ponder\"},{\"type\":\"toolRequest\",\"toolCall\":{\"value\":{\"name\":\"shell\",\"arguments\":{\"cmd\":\"ls\"}}}},{\"type\":\"text\",\"text\":\"sk-1234567890abcdefghij1234\"}]', '{}', 2)",
            [],
        )
        .unwrap();
        drop(conn);

        let dest = dir.path().join("transcript.jsonl");
        let ok = export_goose_sqlite_to_transcript_jsonl(
            &db,
            "s1",
            &dest,
            "cid_test",
            db.to_str().unwrap(),
        );
        assert!(ok);
        let txt = fs::read_to_string(&dest).unwrap();
        let lines: Vec<&str> = txt.lines().collect();
        assert_eq!(lines.len(), 1);
        let parsed: Value = serde_json::from_str(lines[0]).unwrap();
        assert_eq!(parsed["role"], "assistant");
        assert_eq!(parsed["message"]["content"][0]["type"], "thinking");
        assert_eq!(parsed["message"]["content"][1]["type"], "tool_use");
        assert_eq!(parsed["message"]["content"][1]["name"], "shell");
        assert_eq!(parsed["message"]["content"][2]["text"], "[REDACTED_SECRET]");
        assert_eq!(parsed["provenance"]["message_id"], 2);
    }
}
