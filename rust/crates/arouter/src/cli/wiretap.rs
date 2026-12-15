//! Telegram wiretap rendering for `arouter logs <session> --wiretap`.

use std::env;
use std::fs;
use std::path::{Path, PathBuf};

use serde_json::Value;

use crate::fleet::{meta_dirs, read_topic_message_ids};
use crate::io_util::{writeln_stderr, writeln_stdout};

pub fn resolve_session_identity(target: &str) -> (String, String) {
    let raw = target.trim();
    if raw.is_empty() {
        return (String::new(), String::new());
    }
    let mut label = raw.to_string();
    let mut canonical_id = String::new();
    for dir in meta_dirs() {
        if !dir.is_dir() {
            continue;
        }
        let Ok(rd) = fs::read_dir(&dir) else { continue };
        for ent in rd.flatten() {
            let meta = ent.path().join("meta.json");
            if !meta.is_file() {
                continue;
            }
            let Ok(text) = fs::read_to_string(&meta) else { continue };
            let Ok(data) = serde_json::from_str::<Value>(&text) else { continue };
            let cid = data.get("canonical_id").or_else(|| data.get("id")).and_then(|v| v.as_str()).unwrap_or(ent.file_name().to_string_lossy().as_ref()).to_string();
            let esid = data.get("engine_session_id").or_else(|| data.get("chat_id")).or_else(|| data.get("session_id")).and_then(|v| v.as_str()).unwrap_or("");
            let lbl = data.get("label").or_else(|| data.get("session_name")).or_else(|| data.get("session")).or_else(|| data.get("name")).and_then(|v| v.as_str()).unwrap_or("");
            let fallback = ent.file_name().to_string_lossy().to_string();
            let hit = raw == lbl || raw == cid || raw == esid || raw == fallback || cid.starts_with(raw) || esid.starts_with(raw) || fallback.starts_with(raw);
            if hit {
                if !lbl.is_empty() {
                    label = lbl.to_string();
                }
                if !cid.is_empty() {
                    canonical_id = cid;
                }
                return (label, canonical_id);
            }
        }
    }
    (label, canonical_id)
}

pub fn resolve_topic_ids(label: &str, canonical_id: &str) -> (Vec<i64>, Vec<i64>) {
    let mut topic_ids = Vec::new();
    let mut msg_ids = Vec::new();
    let keys = [label, canonical_id];
    for dir in meta_dirs() {
        let topics_file = dir.join("arouter-fleet.topics.json");
        if let Ok(text) = fs::read_to_string(&topics_file) {
            if let Ok(data) = serde_json::from_str::<Value>(&text) {
                if let Some(map) = data.get("topics").and_then(|v| v.as_object()) {
                    for (k, val) in map {
                        let rec_cid = val.get("canonical_id").and_then(|v| v.as_str()).unwrap_or("");
                        if keys.iter().any(|key| !key.is_empty() && (*key == k || (canonical_id == rec_cid && !canonical_id.is_empty()))) {
                            let tid = val.get("thread_id").or_else(|| val.get("topic_id")).or_else(|| val.get("message_thread_id")).and_then(loose_i64).or_else(|| loose_i64(val));
                            if let Some(tid) = tid {
                                if tid > 0 && !topic_ids.contains(&tid) {
                                    topic_ids.push(tid);
                                }
                            }
                        }
                    }
                }
            }
        }
        if !label.is_empty() {
            let (topics, msgs) = read_topic_message_ids(label, &dir);
            for t in topics {
                if !topic_ids.contains(&t) {
                    topic_ids.push(t);
                }
            }
            for m in msgs {
                if !msg_ids.contains(&m) {
                    msg_ids.push(m);
                }
            }
        }
    }
    (topic_ids, msg_ids)
}

pub fn loose_i64(value: &Value) -> Option<i64> {
    if let Some(n) = value.as_i64() {
        return Some(n);
    }
    if let Some(n) = value.as_u64() {
        return i64::try_from(n).ok();
    }
    if let Some(n) = value.as_f64() {
        if n.is_finite() && n >= i64::MIN as f64 && n <= i64::MAX as f64 {
            return Some(n as i64);
        }
        return None;
    }
    if let Some(s) = value.as_str() {
        let s = s.trim();
        if let Ok(n) = s.parse::<i64>() {
            return Some(n);
        }
        if let Ok(n) = s.parse::<f64>() {
            if n.is_finite() && n >= i64::MIN as f64 && n <= i64::MAX as f64 {
                return Some(n as i64);
            }
        }
    }
    None
}

pub fn truncate_snippet(snippet: &str, max_chars: usize, keep: usize) -> String {
    if snippet.chars().count() > max_chars {
        let head: String = snippet.chars().take(keep).collect();
        format!("{head}...")
    } else {
        snippet.to_string()
    }
}

