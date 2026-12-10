//! Detect an idle Goose pane after an empty assistant turn and nudge it.

use std::env;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::OnceLock;
use std::thread;
use std::time::Duration;

use regex::Regex;
use rusqlite::{Connection, OpenFlags};

use crate::hooks::emit_empty_turn_exhausted;

pub const NUDGE_TEXT: &str = "Your previous turn returned an empty response. Continue executing your task from where you left off.";
pub const IDLE_CONFIRM_POLLS: u32 = 2;

fn out_zero_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)out\s+0\)").expect("out zero"))
}

fn zero_tokens_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)\bin\s+0\s*,\s*out\s+0\)").expect("zero tokens"))
}

fn cost_line_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)Cost:\s*\$[0-9.]+\s+USD\s*\([^\n]*out\s+\d+\)").expect("cost line"))
}

fn goose_sid_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\b(\d{8}_\d+)\b").expect("goose sid"))
}

pub fn max_retries() -> i64 {
    env::var("ATOOLS_EMPTY_TURN_MAX_RETRIES")
        .ok()
        .and_then(|s| s.parse().ok())
        .unwrap_or(2)
}

pub fn poll_seconds() -> f64 {
    env::var("ATOOLS_EMPTY_TURN_POLL_S")
        .ok()
        .and_then(|s| s.parse().ok())
        .unwrap_or(5.0)
}

pub fn goose_db_path() -> PathBuf {
    env::var_os("GOOSE_SESSIONS_DB")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            let mut p = env::var_os("HOME").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("."));
            p.push(".local/share/goose/sessions/sessions.db");
            p
        })
}

pub fn find_goose_session_id_in_text(text: &str) -> String {
    goose_sid_re()
        .captures(text)
        .and_then(|c| c.get(1))
        .map(|m| m.as_str().to_string())
        .unwrap_or_default()
}

/// Signature when the pane is idle at `>` immediately after an empty assistant turn.
pub fn looks_empty_turn_idle(pane: &str, db_empty_sig: &str) -> String {
    if pane.is_empty() {
        return String::new();
    }
    let lines: Vec<String> = pane
        .lines()
        .filter(|ln| !ln.trim().is_empty())
        .map(|ln| ln.trim_end().to_string())
        .collect();
    if lines.is_empty() {
        return String::new();
    }
    let start = lines.len().saturating_sub(3);
    let waiting = lines[start..].iter().any(|ln| {
        let t = ln.trim();
        t == ">" || t.starts_with("> Enter to send")
    });
    if !waiting {
        return String::new();
    }
    if !atools_tmux::pane::extract_pane_error(pane, "", "goose").is_empty() {
        return String::new();
    }
    let tail_start = lines.len().saturating_sub(8);
    let tail = lines[tail_start..].join("\n");
    if zero_tokens_re().is_match(&tail) {
        return String::new();
    }
    if out_zero_re().is_match(&tail) {
        if let Some(m) = cost_line_re().find(&tail) {
            return m.as_str().to_string();
        }
        let n = tail.len();
        return tail[n.saturating_sub(80)..].to_string();
    }
    if cost_line_re().is_match(&tail) && !db_empty_sig.is_empty() {
        return db_empty_sig.to_string();
    }
    String::new()
}

fn open_sqlite_ro(path: &Path) -> Result<Connection, rusqlite::Error> {
    let conn = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )?;
    conn.busy_timeout(Duration::from_millis(5000))?;
    Ok(conn)
}

