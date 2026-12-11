//! Forum topic registry, TTL, settings, and `*.tg_topic` files.

use std::path::{Path, PathBuf};

use serde_json::{Map, Value};

use super::common::json_f64;
use super::jsonfmt::dumps_indent;
use super::timefmt::now_epoch;
use crate::jsonutil::{py_falsy, py_float, py_int, read_json_value};
use crate::state::session_meta_dir;
use crate::timeouts::{load_fleet_timeouts, DEFAULT_TIMEOUTS};

pub fn topic_path(session_name: &str, meta: &Path) -> PathBuf {
    meta.join(format!("{session_name}.tg_topic"))
}

pub fn topics_registry_path(meta: &Path) -> PathBuf {
    meta.join("arouter-fleet.topics.json")
}

fn registry_lock_path(meta: &Path) -> PathBuf {
    topics_registry_path(meta).with_extension("json.lock")
}

pub fn topic_ttl_seconds(cfg: Option<&Value>) -> f64 {
    let hours = load_fleet_timeouts(cfg, false)
        .map(|t| t.topic_ttl_hours)
        .unwrap_or(DEFAULT_TIMEOUTS.topic_ttl_hours);
    if hours <= 0.0 {
        0.0
    } else {
        hours * 3600.0
    }
}

pub fn load_topics_registry(meta: &Path) -> Map<String, Value> {
    let path = topics_registry_path(meta);
    if let Some(Value::Object(mut data)) = read_json_value(&path) {
        if !data.get("topics").is_some_and(|v| v.is_object()) {
            data.insert("topics".into(), Value::Object(Map::new()));
        }
        return data;
    }
    let mut data = Map::new();
    data.insert("topics".into(), Value::Object(Map::new()));
    data
}

fn save_topics_registry_unlocked(data: &Map<String, Value>, meta: &Path) {
    let path = topics_registry_path(meta);
    let mut payload = data.clone();
    if !payload.get("topics").is_some_and(|v| v.is_object()) {
        payload.insert("topics".into(), Value::Object(Map::new()));
    }
    let text = format!("{}\n", dumps_indent(&Value::Object(payload), 2, true));
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let tmp = path.with_extension(format!("json.{}.{}.tmp", std::process::id(), now_epoch() as u128));
    if std::fs::write(&tmp, text).is_ok() {
        let _ = std::fs::rename(&tmp, &path);
    }
}

fn with_registry_lock<T>(meta: &Path, f: impl FnOnce() -> T) -> Option<T> {
    let lock_path = registry_lock_path(meta);
    if let Some(parent) = lock_path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let file = std::fs::OpenOptions::new()
        .create(true)
        .write(true)
        .truncate(true)
        .open(&lock_path)
        .ok()?;
    file.lock().ok()?;
    let out = f();
    let _ = file.unlock();
    Some(out)
}

pub fn save_topics_registry(data: &Map<String, Value>, meta: &Path) {
    let _ = with_registry_lock(meta, || save_topics_registry_unlocked(data, meta));
}

pub fn get_topic_record(session_name: &str, meta: &Path) -> Option<Map<String, Value>> {
    if session_name.is_empty() {
        return None;
    }
    let data = load_topics_registry(meta);
    let topics = data.get("topics")?.as_object()?;
    topics.get(session_name)?.as_object().cloned()
}

pub fn upsert_topic_record(session_name: &str, fields: &Map<String, Value>, meta: &Path) -> Map<String, Value> {
    if session_name.is_empty() {
        return Map::new();
    }
    let build = || {
        let mut data = load_topics_registry(meta);
        if !data.get("topics").is_some_and(|v| v.is_object()) {
            data.insert("topics".into(), Value::Object(Map::new()));
        }
        let rec = {
            let Some(topics) = data.get_mut("topics").and_then(Value::as_object_mut) else {
                return Map::new();
            };
            let now = now_epoch();
            let mut rec = match topics.get(session_name).and_then(|v| v.as_object()).cloned() {
                Some(existing) => existing,
                None => {
                    let mut rec = Map::new();
                    rec.insert("session".into(), Value::String(session_name.to_string()));
                    rec.insert("thread_id".into(), Value::from(0));
                    rec.insert("sha".into(), Value::String(String::new()));
                    rec.insert("full_id".into(), Value::String(String::new()));
                    rec.insert("state".into(), Value::String("working".into()));
                    rec.insert("exit_code".into(), Value::Null);
                    rec.insert("keep".into(), Value::Bool(false));
                    rec.insert("created_at".into(), json_f64(now));
                    rec.insert("last_active_at".into(), json_f64(now));
                    rec.insert("closed_at".into(), Value::Null);
                    rec
                }
            };
            for (k, v) in fields {
                rec.insert(k.clone(), v.clone());
            }
            rec.insert("session".into(), Value::String(session_name.to_string()));
            topics.insert(session_name.to_string(), Value::Object(rec.clone()));
            rec
        };
        save_topics_registry_unlocked(&data, meta);
        rec
    };
    with_registry_lock(meta, build).unwrap_or_default()
}

