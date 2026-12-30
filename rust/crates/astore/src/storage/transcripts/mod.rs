//! Transcript export, Cursor discovery, and canonical artifact sync.

use std::env;
use std::fs::{self, Permissions};
use std::os::unix::fs::PermissionsExt;
use std::path::PathBuf;

use rusqlite::types::Value as SqlValue;
use serde_json::{json, Value};

use crate::storage::canonical::{
    execution_class_for_label, read_canonical_metadata_from_dir, write_canonical_metadata,
};
use crate::storage::primitives::{resolve_canonical_dir, utc_now_iso, StorageError};

mod cursor;
mod export;

pub use cursor::{discover_proven_cursor_native_id_from_proc, get_unique_session_files};
pub use export::{
    export_goose_sqlite_to_transcript_jsonl, open_sqlite_readonly, sql_value_to_json,
    sql_value_to_string,
};

pub fn sync_session_transcript_artifact(canonical_id: &str) -> Result<Option<PathBuf>, StorageError> {
    let sdir = resolve_canonical_dir(canonical_id, false)?;
    if !sdir.join("meta.json").is_file() {
        return Ok(None);
    }
    let mut meta = read_canonical_metadata_from_dir(&sdir, false)?;
    let engine = meta
        .get("engine")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_lowercase();
    let mut native_id = meta
        .get("engine_session_id")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string();
    if native_id == canonical_id {
        native_id.clear();
    }
    let label = meta
        .get("label")
        .or_else(|| meta.get("session"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string();
    let exec_class = meta
        .get("execution_class")
        .and_then(|v| v.as_str())
        .filter(|s| !s.is_empty())
        .map(|s| s.to_string())
        .unwrap_or_else(|| execution_class_for_label(&label, &engine, None));
    let tpath = sdir.join("transcript.jsonl");
    let mut artifacts = meta
        .get("artifacts")
        .and_then(|v| v.as_object())
        .cloned()
        .unwrap_or_default();

    if engine == "goose" {
        let db_path = if exec_class == "L2" {
            let pod_root = env::var("ATOOLS_PODS_ROOT")
                .ok()
                .filter(|s| !s.is_empty())
                .unwrap_or_else(|| "/var/lib/atools/pods".to_string());
            let default_db = format!("{pod_root}/{label}/home/.local/share/goose/sessions/sessions.db");
            PathBuf::from(
                artifacts
                    .get("pod_db")
                    .and_then(|v| v.as_str())
                    .filter(|s| !s.is_empty())
                    .unwrap_or(&default_db),
            )
        } else if let Ok(custom_db) = env::var("GOOSE_SESSIONS_DB") {
            if !custom_db.is_empty() {
                PathBuf::from(custom_db)
            } else {
                let home = env::var("HOME").unwrap_or_else(|_| "/root".to_string());
                PathBuf::from(home).join(".local/share/goose/sessions/sessions.db")
            }
        } else {
            let home = env::var("HOME").unwrap_or_else(|_| "/root".to_string());
            PathBuf::from(home).join(".local/share/goose/sessions/sessions.db")
        };

        if native_id.is_empty() && db_path.is_file() {
            if let Ok(conn) = open_sqlite_readonly(&db_path) {
                if let Ok(mut stmt) =
                    conn.prepare("SELECT id FROM sessions WHERE id = ?1 OR name = ?1")
                {
                    if let Ok(rows_it) =
                        stmt.query_map([canonical_id], |r| r.get::<_, SqlValue>(0))
                    {
                        let rows: Vec<String> = rows_it
                            .filter_map(|r| r.ok())
                            .map(|v| sql_value_to_string(&v))
                            .collect();
                        if rows.len() == 1 && !rows[0].is_empty() {
                            native_id = rows[0].clone();
                            meta.insert("engine_session_id".to_string(), json!(native_id));
                            meta.insert("chat_id".to_string(), json!(native_id));
                            meta.insert("session_id".to_string(), json!(native_id));
                        }
                    }
                }
            }
        }

        if !native_id.is_empty() && db_path.is_file() {
            let db_str = db_path.to_string_lossy().into_owned();
            if export_goose_sqlite_to_transcript_jsonl(
                &db_path,
                &native_id,
                &tpath,
                canonical_id,
                &db_str,
            ) {
                artifacts.insert("transcript_state".to_string(), json!("exported"));
                artifacts.insert(
                    "transcript_source".to_string(),
                    json!(format!("sqlite://{db_str}#session_id={native_id}")),
                );
                artifacts.insert(
                    "transcript_jsonl".to_string(),
                    json!(tpath.to_string_lossy()),
                );
                meta.insert("artifacts".to_string(), Value::Object(artifacts));
                meta.insert("updated_at".to_string(), json!(utc_now_iso()));
                write_canonical_metadata(canonical_id, &meta)?;
                return Ok(Some(tpath));
            }
        }

        artifacts.insert(
            "transcript_state".to_string(),
            json!(if native_id.is_empty() {
                "unavailable_in_sqlite"
            } else {
                "sqlite_source_only"
            }),
        );
        artifacts.insert(
            "transcript_source".to_string(),
            json!(db_path.to_string_lossy()),
        );
        meta.insert("artifacts".to_string(), Value::Object(artifacts));
        write_canonical_metadata(canonical_id, &meta)?;
        return Ok(if tpath.is_file() { Some(tpath) } else { None });
    }

    if engine == "cursor" || engine == "cursor-agent" {
        if native_id.is_empty() {
            if let Some(proven_uid) = discover_proven_cursor_native_id_from_proc(&label) {
                native_id = proven_uid;
                meta.insert("engine_session_id".to_string(), json!(native_id));
                meta.insert("chat_id".to_string(), json!(native_id));
                meta.insert("session_id".to_string(), json!(native_id));
            }
        }

        if !native_id.is_empty() {
            for cf in get_unique_session_files() {
                let parent_name = cf
                    .parent()
                    .and_then(|p| p.file_name())
                    .map(|s| s.to_string_lossy().to_lowercase())
                    .unwrap_or_default();
                if parent_name == native_id.to_lowercase() {
                    fs::copy(&cf, &tpath).map_err(|e| {
                        StorageError::Contract(format!(
                            "Failed to copy transcript {}: {e}",
                            cf.display()
                        ))
                    })?;
                    fs::set_permissions(&tpath, Permissions::from_mode(0o600)).map_err(|e| {
                        StorageError::Contract(format!(
                            "Failed to chmod transcript {}: {e}",
                            tpath.display()
                        ))
                    })?;
                    artifacts.insert("transcript_state".to_string(), json!("exported"));
                    artifacts.insert(
                        "transcript_source".to_string(),
                        json!(cf.to_string_lossy()),
                    );
                    artifacts.insert(
                        "transcript_jsonl".to_string(),
                        json!(tpath.to_string_lossy()),
                    );
                    meta.insert("artifacts".to_string(), Value::Object(artifacts));
                    meta.insert("updated_at".to_string(), json!(utc_now_iso()));
                    write_canonical_metadata(canonical_id, &meta)?;
                    return Ok(Some(tpath));
                }
            }
        }

        artifacts.insert(
            "transcript_state".to_string(),
            json!(if tpath.is_file() {
                "exported"
            } else {
                "unavailable_unverified_native_id"
            }),
        );
        let fallback_src = artifacts
            .get("transcript_source")
            .and_then(|v| v.as_str())
            .filter(|s| !s.is_empty())
            .unwrap_or("cursor_agent_store")
            .to_string();
        artifacts.insert("transcript_source".to_string(), json!(fallback_src));
        meta.insert("artifacts".to_string(), Value::Object(artifacts));
        write_canonical_metadata(canonical_id, &meta)?;
        return Ok(if tpath.is_file() { Some(tpath) } else { None });
    }

    artifacts.insert(
        "transcript_state".to_string(),
        json!(if tpath.is_file() {
            "exported"
        } else {
            "unavailable_engine_unsupported"
        }),
    );
    artifacts.insert(
        "transcript_source".to_string(),
        json!(format!("engine:{engine}:console_only")),
    );
    meta.insert("artifacts".to_string(), Value::Object(artifacts));
    write_canonical_metadata(canonical_id, &meta)?;
    Ok(if tpath.is_file() { Some(tpath) } else { None })
}
