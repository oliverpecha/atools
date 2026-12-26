//! Session metadata paths, atomic writes, and tmux session listing.

use std::collections::HashMap;
use std::env;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::{Mutex, OnceLock};
use std::time::Duration;

use serde_json::{json, Value};
use tempfile::NamedTempFile;

use super::family::inject_d61_fields;

use atools_core::duration::format_two_col_duration;

#[derive(Debug)]
pub enum ProcessError {
    Contract(String),
    Ambiguous(String),
}

impl std::fmt::Display for ProcessError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Contract(m) | Self::Ambiguous(m) => write!(f, "{m}"),
        }
    }
}

fn canon_map() -> &'static Mutex<HashMap<String, String>> {
    static M: OnceLock<Mutex<HashMap<String, String>>> = OnceLock::new();
    M.get_or_init(|| Mutex::new(HashMap::new()))
}

pub fn is_legacy_flat_test_mode() -> bool {
    env::var_os("ATOOLS_SESSION_DIR").is_some_and(|v| !v.is_empty())
}

pub fn get_sessions_root() -> PathBuf {
    atools_core::sessions_root::resolve_sessions_root()
}

fn nonempty_env_path(key: &str) -> Option<PathBuf> {
    env::var(key).ok().map(|s| s.trim().to_string()).filter(|s| !s.is_empty()).map(PathBuf::from)
}

pub fn metadata_dir_default() -> PathBuf {
    nonempty_env_path("ATOOLS_SESSION_DIR").unwrap_or_else(get_sessions_root)
}

pub fn log_dir_default() -> PathBuf {
    nonempty_env_path("ATOOLS_LOG_DIR").unwrap_or_else(get_sessions_root)
}

pub fn resolve_metadata_dir() -> PathBuf {
    if is_legacy_flat_test_mode() {
        PathBuf::from(env::var_os("ATOOLS_SESSION_DIR").unwrap_or_default())
    } else {
        get_sessions_root()
    }
}

pub fn resolve_log_dir() -> PathBuf {
    if is_legacy_flat_test_mode() {
        if let Some(p) = env::var_os("ATOOLS_LOG_DIR") {
            if !p.is_empty() {
                return PathBuf::from(p);
            }
        }
        PathBuf::from(env::var_os("ATOOLS_SESSION_DIR").unwrap_or_default())
    } else {
        get_sessions_root()
    }
}

pub fn ensure_sessions_root() -> Result<PathBuf, ProcessError> {
    let root = get_sessions_root();
    fs::create_dir_all(&root).map_err(|e| ProcessError::Contract(e.to_string()))?;
    let _ = fs::set_permissions(&root, fs::Permissions::from_mode(0o700));
    Ok(root)
}

pub fn ensure_environment() {
    if is_legacy_flat_test_mode() {
        let _ = fs::create_dir_all(resolve_log_dir());
        let _ = fs::create_dir_all(resolve_metadata_dir());
    } else {
        let _ = ensure_sessions_root();
    }
    enable_linger();
}

pub fn enable_linger() {
    let user = env::var("USER").unwrap_or_else(|_| "root".into());
    let _ = Command::new("loginctl").args(["enable-linger", &user]).stdout(std::process::Stdio::null()).stderr(std::process::Stdio::null()).status();
}

pub fn atomic_write_text(path: &Path, content: &str, mode: u32) -> Result<(), ProcessError> {
    let parent = path.parent().unwrap_or_else(|| Path::new("."));
    fs::create_dir_all(parent).map_err(|e| ProcessError::Contract(e.to_string()))?;
    let mut tmp = NamedTempFile::new_in(parent).map_err(|e| ProcessError::Contract(e.to_string()))?;
    tmp.as_file().set_permissions(fs::Permissions::from_mode(mode)).map_err(|e| ProcessError::Contract(e.to_string()))?;
    tmp.write_all(content.as_bytes()).map_err(|e| ProcessError::Contract(e.to_string()))?;
    tmp.as_file().sync_all().map_err(|e| ProcessError::Contract(e.to_string()))?;
    tmp.persist(path).map_err(|e| ProcessError::Contract(e.to_string()))?;
    if let Ok(dir) = File::open(parent) {
        let _ = dir.sync_all();
    }
    Ok(())
}

