//! Log, git-diff, and params excerpts for session callbacks.

use std::path::Path;
use std::sync::OnceLock;
use std::time::Duration;

use regex::Regex;
use serde_json::{Map, Value};

use crate::cards::format_params_card;
use crate::core::proc::run_cmd;
use crate::core::watcher::get_telemetry;
use crate::hooks;
use crate::jsonutil::{py_str, py_str_or_empty};
use crate::state::session_meta_dir;

fn ansi_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\x1b\[[0-9;]*[A-Za-z]").expect("ansi"))
}

fn safe_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[^A-Za-z0-9._-]+").expect("safe name"))
}

pub fn safe_session_name(session: &str) -> String {
    let cleaned = safe_re().replace_all(session, "_");
    let trimmed = cleaned.trim_matches(['.', '_']);
    if trimmed.is_empty() { "session".into() } else { trimmed.to_string() }
}

fn tail_chars(text: &str, limit: usize) -> String {
    let count = text.chars().count();
    if count <= limit {
        text.to_string()
    } else {
        text.chars().skip(count - limit).collect()
    }
}

/// Session telemetry, or the sha record when the session map is empty.
/// Mirrors `telemetry(session) or telemetry(sha)` in the Python callbacks.
pub fn telemetry_or_sha(session: &str, sha: &str) -> Map<String, Value> {
    let primary = get_telemetry(session, "");
    if !primary.is_empty() {
        return primary;
    }
    let alt = sha.trim();
    if alt.is_empty() || alt == "-" || alt == session {
        return primary;
    }
    let secondary = get_telemetry(alt, "");
    if secondary.is_empty() { primary } else { secondary }
}

pub fn session_log_excerpt(session: &str, sha: &str, limit: usize) -> String {
    let mut parts = Vec::new();
    let session_tel = hooks::get_session_turn_telemetry(session).and_then(|v| v.as_object().cloned()).unwrap_or_default();
    let last = py_str_or_empty(session_tel.get("last_msg"));
    let last = last.trim();
    if !last.is_empty() {
        parts.push(last.to_string());
    } else {
        let target = if sha.is_empty() || sha == "-" { session } else { sha };
        if target != session {
            if let Some(Value::Object(done)) = hooks::get_session_turn_telemetry(target) {
                let msg = py_str_or_empty(done.get("last_msg"));
                let msg = msg.trim();
                if !msg.is_empty() {
                    parts.push(msg.to_string());
                }
            }
        }
    }
    if let Some(path) = hooks::router_log_path(session) {
        if path.is_file() {
            if let Ok(raw) = std::fs::read_to_string(&path) {
                let cleaned = ansi_re().replace_all(&raw, "");
                let tail = tail_chars(&cleaned, limit);
                if !tail.trim().is_empty() {
                    parts.push(tail.trim().to_string());
                }
            }
        }
    }
    let body = parts.join("\n\n");
    let body = body.trim();
    if body.is_empty() {
        return format!("(no log available for `{session}`)");
    }
    tail_chars(body, limit).trim_start().to_string()
}

pub fn git_diff_excerpt(session: &str, sha: &str, cap: usize) -> String {
    let tel = telemetry_or_sha(session, sha);
    let cand = py_str_or_empty(tel.get("cwd"));
    let cand = cand.trim();
    let cwd = if !cand.is_empty() && Path::new(cand).is_dir() { cand.to_string() } else { "/root/atools".into() };
    let out = match (
        run_cmd(&["git".into(), "status".into(), "-sb".into()], Duration::from_secs(10), Some(Path::new(&cwd))),
        run_cmd(&["git".into(), "diff".into(), "--stat".into()], Duration::from_secs(15), Some(Path::new(&cwd))),
    ) {
        (Ok((_, st, _)), Ok((_, df, _))) => {
            let joined = format!("{}\n\n{}", st.trim(), df.trim());
            let joined = joined.trim();
            if joined.is_empty() { "(working tree clean — no uncommitted changes)".into() } else { joined.to_string() }
        }
        (Err(err), _) | (_, Err(err)) => format!("(git diff failed: {err})"),
    };
    if out.chars().count() > cap {
        let kept: String = out.chars().take(cap.saturating_sub(1)).collect();
        format!("{}…", kept.trim_end())
    } else {
        out
    }
}

pub fn session_params_text(session: &str, sha: &str) -> String {
    let mut meta = object_meta(hooks::load_session_metadata(session));
    if meta.is_empty() && !sha.is_empty() && sha != "-" {
        meta = object_meta(hooks::load_session_metadata(sha));
    }
    if meta.is_empty() {
        meta = scan_meta(session, sha).unwrap_or_default();
    }
    if meta.is_empty() {
        format_params_card(session, None, sha)
    } else {
        format_params_card(session, Some(&meta), sha)
    }
}

fn object_meta(value: Option<Value>) -> Map<String, Value> {
    value.and_then(|v| v.as_object().cloned()).unwrap_or_default()
}

fn scan_meta(session: &str, sha: &str) -> Option<Map<String, Value>> {
    let mut files = Vec::new();
    let rd = std::fs::read_dir(session_meta_dir()).ok()?;
    for ent in rd.flatten() {
        let mf = ent.path().join("meta.json");
        if !mf.is_file() {
            continue;
        }
        let mtime = mf.metadata().and_then(|m| m.modified()).ok();
        files.push((mtime, mf));
    }
    files.sort_by_key(|item| std::cmp::Reverse(item.0));
    for (_, mf) in files.into_iter().take(50) {
        let Ok(text) = std::fs::read_to_string(&mf) else { continue };
        let Ok(Value::Object(data)) = serde_json::from_str::<Value>(&text) else { continue };
        let hit = ["label", "session", "name"].iter().any(|k| data.get(*k).and_then(|v| v.as_str()) == Some(session));
        let id = data.get("id").map(py_str).unwrap_or_default();
        if hit || (!sha.is_empty() && sha != "-" && id.starts_with(sha)) {
            return Some(data);
        }
    }
    None
}