pub fn get_fleet_setting(key: &str, default: Value, meta: &Path) -> Value {
    if key.is_empty() {
        return default;
    }
    let data = load_topics_registry(meta);
    if let Some(settings) = data.get("settings").and_then(|v| v.as_object()) {
        if let Some(v) = settings.get(key) {
            return v.clone();
        }
    }
    default
}

pub fn set_fleet_setting(key: &str, value: Value, meta: &Path) -> Value {
    if key.is_empty() {
        return value;
    }
    let apply = || {
        let mut data = load_topics_registry(meta);
        let settings = data.entry("settings").or_insert_with(|| Value::Object(Map::new()));
        if !settings.is_object() {
            *settings = Value::Object(Map::new());
        }
        if let Some(settings) = settings.as_object_mut() {
            if value.is_null() {
                settings.remove(key);
            } else {
                settings.insert(key.to_string(), value.clone());
            }
        }
        save_topics_registry_unlocked(&data, meta);
    };
    let _ = with_registry_lock(meta, apply);
    value
}

pub fn get_topic_forward_thinking(session_name: &str, meta: &Path) -> Option<bool> {
    let rec = get_topic_record(session_name, meta)?;
    rec.get("forward_thinking").and_then(|v| v.as_bool())
}

pub fn set_topic_forward_thinking(session_name: &str, value: Option<bool>, meta: &Path) -> Option<bool> {
    if session_name.is_empty() {
        return None;
    }
    let mut fields = Map::new();
    fields.insert(
        "forward_thinking".into(),
        match value {
            Some(v) => Value::Bool(v),
            None => Value::Null,
        },
    );
    upsert_topic_record(session_name, &fields, meta);
    value
}

pub fn clamp_stale_topic_timestamps(session_name: &str, rec: Option<Map<String, Value>>, meta: &Path) -> Map<String, Value> {
    let rec = match rec {
        Some(r) => Some(r),
        None => get_topic_record(session_name, meta),
    };
    let Some(mut rec) = rec else {
        return Map::new();
    };
    if session_name.is_empty() {
        return rec;
    }
    let mut activity = crate::state::session_last_activity_ts(session_name, Some(meta), None, true);
    let reopened_at = rec.get("reopened_at").and_then(py_float).unwrap_or(0.0);
    if reopened_at > activity {
        activity = reopened_at;
    }
    if activity <= 0.0 {
        return rec;
    }
    let mut fields = Map::new();
    for key in ["last_active_at", "closed_at"] {
        let Some(raw) = rec.get(key) else { continue };
        if raw.is_null() || (raw.as_str().is_some_and(|s| s.is_empty())) {
            continue;
        }
        let Some(val) = py_float(raw) else { continue };
        if val > activity + 60.0 {
            fields.insert(key.into(), json_f64(activity));
            rec.insert(key.into(), json_f64(activity));
        }
    }
    if !fields.is_empty() {
        upsert_topic_record(session_name, &fields, meta);
    }
    rec
}

pub fn sync_tg_topic_file(session_name: &str, thread_id: i64, meta: &Path) {
    if session_name.is_empty() || thread_id == 0 {
        return;
    }
    let path = topic_path(session_name, meta);
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let _ = std::fs::write(path, format!("{thread_id}\n"));
}