pub fn atomic_write_json(path: &Path, payload: &Value, mode: u32) -> Result<(), ProcessError> {
    let text = serde_json::to_string_pretty(payload).map_err(|e| ProcessError::Contract(e.to_string()))?;
    atomic_write_text(path, &format!("{text}\n"), mode)
}

pub fn random_canonical_id() -> String {
    let mut bytes = [0u8; 16];
    let filled = File::open("/dev/urandom").ok().and_then(|mut f| f.read_exact(&mut bytes).ok()).is_some();
    if !filled {
        let n = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
        bytes = n.to_le_bytes();
    }
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(32);
    for b in bytes {
        out.push(HEX[(b >> 4) as usize] as char);
        out.push(HEX[(b & 0x0f) as usize] as char);
    }
    out
}

fn utc_now_iso() -> String {
    let secs = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    let days = secs / 86400;
    let tod = secs % 86400;
    let (y, m, d) = civil_from_unix_days(days as i64);
    format!("{y:04}-{m:02}-{d:02}T{:02}:{:02}:{:02}Z", tod / 3600, (tod % 3600) / 60, tod % 60)
}

fn civil_from_unix_days(z: i64) -> (i64, u32, u32) {
    let z = z + 719468;
    let era = if z >= 0 { z } else { z - 146096 } / 146097;
    let doe = (z - era * 146097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let y = yoe as i64 + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = if m <= 2 { y + 1 } else { y };
    (y, m as u32, d as u32)
}

pub fn status_from_exit_code(code: i32) -> &'static str {
    match code {
        0 => "completed",
        124 | 137 => "timed_out",
        129 | 130 | 143 => "interrupted",
        _ => "failed",
    }
}

fn remember(name: &str, id: &str) {
    let mut map = canon_map().lock().unwrap_or_else(|e| e.into_inner());
    map.insert(name.to_string(), id.to_string());
}

pub fn canonical_dir_for(session_name: &str, create: bool) -> Option<PathBuf> {
    if is_legacy_flat_test_mode() {
        return None;
    }
    let clean = session_name.trim();
    if clean.is_empty() {
        return None;
    }
    let root = get_sessions_root();
    let mapped = canon_map().lock().unwrap_or_else(|e| e.into_inner()).get(clean).cloned();
    if let Some(id) = mapped {
        let cand = root.join(&id);
        if cand.is_dir() || create {
            if create {
                let _ = fs::create_dir_all(&cand);
            }
            return Some(cand);
        }
        canon_map().lock().unwrap_or_else(|e| e.into_inner()).remove(clean);
    }
    let direct = root.join(clean);
    if direct.is_dir() && direct.join("meta.json").is_file() {
        remember(clean, clean);
        return Some(direct);
    }
    if let Some(found) = find_canonical_session(clean, false) {
        let cid = found.get("id").and_then(|v| v.as_str()).unwrap_or(clean);
        remember(clean, cid);
        return found.get("_canonical_dir").and_then(|v| v.as_str()).map(PathBuf::from);
    }
    if create {
        let cid = if clean.len() == 32 && clean.chars().all(|c| c.is_ascii_hexdigit()) {
            clean.to_string()
        } else {
            random_canonical_id()
        };
        let dir = root.join(&cid);
        let _ = fs::create_dir_all(&dir);
        remember(clean, &cid);
        remember(&cid, &cid);
        return Some(dir);
    }
    None
}

