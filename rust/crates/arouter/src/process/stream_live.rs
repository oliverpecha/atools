//! Interactive log streaming, follow-up wait, and live tmux attach.

use std::env;
use std::fs::File;
use std::io::{self, IsTerminal, Read, Seek, SeekFrom};
use std::process::{Command, Stdio};
use std::sync::OnceLock;
use std::thread;
use std::time::{Duration, Instant};

use regex::Regex;

use super::store::{get_log_path, list_active_tmux_sessions, load_session_metadata, read_exit_code};
use super::stream::{echo_forwarded_keys, kill_session};
use crate::hooks::emit_session_finished;
use crate::io_util::{write_stdout, writeln_stderr, writeln_stdout};
use atools_core::terminal::{is_simple_tty, palette, SimpleStreamFilter};
use atools_tmux::pane::pane_looks_idle_at_followup;
use atools_tmux::tmux_io::capture_pane;

pub const FOLLOWUP_WAIT_DEFAULT: f64 = 180.0;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum PauseAction {
    Ignore,
    Leave,
    Resume,
    Kill,
    KillManual,
    Sessions,
}

fn ansi_sanitize_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"\x1b\[3J|\x1b\](?:10|11|12);\?[^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[\?1004[hl]").expect("ansi sanitize")
    })
}

pub fn sanitize_stream_chunk(chunk: &str) -> String {
    ansi_sanitize_re().replace_all(chunk, "").into_owned()
}

pub fn stream_rule_width(simple: bool, columns: Option<usize>) -> usize {
    if !simple {
        return 77;
    }
    match columns {
        Some(cols) => cols.saturating_sub(1).clamp(10, 77),
        None => 40,
    }
}

pub fn stream_header(session: &str, tier: &str, model: &str, watchdog: &str, rule_w: usize) -> String {
    format!("\n🚀 [{session}] tier: {tier} | model: {model} | watchdog: {watchdog} (Ctrl+C to manage)\n{}\n", "─".repeat(rule_w))
}

pub fn format_finished_banner(session_name: &str, sha: Option<&str>, final_msg: Option<&str>) -> String {
    let c = palette();
    let sha = sha.unwrap_or("");
    let mut out = String::new();
    out.push('\n');
    out.push_str(&"=".repeat(77));
    out.push('\n');
    if !session_name.is_empty() && !sha.is_empty() && session_name != sha {
        out.push_str(&format!("✅ [arouter] Session {session_name} / {sha} finished.\n"));
    } else if !sha.is_empty() {
        out.push_str(&format!("✅ [arouter] Session {sha} finished.\n"));
    } else {
        out.push_str(&format!("✅ [arouter] Session {session_name} finished.\n"));
    }
    out.push_str(&"─".repeat(77));
    out.push('\n');
    if let Some(msg) = final_msg.map(str::trim).filter(|m| !m.is_empty()) {
        out.push_str(&format!("{bold}{cyan}🤖 [FINAL RESULT]{reset}\n", bold = c.bold, cyan = c.bold_cyan, reset = c.reset));
        for line in msg.lines() {
            out.push_str(&format!("  {line}\n"));
        }
        out.push_str(&"─".repeat(77));
        out.push('\n');
    }
    out
}

pub fn pause_action(byte: u8) -> PauseAction {
    match byte {
        0x03 => PauseAction::KillManual,
        b'\r' | b'\n' | b' ' | b'b' | b'B' | b'd' | b'D' | b'l' | b'L' | 0x04 => PauseAction::Leave,
        b'k' | b'K' => PauseAction::Kill,
        b'r' | b'R' => PauseAction::Resume,
        b's' | b'S' => PauseAction::Sessions,
        _ => PauseAction::Ignore,
    }
}

pub fn tmux_hex_args(keys: &[u8]) -> Vec<String> {
    keys.iter().map(|b| format!("{:02x}", if *b == b'\n' { b'\r' } else { *b })).collect()
}

pub fn live_tmux_commands(session_name: &str) -> Vec<Vec<String>> {
    [
        vec!["set-option", "-t", session_name, "mouse", "on"],
        vec!["set-option", "-t", session_name, "history-limit", "50000"],
        vec!["set-option", "-t", session_name, "mode-keys", "vi"],
        vec!["set-window-option", "-t", session_name, "alternate-screen", "off"],
    ]
    .into_iter()
    .map(|args| args.into_iter().map(str::to_string).collect())
    .collect()
}

