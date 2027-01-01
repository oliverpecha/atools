//! Discover, inspect, tail, and control acp-exec Run spools under the 3-root state dir.

use std::fmt;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::time::Duration;

use acp_exec::manifest::{verify_manifest, ManifestError, RunManifest};
use acp_exec::sock::check_run_id;
use acp_exec::{CtlClient, CtlError, RunPhase, RunReader};
use atools_core::sessions_root::{resolve_state_dir, state_subdir};
use serde_json::Value;

use crate::live_window::strip_tui_footer_chrome;

const CTL_RETRY: Duration = Duration::from_secs(3);

#[derive(Debug)]
pub enum AcpRunError {
    Io(io::Error),
    Contract(String),
    Manifest(String),
    Ctl(String),
}

impl fmt::Display for AcpRunError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Io(e) => write!(f, "{e}"),
            Self::Contract(m) | Self::Manifest(m) | Self::Ctl(m) => f.write_str(m),
        }
    }
}

impl std::error::Error for AcpRunError {}

impl From<io::Error> for AcpRunError {
    fn from(value: io::Error) -> Self {
        Self::Io(value)
    }
}

impl From<ManifestError> for AcpRunError {
    fn from(value: ManifestError) -> Self {
        Self::Manifest(value.to_string())
    }
}

impl From<CtlError> for AcpRunError {
    fn from(value: CtlError) -> Self {
        Self::Ctl(value.to_string())
    }
}

/// Terminal and live states for an acp-exec Run spool.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AcpRunState {
    Running,
    Completed,
    Failed,
    Cancelled,
}

impl AcpRunState {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Running => "Running",
            Self::Completed => "Completed",
            Self::Failed => "Failed",
            Self::Cancelled => "Cancelled",
        }
    }
}

/// Parent Session / Task / Artifact identifiers joined onto a Run.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct RunParents {
    pub session_id: Option<String>,
    pub task_id: Option<String>,
    pub artifact_id: Option<String>,
}

/// One discovered Run with listing, integrity, and parent-join fields.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AcpRunRecord {
    pub run_id: String,
    pub dir: PathBuf,
    pub state: AcpRunState,
    pub exit_code: Option<i32>,
    pub total_seq: u64,
    pub manifest_ok: Option<bool>,
    pub parents: RunParents,
}

/// `ATOOLS_STATE_DIR/runs`.
pub fn runs_root() -> PathBuf {
    state_subdir("runs")
}

pub fn is_run_id(id: &str) -> bool {
    check_run_id(id).is_ok()
}

fn contract(msg: impl Into<String>) -> AcpRunError {
    AcpRunError::Contract(msg.into())
}

fn reject_symlink(path: &Path, kind: &str) -> Result<(), AcpRunError> {
    let meta = fs::symlink_metadata(path).map_err(|e| {
        if e.kind() == io::ErrorKind::NotFound {
            contract(format!("{kind} missing: {}", path.display()))
        } else {
            AcpRunError::Io(e)
        }
    })?;
    if meta.file_type().is_symlink() {
        return Err(contract(format!("{kind} symlink rejected: {}", path.display())));
    }
    Ok(())
}

/// Resolve `runs/r_<16hex>/`, rejecting traversal, bad ids, and symlink dirs.
pub fn resolve_run_dir(run_id: &str) -> Result<PathBuf, AcpRunError> {
    if !is_run_id(run_id) {
        return Err(contract(format!("run id must match r_<16 lowercase hex>: {run_id}")));
    }
    let root = runs_root();
    if root.exists() {
        reject_symlink(&root, "runs root")?;
    }
    let dir = root.join(run_id);
    reject_symlink(&dir, "run dir")?;
    if !dir.is_dir() {
        return Err(contract(format!("run dir missing: {}", dir.display())));
    }
    Ok(dir)
}

fn read_json(path: &Path) -> Option<Value> {
    let text = fs::read_to_string(path).ok()?;
    serde_json::from_str(&text).ok()
}

fn opt_str(value: &Value, keys: &[&str]) -> Option<String> {
    for key in keys {
        if let Some(s) = value.get(*key).and_then(Value::as_str) {
            let t = s.trim();
            if !t.is_empty() {
                return Some(t.to_string());
            }
        }
    }
    None
}

fn fill_parents(parents: &mut RunParents, value: &Value) {
    if parents.session_id.is_none() {
        parents.session_id = opt_str(value, &["session_id", "session", "canonical_id"]);
    }
    if parents.task_id.is_none() {
        parents.task_id = opt_str(value, &["task_id", "task"]);
    }
    if parents.artifact_id.is_none() {
        parents.artifact_id = opt_str(value, &["artifact_id", "artifact"]);
    }
}

