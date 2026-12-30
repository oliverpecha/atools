//! internal-storage poll, resolve, and L2 publish handlers.

use std::collections::HashSet;
use std::fs;
use std::path::Path;

use rusqlite::types::Value as SqlValue;
use serde_json::{json, Map, Value};

use super::{
    bind_native_id_impl, hex32_re, write_stdout_line, PollL1NativeIdArgs, PublishL2Args,
    ResolvePodSidArgs,
};
use crate::storage::canonical::{
    list_canonical_sessions, read_canonical_metadata, read_canonical_metadata_from_dir,
    record_canonical_exit,
};
use crate::storage::primitives::{
    atomic_write_text, is_regular_non_symlink_file, parse_utc_to_epoch, resolve_canonical_dir,
    scrub_sensitive_text, StorageError,
};
use crate::storage::transcripts::{
    export_goose_sqlite_to_transcript_jsonl, open_sqlite_readonly, sql_value_to_json,
    sql_value_to_string,
};

pub(super) fn run_poll_l1_native_id(args: PollL1NativeIdArgs) -> i32 {
    let dbp = Path::new(&args.db_path);
    if !dbp.is_file() {
        return 1;
    }
    let Ok(conn) = open_sqlite_readonly(dbp) else {
        return 1;
    };

    if !args.explicit_sid.is_empty() {
        let found: Option<String> = conn
            .query_row(
                "SELECT id FROM sessions WHERE id = ?1 LIMIT 1",
                [&args.explicit_sid],
                |r| r.get::<_, SqlValue>(0),
            )
            .ok()
            .map(|v| sql_value_to_string(&v))
            .filter(|s| !s.is_empty());
        drop(conn);
        if let Some(sid) = found {
            if bind_native_id_impl(&args.canonical_id, &sid, &args.db_path).is_err() {
                return 1;
            }
            write_stdout_line(&sid);
            return 0;
        }
        return 2;
    }

    let exact_rows: Vec<String> = match conn.prepare(
        "SELECT id FROM sessions WHERE name = ?1 OR id = ?1",
    ) {
        Ok(mut stmt) => match stmt.query_map([&args.canonical_id], |r| r.get::<_, SqlValue>(0)) {
            Ok(it) => it
                .filter_map(|r| r.ok())
                .map(|v| sql_value_to_string(&v))
                .collect(),
            Err(_) => return 1,
        },
        Err(_) => return 1,
    };

    if exact_rows.len() == 1 && !exact_rows[0].is_empty() {
        let gid = exact_rows[0].clone();
        drop(conn);
        if bind_native_id_impl(&args.canonical_id, &gid, &args.db_path).is_err() {
            return 1;
        }
        write_stdout_line(&gid);
        return 0;
    }

    let all_sessions = match list_canonical_sessions(false) {
        Ok(s) => s,
        Err(_) => return 1,
    };
    let mut already_bound = HashSet::new();
    let mut other_names = HashSet::new();
    for s in all_sessions {
        let id_s = s.get("id").and_then(|v| v.as_str()).unwrap_or("");
        if id_s == args.canonical_id {
            continue;
        }
        if let Some(esid) = s.get("engine_session_id").and_then(|v| v.as_str()) {
            if !esid.is_empty() {
                already_bound.insert(esid.to_string());
            }
        }
        if !id_s.is_empty() {
            other_names.insert(id_s.to_string());
        }
        if let Some(lbl) = s.get("label").and_then(|v| v.as_str()) {
            if !lbl.is_empty() {
                other_names.insert(lbl.to_string());
            }
        }
    }

    let mut stmt = match conn.prepare(
        "SELECT id, name, created_at FROM sessions \
         WHERE session_type = 'user' AND working_dir = ?1 \
         ORDER BY created_at DESC LIMIT 10",
    ) {
        Ok(s) => s,
        Err(_) => return 1,
    };

    let rows_iter = match stmt.query_map([&args.cwd], |r| {
        Ok((
            r.get::<_, SqlValue>(0)?,
            r.get::<_, SqlValue>(1)?,
            r.get::<_, SqlValue>(2)?,
        ))
    }) {
        Ok(it) => it,
        Err(_) => return 1,
    };

    let mut candidates = Vec::new();
    for row_res in rows_iter {
        let Ok((r_id, r_name, c_at)) = row_res else {
            return 1;
        };
        let sid_s = sql_value_to_string(&r_id);
        let nm_s = sql_value_to_string(&r_name).trim().to_string();
        if sid_s.is_empty() || already_bound.contains(&sid_s) {
            continue;
        }
        if !nm_s.is_empty()
            && (other_names.contains(&nm_s)
                || (hex32_re().is_match(&nm_s) && nm_s != args.canonical_id))
        {
            continue;
        }
        let c_ts = parse_utc_to_epoch(Some(&sql_value_to_json(c_at)));
        if let Some(ts) = c_ts {
            if (args.spawn_epoch - 2.0) <= ts && ts <= (args.spawn_epoch + 30.0) {
                candidates.push(sid_s);
            }
        }
    }
    drop(stmt);
    drop(conn);

    if candidates.len() == 1 {
        let cid_match = candidates[0].clone();
        if bind_native_id_impl(&args.canonical_id, &cid_match, &args.db_path).is_err() {
            return 1;
        }
        write_stdout_line(&cid_match);
        return 0;
    }
    if candidates.len() > 1 {
        return 3;
    }
    1
}

