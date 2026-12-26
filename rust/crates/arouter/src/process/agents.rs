//! Live Cursor agent discovery from `/proc`.

use std::fs;
use std::path::Path;
use std::sync::OnceLock;

use regex::Regex;
use serde_json::{json, Value};

use super::store::{format_duration, get_log_path, load_session_metadata};
use crate::io_util::now_epoch;
use atools_core::duration::format_until_clock;

fn uuid_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}").expect("uuid"))
}

pub fn proc_cmdline(pid: i32) -> Vec<String> {
    let raw = fs::read(format!("/proc/{pid}/cmdline")).unwrap_or_default();
    raw.split(|b| *b == 0).filter(|p| !p.is_empty()).map(|p| String::from_utf8_lossy(p).into_owned()).collect()
}

pub fn is_cursor_agent_argv(argv: &[String]) -> bool {
    if argv.is_empty() {
        return false;
    }
    let joined = argv.join(" ");
    if joined.contains("cursor-agent") && joined.contains("index.js") {
        return true;
    }
    let base = Path::new(&argv[0]).file_name().and_then(|s| s.to_str()).unwrap_or("");
    base == "agent" && argv.iter().any(|a| a.contains("index.js") || a.ends_with("/agent"))
}

pub fn chat_id_from_agent_argv(argv: &[String]) -> Option<String> {
    for (i, arg) in argv.iter().enumerate() {
        if arg == "--resume" {
            if let Some(next) = argv.get(i + 1) {
                if let Some(m) = uuid_re().find(next) {
                    return Some(m.as_str().to_string());
                }
            }
        }
    }
    None
}

pub fn chat_id_from_fd_path(path: &str) -> Option<String> {
    if path.is_empty() || (!path.contains("agent-transcripts") && !path.contains("/chats/")) {
        return None;
    }
    uuid_re().find(path).map(|m| m.as_str().to_string())
}

pub fn proc_ppid(pid: i32) -> Option<i32> {
    let text = fs::read_to_string(format!("/proc/{pid}/stat")).ok()?;
    let rest = text.rsplit_once(')')?.1.trim();
    let mut parts = rest.split_whitespace();
    parts.next()?;
    parts.next()?.parse().ok()
}

pub fn pid_under_tmux(pid: i32, pane_pids: &std::collections::HashSet<i32>) -> bool {
    let mut cur = Some(pid);
    let mut seen = std::collections::HashSet::new();
    for _ in 0..40 {
        let Some(c) = cur else { return false };
        if !seen.insert(c) || c <= 1 {
            return false;
        }
        if pane_pids.contains(&c) {
            return true;
        }
        cur = proc_ppid(c);
    }
    false
}

pub fn float_ts(value: Option<&Value>, fallback: f64) -> f64 {
    if let Some(v) = value {
        if let Some(n) = v.as_f64() {
            return n;
        }
        if let Some(n) = v.as_i64() {
            return n as f64;
        }
        if let Some(s) = v.as_str() {
            if let Ok(n) = s.parse::<f64>() {
                return n;
            }
        }
    }
    fallback
}

pub fn tick_session_clocks(sessions: &mut [Value], now: Option<f64>) -> Vec<Value> {
    let current = now.unwrap_or_else(now_epoch);
    for rec in sessions.iter_mut() {
        let Some(start) = rec.get("started") else { continue };
        let start_ts = float_ts(Some(start), current);
        if let Some(obj) = rec.as_object_mut() {
            obj.insert("elapsed".into(), json!(format_duration(current - start_ts)));
            let watchdog = obj.get("watchdog").and_then(|v| v.as_str()).unwrap_or("");
            if !watchdog.is_empty() {
                obj.insert("until".into(), json!(format_until_clock(start_ts, watchdog, Some(current))));
            } else if obj.get("source").and_then(|v| v.as_str()) == Some("agent") {
                obj.insert("until".into(), json!(""));
            }
        }
    }
    sessions.to_vec()
}

pub fn format_active_tier(tier: &str, source: &str) -> String {
    if source == "agent" {
        return "agent".into();
    }
    let t = tier.trim();
    if matches!(t.to_ascii_lowercase().as_str(), "none" | "resume" | "agent-resumed") {
        return "none".into();
    }
    if t.is_empty() { "-".into() } else { t.to_string() }
}

