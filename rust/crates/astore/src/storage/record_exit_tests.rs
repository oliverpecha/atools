#![cfg(test)]

use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::sync::{Mutex, MutexGuard};

use serde_json::Value;

use clap::Parser;

use super::cli::{dispatch, InternalStorageCmd};
use super::primitives::StorageError;

#[derive(Parser)]
struct StorageCli {
    #[command(subcommand)]
    cmd: InternalStorageCmd,
}

fn env_lock() -> MutexGuard<'static, ()> {
    static LOCK: Mutex<()> = Mutex::new(());
    LOCK.lock().unwrap_or_else(|err| err.into_inner())
}

struct EnvRestore {
    root: Option<String>,
    goose: Option<String>,
    session_dir: Option<String>,
}

impl EnvRestore {
    fn capture() -> Self {
        Self {
            root: std::env::var("ATOOLS_SESSIONS_ROOT").ok(),
            goose: std::env::var("GOOSE_SESSIONS_DB").ok(),
            session_dir: std::env::var("ATOOLS_SESSION_DIR").ok(),
        }
    }
}

impl Drop for EnvRestore {
    fn drop(&mut self) {
        restore("ATOOLS_SESSIONS_ROOT", self.root.take());
        restore("GOOSE_SESSIONS_DB", self.goose.take());
        restore("ATOOLS_SESSION_DIR", self.session_dir.take());
    }
}

fn restore(key: &str, value: Option<String>) {
    match value {
        Some(v) => std::env::set_var(key, v),
        None => std::env::remove_var(key),
    }
}

fn parse_exit(canonical_id: &str, code: &str) -> Result<InternalStorageCmd, clap::Error> {
    Ok(StorageCli::try_parse_from([
        "asessions",
        "record-exit",
        "--canonical-id",
        canonical_id,
        "--exit-code",
        code,
    ])?
    .cmd)
}

fn run(cmd: InternalStorageCmd) -> Result<i32, StorageError> {
    dispatch(cmd)
}

#[test]
fn record_exit_negative_nine_persists_mode_and_skips_missing_meta() {
    let _guard = env_lock();
    let _restore = EnvRestore::capture();
    let tmp = tempfile::tempdir().expect("record-exit tempdir");
    let root = tmp.path().join("sessions");
    let missing_db = tmp.path().join("missing.db");
    std::env::set_var("ATOOLS_SESSIONS_ROOT", &root);
    std::env::set_var("GOOSE_SESSIONS_DB", &missing_db);
    std::env::remove_var("ATOOLS_SESSION_DIR");

    let missing_id = "abc123def456abc123def456abc123de";
    let missing = parse_exit(missing_id, "-9").expect("parse missing --exit-code -9");
    assert_eq!(run(missing).expect("missing meta record-exit"), 0);
    let missing_dir = root.join(missing_id);
    assert!(!missing_dir.join("meta.json").exists(), "missing meta.json stays absent");
    assert_eq!(
        fs::read_to_string(missing_dir.join("exit.code")).expect("exit.code").trim(),
        "-9"
    );

    let init = StorageCli::try_parse_from([
        "asessions",
        "init-session",
        "--label",
        "neg-exit",
        "--cwd",
        "/tmp/neg-exit",
    ])
    .expect("parse init")
    .cmd;
    assert_eq!(run(init).expect("init"), 0);
    let cid = fs::read_dir(&root)
        .expect("sessions root")
        .filter_map(|ent| ent.ok())
        .map(|ent| ent.file_name().to_string_lossy().into_owned())
        .find(|name| name != missing_id)
        .expect("initialized canonical id");

    let recorded = parse_exit(&cid, "-9").expect("parse --exit-code -9");
    assert_eq!(run(recorded).expect("record-exit -9"), 0);

    let meta_path = root.join(&cid).join("meta.json");
    let mode = fs::symlink_metadata(&meta_path).expect("meta mode").permissions().mode() & 0o777;
    assert_eq!(mode, 0o600);
    let meta: Value = serde_json::from_str(&fs::read_to_string(&meta_path).expect("meta.json")).expect("json");
    assert_eq!(meta["exit_code"], -9);
    assert_eq!(
        fs::read_to_string(root.join(&cid).join("exit.code")).expect("exit.code").trim(),
        "-9"
    );
}
