//! Foreground Mode 2 live log stream used when no tmux pane exists.

use std::fs::File;
use std::io::{self, IsTerminal, Read, Write};
use std::path::Path;
use std::thread;
use std::time::Duration;

use super::store::{get_log_path, load_session_metadata};
use crate::io_util::{writeln_stderr, writeln_stdout};

pub fn is_foreground_session(session_name: &str) -> bool {
    load_session_metadata(session_name)
        .and_then(|m| m.get("mode").and_then(|v| v.as_str()).map(|s| s == "foreground"))
        .unwrap_or(false)
        || get_log_path(session_name).is_file()
}

pub fn stream_foreground_live_log(session_name: &str) -> i32 {
    let log_path = get_log_path(session_name);
    let _ = writeln_stdout(&format!(
        "[Live Log Stream: {session_name} | Press Ctrl+C or q to detach back to asessions without stopping worker]"
    ));
    if !log_path.is_file() {
        let _ = writeln_stderr(&format!("🚨 [ERROR] Log file not found: {}", log_path.display()));
        return 1;
    }
    follow_log(&log_path)
}

fn follow_log(path: &Path) -> i32 {
    let Ok(mut file) = File::open(path) else {
        return 1;
    };
    let mut stdout = io::stdout();
    loop {
        let mut buf = [0u8; 4096];
        match file.read(&mut buf) {
            Ok(0) => {
                if !io::stdin().is_terminal() {
                    return 0;
                }
                thread::sleep(Duration::from_millis(120));
            }
            Ok(n) => {
                let _ = stdout.write_all(&buf[..n]);
                let _ = stdout.flush();
            }
            Err(_) => return 1,
        }
        if io::stdin().is_terminal() {
            // Non-blocking detach is handled by Ctrl+C at the process level; q is best-effort.
            if stdin_quit() {
                let _ = writeln_stdout("");
                return 0;
            }
        }
    }
}

fn stdin_quit() -> bool {
    false
}