pub fn db_last_turn_empty_sig(goose_sid: &str) -> String {
    if goose_sid.is_empty() {
        return String::new();
    }
    let db = goose_db_path();
    if !db.is_file() {
        return String::new();
    }
    let Ok(conn) = open_sqlite_ro(&db) else {
        return String::new();
    };
    let Some(rows) = crate::goose_sqlite::query_rows(
        &conn,
        "SELECT id, role, IFNULL(content_json,'') FROM messages WHERE session_id = ?1 ORDER BY id DESC LIMIT 1",
        &[&goose_sid],
    ) else {
        return String::new();
    };
    let Some(cols) = rows.first() else {
        return String::new();
    };
    if cols.len() < 3 {
        return String::new();
    }
    let id = cols[0].as_str();
    let role = cols[1].as_str();
    let content = cols[2].trim();
    if role == "assistant" && content == "[]" {
        format!("db_empty:{goose_sid}:{id}")
    } else {
        String::new()
    }
}

pub fn capture_pane_tail(session: &str) -> String {
    let Ok(res) = Command::new("tmux")
        .args(["capture-pane", "-t", session, "-p", "-S", "-14"])
        .output()
    else {
        return String::new();
    };
    if res.status.success() {
        String::from_utf8_lossy(&res.stdout).into_owned()
    } else {
        String::new()
    }
}