pub fn session_row_from_meta(name: &str, meta: Option<&Value>, created_ts: f64, now: f64) -> Value {
    let log_file = get_log_path(name).display().to_string();
    let (tier, model, engine, start_ts, prompt, chat_id, label, id, followup, resumed, watchdog) = if let Some(meta) = meta {
        (
            meta.get("tier").and_then(|v| v.as_str()).unwrap_or("-").to_string(),
            meta.get("model").and_then(|v| v.as_str()).unwrap_or("-").to_string(),
            meta.get("engine").and_then(|v| v.as_str()).unwrap_or("-").to_string(),
            float_ts(meta.get("start_time").or_else(|| meta.get("created_at")), created_ts),
            meta.get("prompt").and_then(|v| v.as_str()).unwrap_or("").to_string(),
            meta.get("engine_session_id").or_else(|| meta.get("chat_id")).or_else(|| meta.get("resumed_from")).and_then(|v| v.as_str()).unwrap_or("").to_string(),
            meta.get("label").and_then(|v| v.as_str()).unwrap_or(name).to_string(),
            meta.get("id").and_then(|v| v.as_str()).unwrap_or(name).to_string(),
            meta.get("followup").and_then(|v| v.as_str()).unwrap_or("").to_string(),
            meta.get("resumed_from").and_then(|v| v.as_str()).unwrap_or("").to_string(),
            meta.get("watchdog").and_then(|v| v.as_str()).unwrap_or("").to_string(),
        )
    } else {
        ("-".into(), "-".into(), "-".into(), created_ts, String::new(), String::new(), name.into(), name.into(), String::new(), String::new(), String::new())
    };
    let until = if watchdog.is_empty() { String::new() } else { format_until_clock(start_ts, &watchdog, Some(now)) };
    json!({
        "session": name,
        "id": id,
        "label": label,
        "name": name,
        "tier": format_active_tier(&tier, "tmux"),
        "model": model,
        "engine": engine,
        "elapsed": format_duration(now - start_ts),
        "log_file": log_file,
        "prompt": prompt,
        "followup": followup,
        "resumed_from": resumed,
        "source": "tmux",
        "chat_id": chat_id,
        "started": start_ts,
        "watchdog": watchdog,
        "until": until,
    })
}

pub fn render_session_table(sessions: &[Value]) -> String {
    if sessions.is_empty() {
        return "No active arouter sessions.".into();
    }
    let header = format!("{:<28} {:<10} {:<20} {:<12} {}", "LABEL", "TIER", "MODEL", "ELAPSED", "LOG");
    let mut lines = vec![header.clone(), "-".repeat(header.len())];
    for s in sessions {
        let mut label = s.get("label").and_then(|v| v.as_str()).filter(|s| !s.is_empty()).or_else(|| s.get("session").and_then(|v| v.as_str())).unwrap_or("").to_string();
        if let Some(owner) = s.get("owner_user").and_then(|v| v.as_str()).filter(|s| !s.is_empty()) {
            let euid = std::fs::read_to_string("/proc/self/status").ok().and_then(|t| t.lines().find(|l| l.starts_with("Uid:")).and_then(|l| l.split_whitespace().nth(2)?.parse::<u32>().ok())).unwrap_or(1);
            if euid == 0 {
                label = format!("{label}@{owner}");
            }
        }
        lines.push(format!(
            "{:<28} {:<10} {:<20} {:<12} {}",
            label,
            s.get("tier").and_then(|v| v.as_str()).unwrap_or(""),
            s.get("model").and_then(|v| v.as_str()).unwrap_or(""),
            s.get("elapsed").and_then(|v| v.as_str()).unwrap_or(""),
            s.get("log_file").and_then(|v| v.as_str()).unwrap_or("")
        ));
    }
    lines.join("\n")
}

pub fn load_named_meta(name: &str) -> Option<Value> {
    load_session_metadata(name)
}

pub fn is_grok_agent_argv(argv: &[String]) -> bool {
    if argv.is_empty() {
        return false;
    }
    let exe = argv[0].replace('\\', "/");
    let base = Path::new(&exe).file_name().and_then(|s| s.to_str()).unwrap_or("");
    if base == "agent-host" || base == "grok" || base.starts_with("agent-host-") {
        return true;
    }
    exe.contains("/.grok/bin/agent-host") || exe.contains("/.grok/downloads/agent-host")
}

fn grok_session_id_from_fd_path(path: &str) -> Option<String> {
    let norm = path.replace('\\', "/");
    for marker in ["/.grok/agent-host/sessions/", "/agent-host/session-writers/", "/agent-host/session-leases/"] {
        if let Some(idx) = norm.find(marker) {
            let mut part = norm[idx + marker.len()..].split('/').next().unwrap_or("");
            if let Some(stripped) = part.strip_suffix(".lock") {
                part = stripped;
            }
            if !part.is_empty() {
                return Some(part.to_string());
            }
        }
    }
    None
}

fn tmux_pane_pids() -> std::collections::HashSet<i32> {
    let mut set = std::collections::HashSet::new();
    let Ok(out) = std::process::Command::new("tmux").args(["list-panes", "-a", "-F", "#{pane_pid}"]).output() else {
        return set;
    };
    if !out.status.success() {
        return set;
    }
    for tok in String::from_utf8_lossy(&out.stdout).split_whitespace() {
        if let Ok(pid) = tok.parse::<i32>() {
            set.insert(pid);
        }
    }
    set
}

