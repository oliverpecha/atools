//! Chrome-stripped live capture for asessions and afleet live screens.

use std::fs;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::process::Command;

use crate::pane::{approval_overlay_live, question_overlay_live};

fn strip_ansi(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut chars = text.chars().peekable();
    while let Some(ch) = chars.next() {
        if ch != '\u{1b}' {
            out.push(ch);
            continue;
        }
        match chars.next() {
            Some(']') => {
                for c in chars.by_ref() {
                    if c == '\u{7}' {
                        break;
                    }
                }
            }
            Some('[') => {
                for c in chars.by_ref() {
                    if c.is_ascii_alphabetic() || c == '~' {
                        break;
                    }
                }
            }
            _ => {}
        }
    }
    out
}

fn resolve_cr(text: &str) -> String {
    text.lines().map(|ln| ln.rsplit('\r').next().unwrap_or(ln)).collect::<Vec<_>>().join("\n")
}

fn is_chrome_line(line: &str) -> bool {
    let s = line.trim();
    if s.is_empty() || s.chars().all(|c| "─━═╭╮╰╯│┌┐└┘├┤┬┴┼ \t".contains(c)) {
        return true;
    }
    let low = s.to_ascii_lowercase();
    if ["type a message", "ask a follow-up", "send a message", "add a follow-up", "ctrl+c", "ctrl+b", "shift+tab", "alt+", "bypasspermissions", "permission-mode", "? for shortcuts", "[enter/r] resume", "follow-ups:"]
        .iter()
        .any(|k| low.contains(k))
        || ((low.contains("token") || low.contains("context")) && low.contains('%'))
    {
        return true;
    }
    let bare = s.trim_matches(|c| c == '│' || c == '|').trim();
    if bare == "❯" || bare == ">" || ((s.starts_with('•') || s.starts_with('·') || s.starts_with('*')) && s.len() < 80) {
        return true;
    }
    (s.starts_with('╭') || s.starts_with('╰') || s.starts_with('│') || s.starts_with('┌') || s.starts_with('└')) && (s.contains('>') || s.contains('│') || s.contains('─'))
}

pub fn strip_tui_footer_chrome(text: &str) -> String {
    let raw = resolve_cr(&strip_ansi(text));
    let mut lines: Vec<String> = raw.lines().map(|ln| ln.trim_end().to_string()).collect();
    if !(approval_overlay_live(&raw) || question_overlay_live(&raw)) {
        while lines.last().is_some_and(|ln| is_chrome_line(ln)) {
            lines.pop();
        }
        if let Some(idx) = lines.iter().rposition(|ln| ln.trim().eq_ignore_ascii_case("follow-ups:")) {
            if lines[idx + 1..].iter().all(|ln| ln.trim().is_empty() || ln.trim().starts_with('•')) {
                lines.truncate(idx);
            }
        }
        while lines.last().is_some_and(|ln| is_chrome_line(ln)) {
            lines.pop();
        }
    }
    let mut collapsed = Vec::new();
    let mut blank = 0;
    for ln in lines {
        if ln.trim().is_empty() {
            blank += 1;
            if blank <= 1 {
                collapsed.push(String::new());
            }
        } else {
            blank = 0;
            collapsed.push(ln);
        }
    }
    while collapsed.first().is_some_and(|ln| ln.trim().is_empty()) {
        collapsed.remove(0);
    }
    while collapsed.last().is_some_and(|ln| ln.trim().is_empty()) {
        collapsed.pop();
    }
    collapsed.join("\n")
}

fn euid() -> u32 {
    fs::read_to_string("/proc/self/status")
        .ok()
        .and_then(|t| t.lines().find(|l| l.starts_with("Uid:")).and_then(|l| l.split_whitespace().nth(2)?.parse().ok()))
        .unwrap_or(1)
}

