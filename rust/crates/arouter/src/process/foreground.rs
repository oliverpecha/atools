//! Live foreground arouter session discovery from `<session>.json` records.

use std::fs;
use std::path::{Path, PathBuf};

use serde_json::{json, Value};

use super::agents::format_active_tier;
use super::store::{format_duration, get_log_path};

fn euid() -> u32 {
    fs::read_to_string("/proc/self/status")
        .ok()
        .and_then(|t| t.lines().find(|l| l.starts_with("Uid:")).and_then(|l| l.split_whitespace().nth(2)?.parse().ok()))
        .unwrap_or(0)
}

fn extra_homes() -> Vec<PathBuf> {
    std::env::var("ATOOLS_EXTRA_HOMES")
        .ok()
        .map(|s| std::env::split_paths(&s).filter(|p| !p.as_os_str().is_empty()).collect())
        .unwrap_or_default()
}

fn multi_uid() -> bool {
    euid() == 0 || !extra_homes().is_empty()
}

fn pid_alive(pid: i32) -> bool {
    pid > 0 && Path::new(&format!("/proc/{pid}")).exists()
}

fn session_dirs() -> Vec<PathBuf> {
    let mut dirs = Vec::new();
    if let Ok(env_dir) = std::env::var("ATOOLS_SESSION_DIR") {
        if !env_dir.trim().is_empty() {
            dirs.push(PathBuf::from(env_dir));
        }
    }
    if let Ok(home) = std::env::var("HOME") {
        dirs.push(PathBuf::from(home).join(".atools/arouter/sessions"));
    }
    dirs.push(PathBuf::from("/var/log/atools/sessions"));
    if multi_uid() {
        for home in extra_homes() {
            dirs.push(home.join(".atools/arouter/sessions"));
        }
        if euid() == 0 {
            if let Ok(text) = fs::read_to_string("/etc/passwd") {
                for line in text.lines() {
                    let cols: Vec<&str> = line.split(':').collect();
                    if cols.len() >= 6 {
                        dirs.push(PathBuf::from(cols[5]).join(".atools/arouter/sessions"));
                    }
                }
            }
        }
    }
    dirs
}

pub fn list_live_foreground_sessions(now: f64) -> Vec<Value> {
    let mut out = Vec::new();
    let mut seen = std::collections::HashSet::new();
    for dir in session_dirs() {
        let Ok(rd) = fs::read_dir(&dir) else { continue };
        for ent in rd.flatten() {
            let path = ent.path();
            if path.extension().and_then(|s| s.to_str()) != Some("json") {
                continue;
            }
            let Ok(text) = fs::read_to_string(&path) else { continue };
            let Ok(data) = serde_json::from_str::<Value>(&text) else { continue };
            let name = data.get("session").or_else(|| data.get("label")).or_else(|| data.get("id")).and_then(|v| v.as_str()).unwrap_or("").to_string();
            if name.is_empty() || !seen.insert(name.clone()) {
                continue;
            }
            let stem = path.file_stem().and_then(|s| s.to_str()).unwrap_or(&name);
            if dir.join(format!("{stem}.exit")).is_file() || dir.join(format!("{name}.exit")).is_file() {
                continue;
            }
            let mode = data.get("mode").and_then(|v| v.as_str()).unwrap_or("");
            let pid = data.get("pid").and_then(|v| v.as_i64()).unwrap_or(0) as i32;
            if mode != "foreground" && pid <= 0 {
                continue;
            }
            if !pid_alive(pid) {
                continue;
            }
            let start = data.get("started_at").and_then(|v| v.as_str()).and_then(|s| {
                // Fall back to now if ISO parse is unavailable here.
                let _ = s;
                None::<f64>
            }).unwrap_or(now);
            out.push(json!({
                "session": name,
                "id": data.get("id").and_then(|v| v.as_str()).unwrap_or(&name),
                "label": data.get("label").and_then(|v| v.as_str()).unwrap_or(&name),
                "name": data.get("name").and_then(|v| v.as_str()).unwrap_or(&name),
                "tier": format_active_tier(data.get("tier").and_then(|v| v.as_str()).unwrap_or("-"), "tmux"),
                "model": data.get("model").or_else(|| data.get("resolved_model")).and_then(|v| v.as_str()).unwrap_or("-"),
                "engine": data.get("engine").or_else(|| data.get("resolved_engine")).and_then(|v| v.as_str()).unwrap_or("-"),
                "elapsed": format_duration(now - start),
                "log_file": get_log_path(&name).display().to_string(),
                "prompt": data.get("prompt").or_else(|| data.get("query")).and_then(|v| v.as_str()).unwrap_or(""),
                "query": data.get("query").or_else(|| data.get("prompt")).and_then(|v| v.as_str()).unwrap_or(""),
                "role": data.get("role").and_then(|v| v.as_str()).unwrap_or(""),
                "execution_class": data.get("execution_class").and_then(|v| v.as_str()).unwrap_or(""),
                "source": "foreground",
                "pid": pid,
                "started": start,
                "watchdog": data.get("watchdog").and_then(|v| v.as_str()).unwrap_or(""),
                "until": "",
                "owner_user": data.get("owner_user").and_then(|v| v.as_str()).unwrap_or(""),
                "mode": "foreground",
            }));
        }
    }
    out
}

pub fn extra_tmux_sockets() -> Vec<PathBuf> {
    let mut socks = Vec::new();
    if !multi_uid() {
        return socks;
    }
    if let Ok(rd) = fs::read_dir("/tmp") {
        for ent in rd.flatten() {
            let name = ent.file_name();
            if name.to_string_lossy().starts_with("tmux-") {
                socks.push(ent.path().join("default"));
            }
        }
    }
    socks
}
