//! Native Grok CLI session store (`db.sqlite` / JSONL) under `~/.grok`.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::OnceLock;
use std::time::UNIX_EPOCH;

use regex::Regex;
use rusqlite::types::ValueRef;
use serde_json::{json, Value};

use crate::storage::transcripts::open_sqlite_readonly;

pub fn resolve_grok_home() -> PathBuf {
    for key in ["ATOOLS_GROK_HOME", "GROK_HOME"] {
        if let Ok(raw) = std::env::var(key) {
            let trimmed = raw.trim();
            if !trimmed.is_empty() {
                return PathBuf::from(trimmed);
            }
        }
    }
    let home = std::env::var("HOME").unwrap_or_else(|_| "/root".to_string());
    PathBuf::from(home).join(".grok")
}

pub fn get_grok_sessions_root() -> PathBuf {
    resolve_grok_home().join("sessions")
}

pub fn get_grok_agent_host_sessions_root() -> PathBuf {
    resolve_grok_home().join("agent-host").join("sessions")
}

fn dir_mtime(path: &Path) -> u128 {
    fs::metadata(path)
        .and_then(|m| m.modified())
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_nanos())
        .unwrap_or(0)
}

fn push_dir(dirs: &mut Vec<PathBuf>, path: PathBuf) {
    if path.is_dir() && dirs.iter().all(|p| p != &path) {
        dirs.push(path);
    }
}

pub fn get_grok_session_dirs() -> Vec<PathBuf> {
    let mut dirs = Vec::new();
    if let Ok(rd) = fs::read_dir(get_grok_agent_host_sessions_root()) {
        for ent in rd.flatten() {
            push_dir(&mut dirs, ent.path());
        }
    }
    if let Ok(rd) = fs::read_dir(get_grok_sessions_root()) {
        for ent in rd.flatten() {
            let path = ent.path();
            if let Ok(inner) = fs::read_dir(&path) {
                for child in inner.flatten() {
                    push_dir(&mut dirs, child.path());
                }
            }
        }
    }
    dirs.sort_by_key(|path| std::cmp::Reverse(dir_mtime(path)));
    dirs
}

pub fn find_grok_session_dir(session_id: &str) -> Result<Option<PathBuf>, String> {
    let sid = session_id.trim();
    if sid.is_empty() {
        return Ok(None);
    }
    let dirs = get_grok_session_dirs();
    if let Some(hit) = dirs.iter().find(|p| p.file_name().and_then(|s| s.to_str()) == Some(sid)) {
        return Ok(Some(hit.clone()));
    }
    let prefix: Vec<_> = dirs
        .iter()
        .filter(|p| p.file_name().and_then(|s| s.to_str()).is_some_and(|n| n.starts_with(sid)))
        .cloned()
        .collect();
    if prefix.len() > 1 {
        return Err(format!(
            "Ambiguous Grok session ID prefix '{sid}' matches {} sessions.",
            prefix.len()
        ));
    }
    Ok(prefix.into_iter().next())
}

pub fn find_grok_transcript_file(session_id: &str) -> Result<Option<PathBuf>, String> {
    let Some(sdir) = find_grok_session_dir(session_id)? else {
        return Ok(None);
    };
    for fname in ["updates.jsonl", "chat_history.jsonl", "transcript.jsonl", "db.sqlite", "session.sqlite"] {
        let cand = sdir.join(fname);
        if cand.is_file() {
            return Ok(Some(cand));
        }
    }
    Ok(None)
}

fn user_query_re() -> Option<&'static Regex> {
    static RE: OnceLock<Option<Regex>> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?s)<user_query>\s*(.*?)\s*</user_query>").ok())
        .as_ref()
}

fn strip_user_text(raw: &str) -> Option<String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return None;
    }
    let head = trimmed.trim_start();
    if head.starts_with("<user_info>") || head.starts_with("<system_reminder>") {
        return None;
    }
    if let Some(re) = user_query_re() {
        if let Some(caps) = re.captures(trimmed) {
            let body = caps.get(1).map(|m| m.as_str().trim()).unwrap_or("");
            if body.is_empty() {
                return None;
            }
            return Some(body.to_string());
        }
    }
    Some(trimmed.to_string())
}

fn push_user(out: &mut Vec<Value>, text: &str) {
    out.push(json!({"role": "user", "message": {"content": [{"type": "text", "text": text}]}}));
}

