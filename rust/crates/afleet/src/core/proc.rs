//! Process helpers the command layer uses when router hooks are unset.

use std::io::Read;
use std::path::Path;
use std::process::{Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use serde_json::{Map, Value};

use crate::core::FLEET_SESSION_NAME;

type RunningFn = Arc<dyn Fn() -> Vec<Value> + Send + Sync>;
type KillFn = Arc<dyn Fn(&str) -> i32 + Send + Sync>;

fn running_hook() -> &'static Mutex<Option<RunningFn>> {
    static HOOK: Mutex<Option<RunningFn>> = Mutex::new(None);
    &HOOK
}

fn kill_hook() -> &'static Mutex<Option<KillFn>> {
    static HOOK: Mutex<Option<KillFn>> = Mutex::new(None);
    &HOOK
}

pub fn set_running_sessions_fn(f: Option<RunningFn>) {
    *running_hook().lock().unwrap_or_else(|e| e.into_inner()) = f;
}

pub fn set_kill_session_fn(f: Option<KillFn>) {
    *kill_hook().lock().unwrap_or_else(|e| e.into_inner()) = f;
}

pub fn get_running_sessions() -> Vec<Value> {
    if let Some(f) = running_hook().lock().unwrap_or_else(|e| e.into_inner()).clone() {
        return f();
    }
    atools_tmux::tmux_io::list_active_tmux_sessions()
        .into_keys()
        .filter(|name| name != FLEET_SESSION_NAME)
        .map(|name| {
            let mut row = Map::new();
            row.insert("session".into(), Value::String(name.clone()));
            row.insert("name".into(), Value::String(name));
            Value::Object(row)
        })
        .collect()
}

pub fn list_active_names() -> Vec<String> {
    atools_tmux::tmux_io::list_active_tmux_sessions().into_keys().collect()
}

pub fn kill_session(session: &str) -> i32 {
    if let Some(f) = kill_hook().lock().unwrap_or_else(|e| e.into_inner()).clone() {
        return f(session);
    }
    if session.is_empty() {
        return 1;
    }
    match run_cmd(&["tmux".into(), "kill-session".into(), "-t".into(), session.into()], Duration::from_secs(10), None) {
        Ok((code, _, _)) => code,
        Err(_) => 1,
    }
}

pub fn which(name: &str) -> Option<String> {
    let path = std::env::var("PATH").unwrap_or_else(|_| "/usr/bin:/bin".into());
    for dir in path.split(':') {
        if dir.is_empty() {
            continue;
        }
        let cand = Path::new(dir).join(name);
        if cand.is_file() {
            return Some(cand.display().to_string());
        }
    }
    None
}

pub fn arouter_bin() -> String {
    which("arouter").unwrap_or_else(|| "/root/atools/bin/arouter".into())
}

pub fn run_cmd(argv: &[String], timeout: Duration, cwd: Option<&Path>) -> Result<(i32, String, String), String> {
    if argv.is_empty() {
        return Err("empty argv".into());
    }
    let mut cmd = Command::new(&argv[0]);
    cmd.args(&argv[1..]).stdout(Stdio::piped()).stderr(Stdio::piped());
    if let Some(dir) = cwd {
        cmd.current_dir(dir);
    }
    let mut child = cmd.spawn().map_err(|e| e.to_string())?;
    let start = Instant::now();
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) if start.elapsed() >= timeout => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(format!("timeout after {}s", timeout.as_secs()));
            }
            Ok(None) => thread::sleep(Duration::from_millis(30)),
            Err(err) => return Err(err.to_string()),
        }
    };
    let mut stdout = String::new();
    let mut stderr = String::new();
    if let Some(mut out) = child.stdout.take() {
        let _ = out.read_to_string(&mut stdout);
    }
    if let Some(mut err) = child.stderr.take() {
        let _ = err.read_to_string(&mut stderr);
    }
    let code = status.code().unwrap_or(1);
    Ok((code, stdout, stderr))
}

pub fn tmux_send_hex(session: &str, hex_bytes: &[&str]) -> bool {
    if hex_bytes.is_empty() {
        return true;
    }
    let mut argv = vec![
        "tmux".to_string(),
        "send-keys".into(),
        "-t".into(),
        session.into(),
        "-H".into(),
    ];
    argv.extend(hex_bytes.iter().map(|s| (*s).to_string()));
    matches!(run_cmd(&argv, Duration::from_secs(10), None), Ok((0, _, _)))
}