fn agent_fd_chat_id(pid: i32) -> Option<String> {
    let rd = fs::read_dir(format!("/proc/{pid}/fd")).ok()?;
    for ent in rd.flatten() {
        let Ok(target) = fs::read_link(ent.path()) else { continue };
        let text = target.to_string_lossy();
        if let Some(id) = chat_id_from_fd_path(&text).or_else(|| grok_session_id_from_fd_path(&text)) {
            return Some(id);
        }
    }
    None
}

fn agent_tty(pid: i32) -> String {
    fs::read_link(format!("/proc/{pid}/fd/0")).ok().and_then(|p| {
        let text = p.to_string_lossy().into_owned();
        if text.starts_with("/dev/") { Some(text) } else { None }
    }).unwrap_or_default()
}

pub fn list_live_agent_sessions(exclude_tmux: bool, now: Option<f64>) -> Vec<Value> {
    let pane_pids = if exclude_tmux { tmux_pane_pids() } else { std::collections::HashSet::new() };
    let now = now.unwrap_or_else(now_epoch);
    let Ok(rd) = fs::read_dir("/proc") else {
        return Vec::new();
    };
    let mut results = Vec::new();
    for ent in rd.flatten() {
        let Ok(pid) = ent.file_name().to_string_lossy().parse::<i32>() else { continue };
        let argv = proc_cmdline(pid);
        let is_grok = is_grok_agent_argv(&argv);
        let is_cursor = is_cursor_agent_argv(&argv);
        if !is_grok && !is_cursor {
            continue;
        }
        if exclude_tmux && pid_under_tmux(pid, &pane_pids) {
            continue;
        }
        let Some(chat_id) = chat_id_from_agent_argv(&argv).or_else(|| agent_fd_chat_id(pid)) else { continue };
        let start_ts = fs::metadata(format!("/proc/{pid}")).ok().map(|m| m.modified().ok().and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok()).map(|d| d.as_secs_f64()).unwrap_or(now)).unwrap_or(now);
        let mut session_name = super::resume::resolve_resume_session_name(&chat_id, &[]);
        if session_name.starts_with("resume-") || session_name.starts_with("agent-resumed-") || session_name.starts_with("none-") {
            session_name = chat_id.chars().take(8).collect();
        }
        let meta = load_session_metadata(&session_name).unwrap_or_else(|| json!({}));
        let prompt = meta.get("prompt").and_then(|v| v.as_str()).unwrap_or("").to_string();
        let tier = meta.get("tier").and_then(|v| v.as_str()).unwrap_or("agent");
        let model = meta.get("model").and_then(|v| v.as_str()).unwrap_or("-");
        let engine = meta.get("engine").and_then(|v| v.as_str()).filter(|s| !s.is_empty()).unwrap_or(if is_grok { "grok" } else { "cursor" });
        let label = meta.get("label").and_then(|v| v.as_str()).filter(|s| !s.is_empty()).unwrap_or(&session_name).to_string();
        results.push(json!({
            "session": session_name,
            "label": label,
            "name": session_name,
            "tier": format_active_tier(tier, "agent"),
            "model": model,
            "engine": engine,
            "elapsed": format_duration(now - start_ts),
            "log_file": get_log_path(&session_name).display().to_string(),
            "prompt": prompt,
            "chat_id": chat_id,
            "source": "agent",
            "pid": pid,
            "tty": agent_tty(pid),
            "started": start_ts,
            "watchdog": "",
            "until": "",
        }));
    }
    results
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn argv_chat_clocks_and_table() {
        assert!(is_cursor_agent_argv(&["/usr/bin/cursor-agent".into(), "index.js".into()]));
        assert!(is_cursor_agent_argv(&["agent".into(), "/opt/agent/index.js".into()]));
        assert!(!is_cursor_agent_argv(&["bash".into()]));
        let id = "12345678-abcd-abcd-abcd-1234567890ab";
        assert_eq!(chat_id_from_agent_argv(&["agent".into(), "--resume".into(), id.into()]).as_deref(), Some(id));
        assert_eq!(chat_id_from_fd_path(&format!("/root/.cursor/chats/{id}/store.db")).as_deref(), Some(id));
        assert!(chat_id_from_fd_path("/tmp/other").is_none());
        assert_eq!(format_active_tier("resume", "tmux"), "none");
        assert_eq!(format_active_tier("cheap", "agent"), "agent");
        let mut rows = vec![json!({"started": 1_000.0, "watchdog": "30m", "source": "tmux"})];
        let ticked = tick_session_clocks(&mut rows, Some(1_060.0));
        assert!(ticked[0]["elapsed"].as_str().unwrap().contains('s') || ticked[0]["elapsed"].as_str().unwrap().contains('m'));
        assert!(!ticked[0]["until"].as_str().unwrap().is_empty());
        let table = render_session_table(&[json!({"label":"job","tier":"cheap","model":"auto","elapsed":"1m","log_file":"/tmp/x"})]);
        assert!(table.contains("job"));
        assert_eq!(render_session_table(&[]), "No active arouter sessions.");
    }
}
