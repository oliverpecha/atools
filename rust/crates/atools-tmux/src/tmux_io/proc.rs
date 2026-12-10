//! `/proc` walk used to decide whether an agent is still alive under tmux.

use std::collections::HashSet;
use std::fs;
use std::time::Duration;

use super::{list_active_tmux_sessions, read_exit_code, run_ok, tmux_available};

pub(crate) fn cmdline_from_bytes(raw: &[u8]) -> String {
    let replaced: Vec<u8> = raw.iter().map(|byte| if *byte == 0 { b' ' } else { *byte }).collect();
    String::from_utf8_lossy(&replaced).to_lowercase()
}

fn proc_cmdline(pid: i32) -> String {
    let path = format!("/proc/{pid}/cmdline");
    match fs::read(path) {
        Ok(raw) => cmdline_from_bytes(&raw),
        Err(_) => String::new(),
    }
}

pub(crate) fn descendant_cmds(pid: i32, depth: i32, seen: &mut HashSet<i32>) -> String {
    if pid <= 1 || seen.contains(&pid) || depth > 6 {
        return String::new();
    }
    seen.insert(pid);
    let mut blob = proc_cmdline(pid);
    let entries = match fs::read_dir("/proc") {
        Ok(entries) => entries,
        Err(_) => return blob,
    };
    for proc in entries.flatten() {
        let name = proc.file_name();
        let name = name.to_string_lossy();
        if !name.chars().all(|ch| ch.is_ascii_digit()) {
            continue;
        }
        let Ok(stat) = fs::read_to_string(proc.path().join("stat")) else {
            continue;
        };
        let Some(ppid) = stat.split_whitespace().nth(3).and_then(|tok| tok.parse::<i32>().ok()) else {
            continue;
        };
        if ppid != pid {
            continue;
        }
        let Ok(cpid) = name.parse::<i32>() else {
            continue;
        };
        blob.push(' ');
        blob.push_str(&descendant_cmds(cpid, depth + 1, seen));
    }
    blob
}

pub fn session_alive_for_inject(session_name: &str) -> bool {
    if session_name.is_empty() || !list_active_tmux_sessions().contains_key(session_name) {
        return false;
    }
    if read_exit_code(session_name).is_some() || !tmux_available() {
        return false;
    }
    let args = vec![
        "tmux".into(),
        "list-panes".into(),
        "-t".into(),
        session_name.to_string(),
        "-F".into(),
        "#{pane_pid}".into(),
    ];
    let Some(out) = run_ok(&args, Duration::from_secs(3)) else {
        return false;
    };
    let blob = out.stdout.trim();
    if blob.is_empty() {
        return false;
    }
    let mut cmds = String::new();
    for line in blob.lines() {
        let line = line.trim();
        if line.is_empty() {
            continue;
        }
        let Ok(pid) = line.parse::<i32>() else {
            continue;
        };
        let mut seen = HashSet::new();
        cmds.push(' ');
        cmds.push_str(&descendant_cmds(pid, 0, &mut seen));
    }
    ["agent", "node", "goose", "timeout"]
        .iter()
        .any(|tok| cmds.contains(tok))
}