pub fn find_canonical_session(query: &str, allow_latest_for_label: bool) -> Option<Value> {
    let root = get_sessions_root();
    if !root.is_dir() {
        return None;
    }
    let q = query.trim();
    let mut hits = Vec::new();
    let entries = fs::read_dir(&root).ok()?;
    for ent in entries.flatten() {
        let meta_path = ent.path().join("meta.json");
        if !meta_path.is_file() {
            continue;
        }
        let Ok(text) = fs::read_to_string(&meta_path) else { continue };
        let Ok(mut data) = serde_json::from_str::<Value>(&text) else { continue };
        let id = data.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
        let label = data.get("label").and_then(|v| v.as_str()).unwrap_or("");
        let esid = data.get("engine_session_id").or_else(|| data.get("chat_id")).and_then(|v| v.as_str()).unwrap_or("");
        let dir_name = ent.file_name().to_string_lossy().to_string();
        let match_id = id == q || dir_name == q || esid == q || (!q.is_empty() && (id.starts_with(q) || dir_name.starts_with(q) || (!esid.is_empty() && esid.starts_with(q))));
        let match_label = label == q;
        if match_id || match_label {
            if let Some(obj) = data.as_object_mut() {
                obj.insert("_canonical_dir".into(), json!(ent.path().display().to_string()));
                if !obj.contains_key("id") {
                    obj.insert("id".into(), json!(dir_name));
                }
            }
            hits.push(data);
        }
    }
    if hits.is_empty() {
        return None;
    }
    if hits.len() > 1 && !allow_latest_for_label {
        return None;
    }
    hits.into_iter().next()
}

pub fn get_metadata_path(session_name: &str) -> PathBuf {
    if is_legacy_flat_test_mode() {
        return resolve_metadata_dir().join(format!("{session_name}.json"));
    }
    if let Some(dir) = canonical_dir_for(session_name, false) {
        return dir.join("meta.json");
    }
    get_sessions_root().join(session_name).join("meta.json")
}

pub fn get_log_path(session_name: &str) -> PathBuf {
    if is_legacy_flat_test_mode() {
        return super::store_log::resolve_session_log_path(session_name, resolve_log_dir().join(format!("{session_name}.log")));
    }
    if let Some(dir) = canonical_dir_for(session_name, false) {
        return super::store_log::resolve_session_log_path(session_name, dir.join("console.log"));
    }
    let home = env::var_os("HOME").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("."));
    for cand in [
        get_sessions_root().join(session_name).join("console.log"),
        home.join(".atools/logs").join(format!("{session_name}.log")),
        home.join(".cursor/logs").join(format!("{session_name}.log")),
    ] {
        if cand.is_file() {
            return cand;
        }
    }
    super::store_log::resolve_session_log_path(session_name, get_sessions_root().join(session_name).join("console.log"))
}

pub fn get_exit_path(session_name: &str) -> PathBuf {
    if is_legacy_flat_test_mode() {
        return resolve_metadata_dir().join(format!("{session_name}.exit"));
    }
    if let Some(dir) = canonical_dir_for(session_name, false) {
        return dir.join("exit.code");
    }
    for cand in [get_sessions_root().join(session_name).join("exit.code"), get_sessions_root().join(format!("{session_name}.exit"))] {
        if cand.is_file() {
            return cand;
        }
    }
    get_sessions_root().join(session_name).join("exit.code")
}

pub fn read_exit_code(session_name: &str) -> Option<i32> {
    let text = fs::read_to_string(get_exit_path(session_name)).ok()?;
    let text = text.trim();
    if !text.is_empty() && text.chars().all(|c| c.is_ascii_digit()) {
        text.parse().ok()
    } else {
        None
    }
}

pub fn record_exit(session_name: &str, code: i32, overwrite: bool) -> Result<(), ProcessError> {
    if !overwrite && read_exit_code(session_name).is_some() {
        return Ok(());
    }
    let body = format!("{code}\n");
    if is_legacy_flat_test_mode() {
        let path = get_exit_path(session_name);
        atomic_write_text(&path, &body, 0o600)?;
        let tmp = path.with_extension("exit.tmp");
        let _ = fs::remove_file(tmp);
        return Ok(());
    }
    let dir = canonical_dir_for(session_name, true).ok_or_else(|| ProcessError::Contract(format!("Cannot resolve canonical directory to record exit for '{session_name}'")))?;
    let exit_code = dir.join("exit.code");
    atomic_write_text(&exit_code, &body, 0o600)?;
    let legacy = dir.join(format!("{session_name}.exit"));
    if legacy != exit_code {
        atomic_write_text(&legacy, &body, 0o600)?;
    }
    let _ = fs::remove_file(dir.join("exit.code.tmp"));
    let _ = fs::remove_file(legacy.with_extension("exit.tmp"));
    sync_exit_metadata(&dir, code)?;
    Ok(())
}