pub fn read_grok_sqlite_messages(sqlite_path: &Path) -> Vec<Value> {
    if !sqlite_path.is_file() {
        return Vec::new();
    }
    let Ok(conn) = open_sqlite_readonly(sqlite_path) else {
        return Vec::new();
    };
    let _ = conn.execute_batch("PRAGMA query_only = ON;");
    let mut stmt = match conn.prepare("SELECT rowid, value FROM cursorDiskKV ORDER BY rowid ASC") {
        Ok(s) => s,
        Err(_) => return Vec::new(),
    };
    let mut rows = match stmt.query([]) {
        Ok(r) => r,
        Err(_) => return Vec::new(),
    };
    let mut blobs = Vec::new();
    loop {
        let row = match rows.next() {
            Ok(Some(row)) => row,
            _ => break,
        };
        let Ok(val) = row.get_ref(1) else {
            continue;
        };
        let copied = match val {
            ValueRef::Blob(b) => b.to_vec(),
            ValueRef::Text(t) => t.to_vec(),
            _ => continue,
        };
        blobs.push(copied);
    }
    let mut out = Vec::new();
    for blob in blobs {
        let Ok(text) = String::from_utf8(blob) else {
            continue;
        };
        let Ok(Value::Object(obj)) = serde_json::from_str::<Value>(&text) else {
            continue;
        };
        let role = obj.get("role").and_then(|v| v.as_str()).unwrap_or("").trim().to_ascii_lowercase();
        if role != "user" && role != "assistant" {
            continue;
        }
        let content = obj.get("content").cloned().unwrap_or(Value::Null);
        if role == "user" {
            match content {
                Value::String(s) => {
                    if let Some(clean) = strip_user_text(&s) {
                        push_user(&mut out, &clean);
                    }
                }
                Value::Array(items) => {
                    let mut texts = Vec::new();
                    for blk in items {
                        let Some(map) = blk.as_object() else { continue };
                        if map.get("type").and_then(|v| v.as_str()) != Some("text") {
                            continue;
                        }
                        let Some(raw) = map.get("text").and_then(|v| v.as_str()) else { continue };
                        if let Some(clean) = strip_user_text(raw) {
                            texts.push(clean);
                        }
                    }
                    if !texts.is_empty() {
                        push_user(&mut out, &texts.join("\n"));
                    }
                }
                _ => {}
            }
        } else {
            match content {
                Value::String(s) => {
                    let t = s.trim();
                    if !t.is_empty() {
                        out.push(json!({"role": "assistant", "message": {"content": [{"type": "text", "text": t}]}}));
                    }
                }
                Value::Array(items) => {
                    let blocks: Vec<Value> = items.into_iter().filter(|b| b.as_object().is_some()).collect();
                    if !blocks.is_empty() {
                        out.push(json!({"role": "assistant", "message": {"content": blocks}}));
                    }
                }
                _ => {}
            }
        }
    }
    out
}

pub fn export_grok_sqlite_to_jsonl(sqlite_path: &Path) -> String {
    let msgs = read_grok_sqlite_messages(sqlite_path);
    if msgs.is_empty() {
        return String::new();
    }
    let mut lines = Vec::new();
    for msg in msgs {
        if let Ok(line) = serde_json::to_string(&msg) {
            lines.push(line);
        }
    }
    if lines.is_empty() {
        String::new()
    } else {
        format!("{}\n", lines.join("\n"))
    }
}

fn parse_iso_ms(raw: &Value) -> Option<i64> {
    match raw {
        Value::Number(n) => {
            let f = n.as_f64()?;
            if !f.is_finite() {
                return None;
            }
            Some(if f.abs() >= 1e11 { f as i64 } else { (f * 1000.0) as i64 })
        }
        Value::String(s) => {
            let secs = crate::storage::primitives::parse_utc_to_epoch(Some(&Value::String(s.clone())))?;
            Some((secs * 1000.0).round() as i64)
        }
        _ => None,
    }
}

fn pretty_minute(ms: i64) -> String {
    let iso = crate::storage::primitives::epoch_secs_to_iso(ms.div_euclid(1000));
    if iso.len() >= 16 {
        format!("{} {} UTC", &iso[..10], &iso[11..16])
    } else {
        iso
    }
}

pub fn load_grok_summary_meta(session_id: &str) -> Option<serde_json::Map<String, Value>> {
    let sdir = find_grok_session_dir(session_id).ok().flatten()?;
    let mut data = serde_json::Map::new();
    for fname in ["summary.json", "meta.json"] {
        let cand = sdir.join(fname);
        if !cand.is_file() {
            continue;
        }
        if let Ok(raw) = fs::read_to_string(&cand) {
            if let Ok(Value::Object(obj)) = serde_json::from_str::<Value>(&raw) {
                data = obj;
                break;
            }
        }
    }
    if data.is_empty() {
        return None;
    }
    let pick = |keys: &[&str]| -> Option<&Value> {
        keys.iter().find_map(|k| data.get(*k))
    };
    let created_ms = pick(&["created_at", "createdAt", "createdAtMs", "created_ms"]).and_then(parse_iso_ms);
    let updated_ms = pick(&["updated_at", "updatedAt", "updatedAtMs", "updated_ms"]).and_then(parse_iso_ms);
    let title = pick(&["title", "summary", "name"]).and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
    let mut model = pick(&["model", "model_id", "modelId"]).and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
    if model.is_empty() {
        if let Ok(raw) = fs::read_to_string(sdir.join("grok-session-model")) {
            model = raw.trim().to_string();
        }
    }
    let mut cwd = pick(&["cwd", "working_directory"]).and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
    if cwd.is_empty() {
        if let Some(Value::Array(paths)) = data.get("workspacePaths") {
            if let Some(first) = paths.first().and_then(|v| v.as_str()) {
                cwd = first.trim().to_string();
            }
        }
    }
    let mut out = serde_json::Map::new();
    if !model.is_empty() {
        out.insert("model".into(), Value::String(model));
    }
    if !title.is_empty() {
        out.insert("title".into(), Value::String(title));
    }
    if !cwd.is_empty() {
        out.insert("cwd".into(), Value::String(cwd));
    }
    if let Some(ms) = created_ms {
        out.insert("created_ms".into(), json!(ms));
        out.insert("created_utc".into(), Value::String(pretty_minute(ms)));
    }
    if let Some(ms) = updated_ms {
        out.insert("updated_ms".into(), json!(ms));
        out.insert("updated_utc".into(), Value::String(pretty_minute(ms)));
    }
    if let (Some(c), Some(u)) = (created_ms, updated_ms) {
        let delta = (u as i128) - (c as i128);
        if delta >= 0 {
            let sec = (delta as f64) / 1000.0;
            out.insert(
                "duration".into(),
                Value::String(atools_core::duration::format_compact_duration(sec)),
            );
        }
    }
    Some(out)
}

