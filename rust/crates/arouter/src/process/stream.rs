//! Pane echo, log filtering, attach, kill, and tail.

use std::collections::HashSet;
use std::fs;
use std::process::Command;
use std::sync::OnceLock;

use regex::Regex;
use serde_json::Value;

use super::agents::render_session_table;
use super::store::{
    cleanup_session_metadata, get_exit_path, get_log_path, get_sessions_root, is_legacy_flat_test_mode, list_active_tmux_sessions, load_session_metadata,
    record_exit, wait_pids_gone,
};
use crate::io_util::{writeln_stderr, writeln_stdout};
use atools_tmux::tmux_io::capture_pane;

pub use super::stream_live::attach_session;

fn snapshot_ansi_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9:;<=>?]*[@-~]|\x1b[@-Z\\-_]").expect("ansi"))
}

fn log_ansi_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\x1b\[[0-9;?]*[A-Za-z]").expect("log ansi"))
}

fn braille_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^\s*[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]").expect("braille"))
}

pub fn echo_pop_word(line_buf: &mut Vec<char>) -> String {
    let mut n = 0usize;
    while line_buf.last().is_some_and(|c| *c == ' ' || *c == '\t') {
        line_buf.pop();
        n += 1;
    }
    while line_buf.last().is_some_and(|c| *c != ' ' && *c != '\t') {
        line_buf.pop();
        n += 1;
    }
    "\u{8} \u{8}".repeat(n)
}

pub fn echo_forwarded_keys(key_bytes: &[u8], mut line_buf: Option<&mut Vec<char>>) -> String {
    let mut out = String::new();
    let mut i = 0usize;
    while i < key_bytes.len() {
        if key_bytes[i] == 0x17 || (key_bytes[i] == 0x1b && i + 1 < key_bytes.len() && matches!(key_bytes[i + 1], 0x7f | 0x08)) {
            if key_bytes[i] == 0x1b {
                i += 2;
            } else {
                i += 1;
            }
            if let Some(buf) = line_buf.as_deref_mut() {
                out.push_str(&echo_pop_word(buf));
            }
            continue;
        }
        if key_bytes[i] == 0x1b {
            i += 1;
            if i < key_bytes.len() && matches!(key_bytes[i], b'[' | b'O') {
                i += 1;
                while i < key_bytes.len() && !(0x40..=0x7e).contains(&key_bytes[i]) {
                    i += 1;
                }
                if i < key_bytes.len() {
                    i += 1;
                }
            }
            continue;
        }
        let ch = if key_bytes[i] >= 0xC0 {
            let start = i;
            i += 1;
            while i < key_bytes.len() && (0x80..=0xBF).contains(&key_bytes[i]) {
                i += 1;
            }
            String::from_utf8_lossy(&key_bytes[start..i]).into_owned()
        } else {
            let c = key_bytes[i] as char;
            i += 1;
            c.to_string()
        };
        if ch == "\r" || ch == "\n" {
            out.push('\n');
            if let Some(buf) = line_buf.as_deref_mut() {
                buf.clear();
            }
        } else if ch == "\u{7f}" || ch == "\u{8}" {
            out.push_str("\u{8} \u{8}");
            if let Some(buf) = line_buf.as_deref_mut() {
                buf.pop();
            }
        } else if ch == "\t" || ch.chars().all(|c| c.is_whitespace() || !c.is_control()) {
            out.push_str(&ch);
            if let Some(buf) = line_buf.as_deref_mut() {
                buf.extend(ch.chars());
            }
        }
    }
    out
}

pub fn strip_snapshot(raw: &str) -> String {
    let text = snapshot_ansi_re().replace_all(raw, "");
    let mut lines: Vec<&str> = text.lines().map(|ln| ln.trim_end()).collect();
    while lines.first().is_some_and(|l| l.trim().is_empty()) {
        lines.remove(0);
    }
    while lines.last().is_some_and(|l| l.trim().is_empty()) {
        lines.pop();
    }
    lines.join("\n").trim_end().to_string()
}

pub fn pane_snapshot_text(session_name: &str) -> String {
    let mut raw = capture_pane(session_name);
    if raw.trim().is_empty() {
        if let Ok(res) = Command::new("tmux").args(["capture-pane", "-p", "-J", "-S", "-80", "-t", session_name]).output() {
            if res.status.success() {
                raw = String::from_utf8_lossy(&res.stdout).into_owned();
            }
        }
    }
    strip_snapshot(&raw)
}

