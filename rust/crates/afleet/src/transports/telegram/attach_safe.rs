//! Symlink-safe attachment path checks. No `unsafe`; walks with `symlink_metadata`.

use std::path::{Component, Path, PathBuf};
use std::sync::OnceLock;

use regex::Regex;
use serde_json::Value;

use crate::jsonutil::py_str;

use super::config::expanduser;

pub const MAX_TG_ATTACH_BYTES: u64 = 49 * 1024 * 1024;
pub const MAX_TG_ATTACH_COUNT: usize = 8;

fn md_link_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\[[^\]]*\]\(([^)]+)\)").expect("md link"))
}
fn backtick_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"`([^`]+)`").expect("backtick"))
}
fn abs_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"(/(?:[^\s`'"<>]+)+)"#).expect("abs path"))
}

pub fn lexical_abs(path: &Path) -> Option<PathBuf> {
    let raw = path.to_string_lossy();
    let expanded = if raw.starts_with('~') { expanduser(&raw) } else { path.to_path_buf() };
    let abs = if expanded.is_absolute() {
        expanded
    } else {
        std::env::current_dir().ok()?.join(expanded)
    };
    let mut out = PathBuf::new();
    for comp in abs.components() {
        match comp {
            Component::Prefix(_) => return None,
            Component::RootDir => out.push("/"),
            Component::CurDir => {}
            Component::ParentDir => {
                if !out.pop() {
                    return None;
                }
            }
            Component::Normal(part) => out.push(part),
        }
    }
    if out.is_absolute() {
        Some(out)
    } else {
        None
    }
}

fn blocked_component(path: &Path) -> bool {
    path.components().any(|c| {
        matches!(c, Component::Normal(s) if s.eq_ignore_ascii_case("proc")
            || s.eq_ignore_ascii_case("sys")
            || s.eq_ignore_ascii_case("dev"))
    })
}

fn no_symlink(path: &Path) -> bool {
    let mut cur = PathBuf::new();
    for (i, comp) in path.components().enumerate() {
        cur.push(comp);
        if i == 0 {
            continue;
        }
        match std::fs::symlink_metadata(&cur) {
            Ok(meta) if meta.file_type().is_symlink() => return false,
            Ok(_) => {}
            Err(_) => return false,
        }
    }
    true
}

pub fn anchored_regular_file(path: &Path, allowed_roots: Option<&[PathBuf]>) -> Option<PathBuf> {
    let norm = lexical_abs(path)?;
    if norm.components().count() < 2 || blocked_component(&norm) {
        return None;
    }
    if let Some(roots) = allowed_roots {
        let mut ok = false;
        for root in roots {
            let Some(root) = lexical_abs(root) else { continue };
            if norm.starts_with(&root) && norm != root {
                ok = true;
                break;
            }
        }
        if !ok {
            return None;
        }
    }
    if !no_symlink(&norm) {
        return None;
    }
    let meta = std::fs::symlink_metadata(&norm).ok()?;
    if !meta.file_type().is_file() {
        return None;
    }
    let len = meta.len();
    if len == 0 || len > MAX_TG_ATTACH_BYTES {
        return None;
    }
    Some(norm)
}

pub fn safe_attach_file(path: &Path, allowed_roots: Option<&[PathBuf]>) -> Option<PathBuf> {
    anchored_regular_file(path, allowed_roots)
}

pub fn read_attach_bytes(path: &Path, allowed_roots: Option<&[PathBuf]>) -> Option<Vec<u8>> {
    let norm = anchored_regular_file(path, allowed_roots)?;
    let data = std::fs::read(&norm).ok()?;
    if data.is_empty() || data.len() as u64 > MAX_TG_ATTACH_BYTES {
        return None;
    }
    Some(data)
}

pub fn attach_allow_any_path(cfg: Option<&Value>) -> bool {
    if let Ok(env_raw) = std::env::var("ATOOLS_TG_ATTACH_ALLOW_ANY_PATH") {
        if !env_raw.trim().is_empty() {
            return matches!(env_raw.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes" | "on");
        }
    }
    if let Some(cfg) = cfg.and_then(|v| v.as_object()) {
        let tg = cfg.get("notify").and_then(|v| v.as_object()).and_then(|n| n.get("telegram")).and_then(|v| v.as_object());
        if let Some(tg) = tg {
            if let Some(flag) = tg.get("attach_allow_any_path") {
                return !crate::jsonutil::py_falsy(flag);
            }
        }
    }
    true
}

pub fn telegram_inbound_dir() -> PathBuf {
    let env = std::env::var("ATOOLS_TG_INBOX").unwrap_or_default();
    let env = env.trim();
    if env.is_empty() {
        PathBuf::from("/home/syncer/Sync/fleet")
    } else {
        PathBuf::from(env)
    }
}

pub fn session_cwd(session_name: &str, meta: &Path) -> String {
    if let Some(Value::Object(cmeta)) = crate::hooks::load_session_metadata(session_name) {
        let ccwd = cmeta.get("cwd").map(py_str).unwrap_or_default();
        let ccwd = ccwd.trim();
        if !ccwd.is_empty() && Path::new(ccwd).is_dir() {
            return ccwd.to_string();
        }
    }
    let path = meta.join(format!("{session_name}.json"));
    if let Some(Value::Object(data)) = crate::jsonutil::read_json_value(&path) {
        let cwd = data.get("cwd").map(py_str).unwrap_or_default();
        let cwd = cwd.trim();
        if !cwd.is_empty() && Path::new(cwd).is_dir() {
            return cwd.to_string();
        }
    }
    std::env::current_dir().map(|p| p.display().to_string()).unwrap_or_else(|_| ".".into())
}

pub fn approved_roots(session_name: &str, meta: &Path) -> Vec<PathBuf> {
    vec![PathBuf::from(session_cwd(session_name, meta)), telegram_inbound_dir()]
}

pub fn extract_attachment_paths(text: &str, cwd: Option<&str>) -> Vec<PathBuf> {
    let blob = text;
    if blob.trim().is_empty() {
        return Vec::new();
    }
    let base = cwd
        .filter(|c| Path::new(c).is_dir())
        .map(PathBuf::from)
        .or_else(|| std::env::current_dir().ok())
        .unwrap_or_else(|| PathBuf::from("."));
    let mut candidates = Vec::new();
    for cap in md_link_re().captures_iter(blob) {
        candidates.push(cap.get(1).map(|m| m.as_str().trim().to_string()).unwrap_or_default());
    }
    for cap in backtick_re().captures_iter(blob) {
        candidates.push(cap.get(1).map(|m| m.as_str().trim().to_string()).unwrap_or_default());
    }
    for cap in abs_re().captures_iter(blob) {
        candidates.push(cap.get(1).map(|m| m.as_str().trim().to_string()).unwrap_or_default());
    }
    let roots = vec![base.clone(), telegram_inbound_dir()];
    let mut out = Vec::new();
    let mut seen = std::collections::HashSet::new();
    for raw in candidates {
        let token = raw.split_whitespace().next().unwrap_or("").trim_matches(|c| ".,);]\"'".contains(c));
        if token.is_empty() || token.contains("://") || token.starts_with("mailto:") {
            continue;
        }
        let path = PathBuf::from(token);
        let path = if path.is_absolute() { path } else { base.join(token) };
        let Some(found) = safe_attach_file(&path, Some(&roots)) else { continue };
        let key = found.display().to_string();
        if seen.insert(key) {
            out.push(found);
        }
        if out.len() >= MAX_TG_ATTACH_COUNT {
            break;
        }
    }
    out
}