fn session_id_from_events(run_dir: &Path) -> Option<String> {
    let text = fs::read_to_string(run_dir.join("events.jsonl")).ok()?;
    for line in text.lines() {
        let Ok(rec) = serde_json::from_str::<Value>(line) else {
            continue;
        };
        let payload = rec.get("payload").unwrap_or(&rec);
        if let Some(sid) = payload
            .pointer("/result/sessionId")
            .or_else(|| payload.pointer("/params/sessionId"))
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
        {
            return Some(sid.to_string());
        }
    }
    None
}

fn scan_owner(dir: &Path, run_id: &str) -> Option<(String, Value)> {
    let rd = fs::read_dir(dir).ok()?;
    for ent in rd.flatten() {
        let path = ent.path();
        let name = ent.file_name().to_string_lossy().into_owned();
        let meta = if path.is_dir() {
            read_json(&path.join("meta.json")).or_else(|| read_json(&path.join("state.json")))
        } else if path.extension().and_then(|s| s.to_str()) == Some("json") {
            read_json(&path)
        } else {
            None
        };
        let Some(value) = meta else {
            continue;
        };
        if opt_str(&value, &["run_id", "rid"]).as_deref() == Some(run_id) {
            let id = opt_str(&value, &["id", "session", "task_id", "artifact_id"]).unwrap_or(name);
            return Some((id, value));
        }
    }
    None
}

fn enrich_from_parent_dirs(parents: &mut RunParents) {
    let state = resolve_state_dir();
    if let Some(sid) = parents.session_id.clone() {
        if let Some(meta) = read_json(&state.join("sessions").join(&sid).join("meta.json")) {
            fill_parents(parents, &meta);
        }
    }
    if let Some(tid) = parents.task_id.clone() {
        let tdir = state.join("tasks").join(&tid);
        if let Some(meta) = read_json(&tdir.join("meta.json")).or_else(|| read_json(&tdir.join("state.json")))
        {
            fill_parents(parents, &meta);
        }
    }
    if let Some(aid) = parents.artifact_id.clone() {
        let adir = state.join("artifacts").join(&aid);
        if let Some(meta) = read_json(&adir.join("meta.json")).or_else(|| read_json(&adir.join("state.json")))
        {
            fill_parents(parents, &meta);
        }
    }
}

/// Join a Run to parent Session / Task / Artifact records in the 3-root layout.
pub fn join_run_parents(run_dir: &Path, run_id: &str) -> RunParents {
    let mut parents = RunParents::default();
    for name in ["meta.json", "run.json"] {
        if let Some(value) = read_json(&run_dir.join(name)) {
            fill_parents(&mut parents, &value);
        }
    }
    if parents.session_id.is_none() {
        parents.session_id = session_id_from_events(run_dir);
    }
    let state = resolve_state_dir();
    if parents.session_id.is_none() {
        if let Some((id, value)) = scan_owner(&state.join("sessions"), run_id) {
            parents.session_id = Some(id);
            fill_parents(&mut parents, &value);
        }
    }
    if parents.task_id.is_none() {
        if let Some((id, value)) = scan_owner(&state.join("tasks"), run_id) {
            parents.task_id = Some(id);
            fill_parents(&mut parents, &value);
        }
    }
    if parents.artifact_id.is_none() {
        if let Some((id, value)) = scan_owner(&state.join("artifacts"), run_id) {
            parents.artifact_id = Some(id);
            fill_parents(&mut parents, &value);
        }
    }
    enrich_from_parent_dirs(&mut parents);
    parents
}

fn events_mention_cancel(run_dir: &Path) -> bool {
    let Ok(text) = fs::read_to_string(run_dir.join("events.jsonl")) else {
        return false;
    };
    text.contains("session/cancel") || text.contains("\"kind\":\"cancel\"") || text.contains("\"kind\": \"cancel\"")
}

fn meta_cancelled(run_dir: &Path) -> bool {
    if run_dir.join("cancelled").is_file() {
        return true;
    }
    for name in ["meta.json", "run.json"] {
        if let Some(value) = read_json(&run_dir.join(name)) {
            if value.get("cancelled").and_then(Value::as_bool) == Some(true) {
                return true;
            }
            if opt_str(&value, &["status", "state"])
                .map(|s| s.eq_ignore_ascii_case("cancelled") || s.eq_ignore_ascii_case("canceled"))
                .unwrap_or(false)
            {
                return true;
            }
        }
    }
    false
}

