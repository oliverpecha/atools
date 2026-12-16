use std::collections::{HashMap, HashSet};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

use serde_json::Value;

use crate::jsonutil::{py_falsy, py_str};
use crate::sha256::sha256_hex16;

use super::session_meta_dir;

struct OutboxCacheEntry {
    exists: bool,
    mtime_ns: u128,
    len: u64,
    ids: HashSet<String>,
}

fn cache() -> &'static Mutex<HashMap<PathBuf, OutboxCacheEntry>> {
    static CACHE: std::sync::OnceLock<Mutex<HashMap<PathBuf, OutboxCacheEntry>>> = std::sync::OnceLock::new();
    CACHE.get_or_init(|| Mutex::new(HashMap::new()))
}

fn file_stamp(path: &Path) -> (bool, u128, u64) {
    match std::fs::metadata(path) {
        Ok(meta) => {
            let ns = meta
                .modified()
                .ok()
                .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                .map(|d| d.as_nanos())
                .unwrap_or(0);
            (true, ns, meta.len())
        }
        Err(_) => (false, 0, 0),
    }
}

pub fn clear_outbox_cache() {
    cache().lock().unwrap_or_else(|e| e.into_inner()).clear();
}

pub fn outbox_path(session_name: &str, meta_dir: Option<&Path>) -> PathBuf {
    let dir = meta_dir.map(Path::to_path_buf).unwrap_or_else(session_meta_dir);
    dir.join(format!("{session_name}.outbox"))
}

pub fn bubble_fingerprint(text: &str) -> String {
    sha256_hex16(text.as_bytes())
}

fn load_ids(path: &Path) -> HashSet<String> {
    let stamp = file_stamp(path);
    let mut guard = cache().lock().unwrap_or_else(|e| e.into_inner());
    if let Some(entry) = guard.get(path) {
        if entry.exists == stamp.0 && entry.mtime_ns == stamp.1 && entry.len == stamp.2 {
            return entry.ids.clone();
        }
    }
    let mut ids = HashSet::new();
    if stamp.0 {
        if let Ok(text) = std::fs::read_to_string(path) {
            for line in text.split('\n') {
                let item = line.trim();
                if !item.is_empty() {
                    ids.insert(item.to_string());
                }
            }
        }
    }
    guard.insert(
        path.to_path_buf(),
        OutboxCacheEntry { exists: stamp.0, mtime_ns: stamp.1, len: stamp.2, ids: ids.clone() },
    );
    ids
}

pub fn outbox_has(session: &str, event_id: &str, meta_dir: Option<&Path>) -> bool {
    if session.is_empty() || event_id.is_empty() {
        return false;
    }
    let path = outbox_path(session, meta_dir);
    let ids = load_ids(&path);
    if ids.contains(event_id) {
        return true;
    }
    let parts: Vec<&str> = event_id.split(':').collect();
    if parts.len() >= 4 && matches!(parts[0], "ready" | "pretool" | "draft" | "milestone") {
        let ev_sha = parts[1];
        let suffix = format!(":{}", parts[2..].join(":"));
        let prefix = format!("{}:", parts[0]);
        for existing in &ids {
            if existing.starts_with(&prefix) && existing.ends_with(&suffix) {
                let ex_parts: Vec<&str> = existing.split(':').collect();
                let ex_sha = if ex_parts.len() >= 4 { ex_parts[1] } else { "" };
                if matches!(ev_sha, "" | "-" | "None") || matches!(ex_sha, "" | "-" | "None") {
                    return true;
                }
            }
        }
    }
    false
}

pub fn outbox_record(session: &str, event_id: &str, meta_dir: Option<&Path>) {
    if session.is_empty() || event_id.is_empty() {
        return;
    }
    if outbox_has(session, event_id, meta_dir) {
        return;
    }
    let path = outbox_path(session, meta_dir);
    let wrote = (|| -> std::io::Result<()> {
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent)?;
        }
        let mut fp = std::fs::OpenOptions::new().create(true).append(true).open(&path)?;
        writeln!(fp, "{event_id}")?;
        Ok(())
    })();
    if wrote.is_ok() {
        let stamp = file_stamp(&path);
        let mut guard = cache().lock().unwrap_or_else(|e| e.into_inner());
        let entry = guard.entry(path).or_insert_with(|| OutboxCacheEntry {
            exists: stamp.0,
            mtime_ns: stamp.1,
            len: stamp.2,
            ids: HashSet::new(),
        });
        entry.exists = stamp.0;
        entry.mtime_ns = stamp.1;
        entry.len = stamp.2;
        entry.ids.insert(event_id.to_string());
    }
}

pub fn ready_outbox_id(telemetry: &Value) -> String {
    let tel = telemetry.as_object();
    let sha = tel
        .and_then(|m| m.get("sha"))
        .map(|v| if py_falsy(v) { String::new() } else { py_str(v) })
        .unwrap_or_default();
    let user_turns = tel
        .and_then(|m| m.get("user_turns"))
        .filter(|v| !py_falsy(v))
        .map(py_str)
        .unwrap_or_else(|| "0".to_string());
    let final_text = if let Some(bubbles) = tel.and_then(|m| m.get("turn_bubbles")).and_then(|v| v.as_array()) {
        if bubbles.is_empty() {
            tel.and_then(|m| m.get("last_msg"))
                .filter(|v| !py_falsy(v))
                .map(py_str)
                .unwrap_or_default()
        } else {
            let last = bubbles.last().cloned().unwrap_or(Value::Null);
            if py_falsy(&last) {
                String::new()
            } else {
                py_str(&last)
            }
        }
    } else {
        tel.and_then(|m| m.get("last_msg"))
            .filter(|v| !py_falsy(v))
            .map(py_str)
            .unwrap_or_default()
    };
    let fp = bubble_fingerprint(final_text.trim());
    format!("ready:{sha}:{user_turns}:{fp}")
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn dedup_and_fuzzy_sha() {
        let dir = tempfile::tempdir().expect("temp");
        clear_outbox_cache();
        let meta = dir.path();
        assert!(!outbox_has("s", "ready:abc:1:ff", Some(meta)));
        outbox_record("s", "ready:-:1:ff", Some(meta));
        assert!(outbox_has("s", "ready:dead:1:ff", Some(meta)));
        assert!(!outbox_has("s", "ready:dead:2:ff", Some(meta)));
        let id = ready_outbox_id(&json!({"sha": "abc", "user_turns": 2, "last_msg": "hi"}));
        assert!(id.starts_with("ready:abc:2:"));
        assert_eq!(id.split(':').nth(3).unwrap().len(), 16);
    }
}