pub fn tmux_socket_for_session(session: &str, owner_uid: Option<u32>) -> Option<PathBuf> {
    if session.is_empty() {
        return None;
    }
    let has = |sock: Option<&Path>| {
        let mut cmd = Command::new("tmux");
        if let Some(s) = sock {
            cmd.args(["-S", &s.display().to_string()]);
        }
        cmd.args(["has-session", "-t", session]).output().map(|o| o.status.success()).unwrap_or(false)
    };
    if has(None) {
        return None;
    }
    if let Some(uid) = owner_uid {
        let sock = PathBuf::from(format!("/tmp/tmux-{uid}/default"));
        if sock.exists() && has(Some(&sock)) {
            return Some(sock);
        }
    }
    if euid() == 0 {
        if let Ok(rd) = fs::read_dir("/tmp") {
            for ent in rd.flatten() {
                if ent.file_name().to_string_lossy().starts_with("tmux-") {
                    let sock = ent.path().join("default");
                    if sock.exists() && has(Some(&sock)) {
                        return Some(sock);
                    }
                }
            }
        }
    }
    None
}

pub fn capture_tmux_pane(session: &str, owner_uid: Option<u32>) -> String {
    if session.is_empty() {
        return String::new();
    }
    let mut cmd = Command::new("tmux");
    if let Some(s) = tmux_socket_for_session(session, owner_uid) {
        cmd.args(["-S", &s.display().to_string()]);
    }
    cmd.args(["capture-pane", "-p", "-J", "-S", "-90", "-t", session]);
    match cmd.output() {
        Ok(out) if out.status.success() => String::from_utf8_lossy(&out.stdout).into_owned(),
        _ => String::new(),
    }
}

fn tail_file(path: &Path, nbytes: u64) -> String {
    let Ok(mut fh) = fs::File::open(path) else { return String::new() };
    let len = fh.metadata().map(|m| m.len()).unwrap_or(0);
    if len > nbytes {
        let _ = fh.seek(SeekFrom::End(-(nbytes as i64)));
    }
    let mut buf = Vec::new();
    let _ = fh.read_to_end(&mut buf);
    String::from_utf8_lossy(&buf).into_owned()
}

pub fn capture_session_live_text(session: &str, log_file: Option<&Path>, owner_uid: Option<u32>) -> String {
    let pane = capture_tmux_pane(session, owner_uid);
    if !pane.trim().is_empty() {
        return pane;
    }
    log_file.filter(|p| p.is_file()).map(|p| resolve_cr(&strip_ansi(&tail_file(p, 8192)))).unwrap_or_default()
}

pub fn live_preview_text(session: &str, log_file: Option<&Path>, owner_uid: Option<u32>, max_lines: usize, max_chars: usize) -> String {
    let body = strip_tui_footer_chrome(&capture_session_live_text(session, log_file, owner_uid));
    let lines: Vec<&str> = body.lines().collect();
    let start = lines.len().saturating_sub(max_lines.max(1));
    let mut text = lines[start..].join("\n");
    if text.chars().count() > max_chars {
        text = text.chars().rev().take(max_chars).collect::<String>().chars().rev().collect();
    }
    text
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strips_grok_footer_keeps_assistant_output() {
        let pane = "I'll inspect the failing test and patch the parser.\n  $ pytest -q test/foo.py\n  3 passed\n╭──────────────────────────────────────╮\n│ Type a message                       │\n╰──────────────────────────────────────╯\n  Ctrl+C interrupt  Shift+Tab permission-mode\n  grok-4  12% context\nFollow-ups:\n  • Add tests\n  • Explain the change\n";
        let cleaned = strip_tui_footer_chrome(pane);
        assert!(cleaned.contains("failing test"));
        assert!(cleaned.contains("3 passed"));
        assert!(!cleaned.to_lowercase().contains("type a message"));
        assert!(!cleaned.to_lowercase().contains("follow-ups:"));
        assert!(!cleaned.contains("Ctrl+C"));
    }
}