pub fn send_nudge(session: &str) -> bool {
    let Ok(first) = Command::new("tmux")
        .args(["send-keys", "-t", session, "-l", NUDGE_TEXT])
        .status()
    else {
        return false;
    };
    if !first.success() {
        return false;
    }
    thread::sleep(Duration::from_millis(150));
    Command::new("tmux")
        .args(["send-keys", "-t", session, "Enter"])
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

pub fn notify_exhausted(session: &str, retries: i64) {
    emit_empty_turn_exhausted(session, retries);
}

/// One poll step used by the guard loop and by tests. Returns the new signature state.
pub struct GuardState {
    pub seen_sig: String,
    pub stable_hits: u32,
    pub retries_for_sig: i64,
    pub alerted_sig: String,
    pub total_retries: i64,
    pub goose_sid: String,
}

impl GuardState {
    pub fn new(goose_sid: &str) -> Self {
        Self {
            seen_sig: String::new(),
            stable_hits: 0,
            retries_for_sig: 0,
            alerted_sig: String::new(),
            total_retries: 0,
            goose_sid: goose_sid.to_string(),
        }
    }
}

pub enum GuardStep {
    Continue,
    Exit,
}

/// Advance one observation of pane text. `nudge` is invoked when a retry should be sent.
pub fn step_guard(state: &mut GuardState, pane: &str, nudge: &mut dyn FnMut(&str) -> bool) -> GuardStep {
    if pane.is_empty() {
        return GuardStep::Exit;
    }
    if state.goose_sid.is_empty() {
        state.goose_sid = find_goose_session_id_in_text(pane);
    }
    let db_sig = if state.goose_sid.is_empty() {
        String::new()
    } else {
        db_last_turn_empty_sig(&state.goose_sid)
    };
    let sig = looks_empty_turn_idle(pane, &db_sig);
    if sig.is_empty() {
        state.stable_hits = 0;
        return GuardStep::Continue;
    }
    if sig != state.seen_sig {
        state.seen_sig = sig;
        state.stable_hits = 1;
        state.retries_for_sig = 0;
        return GuardStep::Continue;
    }
    state.stable_hits += 1;
    if state.stable_hits < IDLE_CONFIRM_POLLS {
        return GuardStep::Continue;
    }
    let max = max_retries();
    if state.retries_for_sig >= max {
        if state.alerted_sig != sig {
            notify_exhausted("session", state.retries_for_sig);
            state.alerted_sig = sig;
        }
        return GuardStep::Continue;
    }
    if nudge("session") {
        state.retries_for_sig += 1;
        state.total_retries += 1;
        state.stable_hits = 0;
    }
    GuardStep::Continue
}

pub fn run_guard(session: &str, goose_sid: &str) -> i32 {
    if session.is_empty() || max_retries() <= 0 {
        return 0;
    }
    let mut state = GuardState::new(goose_sid);
    let cap = max_retries().saturating_mul(3).max(0) as u64;
    let mut loops = 0u64;
    while loops < cap {
        loops += 1;
        let secs = poll_seconds();
        if secs > 0.0 {
            thread::sleep(Duration::from_secs_f64(secs));
        }
        let pane = capture_pane_tail(session);
        let mut nudger = |s: &str| send_nudge(s);
        // The loop in Python uses the real session name for the nudge.
        let step = step_with_session(&mut state, &pane, session, &mut nudger);
        if matches!(step, GuardStep::Exit) {
            return 0;
        }
        if state.total_retries > 0 && state.stable_hits == 0 {
            thread::sleep(Duration::from_secs_f64(poll_seconds() * 2.0));
        }
    }
    0
}

fn step_with_session(
    state: &mut GuardState,
    pane: &str,
    session: &str,
    nudge: &mut dyn FnMut(&str) -> bool,
) -> GuardStep {
    if pane.is_empty() {
        return GuardStep::Exit;
    }
    if state.goose_sid.is_empty() {
        state.goose_sid = find_goose_session_id_in_text(pane);
    }
    let db_sig = if state.goose_sid.is_empty() {
        String::new()
    } else {
        db_last_turn_empty_sig(&state.goose_sid)
    };
    let sig = looks_empty_turn_idle(pane, &db_sig);
    if sig.is_empty() {
        state.stable_hits = 0;
        return GuardStep::Continue;
    }
    if sig != state.seen_sig {
        state.seen_sig = sig;
        state.stable_hits = 1;
        state.retries_for_sig = 0;
        return GuardStep::Continue;
    }
    state.stable_hits += 1;
    if state.stable_hits < IDLE_CONFIRM_POLLS {
        return GuardStep::Continue;
    }
    if state.retries_for_sig >= max_retries() {
        if state.alerted_sig != sig {
            notify_exhausted(session, state.retries_for_sig);
            state.alerted_sig = sig;
        }
        return GuardStep::Continue;
    }
    if nudge(session) {
        state.retries_for_sig += 1;
        state.total_retries += 1;
        state.stable_hits = 0;
    }
    GuardStep::Continue
}

pub fn main(args: &[String]) -> i32 {
    if args.len() < 2 || max_retries() <= 0 {
        return 0;
    }
    let sid = args.get(2).map(|s| s.as_str()).unwrap_or("");
    run_guard(&args[1], sid)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pane(body: &str) -> String {
        format!("{body}\n>\n")
    }

    #[test]
    fn empty_out_zero_signature() {
        let text = pane("Cost: $0.00 USD (in 12, out 0)");
        let sig = looks_empty_turn_idle(&text, "");
        assert!(sig.contains("out 0"), "{sig}");
        assert!(looks_empty_turn_idle("still working", "").is_empty());
        let zero = pane("Cost: $0.00 USD (in 0, out 0)");
        assert!(looks_empty_turn_idle(&zero, "").is_empty());
    }

    #[test]
    fn billed_but_db_empty_uses_signature() {
        let text = pane("Cost: $0.02 USD (in 10, out 20)");
        assert!(looks_empty_turn_idle(&text, "").is_empty());
        assert_eq!(looks_empty_turn_idle(&text, "db_empty:20260101_1:9"), "db_empty:20260101_1:9");
    }

    #[test]
    fn sid_extract_and_stable_nudge() {
        assert_eq!(find_goose_session_id_in_text("session 20261119_6 ready"), "20261119_6");
        let text = pane("Cost: $0.00 USD (in 3, out 0)");
        let mut state = GuardState::new("");
        let nudged = std::cell::Cell::new(0);
        let mut nudge = |_: &str| {
            nudged.set(nudged.get() + 1);
            true
        };
        assert!(matches!(step_guard(&mut state, &text, &mut nudge), GuardStep::Continue));
        assert_eq!(nudged.get(), 0);
        let _ = step_guard(&mut state, &text, &mut nudge);
        assert_eq!(nudged.get(), 1);
        assert!(matches!(step_guard(&mut state, "", &mut nudge), GuardStep::Exit));
    }
}
