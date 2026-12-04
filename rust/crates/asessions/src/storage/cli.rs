//! Clap definitions and handlers for `asessions internal-storage <subcmd>`.

use std::collections::HashSet;
use std::env;
use std::fs;
use std::io::{self, ErrorKind, Write};
use std::path::Path;
use std::sync::OnceLock;

use clap::{Args, Subcommand};
use regex::Regex;
use rusqlite::types::Value as SqlValue;
use serde_json::{json, Map, Value};

use crate::storage::canonical::{
    get_or_create_canonical_session_for_spawn, list_canonical_sessions, read_canonical_metadata,
    read_canonical_metadata_from_dir, record_canonical_exit, write_canonical_metadata,
};
use crate::storage::primitives::{
    atomic_write_text, is_regular_non_symlink_file, parse_utc_to_epoch, resolve_canonical_dir,
    scrub_sensitive_text, utc_now_iso, StorageError,
};
use crate::storage::transcripts::{
    export_goose_sqlite_to_transcript_jsonl, open_sqlite_readonly, sql_value_to_json,
    sql_value_to_string, sync_session_transcript_artifact,
};

#[derive(Subcommand, Debug)]
pub enum InternalStorageCmd {
    /// Initialize or resume a canonical session directory and meta.json
    InitSession(InitSessionArgs),
    /// Bind an engine-native session ID to a canonical session
    BindNativeId(BindNativeIdArgs),
    /// Verify that a canonical session has a bound native engine_session_id
    VerifyNativeBound(VerifyNativeBoundArgs),
    /// Record an incomplete native ID binding failure
    RecordBindingIncomplete(RecordBindingIncompleteArgs),
    /// Poll an L1 Goose SQLite DB for the matching native session ID
    PollL1NativeId(PollL1NativeIdArgs),
    /// Resolve an L2 pod Goose native session ID from SQLite
    ResolvePodSid(ResolvePodSidArgs),
    /// Publish authoritative L2 logs, digest, transcript, and exit metadata
    PublishL2(PublishL2Args),
    /// Record exit code and sync session transcript artifact
    RecordExit(RecordExitArgs),
}

#[derive(Args, Debug)]
pub struct InitSessionArgs {
    #[arg(long)]
    pub label: String,
    #[arg(long, default_value = "goose")]
    pub engine: String,
    #[arg(long, default_value = "")]
    pub tier: String,
    #[arg(long, default_value = "gemini-3.8-flash")]
    pub model: String,
    #[arg(long, default_value = "")]
    pub cwd: String,
    #[arg(long, default_value = "")]
    pub canonical_id: String,
    #[arg(long, default_value = "")]
    pub parent_id: String,
    #[arg(long, default_value = "")]
    pub engine_session_id: String,
    #[arg(long)]
    pub resume: bool,
}

#[derive(Args, Debug)]
pub struct BindNativeIdArgs {
    #[arg(long)]
    pub canonical_id: String,
    #[arg(long)]
    pub engine_session_id: String,
    #[arg(long, default_value = "")]
    pub db_path: String,
}

#[derive(Args, Debug)]
pub struct PollL1NativeIdArgs {
    #[arg(long)]
    pub canonical_id: String,
    #[arg(long)]
    pub db_path: String,
    #[arg(long)]
    pub cwd: String,
    #[arg(long, allow_hyphen_values = true)]
    pub spawn_epoch: f64,
    #[arg(long, default_value = "")]
    pub explicit_sid: String,
}

#[derive(Args, Debug)]
pub struct VerifyNativeBoundArgs {
    #[arg(long)]
    pub canonical_id: String,
}

#[derive(Args, Debug)]
pub struct RecordBindingIncompleteArgs {
    #[arg(long)]
    pub canonical_id: String,
    #[arg(long, default_value_t = 78, allow_hyphen_values = true)]
    pub exit_code: i64,
}

#[derive(Args, Debug)]
pub struct ResolvePodSidArgs {
    #[arg(long)]
    pub db_path: String,
    #[arg(long)]
    pub label: String,
    #[arg(long, default_value = "")]
    pub explicit_sid: String,
    #[arg(long, default_value = "")]
    pub canonical_id: String,
}

#[derive(Args, Debug)]
pub struct PublishL2Args {
    #[arg(long)]
    pub canonical_id: String,
    #[arg(long)]
    pub label: String,
    #[arg(long, allow_hyphen_values = true)]
    pub runner_exit: i64,
    #[arg(long, allow_hyphen_values = true)]
    pub verifier_exit: i64,
    #[arg(long, allow_hyphen_values = true)]
    pub final_exit: i64,
    #[arg(long)]
    pub digest_file: String,
    #[arg(long)]
    pub runner_log: String,
    #[arg(long)]
    pub verify_log: String,
    #[arg(long, default_value = "")]
    pub pod_db: String,
    #[arg(long)]
    pub allow_mock_unmapped: bool,
}

#[derive(Args, Debug)]
pub struct RecordExitArgs {
    #[arg(long)]
    pub canonical_id: String,
    #[arg(long, allow_hyphen_values = true)]
    pub exit_code: i64,
}

fn write_stdout_line(line: &str) {
    let stdout = io::stdout();
    let mut handle = stdout.lock();
    if let Err(e) = writeln!(handle, "{line}") {
        if e.kind() == ErrorKind::BrokenPipe {
            std::process::exit(0);
        }
        eprintln!("stdout write error: {e}");
        std::process::exit(1);
    }
    if let Err(e) = handle.flush() {
        if e.kind() == ErrorKind::BrokenPipe {
            std::process::exit(0);
        }
    }
}