pub fn followup_prompt_ready(pane: &str, engine: &str) -> bool {
    pane_looks_idle_at_followup(pane, engine)
}

pub fn wants_tmux_attach(force_tmux: Option<bool>, simple_tty: bool) -> bool {
    force_tmux.unwrap_or(!simple_tty)
}

fn interactive_stdio() -> bool {
    if env::var("ATOOLS_STREAM_NONINTERACTIVE").ok().as_deref() == Some("1") {
        return false;
    }
    io::stdin().is_terminal() && io::stdout().is_terminal()
}

fn tmux_bin_available() -> bool {
    Command::new("tmux").arg("-V").stdout(Stdio::null()).stderr(Stdio::null()).status().map(|s| s.success()).unwrap_or(false)
}

pub fn prepare_live_tmux(session_name: &str) {
    if session_name.is_empty() || !tmux_bin_available() {
        return;
    }
    for args in live_tmux_commands(session_name) {
        let _ = Command::new("tmux").args(&args).stdout(Stdio::null()).stderr(Stdio::null()).status();
    }
}

struct TermGuard {
    saved: Option<String>,
}

impl TermGuard {
    fn arm() -> Self {
        if !interactive_stdio() {
            return Self { saved: None };
        }
        let Ok(out) = Command::new("stty").arg("-g").output() else {
            return Self { saved: None };
        };
        if !out.status.success() {
            return Self { saved: None };
        }
        let saved = String::from_utf8_lossy(&out.stdout).trim().to_string();
        if saved.is_empty() {
            return Self { saved: None };
        }
        let ok = Command::new("stty").args(["cbreak", "-echo", "-isig"]).status().map(|s| s.success()).unwrap_or(false);
        Self { saved: ok.then_some(saved) }
    }

    fn restore(&self) {
        if io::stdout().is_terminal() {
            let _ = write_stdout("\x1b]0;\x07");
            let _ = write_stdout("\x1b[?1004l");
        }
        if let Some(saved) = &self.saved {
            let _ = Command::new("stty").arg(saved).status();
        }
    }
}

impl Drop for TermGuard {
    fn drop(&mut self) {
        self.restore();
    }
}

fn set_title(title: &str, simple: bool) {
    if io::stdout().is_terminal() && !simple {
        let _ = write_stdout(&format!("\x1b]0;{title}\x07"));
    }
}

fn reset_stream_colors() {
    if io::stdout().is_terminal() {
        let _ = write_stdout("\x1b[0m\x1b[39m\x1b[49m");
    }
}

fn session_active(name: &str) -> bool {
    list_active_tmux_sessions().contains_key(name)
}

pub fn wait_for_followup_prompt(session_name: &str, timeout: f64, mut on_tick: Option<&mut dyn FnMut() -> bool>) -> bool {
    let deadline = Instant::now() + Duration::from_secs_f64(timeout.max(0.0));
    let engine = load_session_metadata(session_name).and_then(|m| m.get("engine").and_then(|v| v.as_str()).map(str::to_string)).unwrap_or_default();
    let mut announced = false;
    while Instant::now() < deadline {
        if let Some(cb) = on_tick.as_mut() {
            if cb() {
                return false;
            }
        }
        if !session_active(session_name) {
            return false;
        }
        if followup_prompt_ready(&capture_pane(session_name), &engine) {
            return true;
        }
        if io::stdout().is_terminal() && !announced {
            let _ = writeln_stdout("⏳ Waiting for follow-up prompt (skipping history replay)…");
            announced = true;
        }
        thread::sleep(Duration::from_millis(250));
    }
    false
}

fn set_tty_pace(min: &str, time_ds: &str) {
    let _ = Command::new("stty").args(["min", min, "time", time_ds]).status();
}

fn open_tty() -> Option<File> {
    if !interactive_stdio() {
        return None;
    }
    set_tty_pace("0", "0");
    File::open("/dev/stdin").ok()
}

fn read_tty(tty: &mut File, buf: &mut [u8]) -> usize {
    tty.read(buf).unwrap_or_default()
}