pub fn filter_console_log(raw: &str) -> String {
    let mut out = String::new();
    let mut prev_spinner = false;
    for raw_line in raw.split_inclusive('\n') {
        let had_nl = raw_line.ends_with('\n');
        let body = raw_line.trim_end_matches(['\n', '\r']);
        let body = if body.contains('\r') {
            body.split('\r').rfind(|p| !p.is_empty()).unwrap_or("")
        } else {
            body
        };
        let plain = log_ansi_re().replace_all(body, "");
        if braille_re().is_match(&plain) {
            continue;
        }
        let is_spinner = plain.contains("(Ctrl+C to interrupt)");
        if is_spinner && prev_spinner {
            continue;
        }
        prev_spinner = is_spinner;
        out.push_str(body);
        if had_nl {
            out.push('\n');
        }
    }
    out
}

pub fn print_sessions() -> i32 {
    let sessions = running_sessions();
    writeln_stdout(&render_session_table(&sessions))
}

pub fn running_sessions() -> Vec<Value> {
    let active = list_active_tmux_sessions();
    let now = crate::io_util::now_epoch();
    if is_legacy_flat_test_mode() {
        let meta = super::store::resolve_metadata_dir();
        if meta.exists() {
            if let Ok(rd) = fs::read_dir(&meta) {
                for ent in rd.flatten() {
                    let name = ent.file_name().to_string_lossy().to_string();
                    let sess = name.strip_suffix(".run.sh").or_else(|| name.strip_suffix(".boot.sh")).or_else(|| name.strip_suffix(".exit.tmp"));
                    if let Some(sess) = sess {
                        if !active.contains_key(sess) {
                            let _ = fs::remove_file(ent.path());
                        }
                    }
                }
            }
        }
    }
    let mut results = Vec::new();
    for (name, created) in &active {
        let meta = load_session_metadata(name);
        let log_file = get_log_path(name);
        if meta.is_none() && !log_file.exists() && !name.starts_with("arun-") {
            continue;
        }
        results.push(super::agents::session_row_from_meta(name, meta.as_ref(), *created, now));
    }
    let is_hex_uuidish = |s: &str| -> bool {
        let clean: String = s.chars().filter(|c| *c != '-').collect();
        clean.len() >= 16 && clean.chars().all(|c| c.is_ascii_hexdigit())
    };
    let mut seen_sessions: HashSet<String> = HashSet::new();
    let mut seen_cids: HashSet<String> = HashSet::new();
    for row in &results {
        if let Some(cid) = row.get("chat_id").and_then(|v| v.as_str()).filter(|s| !s.is_empty()) {
            let low = cid.to_ascii_lowercase();
            seen_cids.insert(low.clone());
            if is_hex_uuidish(&low) {
                seen_cids.insert(low.chars().take(8).collect());
            }
        }
        if let Some(sess) = row.get("session").and_then(|v| v.as_str()).filter(|s| !s.is_empty()) {
            let low = sess.to_ascii_lowercase();
            seen_sessions.insert(low.clone());
            if is_hex_uuidish(&low) {
                seen_cids.insert(low.chars().take(8).collect());
            }
        }
    }
    for live in super::foreground::list_live_foreground_sessions(now) {
        let key = live.get("session").and_then(|v| v.as_str()).unwrap_or("").trim().to_ascii_lowercase();
        if !key.is_empty() && seen_sessions.contains(&key) {
            continue;
        }
        if !key.is_empty() {
            seen_sessions.insert(key);
        }
        results.push(live);
    }
    for live in super::agents::list_live_agent_sessions(true, Some(now)) {
        let cid = live.get("chat_id").and_then(|v| v.as_str()).unwrap_or("").trim().to_ascii_lowercase();
        let cid8: String = cid.chars().take(8).collect();
        let key = live.get("session").and_then(|v| v.as_str()).unwrap_or("").trim().to_ascii_lowercase();
        if (!cid.is_empty() && (seen_cids.contains(&cid) || (is_hex_uuidish(&cid) && seen_cids.contains(&cid8))))
            || (!key.is_empty() && (seen_sessions.contains(&key) || (key.len() == 8 && key.chars().all(|c| c.is_ascii_hexdigit()) && seen_cids.contains(&key))))
        {
            continue;
        }
        if !cid.is_empty() {
            seen_cids.insert(cid.clone());
            if is_hex_uuidish(&cid) {
                seen_cids.insert(cid8);
            }
        }
        if !key.is_empty() {
            seen_sessions.insert(key);
        }
        results.push(live);
    }
    results
}

