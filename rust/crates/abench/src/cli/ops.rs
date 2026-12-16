//! `status` and `stop` commands, including tmux and /proc descendant teardown.

use std::collections::{BTreeMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::thread;
use std::time::Duration;

use serde_json::Value;

use crate::schema::load_manifest;
use crate::util::{
    println_err, println_out, py_splitlines, py_str, py_truthy, read_replace, signal_pid, utc_now,
    which,
};

pub fn cmd_status(suite_ref: Option<&str>) -> i32 {
    if let Some(suite_ref) = suite_ref {
        return print_single(suite_ref);
    }
    let suites = discover_suite_ids();
    if suites.is_empty() {
        println_out("No active or recent abench suites found.");
        return 0;
    }
    for sid in suites {
        print_single(&sid);
    }
    0
}

pub fn cmd_stop(suite_ref: &str) -> i32 {
    let (suite_id, work, _) = resolve_work_and_out(suite_ref);
    let sess = format!("abench-{suite_id}");
    if which("tmux").is_none() {
        println_err("ERROR: tmux not found on PATH");
        return 1;
    }
    if !tmux_alive(&sess) {
        println_out(&format!("Session '{sess}' is not running."));
        return 0;
    }
    let pane = Command::new("tmux")
        .args(["list-panes", "-t", &sess, "-F", "#{pane_pid}"])
        .output();
    let mut pane_pids = Vec::new();
    if let Ok(out) = pane {
        let text = String::from_utf8_lossy(&out.stdout);
        for line in text.lines() {
            if let Ok(pid) = line.trim().parse::<i32>() {
                pane_pids.push(pid);
            }
        }
    }
    kill_descendants(&pane_pids);
    let _ = Command::new("tmux").args(["kill-session", "-t", &sess]).status();
    let _ = fs::create_dir_all(&work);
    let body = format!("UPDATED_UTC={}\nSTATE=STOPPED_BY_USER\nSTAGE=STOPPED_BY_USER\n", utc_now());
    let _ = crate::util::atomic_write_str(&work.join("state.txt"), &body);
    println_out(&format!("Stopped detached benchmark session: {sess}"));
    0
}

fn print_single(suite_ref: &str) -> i32 {
    let (suite_id, work, out_dir) = resolve_work_and_out(suite_ref);
    let sess = format!("abench-{suite_id}");
    let alive = tmux_alive(&sess);
    println_out(&format!("=== QUEUE ({sess}): {} ===", if alive { "ALIVE" } else { "DONE" }));
    let mut stops = Vec::new();
    if let Some(out) = &out_dir {
        stops.push(out.join("BENCH_STOPPED.md"));
    }
    stops.push(work.join("BENCH_STOPPED.md"));
    for sf in stops {
        if sf.is_file() {
            let banner = "!".repeat(64);
            println_out(&banner);
            println_out(&format!("!!! SYSTEMIC HARD STOP DETECTED: {}", sf.display()));
            println_out(&banner);
            if let Ok(text) = read_replace(&sf) {
                println_out(text.trim());
            }
            println_out(&banner);
            break;
        }
    }
    let state = work.join("state.txt");
    if state.is_file() {
        println_out("--- STATE ---");
        if let Ok(text) = read_replace(&state) {
            println_out(text.trim());
        }
    } else {
        println_out(&format!("No state.txt found in {}", work.display()));
    }
    let jsonl = work.join("results.jsonl");
    if jsonl.is_file() {
        if let Ok(text) = read_replace(&jsonl) {
            let mut latest: BTreeMap<String, Value> = BTreeMap::new();
            let mut order = Vec::new();
            for ln in py_splitlines(&text) {
                let ln = ln.trim();
                if ln.is_empty() {
                    continue;
                }
                let Ok(Value::Object(rec)) = serde_json::from_str::<Value>(ln) else {
                    continue;
                };
                let Some(slug) = rec.get("slug").and_then(|v| v.as_str()) else {
                    continue;
                };
                if !latest.contains_key(slug) {
                    order.push(slug.to_string());
                }
                latest.insert(slug.to_string(), Value::Object(rec));
            }
            if !latest.is_empty() {
                let pass_n = latest.values().filter(|r| status_is(r, "PASS") || (flag(r, "passed") && status_of(r) != "SKIP")).count();
                let skip_n = latest.values().filter(|r| status_is(r, "SKIP")).count();
                let fail_n = latest.values().filter(|r| {
                    status_is(r, "FAIL") || (!flag(r, "passed") && status_of(r) != "404" && status_of(r) != "SKIP")
                }).count();
                let pre_n = latest.values().filter(|r| status_is(r, "404")).count();
                println_out(&format!("--- RESULTS SUMMARY ({pass_n} PASS, {skip_n} SKIP, {fail_n} FAIL, {pre_n} 404) ---"));
                for slug in order {
                    if let Some(rec) = latest.get(&slug) {
                        let st = status_label(rec);
                        let el = rec.get("elapsed_sec").map(|v| v.to_string()).unwrap_or_else(|| "0".into());
                        let rsn = rec.get("reason").map(py_str).unwrap_or_default();
                        println_out(&format!("  {slug}: {st} ({el}s) {rsn}"));
                    }
                }
            }
        }
    }
    let log = work.join("queue.log");
    if log.is_file() {
        println_out("--- LAST 15 LOG LINES ---");
        if let Ok(text) = read_replace(&log) {
            let lines = py_splitlines(&text);
            let start = lines.len().saturating_sub(15);
            println_out(&lines[start..].join("\n"));
        }
    }
    0
}

pub fn status_label(rec: &Value) -> String {
    rec.get("status")
        .filter(|v| py_truthy(v))
        .map(py_str)
        .unwrap_or_else(|| {
            if flag(rec, "passed") {
                "PASS".into()
            } else {
                "FAIL".into()
            }
        })
}

fn status_of(rec: &Value) -> String {
    rec.get("status").and_then(|v| v.as_str()).unwrap_or("").to_string()
}

fn status_is(rec: &Value, want: &str) -> bool {
    status_of(rec) == want
}

fn flag(rec: &Value, key: &str) -> bool {
    rec.get(key).is_some_and(|v| v.as_bool() == Some(true))
}

pub fn tmux_alive(sess: &str) -> bool {
    if which("tmux").is_none() {
        return false;
    }
    Command::new("tmux")
        .args(["has-session", "-t", sess])
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

pub fn discover_suite_ids() -> Vec<String> {
    let mut found = HashSet::new();
    if which("tmux").is_some() {
        if let Ok(out) = Command::new("tmux")
            .args(["list-sessions", "-F", "#{session_name}"])
            .output()
        {
            if out.status.success() {
                let text = String::from_utf8_lossy(&out.stdout);
                for ln in text.lines() {
                    let ln = ln.trim();
                    if let Some(rest) = ln.strip_prefix("abench-") {
                        found.insert(rest.to_string());
                    }
                }
            }
        }
    }
    if let Ok(rd) = fs::read_dir("/tmp") {
        for entry in rd.flatten() {
            let name = entry.file_name().to_string_lossy().into_owned();
            if let Some(rest) = name.strip_prefix("abench-") {
                if entry.path().is_dir() {
                    found.insert(rest.to_string());
                }
            }
        }
    }
    let mut ids: Vec<String> = found.into_iter().collect();
    ids.sort();
    ids
}

pub fn resolve_work_and_out(suite_ref: &str) -> (String, PathBuf, Option<PathBuf>) {
    let path = Path::new(suite_ref);
    if path.is_file() {
        if let Ok(suite) = load_manifest(path) {
            return (suite.suite_id, PathBuf::from(suite.work_dir), Some(PathBuf::from(suite.output_dir)));
        }
    }
    let suite_id = suite_ref.strip_prefix("abench-").unwrap_or(suite_ref).to_string();
    let work = PathBuf::from(format!("/tmp/abench-{suite_id}"));
    let mut out_dir = None;
    let meta = work.join("suite_meta.json");
    if meta.is_file() {
        if let Ok(text) = read_replace(&meta) {
            if let Ok(Value::Object(obj)) = serde_json::from_str::<Value>(&text) {
                if let Some(dir) = obj.get("output_dir").filter(|v| py_str(v).as_str() != "" && !v.is_null()) {
                    let s = py_str(dir);
                    if !s.is_empty() && s != "None" {
                        out_dir = Some(PathBuf::from(s));
                    }
                }
            }
        }
    }
    (suite_id, work, out_dir)
}

/// Parent pid from a `/proc/<pid>/stat` line. A short or unparsable line yields `None`
/// instead of slicing past the end of the string.
pub fn ppid_from_proc_stat(stat: &str) -> Option<i32> {
    let rparen = stat.rfind(')')?;
    let tail = stat.get(rparen + 2..).unwrap_or("");
    let mut fields = tail.split_whitespace();
    let _state = fields.next()?;
    fields.next()?.parse().ok()
}

fn kill_descendants(root_pids: &[i32]) {
    if root_pids.is_empty() {
        return;
    }
    let mut children: BTreeMap<i32, Vec<i32>> = BTreeMap::new();
    if let Ok(rd) = fs::read_dir("/proc") {
        for entry in rd.flatten() {
            let name = entry.file_name().to_string_lossy().into_owned();
            let Ok(pid) = name.parse::<i32>() else {
                continue;
            };
            let Ok(stat) = read_replace(&entry.path().join("stat")) else {
                continue;
            };
            let Some(ppid) = ppid_from_proc_stat(&stat) else {
                continue;
            };
            children.entry(ppid).or_default().push(pid);
        }
    }
    let mut to_kill = Vec::new();
    let mut stack: Vec<i32> = root_pids.to_vec();
    let mut seen: HashSet<i32> = root_pids.iter().copied().collect();
    while let Some(cur) = stack.pop() {
        if let Some(ch) = children.get(&cur) {
            for pid in ch {
                if seen.insert(*pid) {
                    to_kill.push(*pid);
                    stack.push(*pid);
                }
            }
        }
    }
    to_kill.extend_from_slice(root_pids);
    for sig in ["-TERM", "-KILL"] {
        for pid in &to_kill {
            signal_pid(*pid, sig);
        }
        if sig == "-TERM" {
            thread::sleep(Duration::from_millis(300));
        }
    }
}