fn forward_keys(session_name: &str, key_bytes: &[u8], echo: bool, line: &mut Vec<char>) {
    if key_bytes.is_empty() {
        return;
    }
    let hex = tmux_hex_args(key_bytes);
    let mut args = vec!["send-keys".to_string(), "-t".into(), session_name.into(), "-H".into()];
    args.extend(hex);
    let sent = Command::new("tmux").args(&args).stdout(Stdio::null()).stderr(Stdio::null()).status();
    if !sent.map(|s| s.success()).unwrap_or(false) {
        let literal = String::from_utf8_lossy(key_bytes).replace('\n', "\r");
        let _ = Command::new("tmux").args(["send-keys", "-t", session_name, "-l", &literal]).stdout(Stdio::null()).stderr(Stdio::null()).status();
    }
    if echo {
        let shown = echo_forwarded_keys(key_bytes, Some(line));
        if !shown.is_empty() {
            let _ = write_stdout(&shown);
        }
    }
}

fn read_menu_action(tty: &mut File) -> PauseAction {
    set_tty_pace("1", "0");
    loop {
        let mut buf = [0u8; 32];
        let n = read_tty(tty, &mut buf);
        if n == 0 {
            set_tty_pace("0", "0");
            return PauseAction::Leave;
        }
        for byte in &buf[..n] {
            let action = pause_action(*byte);
            if action != PauseAction::Ignore {
                set_tty_pace("0", "0");
                return action;
            }
        }
    }
}

fn print_pause_menu(session_name: &str) {
    let _ = write_stdout(&format!(
        "\n\x1b[1;32m🟢 Work continues streaming in the background for\x1b[0m \x1b[1;36m🤖 Session \"{session_name}\"\x1b[0m\n"
    ));
    let _ = write_stdout(
        "\x1b[1m[enter/b]\x1b[0m Back to shell   \x1b[1m[r]\x1b[0m Resume stream   \x1b[1m[k]\x1b[0m Kill session   \x1b[1m[s]\x1b[0m All sessions\nSelection: ",
    );
}

fn apply_pause(session_name: &str, action: PauseAction, simple: bool, term: &TermGuard) -> Option<i32> {
    match action {
        PauseAction::Resume => {
            set_title(&format!("🤖 [{session_name}] Live | Ctrl+C to manage"), simple);
            let _ = write_stdout("\r\x1b[2K\x1b[1A\x1b[2K\x1b[1A\x1b[2K\x1b[1A\x1b[2K\r");
            None
        }
        PauseAction::Kill | PauseAction::KillManual => {
            term.restore();
            let _ = writeln_stdout("");
            let _ = kill_session(session_name, action == PauseAction::KillManual);
            std::process::exit(0);
        }
        PauseAction::Sessions => {
            term.restore();
            let _ = writeln_stdout("");
            let _ = writeln_stdout("ℹ️  Detached. View sessions with 'asessions'.");
            std::process::exit(0);
        }
        PauseAction::Leave | PauseAction::Ignore => {
            let _ = writeln_stdout("");
            let _ = writeln_stdout(&format!("ℹ️  [arouter] Detached from session '{session_name}'. Reattach with: arouter attach {session_name}"));
            Some(0)
        }
    }
}

fn emit_chunk(chunk: &str, filter: &mut Option<SimpleStreamFilter>) {
    if chunk.is_empty() {
        return;
    }
    let cleaned = if let Some(filter) = filter.as_mut() {
        filter.feed(chunk)
    } else {
        sanitize_stream_chunk(chunk)
    };
    if !cleaned.is_empty() {
        let _ = write_stdout(&cleaned);
    }
}

fn flush_filter(filter: &mut Option<SimpleStreamFilter>) {
    if let Some(filter) = filter.as_mut() {
        let tail = filter.flush_partial();
        if !tail.is_empty() {
            let _ = write_stdout(&tail);
        }
    }
}

fn capture_seed(session_name: &str) -> String {
    let Ok(res) = Command::new("tmux").args(["capture-pane", "-e", "-p", "-J", "-t", session_name]).output() else {
        return String::new();
    };
    if !res.status.success() {
        return String::new();
    }
    let seed = String::from_utf8_lossy(&res.stdout).into_owned();
    if seed.is_empty() || seed.ends_with('\n') {
        seed
    } else {
        format!("{seed}\n")
    }
}