pub fn grok_session_id_from_fd_path(path: &str) -> Option<String> {
    if path.is_empty() {
        return None;
    }
    let norm = path.replace('\\', "/");
    let ah = get_grok_agent_host_sessions_root().display().to_string().replace('\\', "/");
    let ah_marker = format!("{}/", ah.trim_end_matches('/'));
    for marker in ["/.grok/agent-host/sessions/", ah_marker.as_str()] {
        if let Some(idx) = norm.find(marker) {
            let rest = &norm[idx + marker.len()..];
            let part = rest.split('/').find(|p| !p.is_empty())?;
            return Some(part.to_string());
        }
    }
    for marker in ["/agent-host/session-writers/", "/agent-host/session-leases/"] {
        if let Some(idx) = norm.find(marker) {
            let mut fname = norm[idx + marker.len()..].split('/').next().unwrap_or("").to_string();
            if let Some(stripped) = fname.strip_suffix(".lock") {
                fname = stripped.to_string();
            }
            if !fname.is_empty() {
                return Some(fname);
            }
        }
    }
    let rest = if let Some(idx) = norm.find("/.grok/sessions/") {
        norm[idx + "/.grok/sessions/".len()..].to_string()
    } else {
        let custom = format!("{}/", get_grok_sessions_root().display().to_string().replace('\\', "/").trim_end_matches('/'));
        if norm.starts_with(&custom) {
            norm[custom.len()..].to_string()
        } else {
            return None;
        }
    };
    let parts: Vec<_> = rest.split('/').filter(|p| !p.is_empty()).collect();
    if parts.len() >= 2 {
        Some(parts[1].to_string())
    } else {
        None
    }
}

fn ppid_of(stat_txt: &str) -> Option<i32> {
    let after = stat_txt.get(stat_txt.rfind(')')? + 2..)?;
    after.split_whitespace().nth(1)?.parse().ok()
}

pub fn discover_proven_grok_native_id_from_proc(session_label: &str) -> Option<String> {
    let label = session_label.trim();
    if label.is_empty() {
        return None;
    }
    let listed = Command::new("tmux").args(["list-panes", "-t", label, "-F", "#{pane_pid}"]).output().ok()?;
    if !listed.status.success() {
        return None;
    }
    let mut roots = Vec::new();
    for line in String::from_utf8_lossy(&listed.stdout).lines() {
        if let Ok(pid) = line.trim().parse::<i32>() {
            roots.push(pid);
        }
    }
    if roots.is_empty() {
        return None;
    }
    let mut children: std::collections::HashMap<i32, Vec<i32>> = std::collections::HashMap::new();
    for ent in fs::read_dir("/proc").ok()?.flatten() {
        let name = ent.file_name();
        let name = name.to_string_lossy();
        let Ok(pid) = name.parse::<i32>() else { continue };
        let Ok(stat_txt) = fs::read_to_string(ent.path().join("stat")) else { continue };
        if let Some(ppid) = ppid_of(&stat_txt) {
            children.entry(ppid).or_default().push(pid);
        }
    }
    let mut descendants = roots.clone();
    let mut queue = roots;
    while let Some(cur) = queue.pop() {
        for ch in children.get(&cur).into_iter().flatten() {
            if !descendants.contains(ch) {
                descendants.push(*ch);
                queue.push(*ch);
            }
        }
    }
    for pid in descendants {
        let Ok(fds) = fs::read_dir(format!("/proc/{pid}/fd")) else { continue };
        for fd in fds.flatten() {
            let Ok(target) = fs::read_link(fd.path()) else { continue };
            if let Some(sid) = grok_session_id_from_fd_path(&target.to_string_lossy()) {
                return Some(sid);
            }
        }
    }
    None
}