pub fn tail_logs(session_name: &str, follow: bool) -> i32 {
    let mut log_path = get_log_path(session_name);
    if !log_path.exists() && !is_legacy_flat_test_mode() {
        if let Some(found) = resolve_log_by_scan(session_name) {
            match found {
                Ok(p) => log_path = p,
                Err(msg) => {
                    let _ = writeln_stderr(&msg);
                    return 1;
                }
            }
        }
    }
    if !log_path.exists() {
        let _ = writeln_stderr(&format!("🚨 [ERROR] Log file not found: {}", log_path.display()));
        return 1;
    }
    if follow {
        let status = Command::new("tail").args(["-f", &log_path.display().to_string()]).status();
        let _ = status;
        return 0;
    }
    let raw = String::from_utf8_lossy(&fs::read(&log_path).unwrap_or_default()).into_owned();
    let filtered = filter_console_log(&raw);
    let _ = writeln_stdout(filtered.trim_end_matches('\n'));
    let auth = log_path.parent().map(|p| p.join("authoritative.log"));
    if let Some(auth) = auth {
        if auth.is_file() && fs::metadata(&auth).map(|m| m.len() > 0).unwrap_or(false) {
            if let Some(parent) = log_path.parent() {
                if let Ok(text) = fs::read_to_string(parent.join("meta.json")) {
                    if let Ok(meta) = serde_json::from_str::<Value>(&text) {
                        if let Some(prompt) = meta.get("prompt").and_then(|v| v.as_str()) {
                            let _ = writeln_stdout(&format!("\n--- DISPATCH PROMPT ---\n{}", prompt.trim()));
                        }
                    }
                }
            }
            let _ = writeln_stdout("\n--- L2 AUTHORITATIVE POD LOG ---");
            let bytes = fs::read(&auth).unwrap_or_default();
            let text = String::from_utf8_lossy(&bytes);
            let _ = writeln_stdout(filter_console_log(&text).trim_end());
        }
    }
    0
}

fn resolve_log_by_scan(clean: &str) -> Option<Result<std::path::PathBuf, String>> {
    let root = get_sessions_root();
    if clean.is_empty() || !root.is_dir() {
        return None;
    }
    let active = list_active_tmux_sessions();
    let mut exact = Vec::new();
    let mut prefix = Vec::new();
    let rd = fs::read_dir(&root).ok()?;
    for ent in rd.flatten() {
        let meta_file = ent.path().join("meta.json");
        let Ok(text) = fs::read_to_string(&meta_file) else { continue };
        let Ok(data) = serde_json::from_str::<Value>(&text) else { continue };
        let lbl = data.get("label").or_else(|| data.get("session")).and_then(|v| v.as_str()).unwrap_or("");
        let cid = data.get("id").and_then(|v| v.as_str()).unwrap_or(&ent.file_name().to_string_lossy()).to_string();
        let esid = data.get("engine_session_id").or_else(|| data.get("chat_id")).and_then(|v| v.as_str()).unwrap_or("");
        let clog = ent.path().join("console.log");
        if !clog.is_file() {
            continue;
        }
        let rec = (active.contains_key(lbl), lbl.to_string(), cid.clone(), clog);
        if clean == lbl || clean == cid || clean == esid || clean.eq_ignore_ascii_case(&cid) {
            exact.push(rec);
        } else if lbl.starts_with(clean) || cid.to_ascii_lowercase().starts_with(&clean.to_ascii_lowercase()) || (!esid.is_empty() && esid.starts_with(clean)) {
            prefix.push(rec);
        }
    }
    let pool = if exact.is_empty() { prefix } else { exact };
    if pool.is_empty() {
        return None;
    }
    let distinct_cids: std::collections::HashSet<_> = pool.iter().map(|m| m.2.clone()).collect();
    let distinct_labels: std::collections::HashSet<_> = pool.iter().filter(|m| !m.1.is_empty()).map(|m| m.1.clone()).collect();
    let active_pool: Vec<_> = pool.iter().filter(|m| m.0).collect();
    if distinct_cids.len() == 1 || distinct_labels.len() <= 1 {
        return Some(Ok(pool[0].3.clone()));
    }
    if active_pool.len() == 1 {
        return Some(Ok(active_pool[0].3.clone()));
    }
    let cands = pool.iter().take(6).map(|m| format!("{} [{}]", if m.1.is_empty() { "-" } else { &m.1 }, m.2.chars().take(8).collect::<String>())).collect::<Vec<_>>().join(", ");
    Some(Err(format!("🚨 [ERROR] Ambiguous session '{clean}'. Matches: {cands}")))
}

