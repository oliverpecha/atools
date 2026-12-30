//! Clap definitions and handlers for `asessions internal-storage <subcmd>`.

use std::env;
use std::io::{self, ErrorKind, Write};
use std::path::Path;
use std::sync::OnceLock;

use regex::Regex;
use serde_json::{json, Map, Value};

use crate::storage::canonical::{
    get_or_create_canonical_session_for_spawn, read_canonical_metadata,
    read_canonical_metadata_from_dir, record_canonical_exit, write_canonical_metadata,
};
use crate::storage::primitives::{atomic_write_text, resolve_canonical_dir, utc_now_iso, StorageError};
use crate::storage::transcripts::{export_goose_sqlite_to_transcript_jsonl, sync_session_transcript_artifact};

mod commands;
mod parse;

pub use parse::*;

pub(super) fn write_stdout_line(line: &str) {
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

pub(super) fn hex32_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^[0-9a-f]{32}$").expect("valid hex32 regex"))
}

pub(super) fn bind_native_id_impl(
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
        InternalStorageCmd::PollL1NativeId(args) => Ok(commands::run_poll_l1_native_id(args)),
        InternalStorageCmd::ResolvePodSid(args) => Ok(commands::run_resolve_pod_sid(args)),
        InternalStorageCmd::PublishL2(args) => commands::run_publish_l2(args),
        InternalStorageCmd::RecordExit(args) => run_record_exit(args),
    }
}
