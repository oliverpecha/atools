//! Shared per-session watcher maps. Callers must not re-enter the lock.

use std::collections::HashMap;
use std::sync::{Mutex, MutexGuard, OnceLock};

use serde_json::{Map, Value};

use crate::jsonutil::{py_float, py_int, py_str_or_empty};

fn state() -> &'static Mutex<HashMap<String, Map<String, Value>>> {
    static STATE: OnceLock<Mutex<HashMap<String, Map<String, Value>>>> = OnceLock::new();
    STATE.get_or_init(|| Mutex::new(HashMap::new()))
}

pub type WatchMap = HashMap<String, Map<String, Value>>;
pub type WatchGuard = MutexGuard<'static, WatchMap>;

pub fn lock_watch() -> WatchGuard {
    state().lock().unwrap_or_else(|e| e.into_inner())
}

pub fn lock_watch_try() -> Option<WatchGuard> {
    state().try_lock().ok()
}

pub fn gstr(map: &Map<String, Value>, key: &str) -> String {
    py_str_or_empty(map.get(key))
}

pub fn gint(map: &Map<String, Value>, key: &str) -> i64 {
    map.get(key).and_then(py_int).unwrap_or(0)
}

pub fn gfloat(map: &Map<String, Value>, key: &str) -> f64 {
    map.get(key).and_then(py_float).unwrap_or(0.0)
}

pub fn gbool(map: &Map<String, Value>, key: &str) -> bool {
    match map.get(key) {
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64().unwrap_or(0.0) != 0.0,
        Some(Value::String(s)) => matches!(s.to_ascii_lowercase().as_str(), "1" | "true" | "yes" | "on"),
        _ => false,
    }
}

pub fn ensure_sess<'a>(
    state: &'a mut HashMap<String, Map<String, Value>>,
    session: &str,
) -> &'a mut Map<String, Value> {
    state.entry(session.to_string()).or_default()
}