pub fn ensure_topic_registry(session_name: &str, thread_id: i64, extra: &Map<String, Value>, meta: &Path) {
    if session_name.is_empty() || thread_id == 0 {
        return;
    }
    let rec = get_topic_record(session_name, meta);
    let mut fields = Map::new();
    fields.insert("thread_id".into(), Value::from(thread_id));
    if rec.is_none() {
        let state = extra.get("state").cloned().unwrap_or_else(|| Value::String("working".into()));
        let state = if py_falsy(&state) {
            Value::String("working".into())
        } else {
            state
        };
        fields.insert("state".into(), state);
        let now = json_f64(now_epoch());
        fields.insert("created_at".into(), now.clone());
        fields.insert("last_active_at".into(), now);
    } else if let Some(rec) = &rec {
        let existing = rec.get("thread_id").and_then(py_int).unwrap_or(0);
        if existing != thread_id {
            fields.insert("thread_id".into(), Value::from(thread_id));
        }
    }
    for (k, v) in extra {
        fields.insert(k.clone(), v.clone());
    }
    upsert_topic_record(session_name, &fields, meta);
}

pub fn dedicated_topic_id(session_name: &str, meta: &Path) -> Option<i64> {
    if session_name.is_empty() {
        return None;
    }
    let path = topic_path(session_name, meta);
    if path.is_file() {
        let val = std::fs::read_to_string(&path)
            .ok()
            .and_then(|t| t.trim().parse::<i64>().ok())
            .unwrap_or(0);
        if val > 0 {
            ensure_topic_registry(session_name, val, &Map::new(), meta);
            return Some(val);
        }
    }
    let rec = get_topic_record(session_name, meta)?;
    if rec.get("state").and_then(|v| v.as_str()) == Some("purged") {
        return None;
    }
    let val = rec.get("thread_id").and_then(py_int).unwrap_or(0);
    if val > 0 {
        sync_tg_topic_file(session_name, val, meta);
        return Some(val);
    }
    None
}

pub fn is_dedicated_topic(session_name: &str, thread_id: Option<&Value>, meta: &Path) -> bool {
    let Some(thread_id) = thread_id else {
        return false;
    };
    if thread_id.is_null() || thread_id.as_str().is_some_and(|s| s.is_empty()) {
        return false;
    }
    let Some(stored) = dedicated_topic_id(session_name, meta) else {
        return false;
    };
    py_int(thread_id).is_some_and(|v| v == stored)
}

pub fn aliases_for_thread(thread_id: i64, meta: &Path) -> Vec<String> {
    if thread_id <= 0 {
        return Vec::new();
    }
    let mut names = Vec::new();
    if meta.is_dir() {
        if let Ok(rd) = std::fs::read_dir(meta) {
            for ent in rd.flatten() {
                let name = ent.file_name();
                let Some(name) = name.to_str() else { continue };
                let Some(stem) = name.strip_suffix(".tg_topic") else { continue };
                if let Ok(text) = std::fs::read_to_string(ent.path()) {
                    if text.trim().parse::<i64>().ok() == Some(thread_id) {
                        names.push(stem.to_string());
                    }
                }
            }
        }
    }
    let data = load_topics_registry(meta);
    if let Some(topics) = data.get("topics").and_then(|v| v.as_object()) {
        for (name, rec) in topics {
            let Some(rec) = rec.as_object() else { continue };
            if rec.get("thread_id").and_then(py_int) == Some(thread_id) {
                let sess = rec.get("session").and_then(|v| v.as_str()).unwrap_or(name);
                names.push(sess.to_string());
            }
        }
    }
    let mut seen = std::collections::HashSet::new();
    names.retain(|n| !n.is_empty() && seen.insert(n.clone()));
    names
}

pub fn meta_dir() -> PathBuf {
    session_meta_dir()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn upsert_recovers_malformed_topics_json() {
        for raw in ["[]\n", "{\"topics\": null}\n"] {
            let dir = tempfile::tempdir().expect("temp");
            let path = topics_registry_path(dir.path());
            std::fs::write(&path, raw).expect("write topics");
            let mut fields = Map::new();
            fields.insert("thread_id".into(), json!(7));
            let rec = upsert_topic_record("sess", &fields, dir.path());
            assert_eq!(rec.get("session").and_then(|v| v.as_str()), Some("sess"));
            assert_eq!(rec.get("thread_id").and_then(|v| v.as_i64()), Some(7));
            let loaded = load_topics_registry(dir.path());
            let topics = loaded.get("topics").and_then(|v| v.as_object()).expect("topics object");
            assert!(topics.get("sess").is_some_and(|v| v.is_object()));
            let saved = std::fs::read_to_string(&path).expect("saved");
            let parsed: Value = serde_json::from_str(&saved).expect("json");
            assert!(parsed.get("topics").is_some_and(|v| v.is_object()));
        }
    }
}
