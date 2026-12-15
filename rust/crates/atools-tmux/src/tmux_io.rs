//! Tmux subprocess wrappers for capture, inject, and session liveness.

use std::collections::BTreeMap;
use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitStatus, Stdio};
use std::time::{Duration, Instant};

use serde_json::{Map, Value};

mod inject;
mod proc;

pub use inject::{
    clear_live_composer, clear_stale_composer_draft, dismiss_followups_panel, inject_live_reply,
    inject_live_reply_for_engine, inject_question_overlay, inject_steer_reply, live_reply_route,
    unstall_approval_prompt, LiveReplyRoute,
};
pub use proc::session_alive_for_inject;

/// Tmux or session-probe failure.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TmuxIoError {
    Contract(String),
    Ambiguous(String),
}

impl std::fmt::Display for TmuxIoError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Contract(msg) | Self::Ambiguous(msg) => f.write_str(msg),
        }
    }
}

impl std::error::Error for TmuxIoError {}

impl TmuxIoError {
    pub fn contract(msg: impl Into<String>) -> Self {
        Self::Contract(msg.into())
    }

    pub fn ambiguous(msg: impl Into<String>) -> Self {
        Self::Ambiguous(msg.into())
    }
}

pub(crate) struct CmdOut {
    pub code: i32,
    pub stdout: String,
}

pub(crate) fn tmux_available() -> bool {
    let Some(paths) = std::env::var_os("PATH") else {
        return false;
    };
    std::env::split_paths(&paths).any(|dir| is_exec(&dir.join("tmux")))
}

fn is_exec(path: &Path) -> bool {
    let Ok(meta) = fs::metadata(path) else {
        return false;
    };
    if !meta.is_file() {
        return false;
    }
    use std::os::unix::fs::PermissionsExt;
    meta.permissions().mode() & 0o111 != 0
}

fn status_code(status: ExitStatus) -> i32 {
    use std::os::unix::process::ExitStatusExt;
    if let Some(code) = status.code() {
        return code;
    }
    status.signal().map(|sig| -sig).unwrap_or(1)
}

fn normalize_newlines(text: String) -> String {
    text.replace("\r\n", "\n").replace('\r', "\n")
}

pub(crate) fn run_argv(argv: &[String], timeout: Duration) -> Result<CmdOut, TmuxIoError> {
    if argv.is_empty() {
        return Err(TmuxIoError::contract("empty argv"));
    }
    let mut child = Command::new(&argv[0])
        .args(&argv[1..])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|err| TmuxIoError::contract(err.to_string()))?;
    let mut stdout = child
        .stdout
        .take()
        .ok_or_else(|| TmuxIoError::contract("stdout pipe"))?;
    let mut stderr = child
        .stderr
        .take()
        .ok_or_else(|| TmuxIoError::contract("stderr pipe"))?;
    let stdout_reader = std::thread::spawn(move || {
        let mut out = Vec::new();
        let _ = stdout.read_to_end(&mut out);
        out
    });
    let stderr_reader = std::thread::spawn(move || {
        let mut err = Vec::new();
        let _ = stderr.read_to_end(&mut err);
        err
    });
    let started = Instant::now();
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) if started.elapsed() >= timeout => {
                let _ = child.kill();
                let _ = child.wait();
                let _ = stdout_reader.join();
                let _ = stderr_reader.join();
                return Err(TmuxIoError::contract("timeout"));
            }
            Ok(None) => std::thread::sleep(Duration::from_millis(20)),
            Err(err) => {
                let _ = child.kill();
                let _ = stdout_reader.join();
                let _ = stderr_reader.join();
                return Err(TmuxIoError::contract(err.to_string()));
            }
        }
    };
    let out = stdout_reader
        .join()
        .map_err(|_| TmuxIoError::contract("stdout reader"))?;
    stderr_reader
        .join()
        .map_err(|_| TmuxIoError::contract("stderr reader"))?;
    Ok(CmdOut {
        code: status_code(status),
        stdout: normalize_newlines(String::from_utf8_lossy(&out).into_owned()),
    })
}

pub(crate) fn run_ok(argv: &[String], timeout: Duration) -> Option<CmdOut> {
    run_argv(argv, timeout).ok()
}

pub fn capture_pane(session_name: &str) -> String {
    if session_name.is_empty() || !tmux_available() {
        return String::new();
    }
    let args = vec![
        "tmux".into(),
        "capture-pane".into(),
        "-p".into(),
        "-J".into(),
        "-S".into(),
        "-200".into(),
        "-t".into(),
        session_name.to_string(),
    ];
    match run_ok(&args, Duration::from_secs(5)) {
        Some(out) if out.code == 0 => out.stdout,
        _ => String::new(),
    }
}

pub fn tmux_session_attached(session_name: &str) -> bool {
    if session_name.is_empty() || !tmux_available() {
        return false;
    }
    let args = vec![
        "tmux".into(),
        "list-clients".into(),
        "-t".into(),
        session_name.to_string(),
    ];
    match run_ok(&args, Duration::from_secs(5)) {
        Some(out) => out.code == 0 && !out.stdout.trim().is_empty(),
        None => false,
    }
}

pub(crate) fn tmux_send_hex(session_name: &str, hex_bytes: &[String], timeout: Duration) -> bool {
    if hex_bytes.is_empty() {
        return true;
    }
    for chunk in hex_bytes.chunks(120) {
        let mut args = vec![
            "tmux".into(),
            "send-keys".into(),
            "-t".into(),
            session_name.to_string(),
            "-H".into(),
        ];
        args.extend(chunk.iter().cloned());
        match run_ok(&args, timeout) {
            Some(out) if out.code == 0 => {}
            _ => return false,
        }
    }
    true
}

pub(crate) fn tmux_send_keys(session_name: &str, keys: &[String], literal: bool) -> bool {
    let mut args = vec![
        "tmux".into(),
        "send-keys".into(),
        "-t".into(),
        session_name.to_string(),
    ];
    if literal {
        args.push("-l".into());
    }
    args.extend(keys.iter().cloned());
    match run_ok(&args, Duration::from_secs(10)) {
        Some(out) => out.code == 0,
        None => false,
    }
}

pub fn list_active_tmux_sessions() -> BTreeMap<String, String> {
    let mut map = BTreeMap::new();
    if !tmux_available() {
        return map;
    }
    let args = vec![
        "tmux".into(),
        "list-sessions".into(),
        "-F".into(),
        "#{session_name}".into(),
    ];
    let Some(out) = run_ok(&args, Duration::from_secs(5)) else {
        return map;
    };
    if out.code != 0 {
        return map;
    }
    for line in out.stdout.lines() {
        let name = line.trim();
        if !name.is_empty() {
            map.insert(name.to_string(), String::new());
        }
    }
    map
}

pub fn read_exit_code(session_name: &str) -> Option<i32> {
    if session_name.is_empty() || session_name.contains('/') || session_name.contains("..") {
        return None;
    }
    let base = std::env::var_os("ATOOLS_STATE_DIR")?;
    let dir = PathBuf::from(base).join(session_name);
    for name in [".exit", "exit_code"] {
        if let Some(code) = fs::read_to_string(dir.join(name))
            .ok()
            .and_then(|text| text.trim().parse::<i32>().ok())
        {
            return Some(code);
        }
    }
    None
}

pub fn approval_state_stamp(state: &mut Map<String, Value>) {
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|dur| dur.as_secs_f64())
        .unwrap_or(0.0);
    state.insert("approval_unstalled_at".into(), Value::from(now));
}

#[cfg(test)]
mod tests;