fn classify_state(run_dir: &Path, phase: RunPhase, exit_code: Option<i32>) -> AcpRunState {
    if phase == RunPhase::Running && exit_code.is_none() {
        return AcpRunState::Running;
    }
    if meta_cancelled(run_dir) || events_mention_cancel(run_dir) || matches!(exit_code, Some(130 | 143)) {
        return AcpRunState::Cancelled;
    }
    match exit_code {
        Some(0) => AcpRunState::Completed,
        Some(_) => AcpRunState::Failed,
        None => AcpRunState::Running,
    }
}

fn inspect_dir(run_id: &str, dir: &Path) -> Result<AcpRunRecord, AcpRunError> {
    let mut reader = RunReader::open(dir)?;
    let status = reader.status()?;
    let state = classify_state(dir, status.phase, status.exit_code);
    Ok(AcpRunRecord {
        run_id: if status.run_id.is_empty() {
            run_id.to_string()
        } else {
            status.run_id
        },
        dir: dir.to_path_buf(),
        state,
        exit_code: status.exit_code,
        total_seq: status.total_seq,
        manifest_ok: status.manifest_ok,
        parents: join_run_parents(dir, run_id),
    })
}

/// Inspect one Run spool by id.
pub fn inspect_acp_run(run_id: &str) -> Result<AcpRunRecord, AcpRunError> {
    let dir = resolve_run_dir(run_id)?;
    inspect_dir(run_id, &dir)
}

/// Discover `r_<16hex>` Run directories under `ATOOLS_STATE_DIR/runs`.
pub fn list_acp_runs() -> Result<Vec<AcpRunRecord>, AcpRunError> {
    let root = runs_root();
    if !root.exists() {
        return Ok(Vec::new());
    }
    reject_symlink(&root, "runs root")?;
    let mut out = Vec::new();
    for ent in fs::read_dir(&root)? {
        let ent = ent?;
        let name = ent.file_name();
        let Some(run_id) = name.to_str() else {
            continue;
        };
        if !is_run_id(run_id) {
            continue;
        }
        let path = ent.path();
        let Ok(meta) = fs::symlink_metadata(&path) else {
            continue;
        };
        if meta.file_type().is_symlink() || !meta.is_dir() {
            continue;
        }
        if let Ok(rec) = inspect_dir(run_id, &path) {
            out.push(rec);
        }
    }
    out.sort_by(|a, b| a.run_id.cmp(&b.run_id));
    Ok(out)
}

/// Verify `manifest.json` SHA-256, byte length, seq count, and `exit.code`.
pub fn verify_acp_run(run_id: &str) -> Result<RunManifest, AcpRunError> {
    let dir = resolve_run_dir(run_id)?;
    Ok(verify_manifest(&dir)?)
}

/// Chrome-stripped live transcript tail rendered from `events.jsonl` (no tmux capture).
pub fn live_acp_tail(run_id: &str, max_lines: usize) -> Result<String, AcpRunError> {
    let dir = resolve_run_dir(run_id)?;
    let mut reader = RunReader::open(&dir)?;
    let window = reader.live_window(max_lines.max(1))?;
    Ok(strip_tui_footer_chrome(&window))
}

fn connect_ctl(run_id: &str) -> Result<CtlClient, AcpRunError> {
    let dir = resolve_run_dir(run_id)?;
    Ok(CtlClient::connect_retry(&dir, CTL_RETRY)?)
}

/// Ping a live Run over `ctl.sock`.
pub fn ping_acp_run(run_id: &str) -> Result<Value, AcpRunError> {
    let mut ctl = connect_ctl(run_id)?;
    Ok(ctl.ping()?)
}

/// Steer a live Run with additional prompt text.
pub fn steer_acp_run(run_id: &str, text: &str) -> Result<Value, AcpRunError> {
    let mut ctl = connect_ctl(run_id)?;
    Ok(ctl.send_steer(text)?)
}

/// Cancel a live Run and record a cancelled marker for later listing.
pub fn cancel_acp_run(run_id: &str) -> Result<Value, AcpRunError> {
    let dir = resolve_run_dir(run_id)?;
    let mut ctl = CtlClient::connect_retry(&dir, CTL_RETRY)?;
    let resp = ctl.cancel()?;
    let _ = fs::write(dir.join("cancelled"), b"1\n");
    Ok(resp)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn run_id_accepts_compact_hex() {
        assert!(is_run_id("r_0123456789abcdef"));
        assert!(!is_run_id("r_0123456789abcde"));
        assert!(!is_run_id("run1"));
    }
}