pub fn fmt_ts(ts: &Value) -> String {
    let Some(n) = ts.as_f64().or_else(|| ts.as_i64().map(|i| i as f64)).or_else(|| ts.as_str().and_then(|s| s.parse().ok())) else {
        return ts.as_str().unwrap_or("").to_string();
    };
    if !n.is_finite() || n < 0.0 || n > 253_402_300_799.0 {
        return String::new();
    }
    let secs = n as u64;
    let days = secs / 86400;
    let tod = secs % 86400;
    let (y, m, d) = civil(days as i64);
    format!("{y:04}-{m:02}-{d:02}T{:02}:{:02}:{:02}Z", tod / 3600, (tod % 3600) / 60, tod % 60)
}

fn civil(z: i64) -> (i64, u32, u32) {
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

pub fn cmd_fleet_wiretap(args: &[String]) -> i32 {
    let mut raw_mode = false;
    let mut md_mode = false;
    let mut limit: Option<usize> = None;
    let mut positionals = Vec::new();
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--raw" => raw_mode = true,
            "--md" | "--markdown" => md_mode = true,
            "--limit" => {
                let Some(val) = args.get(i + 1) else {
                    let _ = writeln_stderr("Usage: arouter logs <session> --wiretap [--raw] [--md] [--limit N]");
                    return 1;
                };
                match val.parse::<i64>() {
                    Ok(n) if n >= 0 => limit = Some(n as usize),
                    _ => {
                        let _ = writeln_stderr(&format!("Invalid --limit value: {val}"));
                        return 1;
                    }
                }
                i += 1;
            }
            tok if tok.starts_with("--limit=") => {
                match tok[8..].parse::<i64>() {
                    Ok(n) if n >= 0 => limit = Some(n as usize),
                    _ => {
                        let _ = writeln_stderr(&format!("Invalid --limit value: {tok}"));
                        return 1;
                    }
                }
            }
            tok if tok.starts_with('-') => {
                let _ = writeln_stderr(&format!("Unknown option for wiretap: {tok}"));
                return 1;
            }
            tok => positionals.push(tok.to_string()),
        }
        i += 1;
    }
    if positionals.is_empty() {
        let _ = writeln_stderr("Usage: arouter logs <session> --wiretap [--raw] [--md] [--limit N]");
        return 1;
    }
    let target = &positionals[0];
    let (label, canonical_id) = resolve_session_identity(target);
    let (topic_ids, msg_ids) = resolve_topic_ids(&label, &canonical_id);
    let mut needles = Vec::new();
    if !label.is_empty() {
        needles.push(label.clone());
    }
    if !canonical_id.is_empty() {
        needles.push(canonical_id.chars().take(8).collect());
    }
    let sessions_root = env::var("ATOOLS_SESSIONS_ROOT").unwrap_or_else(|_| "/var/log/atools/sessions".into());
    let canonical_wire = if canonical_id.is_empty() { None } else { Some(PathBuf::from(sessions_root.trim()).join(&canonical_id).join("tg_wire.jsonl")) };
    let global_wire = PathBuf::from(env::var("ATOOLS_TELEGRAM_AUDIT_LOG").unwrap_or_else(|_| "/var/log/atools/telegram_wiretap.jsonl".into()));
    let mut matched: Vec<(String, Value)> = Vec::new();
    let source_used: &Path;
    let owned_source;
    if let Some(path) = canonical_wire.as_ref().filter(|p| p.is_file()) {
        owned_source = path.clone();
        source_used = &owned_source;
        if let Ok(text) = fs::read_to_string(path) {
            for line in text.lines() {
                let s = line.trim();
                if s.is_empty() {
                    continue;
                }
                if let Ok(rec) = serde_json::from_str::<Value>(s) {
                    if rec.is_object() {
                        matched.push((s.to_string(), rec));
                    }
                }
            }
        }
    } else if global_wire.is_file() {
        owned_source = global_wire.clone();
        source_used = &owned_source;
        if let Ok(text) = fs::read_to_string(&global_wire) {
            for line in text.lines() {
                let s = line.trim();
                if s.is_empty() {
                    continue;
                }
                let Ok(rec) = serde_json::from_str::<Value>(s) else { continue };
                if !rec.is_object() {
                    continue;
                }
                let req = rec.get("request").cloned().unwrap_or(Value::Null);
                let req_obj = req.as_object();
                let mut hit = false;
                if let Some(tid) = req_obj.and_then(|o| o.get("message_thread_id")).and_then(loose_i64) {
                    if topic_ids.contains(&tid) {
                        hit = true;
                    }
                }
                if let Some(mid) = req_obj.and_then(|o| o.get("message_id")).and_then(loose_i64) {
                    if msg_ids.contains(&mid) {
                        hit = true;
                    }
                }
                let blob = serde_json::to_string(req_obj.map(|o| Value::Object(o.clone())).as_ref().unwrap_or(&Value::Null)).unwrap_or_default();
                if needles.iter().any(|n| !n.is_empty() && blob.contains(n)) {
                    hit = true;
                }
                if hit {
                    matched.push((s.to_string(), rec));
                }
            }
        }
    } else {
        let shown = canonical_wire.as_ref().map(|p| p.display().to_string()).unwrap_or_else(|| global_wire.display().to_string());
        let _ = writeln_stdout(&format!("No wiretap log found at {shown}"));
        return 0;
    }
    if matched.is_empty() {
        let _ = writeln_stdout(&format!("No wiretap entries found for session '{target}' in {}", source_used.display()));
        return 0;
    }
    if let Some(limit) = limit {
        if limit == 0 {
            matched.clear();
        } else if matched.len() > limit {
            matched = matched.split_off(matched.len() - limit);
        }
    }
    if raw_mode {
        for (line, _) in &matched {
            let _ = writeln_stdout(line);
        }
        return 0;
    }
    if md_mode {
        let hdr = if !canonical_id.is_empty() && canonical_id != label {
            format!("{label} (`{canonical_id}`)")
        } else if !canonical_id.is_empty() {
            canonical_id.clone()
        } else {
            label.clone()
        };
        let _ = writeln_stdout(&format!("# Telegram Wiretap — {hdr}"));
        let _ = writeln_stdout(&format!("- **Source:** `{}`", source_used.display()));
        let _ = writeln_stdout(&format!("- **Events:** {}\n", matched.len()));
        for (idx, (_, rec)) in matched.iter().enumerate() {
            let utc = fmt_ts(rec.get("ts").unwrap_or(&Value::Null));
            let method = rec.get("method").and_then(|v| v.as_str()).unwrap_or("");
            let status = rec.get("status").map(|v| v.to_string()).unwrap_or_default();
            let req = rec.get("request").and_then(|v| v.as_object());
            let tid = req.and_then(|o| o.get("message_thread_id"));
            let body = req.and_then(|o| o.get("text").or_else(|| o.get("name")).or_else(|| o.get("caption"))).and_then(|v| v.as_str()).unwrap_or("").trim();
            let thread = tid.map(|t| format!(" · thread `{t}`")).unwrap_or_default();
            let _ = writeln_stdout(&format!("## {}. `{method}` (HTTP {status}) · `{utc}`{thread}", idx + 1));
            if !body.is_empty() {
                let _ = writeln_stdout(&format!("```text\n{body}\n```"));
            }
        }
        return 0;
    }
    for (_, rec) in &matched {
        let utc = fmt_ts(rec.get("ts").unwrap_or(&Value::Null));
        let method = rec.get("method").and_then(|v| v.as_str()).unwrap_or("");
        let status = rec.get("status").map(|v| v.to_string()).unwrap_or_default();
        let req = rec.get("request").and_then(|v| v.as_object());
        let mut snippet = req
            .and_then(|o| o.get("text").or_else(|| o.get("name")).or_else(|| o.get("caption")))
            .map(|v| v.as_str().map(|s| s.to_string()).unwrap_or_else(|| v.to_string()))
            .unwrap_or_default();
        snippet = snippet.split_whitespace().collect::<Vec<_>>().join(" ");
        snippet = truncate_snippet(&snippet, 90, 87);
        let _ = writeln_stdout(&format!("[{utc}] {method} {status} | {snippet}"));
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_lock::env_guard;

    #[test]
    fn identity_and_summary_line() {
        let _g = env_guard();
        let dir = std::env::temp_dir().join(format!("wire-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        let canon = dir.join("sessions").join("abc123456789");
        fs::create_dir_all(&canon).unwrap();
        fs::write(canon.join("meta.json"), r#"{"id":"abc123456789","label":"job-a","engine_session_id":"es1"}"#).unwrap();
        env::set_var("ATOOLS_SESSION_DIR", dir.join("sessions"));
        let (label, cid) = resolve_session_identity("job-a");
        assert_eq!(label, "job-a");
        assert_eq!(cid, "abc123456789");
        fs::write(
            canon.join("tg_wire.jsonl"),
            "{\"ts\":1700000000,\"method\":\"sendMessage\",\"status\":200,\"request\":{\"text\":\"hello wiretap world\"}}\n",
        )
        .unwrap();
        env::set_var("ATOOLS_SESSIONS_ROOT", dir.join("sessions"));
        let code = cmd_fleet_wiretap(&["job-a".into()]);
        assert_eq!(code, 0);
        env::remove_var("ATOOLS_SESSION_DIR");
        env::remove_var("ATOOLS_SESSIONS_ROOT");
        let _ = fs::remove_dir_all(&dir);
    }
}
