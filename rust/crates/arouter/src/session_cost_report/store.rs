//! Read-only Goose session lookup for the cost report.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use rusqlite::{Connection, OpenFlags};
use serde_json::{json, Value};

use super::pricing::{analyze_messages, split_model_spec, TurnInput};

fn open_sqlite_ro(path: &Path) -> Result<Connection, rusqlite::Error> {
    let conn = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )?;
    conn.busy_timeout(Duration::from_millis(5000))?;
    Ok(conn)
}

fn sqlite_rows(db: &Path, sql: &str, params: &[&dyn rusqlite::ToSql]) -> Option<Vec<Vec<String>>> {
    let conn = open_sqlite_ro(db).ok()?;
    crate::goose_sqlite::query_rows(&conn, sql, params)
}

pub fn analyze_goose_session(session_id: &str, model_spec: &str, db_path: &Path, catalog_path: &Path) -> Option<Value> {
    if !db_path.is_file() {
        return None;
    }
    let header = sqlite_rows(
        db_path,
        "SELECT id, IFNULL(provider_name,''), IFNULL(accumulated_input_tokens,0), IFNULL(accumulated_output_tokens,0), IFNULL(accumulated_cache_read_tokens,0), IFNULL(accumulated_cost,''), IFNULL(model_config_json,'{}') FROM sessions WHERE id = ?1",
        &[&session_id],
    )?;
    let parts = header.into_iter().next()?;
    if parts.len() < 7 || parts[0].is_empty() {
        return None;
    }
    let mcfg: Value = serde_json::from_str(&parts[6]).unwrap_or(json!({}));
    let (spec_prov, spec_mod) = split_model_spec(model_spec);
    let prov = if spec_prov.is_empty() { parts[1].clone() } else { spec_prov };
    let model = if spec_mod.is_empty() {
        mcfg.get("model_name").and_then(|v| v.as_str()).unwrap_or("").to_string()
    } else {
        spec_mod
    };
    let acc_in = parts[2].parse().unwrap_or(0);
    let acc_out = parts[3].parse().unwrap_or(0);
    let acc_cache = parts[4].parse().unwrap_or(0);
    let goose_cost = if parts[5].is_empty() { None } else { parts[5].parse().ok() };
    let msgs = sqlite_rows(
        db_path,
        "SELECT IFNULL(content_json,'[]'), IFNULL(metadata_json,'{}') FROM messages WHERE session_id = ?1 AND role = 'assistant' ORDER BY id ASC",
        &[&session_id],
    )?;
    let mut rows = Vec::new();
    for cols in msgs {
        if cols.is_empty() {
            continue;
        }
        rows.push(TurnInput {
            content_json: cols.first().cloned().unwrap_or_else(|| "[]".into()),
            metadata_json: cols.get(1).cloned().unwrap_or_else(|| "{}".into()),
        });
    }
    Some(analyze_messages(&parts[0], &prov, &model, goose_cost, (acc_in, acc_out, acc_cache), &rows, catalog_path))
}

pub fn find_recent_session_id(since_epoch: f64, cwd: Option<&str>, db_path: &Path) -> Option<String> {
    if !db_path.is_file() {
        return None;
    }
    let listed = sqlite_rows(
        db_path,
        "SELECT id, IFNULL(working_dir,''), IFNULL(strftime('%s', created_at),'') FROM sessions ORDER BY rowid DESC LIMIT 15",
        &[],
    )?;
    for cols in listed {
        if cols.len() < 3 {
            continue;
        }
        let sid = &cols[0];
        let wdir = &cols[1];
        let ep = &cols[2];
        if let Ok(created) = ep.parse::<f64>() {
            if created < since_epoch - 5.0 {
                continue;
            }
        }
        if let Some(cwd) = cwd {
            if !wdir.is_empty() && !same_path(wdir, cwd) {
                continue;
            }
        }
        if !sid.is_empty() {
            return Some(sid.clone());
        }
    }
    None
}

fn same_path(left: &str, right: &str) -> bool {
    let norm = |raw: &str| fs::canonicalize(raw).unwrap_or_else(|_| PathBuf::from(raw));
    norm(left) == norm(right)
}