fn poll_keys(tty: &mut Option<File>, session_name: &str, simple: bool, line: &mut Vec<char>, term: &TermGuard) -> Option<i32> {
    let Some(tty) = tty else {
        return None;
    };
    let mut buf = [0u8; 1024];
    loop {
        let n = read_tty(tty, &mut buf);
        if n == 0 {
            return None;
        }
        let bytes = buf[..n].to_vec();
        if let Some(idx) = bytes.iter().position(|b| *b == 3) {
            if idx > 0 {
                forward_keys(session_name, &bytes[..idx], simple, line);
            }
            set_title(&format!("⏸️ [{session_name}] Paused"), simple);
            print_pause_menu(session_name);
            let action = if idx + 1 < bytes.len() {
                bytes[idx + 1..].iter().copied().map(pause_action).find(|a| *a != PauseAction::Ignore).unwrap_or_else(|| read_menu_action(tty))
            } else {
                read_menu_action(tty)
            };
            if let Some(code) = apply_pause(session_name, action, simple, term) {
                return Some(code);
            }
        } else {
            forward_keys(session_name, &bytes, simple, line);
        }
    }
}

fn finish_session(session_name: &str, log_path: &std::path::Path, watchdog: &str, filter: &mut Option<SimpleStreamFilter>, file: &mut File, tty: &mut Option<File>) -> i32 {
    let mut rest = String::new();
    let _ = file.read_to_string(&mut rest);
    emit_chunk(&rest, filter);
    flush_filter(filter);
    set_title("", is_simple_tty());
    if let Ok(content) = std::fs::read_to_string(log_path) {
        if content.contains("[TIMEOUT]") {
            let _ = writeln_stdout(&format!("\n🚨 [TIMEOUT] Execution exceeded watchdog limit of {watchdog} and was terminated."));
        }
    }
    prompt_after_finish(session_name, tty);
    read_exit_code(session_name).unwrap_or(0)
}

fn read_prompt_byte(tty: Option<&mut File>) -> Option<u8> {
    let mut buf = [0u8; 1];
    let n = if let Some(tty) = tty {
        set_tty_pace("1", "0");
        read_tty(tty, &mut buf)
    } else {
        match io::stdin().read(&mut buf) {
            Ok(n) => n,
            Err(_) => return None,
        }
    };
    (n == 1).then_some(buf[0])
}

fn swallow_escape_tail(tty: Option<&mut File>) {
    if let Some(tty) = tty {
        set_tty_pace("0", "1");
        let mut extra = [0u8; 2];
        let _ = read_tty(tty, &mut extra);
        return;
    }
    let _ = Command::new("stty").args(["min", "0", "time", "1"]).status();
    let mut extra = [0u8; 2];
    let _ = io::stdin().read(&mut extra);
}

pub fn handle_post_session_flow(session_name: &str) {
    prompt_after_finish(session_name, &mut None);
}

fn prompt_after_finish(session_name: &str, tty: &mut Option<File>) {
    let _ = write_stdout(&format_finished_banner(session_name, None, None));
    if !interactive_stdio() {
        let _ = writeln_stdout(&format!("If you change your mind, you may run asessions {session_name}\n"));
        return;
    }
    let c = palette();
    let _ = write_stdout(&format!("{bold}Do you want to see complete session log? Enter or escape{reset} ", bold = c.bold, reset = c.reset));
    let guard = tty.is_none().then(TermGuard::arm);
    let ch = read_prompt_byte(tty.as_mut());
    let enter = matches!(ch, Some(b'\r' | b'\n' | b'y' | b'Y'));
    if ch == Some(0x1b) {
        swallow_escape_tail(tty.as_mut());
    }
    drop(guard);
    let _ = writeln_stdout("");
    if enter {
        if Command::new("asessions").arg(session_name).status().is_err() {
            let _ = Command::new("python3").args(["-m", "sessions.cli", session_name]).status();
        }
    } else {
        let _ = writeln_stdout(&format!("\nIf you change your mind, you may run asessions {session_name}\n"));
    }
    emit_session_finished(session_name);
}