pub(super) fn run_resolve_pod_sid(args: ResolvePodSidArgs) -> i32 {
    let dbp = Path::new(&args.db_path);
    if !dbp.is_file() {
        return 1;
    }
    let mut explicit = args.explicit_sid.trim().to_string();
    if explicit.is_empty() && !args.canonical_id.is_empty() {
        if let Ok(cmeta) = read_canonical_metadata(&args.canonical_id, false) {
            explicit = cmeta
                .get("engine_session_id")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim()
                .to_string();
            if explicit == args.canonical_id {
                explicit.clear();
            }
        }
    }

    let Ok(conn) = open_sqlite_readonly(dbp) else {
        return 1;
    };

    if !explicit.is_empty() && explicit != args.label {
        let row = conn
            .query_row(
                "SELECT id FROM sessions WHERE id = ?1 LIMIT 1",
                [&explicit],
                |r| r.get::<_, SqlValue>(0),
            )
            .ok()
            .map(|v| sql_value_to_string(&v))
            .filter(|s| !s.is_empty());
        if let Some(sid) = row {
            write_stdout_line(&sid);
            return 0;
        }
        return 2;
    }

    if !args.canonical_id.is_empty() {
        let rows_cid: Vec<String> = match conn.prepare(
            "SELECT id FROM sessions WHERE id = ?1 OR name = ?1",
        ) {
            Ok(mut stmt) => match stmt.query_map([&args.canonical_id], |r| r.get::<_, SqlValue>(0))
            {
                Ok(it) => it
                    .filter_map(|r| r.ok())
                    .map(|v| sql_value_to_string(&v))
                    .collect(),
                Err(_) => return 1,
            },
            Err(_) => return 1,
        };
        if rows_cid.len() == 1 && !rows_cid[0].is_empty() {
            write_stdout_line(&rows_cid[0]);
            return 0;
        }
        if rows_cid.len() > 1 {
            return 3;
        }
    }

    let rows: Vec<String> = match conn.prepare(
        "SELECT id FROM sessions WHERE id = ?1 OR name = ?1",
    ) {
        Ok(mut stmt) => match stmt.query_map([&args.label], |r| r.get::<_, SqlValue>(0)) {
            Ok(it) => it
                .filter_map(|r| r.ok())
                .map(|v| sql_value_to_string(&v))
                .collect(),
            Err(_) => return 1,
        },
        Err(_) => return 1,
    };

    if rows.len() == 1 && !rows[0].is_empty() {
        write_stdout_line(&rows[0]);
        return 0;
    }
    if rows.len() > 1 {
        return 3;
    }
    1
}

fn read_lossy_utf8(path: &Path) -> Result<String, StorageError> {
    let bytes = fs::read(path).map_err(|e| {
        StorageError::Contract(format!("Failed to read {}: {e}", path.display()))
    })?;
    Ok(String::from_utf8_lossy(&bytes).into_owned())
}