fn sync_exit_metadata(dir: &Path, code: i32) -> Result<(), ProcessError> {
    let path = dir.join("meta.json");
    if !path.is_file() {
        return Ok(());
    }
    let text = fs::read_to_string(&path).map_err(|e| ProcessError::Contract(e.to_string()))?;
    let mut data: Value = serde_json::from_str(&text).unwrap_or_else(|_| json!({}));
    if let Some(obj) = data.as_object_mut() {
        obj.insert("exit_code".into(), json!(code));
        obj.insert("status".into(), json!(status_from_exit_code(code)));
        obj.insert("updated_at".into(), json!(utc_now_iso()));
    }
    atomic_write_json(&path, &data, 0o600)
}

pub fn wait_pids_gone(pids: &[String], timeout: Duration) -> bool {
    let deadline = std::time::Instant::now() + timeout;
    while std::time::Instant::now() < deadline {
        let mut alive = false;
        for p in pids {
            if let Ok(pid) = p.parse::<i32>() {
                let status = Command::new("kill").args(["-0", &pid.to_string()]).status();
                if status.map(|s| s.success()).unwrap_or(false) {
                    alive = true;
                }
            }
        }
        if !alive {
            return true;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    false
}

pub fn save_session_metadata(session_name: &str, tier: &str, model: &str, engine: &str, extra: Option<&Value>) -> Result<PathBuf, ProcessError> {
    ensure_environment();
    let mut owned_extra = extra.cloned().unwrap_or_else(|| json!({}));
    super::notify_meta::inject_env_notify_metadata(&mut owned_extra);
    let extra = Some(&owned_extra);
    let now = crate::io_util::now_epoch();
    if is_legacy_flat_test_mode() {
        let mut data = json!({
            "session": session_name,
            "label": session_name,
            "tier": tier,
            "model": model,
            "engine": engine,
            "start_time": now,
            "log_file": get_log_path(session_name).display().to_string(),
        });
        if let Some(extra) = extra.and_then(|v| v.as_object()) {
            if let Some(obj) = data.as_object_mut() {
                for (k, v) in extra {
                    if k != "_keep_log" {
                        obj.insert(k.clone(), v.clone());
                    }
                }
                if obj.get("label").and_then(|v| v.as_str()).unwrap_or("").trim().is_empty() {
                    obj.insert("label".into(), json!(session_name));
                }
            }
        }
        inject_d61_fields(&mut data, session_name, model, engine);
        let path = get_metadata_path(session_name);
        atomic_write_json(&path, &data, 0o600)?;
        return Ok(path);
    }
    let dir = canonical_dir_for(session_name, true).ok_or_else(|| ProcessError::Contract("no canonical dir".into()))?;
    let cid = dir.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_else(|| session_name.to_string());
    let iso = utc_now_iso();
    let cwd = extra.and_then(|v| v.get("cwd")).and_then(|v| v.as_str()).unwrap_or("");
    let mut data = json!({
        "schema_version": 1,
        "id": cid,
        "session": session_name,
        "label": session_name,
        "name": session_name,
        "parent_id": Value::Null,
        "engine": engine,
        "engine_session_id": Value::Null,
        "tier": tier,
        "model": model,
        "status": "running",
        "created_at": iso,
        "updated_at": iso,
        "start_time": now,
        "cwd": cwd,
        "exit_code": Value::Null,
        "log_file": dir.join("console.log").display().to_string(),
        "artifacts": {
            "meta_json": dir.join("meta.json").display().to_string(),
            "console_log": dir.join("console.log").display().to_string(),
            "exit_code_file": dir.join("exit.code").display().to_string(),
            "transcript_jsonl": dir.join("transcript.jsonl").display().to_string()
        }
    });
    if let Some(extra) = extra.and_then(|v| v.as_object()) {
        if let Some(obj) = data.as_object_mut() {
            for (k, v) in extra {
                if k != "_keep_log" {
                    obj.insert(k.clone(), v.clone());
                }
            }
        }
    }
    inject_d61_fields(&mut data, session_name, model, engine);
    let path = dir.join("meta.json");
    atomic_write_json(&path, &data, 0o600)?;
    remember(session_name, &cid);
    remember(&cid, &cid);
    Ok(path)
}

pub fn load_session_metadata(session_name: &str) -> Option<Value> {
    if session_name.is_empty() {
        return None;
    }
    let path = get_metadata_path(session_name);
    if path.is_file() {
        return fs::read_to_string(path).ok().and_then(|t| serde_json::from_str(&t).ok());
    }
    let flat = get_sessions_root().join(format!("{session_name}.json"));
    if flat.is_file() {
        return fs::read_to_string(flat).ok().and_then(|t| serde_json::from_str(&t).ok());
    }
    super::store_log::load_foreground_metadata(session_name)
}

pub fn cleanup_session_metadata(session_name: &str) {
    if is_legacy_flat_test_mode() {
        let meta = resolve_metadata_dir();
        for suffix in [".run.sh", ".boot.sh", ".exit.tmp", ".pipe_ready", ".preview"] {
            let path = meta.join(format!("{session_name}{suffix}"));
            let _ = fs::remove_file(path);
        }
        return;
    }
    if let Some(dir) = canonical_dir_for(session_name, false) {
        for name in ["runner.sh", "boot.sh", &format!("{session_name}.run.sh"), &format!("{session_name}.boot.sh"), "exit.code.tmp", ".pipe_ready", "preview.txt", "preview.txt.printing"] {
            let _ = fs::remove_file(dir.join(name));
        }
    }
}

fn ingest_tmux_list(sessions: &mut HashMap<String, f64>, stdout: &[u8], now: f64) {
    for line in String::from_utf8_lossy(stdout).lines() {
        let line = line.trim();
        if line.is_empty() {
            continue;
        }
        let (name, created) = line.split_once('|').unwrap_or((line, ""));
        let ts = created.parse::<f64>().unwrap_or(now);
        sessions.insert(name.to_string(), ts);
    }
}

pub fn list_active_tmux_sessions() -> HashMap<String, f64> {
    let mut sessions = HashMap::new();
    let now = crate::io_util::now_epoch();
    if let Ok(out) = Command::new("tmux").args(["list-sessions", "-F", "#{session_name}|#{session_created}"]).output() {
        if out.status.success() {
            ingest_tmux_list(&mut sessions, &out.stdout, now);
        }
    }
    for sock in super::foreground::extra_tmux_sockets() {
        if let Ok(out) = Command::new("tmux").args(["-S", &sock.display().to_string(), "list-sessions", "-F", "#{session_name}|#{session_created}"]).output() {
            if out.status.success() {
                ingest_tmux_list(&mut sessions, &out.stdout, now);
            }
        }
    }
    sessions
}

pub fn format_duration(seconds: f64) -> String {
    format_two_col_duration(seconds)
}

pub fn touch_empty(path: &Path) -> Result<(), ProcessError> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|e| ProcessError::Contract(e.to_string()))?;
    }
    OpenOptions::new().create(true).write(true).truncate(false).open(path).map_err(|e| ProcessError::Contract(e.to_string()))?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_lock::env_guard;

    #[test]
    fn legacy_metadata_roundtrip_and_exit() {
        let _g = env_guard();
        let dir = std::env::temp_dir().join(format!("proc-meta-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        env::set_var("ATOOLS_SESSION_DIR", &dir);
        env::set_var("ATOOLS_LOG_DIR", &dir);
        let extra = json!({"prompt": "hello", "cwd": "/tmp"});
        let path = save_session_metadata("job-1", "cheap", "auto", "cursor", Some(&extra)).unwrap();
        assert!(path.is_file());
        let loaded = load_session_metadata("job-1").unwrap();
        assert_eq!(loaded["prompt"], "hello");
        assert_eq!(loaded["tier"], "cheap");
        record_exit("job-1", 7, false).unwrap();
        assert_eq!(read_exit_code("job-1"), Some(7));
        record_exit("job-1", 9, false).unwrap();
        assert_eq!(read_exit_code("job-1"), Some(7));
        record_exit("job-1", 9, true).unwrap();
        assert_eq!(read_exit_code("job-1"), Some(9));
        let mode = fs::metadata(&path).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, 0o600);
        cleanup_session_metadata("job-1");
        env::remove_var("ATOOLS_SESSION_DIR");
        env::remove_var("ATOOLS_LOG_DIR");
        let _ = fs::remove_dir_all(&dir);
    }
}
