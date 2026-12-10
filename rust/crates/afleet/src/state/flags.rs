use std::path::Path;

use serde_json::Value;

use crate::atomic_file::atomic_write_text;

use super::paths::{killed_path, origin_path};

pub fn set_session_origin(session_name: &str, origin: &str, meta_dir: Option<&Path>) {
    let raw = origin.trim().to_lowercase();
    if session_name.is_empty() || raw.is_empty() {
        return;
    }
    let path = origin_path(session_name, meta_dir);
    let _ = atomic_write_text(&path, &format!("{raw}\n"));
}

pub fn get_session_origin(session_name: &str, meta_dir: Option<&Path>) -> String {
    if !session_name.is_empty() {
        let path = origin_path(session_name, meta_dir);
        if path.is_file() {
            if let Ok(text) = std::fs::read_to_string(&path) {
                return text.trim().to_lowercase();
            }
        }
    }
    std::env::var("ATOOLS_SESSION_ORIGIN")
        .unwrap_or_default()
        .trim()
        .to_lowercase()
}

pub fn is_session_killed(session_name: &str, meta_dir: Option<&Path>) -> bool {
    if session_name.is_empty() {
        return false;
    }
    if crate::hooks::topic_record_hook_set() {
        let rec = crate::hooks::get_topic_record(session_name).unwrap_or(Value::Null);
        let state = rec
            .as_object()
            .and_then(|m| m.get("state"))
            .and_then(|v| if crate::jsonutil::py_falsy(v) { None } else { Some(crate::jsonutil::py_str(v)) })
            .unwrap_or_default();
        if state == "killed" {
            return true;
        }
    }
    killed_path(session_name, meta_dir).is_file()
}

pub fn mark_session_killed(session_name: &str, meta_dir: Option<&Path>) {
    if session_name.is_empty() {
        return;
    }
    let path = killed_path(session_name, meta_dir);
    let _ = atomic_write_text(&path, "1\n");
}

pub fn clear_session_killed(session_name: &str, meta_dir: Option<&Path>) {
    if session_name.is_empty() {
        return;
    }
    let _ = std::fs::remove_file(killed_path(session_name, meta_dir));
}