pub(super) fn run_publish_l2(args: PublishL2Args) -> Result<i32, StorageError> {
    let sdir = resolve_canonical_dir(&args.canonical_id, true)?;
    let dfile = Path::new(&args.digest_file);
    let rlog = Path::new(&args.runner_log);
    let vlog = Path::new(&args.verify_log);

    let d_size = is_regular_non_symlink_file(dfile);
    let r_size = is_regular_non_symlink_file(rlog);
    let v_size = is_regular_non_symlink_file(vlog);

    let mut missing_inputs: Vec<String> = Vec::new();
    if d_size.is_none_or(|sz| sz == 0) {
        missing_inputs.push(format!("digest_file:{}", args.digest_file));
    }
    if r_size.is_none() {
        missing_inputs.push(format!("runner_log:{}", args.runner_log));
    }

    if d_size.is_some() {
        let content = scrub_sensitive_text(&read_lossy_utf8(dfile)?);
        atomic_write_text(&sdir.join("digest.txt"), &content, 0o600)?;
    }

    let mut combined = String::new();
    if r_size.is_some() {
        combined = scrub_sensitive_text(&read_lossy_utf8(rlog)?);
    }
    if v_size.is_some_and(|sz| sz > 0) {
        let vtext = scrub_sensitive_text(&read_lossy_utf8(vlog)?);
        combined.push_str("\n--- VERIFIER LOG ---\n");
        combined.push_str(&vtext);
    }
    if !combined.is_empty() || r_size.is_some() {
        atomic_write_text(&sdir.join("authoritative.log"), &combined, 0o600)?;
    }

    let clog = sdir.join("console.log");
    if fs::symlink_metadata(&clog).is_err() {
        atomic_write_text(&clog, &combined, 0o600)?;
    }

    let existing = if is_regular_non_symlink_file(&sdir.join("meta.json")).is_some() {
        read_canonical_metadata_from_dir(&sdir, false)?
    } else {
        Map::new()
    };
    let mut native_sid = existing
        .get("engine_session_id")
        .and_then(|v| v.as_str())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());
    if native_sid.as_deref() == Some(args.canonical_id.as_str()) {
        native_sid = None;
    }

    let mut tx_state = "unavailable_in_sqlite".to_string();
    let mut tx_src = if args.pod_db.is_empty() {
        None
    } else {
        Some(args.pod_db.clone())
    };

    if !args.pod_db.is_empty() && Path::new(&args.pod_db).is_file() {
        if let Ok(conn) = open_sqlite_readonly(Path::new(&args.pod_db)) {
            if let Some(ref nsid) = native_sid {
                let exists = conn
                    .query_row(
                        "SELECT id FROM sessions WHERE id = ?1 LIMIT 1",
                        [nsid],
                        |r| r.get::<_, SqlValue>(0),
                    )
                    .is_ok();
                if !exists {
                    native_sid = None;
                }
            }
            if native_sid.is_none() {
                let mut rows: Vec<String> = conn
                    .prepare("SELECT id FROM sessions WHERE name = ?1 OR id = ?1")
                    .and_then(|mut st| {
                        st.query_map([&args.canonical_id], |r| r.get::<_, SqlValue>(0))
                            .map(|it| {
                                it.filter_map(|r| r.ok())
                                    .map(|v| sql_value_to_string(&v))
                                    .collect()
                            })
                    })
                    .unwrap_or_default();
                if rows.is_empty() {
                    let rows_lbl: Vec<String> = conn
                        .prepare("SELECT id FROM sessions WHERE name = ?1 OR id = ?1")
                        .and_then(|mut st| {
                            st.query_map([&args.label], |r| r.get::<_, SqlValue>(0))
                                .map(|it| {
                                    it.filter_map(|r| r.ok())
                                        .map(|v| sql_value_to_string(&v))
                                        .collect()
                                })
                        })
                        .unwrap_or_default();
                    if rows_lbl.len() == 1 {
                        rows = rows_lbl;
                    }
                }
                if rows.len() == 1 && !rows[0].is_empty() {
                    native_sid = Some(rows[0].clone());
                }
            }
            drop(conn);

            if let Some(ref nsid) = native_sid {
                if export_goose_sqlite_to_transcript_jsonl(
                    Path::new(&args.pod_db),
                    nsid,
                    &sdir.join("transcript.jsonl"),
                    &args.canonical_id,
                    &args.pod_db,
                ) {
                    tx_state = "exported".to_string();
                    tx_src = Some(format!("sqlite://{}#session_id={nsid}", args.pod_db));
                }
            }
        }
    }

    let pub_incomplete = !missing_inputs.is_empty()
        || (args.runner_exit == 0 && native_sid.is_none() && !args.allow_mock_unmapped);
    let pub_state = if pub_incomplete {
        "incomplete_missing_evidence_or_native_id"
    } else {
        "verified"
    };

    let mut arts = Map::new();
    arts.insert(
        "authoritative_log".to_string(),
        json!(sdir.join("authoritative.log").to_string_lossy()),
    );
    arts.insert(
        "digest_txt".to_string(),
        json!(sdir.join("digest.txt").to_string_lossy()),
    );
    arts.insert(
        "pod_db".to_string(),
        match args.pod_db.as_str() {
            "" => Value::Null,
            p => json!(p),
        },
    );
    arts.insert("transcript_state".to_string(), json!(tx_state));
    arts.insert(
        "transcript_source".to_string(),
        match tx_src {
            Some(s) => json!(s),
            None => Value::Null,
        },
    );
    arts.insert("publication_state".to_string(), json!(pub_state));
    if !missing_inputs.is_empty() {
        arts.insert("missing_inputs".to_string(), json!(missing_inputs));
    }

    let mut extra_updates = Map::new();
    extra_updates.insert("runner_exit".to_string(), json!(args.runner_exit));
    extra_updates.insert("verifier_exit".to_string(), json!(args.verifier_exit));
    extra_updates.insert("artifacts".to_string(), Value::Object(arts));
    if let Some(ref nsid) = native_sid {
        extra_updates.insert("engine_session_id".to_string(), json!(nsid));
        extra_updates.insert("chat_id".to_string(), json!(nsid));
        extra_updates.insert("session_id".to_string(), json!(nsid));
    }

    if pub_incomplete {
        let fail_ec = if args.final_exit != 0 {
            args.final_exit
        } else {
            78
        };
        record_canonical_exit(
            &args.canonical_id,
            fail_ec,
            Some("failed"),
            true,
            Some(extra_updates),
        )?;
        return Ok(78);
    }

    record_canonical_exit(
        &args.canonical_id,
        args.final_exit,
        None,
        true,
        Some(extra_updates),
    )?;
    Ok(0)
}
