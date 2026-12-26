//! Foreground/multi-UID log and metadata discovery for Mode 2 runs.

use std::env;
use std::fs;
use std::path::{Path, PathBuf};

use serde_json::Value;

fn euid() -> u32 {
    fs::read_to_string("/proc/self/status")
        .ok()
        .and_then(|t| t.lines().find(|l| l.starts_with("Uid:")).and_then(|l| l.split_whitespace().nth(2)?.parse().ok()))
        .unwrap_or(1)
}

pub fn foreground_meta_dirs() -> Vec<PathBuf> {
    let mut dirs = Vec::new();
    let mut push = |p: PathBuf| {
        if !dirs.iter().any(|d| d == &p) {
            dirs.push(p);
        }
    };
    if let Ok(env_dir) = env::var("ATOOLS_SESSION_DIR") {
        if !env_dir.trim().is_empty() {
            push(PathBuf::from(env_dir));
        }
    }
    if let Ok(home) = env::var("HOME") {
        push(PathBuf::from(home).join(".atools/arouter/sessions"));
    }
    push(PathBuf::from("/var/log/atools/sessions"));
    if let Ok(extra) = env::var("ATOOLS_EXTRA_HOMES") {
        for raw in env::split_paths(&extra) {
            if !raw.as_os_str().is_empty() {
                push(raw.join(".atools/arouter/sessions"));
            }
        }
    }
    if euid() == 0 {
        if let Ok(text) = fs::read_to_string("/etc/passwd") {
            for line in text.lines() {
                let cols: Vec<&str> = line.split(':').collect();
                if cols.len() >= 6 {
                    push(PathBuf::from(cols[5]).join(".atools/arouter/sessions"));
                }
            }
        }
    }
    dirs
}

pub fn load_foreground_metadata(session_name: &str) -> Option<Value> {
    let clean = session_name.trim();
    if clean.is_empty() {
        return None;
    }
    for dir in foreground_meta_dirs() {
        let path = dir.join(format!("{clean}.json"));
        let Ok(text) = fs::read_to_string(&path) else { continue };
        let Ok(mut data) = serde_json::from_str::<Value>(&text) else { continue };
        if let Some(obj) = data.as_object_mut() {
            obj.entry("_meta_path").or_insert(Value::String(path.display().to_string()));
            obj.entry("_meta_dir").or_insert(Value::String(dir.display().to_string()));
        }
        return Some(data);
    }
    None
}

pub fn resolve_session_log_path(session_name: &str, fallback: PathBuf) -> PathBuf {
    if let Some(meta) = load_foreground_metadata(session_name) {
        if let Some(hint) = meta.get("log_file").and_then(|v| v.as_str()).filter(|s| !s.is_empty()) {
            let hinted = PathBuf::from(hint);
            if hinted.is_file() || !fallback.is_file() {
                return hinted;
            }
        }
        let meta_dir = meta
            .get("_meta_dir")
            .and_then(|v| v.as_str())
            .map(PathBuf::from)
            .or_else(|| meta.get("_meta_path").and_then(|v| v.as_str()).and_then(|p| Path::new(p).parent().map(Path::to_path_buf)));
        if let Some(dir) = meta_dir {
            for cand in [dir.join(format!("{session_name}.log")), dir.join(session_name).join("console.log")] {
                if cand.is_file() {
                    return cand;
                }
            }
        }
    }
    for dir in foreground_meta_dirs() {
        for cand in [dir.join(format!("{session_name}.log")), dir.join(session_name).join("console.log")] {
            if cand.is_file() {
                return cand;
            }
        }
    }
    fallback
}
