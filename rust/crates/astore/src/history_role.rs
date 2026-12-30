//! Role metadata lookup, filtering, and display badges for asessions history.

use std::fs;
use std::path::Path;

use serde_json::{Map, Value};

use crate::history::HistoryRecord;
use crate::reader::{load_all_session_names, loose_canonical_sessions};
use crate::storage::primitives::get_sessions_root;

pub fn trimmed_role(raw: &str) -> String {
    raw.trim().to_string()
}

pub fn role_from_map(map: &Map<String, Value>) -> String {
    map.get("role")
        .and_then(|v| v.as_str())
        .map(trimmed_role)
        .unwrap_or_default()
}

pub fn class_from_map(map: &Map<String, Value>) -> String {
    map.get("execution_class")
        .and_then(|v| v.as_str())
        .map(|s| s.trim().to_string())
        .unwrap_or_default()
}

fn record_matches(rec: &Map<String, Value>, keys: &[&str]) -> bool {
    let fields = ["id", "canonical_id", "session", "label", "chat_id", "engine_session_id", "session_id"];
    for key in keys {
        let key = key.trim();
        if key.is_empty() {
            continue;
        }
        for field in fields {
            if rec.get(field).and_then(|v| v.as_str()).is_some_and(|s| s.trim() == key) {
                return true;
            }
        }
    }
    false
}

pub fn role_from_records(records: &[Map<String, Value>], keys: &[&str]) -> String {
    for rec in records {
        if record_matches(rec, keys) {
            let role = role_from_map(rec);
            if !role.is_empty() {
                return role;
            }
        }
    }
    String::new()
}

pub fn class_from_records(records: &[Map<String, Value>], keys: &[&str]) -> String {
    for rec in records {
        if record_matches(rec, keys) {
            let class = class_from_map(rec);
            if !class.is_empty() {
                return class;
            }
        }
    }
    String::new()
}

pub fn first_non_empty(primary: &str, fallback: String) -> String {
    let primary = primary.trim();
    if primary.is_empty() {
        fallback
    } else {
        primary.to_string()
    }
}

pub fn role_matches_filter(role: &str, filter: &str) -> bool {
    role.trim().eq_ignore_ascii_case(filter.trim())
}

pub fn filter_records_by_role(records: Vec<HistoryRecord>, filter: Option<&str>) -> Vec<HistoryRecord> {
    let Some(filter) = filter.map(str::trim).filter(|s| !s.is_empty()) else {
        return records;
    };
    records
        .into_iter()
        .filter(|rec| role_matches_filter(&rec.role, filter))
        .collect()
}

pub fn role_badge(role: &str) -> String {
    let role = role.trim();
    if role.is_empty() {
        String::new()
    } else {
        format!(" [role:{role}]")
    }
}

fn role_from_meta_file(path: &Path) -> String {
    let Ok(raw) = fs::read_to_string(path) else {
        return String::new();
    };
    let Ok(Value::Object(obj)) = serde_json::from_str::<Value>(&raw) else {
        return String::new();
    };
    role_from_map(&obj)
}

pub fn lookup_role_for_session(full_id: &str) -> String {
    let full_id = full_id.trim();
    if full_id.is_empty() {
        return String::new();
    }
    if let Ok(root) = get_sessions_root() {
        let role = role_from_meta_file(&root.join(full_id).join("meta.json"));
        if !role.is_empty() {
            return role;
        }
    }
    for session in loose_canonical_sessions() {
        if session.id == full_id || session.canonical_id == full_id || session.native_id == full_id {
            if !session.role.is_empty() {
                return session.role;
            }
            let role = role_from_meta_file(&session.dir.join("meta.json"));
            if !role.is_empty() {
                return role;
            }
        }
    }
    role_from_records(&load_all_session_names(), &[full_id])
}