pub fn kill_session(session_name: &str, manual: bool) -> i32 {
    let active = list_active_tmux_sessions();
    let mut name = session_name.to_string();
    if !active.contains_key(&name) {
        if let Some(meta) = load_session_metadata(&name) {
            if let Some(label) = meta.get("label").and_then(|v| v.as_str()) {
                if active.contains_key(label) {
                    name = label.to_string();
                }
            }
        }
    }
    let msg = if manual {
        format!("❌ Session '{name}' manually terminated.")
    } else {
        format!("✅ Session '{name}' terminated.")
    };
    if !active.contains_key(&name) {
        cleanup_session_metadata(&name);
        if get_log_path(&name).exists() {
            let _ = writeln_stdout(&format!("✅ Session '{name}' has already finished."));
            return 0;
        }
        let _ = writeln_stderr(&format!("⚠️  [WARN] No active session found named '{name}'."));
        return 1;
    }
    let panes = Command::new("tmux").args(["list-panes", "-t", &name, "-F", "#{pane_pid}"]).output();
    let pids = panes.ok().map(|o| String::from_utf8_lossy(&o.stdout).lines().map(|s| s.trim().to_string()).filter(|s| !s.is_empty()).collect::<Vec<_>>()).unwrap_or_default();
    for pid in &pids {
        let _ = Command::new("kill").args(["-15", pid]).status();
    }
    let killed = Command::new("tmux").args(["kill-session", "-t", &name]).output();
    match killed {
        Ok(out) if !out.status.success() => {
            let err = String::from_utf8_lossy(&out.stderr).to_string();
            let low = err.to_ascii_lowercase();
            if ["no server running", "can't find session", "no current target", "server exited unexpectedly"].iter().any(|k| low.contains(k)) {
                if wait_pids_gone(&pids, std::time::Duration::from_secs(2)) {
                    let _ = record_exit(&name, 143, true);
                }
                cleanup_session_metadata(&name);
                let _ = writeln_stdout(&msg);
                return 0;
            }
            let _ = writeln_stderr(&format!("🚨 [ERROR] Failed to kill session '{name}': {err}"));
            1
        }
        Ok(_) => {
            for pid in &pids {
                let _ = Command::new("kill").args(["-9", pid]).status();
            }
            if wait_pids_gone(&pids, std::time::Duration::from_secs(2)) {
                let _ = record_exit(&name, 143, true);
            } else {
                let exit_path = get_exit_path(&name);
                let _ = fs::remove_file(&exit_path);
                let _ = fs::remove_file(exit_path.with_extension("tmp"));
            }
            cleanup_session_metadata(&name);
            let _ = writeln_stdout(&msg);
            0
        }
        Err(err) => {
            let _ = writeln_stderr(&format!("🚨 [ERROR] Failed to kill session '{name}': {err}"));
            1
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn echo_and_log_filter() {
        let mut buf = vec!['h', 'i', ' ', 'y', 'o'];
        let popped = echo_pop_word(&mut buf);
        assert_eq!(buf, vec!['h', 'i', ' ']);
        assert_eq!(popped, "\u{8} \u{8}\u{8} \u{8}");
        let mut line = Vec::new();
        let echoed = echo_forwarded_keys(b"ab\x7f\r", Some(&mut line));
        assert!(echoed.contains('\n'));
        assert!(line.is_empty());
        let raw = "\u{1b}[31mhello\rworld\n⠋ spinning\nwait (Ctrl+C to interrupt)\nwait (Ctrl+C to interrupt)\n";
        let filtered = filter_console_log(raw);
        assert!(filtered.contains("world"));
        assert!(!filtered.contains('⠋'));
        assert_eq!(filtered.matches("Ctrl+C").count(), 1);
        let snap = strip_snapshot("\n\u{1b}[0mhello  \n\n");
        assert_eq!(snap, "hello");
    }
}