fn hex32_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^[0-9a-f]{32}$").expect("valid hex32 regex"))
}

fn bind_native_id_impl(
    canonical_id: &str,
    engine_session_id: &str,
    db_path: &str,
) -> Result<(), StorageError> {
    let sdir = resolve_canonical_dir(canonical_id, false)?;
    let mut meta = read_canonical_metadata_from_dir(&sdir, false)?;
    meta.insert("engine_session_id".to_string(), json!(engine_session_id));
    meta.insert("chat_id".to_string(), json!(engine_session_id));
    meta.insert("session_id".to_string(), json!(engine_session_id));
    meta.insert("updated_at".to_string(), json!(utc_now_iso()));

    let arts_val = meta
        .entry("artifacts".to_string())
        .or_insert_with(|| Value::Object(Map::new()));
    if !arts_val.is_object() {
        *arts_val = Value::Object(Map::new());
    }
    if let Some(arts) = arts_val.as_object_mut() {
        arts.insert("binding_state".to_string(), json!("verified"));
        if !db_path.is_empty() && Path::new(db_path).is_file() {
            let tpath = sdir.join("transcript.jsonl");
            export_goose_sqlite_to_transcript_jsonl(
                Path::new(db_path),
                engine_session_id,
                &tpath,
                canonical_id,
                db_path,
            );
            arts.insert("transcript_state".to_string(), json!("exported"));
            arts.insert(
                "transcript_source".to_string(),
                json!(format!("sqlite://{db_path}#session_id={engine_session_id}")),
            );
        }
    }
    write_canonical_metadata(canonical_id, &meta)?;
    Ok(())
}

fn run_init_session(args: InitSessionArgs) -> Result<i32, StorageError> {
    let cwd = if !args.cwd.is_empty() {
        args.cwd
    } else {
        env::current_dir()
            .map(|p| p.to_string_lossy().into_owned())
            .unwrap_or_else(|_| ".".to_string())
    };
    let mut extra = Map::new();
    if !args.canonical_id.is_empty() {
        extra.insert("canonical_id".to_string(), json!(args.canonical_id));
    }
    if !args.parent_id.is_empty() {
        extra.insert("parent_id".to_string(), json!(args.parent_id));
    }
    if !args.engine_session_id.is_empty() {
        extra.insert(
            "engine_session_id".to_string(),
            json!(args.engine_session_id),
        );
    }

    let (cid, sdir, _) = get_or_create_canonical_session_for_spawn(
        &args.label,
        &args.tier,
        &args.model,
        &args.engine,
        &cwd,
        args.resume,
        Some(extra),
    )?;
    let clog = sdir.join("console.log");
    if !clog.exists() {
        atomic_write_text(&clog, "", 0o600)?;
    }
    write_stdout_line(&cid);
    Ok(0)
}

fn run_verify_native_bound(args: VerifyNativeBoundArgs) -> i32 {
    let Ok(meta) = read_canonical_metadata(&args.canonical_id, false) else {
        return 1;
    };
    let nid = meta
        .get("engine_session_id")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string();
    if !nid.is_empty() && nid != args.canonical_id {
        write_stdout_line(&nid);
        0
    } else {
        1
    }
}

fn run_record_binding_incomplete(args: RecordBindingIncompleteArgs) -> Result<i32, StorageError> {
    let mut extra = Map::new();
    extra.insert(
        "artifacts".to_string(),
        json!({
            "binding_state": "failed_unverified",
            "transcript_state": "unavailable_unverified_binding",
        }),
    );
    record_canonical_exit(
        &args.canonical_id,
        args.exit_code,
        Some("failed"),
        true,
        Some(extra),
    )?;
    Ok(0)
}

fn run_poll_l1_native_id(args: PollL1NativeIdArgs) -> i32 {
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

fn run_resolve_pod_sid(args: ResolvePodSidArgs) -> i32 {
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

fn run_publish_l2(args: PublishL2Args) -> Result<i32, StorageError> {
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

fn run_record_exit(args: RecordExitArgs) -> Result<i32, StorageError> {
    record_canonical_exit(&args.canonical_id, args.exit_code, None, true, None)?;
    sync_session_transcript_artifact(&args.canonical_id)?;
    Ok(0)
}

pub fn dispatch(cmd: InternalStorageCmd) -> Result<i32, StorageError> {
    match cmd {
        InternalStorageCmd::InitSession(args) => run_init_session(args),
        InternalStorageCmd::BindNativeId(args) => {
            bind_native_id_impl(&args.canonical_id, &args.engine_session_id, &args.db_path)?;
            Ok(0)
        }
        InternalStorageCmd::VerifyNativeBound(args) => Ok(run_verify_native_bound(args)),
        InternalStorageCmd::RecordBindingIncomplete(args) => run_record_binding_incomplete(args),
        InternalStorageCmd::PollL1NativeId(args) => Ok(run_poll_l1_native_id(args)),
        InternalStorageCmd::ResolvePodSid(args) => Ok(run_resolve_pod_sid(args)),
        InternalStorageCmd::PublishL2(args) => run_publish_l2(args),
        InternalStorageCmd::RecordExit(args) => run_record_exit(args),
    }
}