pub fn stream_session(session_name: &str, watchdog_timeout: &str, _kill_grace: &str, start_at_end: bool, wait_followup: bool) -> i32 {
    let meta = load_session_metadata(session_name);
    let tier = meta.as_ref().and_then(|m| m.get("tier")).and_then(|v| v.as_str()).unwrap_or("-").to_string();
    let model = meta.as_ref().and_then(|m| m.get("model")).and_then(|v| v.as_str()).unwrap_or("-").to_string();
    let watchdog = meta
        .as_ref()
        .and_then(|m| m.get("watchdog"))
        .and_then(|v| v.as_str())
        .filter(|s| !s.is_empty())
        .map(str::to_string)
        .unwrap_or_else(|| if watchdog_timeout.is_empty() { "30m".to_string() } else { watchdog_timeout.to_string() });
    let log_path = get_log_path(session_name);
    let simple = is_simple_tty();
    let mut filter = simple.then(SimpleStreamFilter::default);
    let mut line = Vec::new();
    let term = TermGuard::arm();
    let mut tty = open_tty();
    set_title(&format!("🤖 [{session_name}] Live | Ctrl+C to manage"), simple);
    let cols = env::var("COLUMNS").ok().and_then(|v| v.parse().ok());
    let _ = write_stdout(&stream_header(session_name, &tier, &model, &watchdog, stream_rule_width(simple, if simple { cols.or(Some(80)) } else { None })));
    reset_stream_colors();
    if start_at_end {
        if wait_followup {
            let mut detached = false;
            let mut tick = || {
                detached = poll_keys(&mut tty, session_name, simple, &mut line, &term).is_some();
                detached
            };
            let _ = wait_for_followup_prompt(session_name, FOLLOWUP_WAIT_DEFAULT, Some(&mut tick));
            if detached {
                return 0;
            }
        }
        reset_stream_colors();
        let seed = capture_seed(session_name);
        if !seed.is_empty() {
            let _ = write_stdout(&seed);
        }
    }
    for _ in 0..25 {
        if poll_keys(&mut tty, session_name, simple, &mut line, &term).is_some() {
            return 0;
        }
        if log_path.exists() {
            break;
        }
        thread::sleep(Duration::from_millis(100));
    }
    if !log_path.exists() {
        set_title("", simple);
        let _ = writeln_stderr(&format!("🚨 [ERROR] Log file not found: {}", log_path.display()));
        return 1;
    }
    let Ok(mut file) = File::open(&log_path) else {
        let _ = writeln_stderr(&format!("🚨 [ERROR] Log file not found: {}", log_path.display()));
        return 1;
    };
    if start_at_end {
        let _ = file.seek(SeekFrom::End(0));
    }
    loop {
        if poll_keys(&mut tty, session_name, simple, &mut line, &term).is_some() {
            return 0;
        }
        let mut buf = [0u8; 4096];
        let n = file.read(&mut buf).unwrap_or(0);
        if n > 0 {
            emit_chunk(&String::from_utf8_lossy(&buf[..n]), &mut filter);
            continue;
        }
        flush_filter(&mut filter);
        if !session_active(session_name) {
            return finish_session(session_name, &log_path, &watchdog, &mut filter, &mut file, &mut tty);
        }
        thread::sleep(Duration::from_millis(30));
    }
}

fn attach_via_tmux(session_name: &str) -> i32 {
    prepare_live_tmux(session_name);
    if env::var_os("TMUX").is_some() {
        let _ = write_stdout(&format!(
            "ℹ️  [arouter] Already in tmux — switching to '{session_name}'.\n   Leave pane: Ctrl-B then d  (or: tmux switch-client -l)\n"
        ));
        let status = Command::new("tmux").args(["switch-client", "-t", session_name]).status();
        return status.map(|s| s.code().unwrap_or(0)).unwrap_or(1);
    }
    let status = Command::new("tmux").args(["attach-session", "-t", session_name]).status();
    let code = status.map(|s| s.code().unwrap_or(0)).unwrap_or(1);
    if !session_active(session_name) {
        handle_post_session_flow(session_name);
    }
    code
}

pub fn attach_session(session_name: &str, force_tmux: Option<bool>, start_at_end: bool, wait_followup: bool) -> i32 {
    let mut name = session_name.to_string();
    if !session_active(&name) {
        if let Some(meta) = load_session_metadata(&name) {
            if let Some(label) = meta.get("label").and_then(|v| v.as_str()) {
                if session_active(label) {
                    name = label.to_string();
                }
            }
        }
    }
    if !session_active(&name) {
        let mut appeared = false;
        for _ in 0..15 {
            thread::sleep(Duration::from_millis(100));
            if session_active(&name) {
                appeared = true;
                break;
            }
        }
        if !appeared {
            let _ = writeln_stderr(&format!("🚨 [ERROR] No active tmux session found named '{name}'."));
            return 1;
        }
    }
    if wants_tmux_attach(force_tmux, is_simple_tty()) {
        attach_via_tmux(&name)
    } else {
        stream_session(&name, "", "3s", start_at_end, wait_followup)
    }
}

#[cfg(test)]
#[path = "stream_live_tests.rs"]
mod tests;
