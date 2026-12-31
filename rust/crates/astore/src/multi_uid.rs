//! Cross-UID home discovery and live foreground session probes.

use std::fs;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};

use serde_json::{Map, Value};

pub fn euid() -> u32 {
    std::fs::read_to_string("/proc/self/status")
        .ok()
        .and_then(|t| {
            t.lines().find(|l| l.starts_with("Uid:")).and_then(|l| l.split_whitespace().nth(2)?.parse().ok())
        })
        .unwrap_or(0)
}

pub fn extra_homes() -> Vec<PathBuf> {
    std::env::var("ATOOLS_EXTRA_HOMES")
        .ok()
        .map(|s| std::env::split_paths(&s).filter(|p| !p.as_os_str().is_empty()).collect())
        .unwrap_or_default()
}

pub fn multi_uid_enabled() -> bool {
    euid() == 0 || !extra_homes().is_empty()
}

pub fn owner_user_for_uid(uid: u32) -> String {
    fs::read_to_string("/etc/passwd")
        .ok()
        .and_then(|t| {
            t.lines().find_map(|line| {
                let mut p = line.split(':');
                let name = p.next()?;
                let _ = p.next()?;
                let id: u32 = p.next()?.parse().ok()?;
                if id == uid { Some(name.to_string()) } else { None }
            })
        })
        .unwrap_or_else(|| uid.to_string())
}

pub fn owner_user_for_path(path: &Path) -> String {
    fs::metadata(path).map(|m| owner_user_for_uid(m.uid())).unwrap_or_default()
}

pub fn caller_user() -> String {
    owner_user_for_uid(euid())
}

pub fn should_show_owner(owner: &str) -> bool {
    let owner = owner.trim();
    !owner.is_empty() && (euid() == 0 || owner != caller_user())
}

fn skip_home(home: &str) -> bool {
    matches!(home, "" | "/" | "/nonexistent" | "/usr/sbin" | "/bin" | "/dev")
}

pub fn discover_homes() -> Vec<(String, PathBuf, u32)> {
    let mut out = Vec::new();
    let mut seen = std::collections::HashSet::new();
    let mut add = |user: String, home: PathBuf, uid: u32| {
        let key = home.to_string_lossy().to_string();
        if skip_home(&key) || !seen.insert(key) {
            return;
        }
        if extra_homes().is_empty() && !home.is_dir() {
            return;
        }
        out.push((user, home, uid));
    };
    for home in extra_homes() {
        let uid = fs::metadata(&home).map(|m| m.uid()).unwrap_or(u32::MAX);
        let user = if uid == u32::MAX { home.file_name().and_then(|s| s.to_str()).unwrap_or("extra").to_string() } else { owner_user_for_uid(uid) };
        add(user, home, uid);
    }
    if euid() != 0 && extra_homes().is_empty() {
        let home = std::env::var("HOME").unwrap_or_else(|_| ".".into());
        add(caller_user(), PathBuf::from(home), euid());
        return out;
    }
    if let Ok(text) = fs::read_to_string("/etc/passwd") {
        for line in text.lines() {
            let cols: Vec<&str> = line.split(':').collect();
            if cols.len() >= 6 {
                if let Ok(uid) = cols[2].parse::<u32>() {
                    add(cols[0].to_string(), PathBuf::from(cols[5]), uid);
                }
            }
        }
    }
    for base in ["/home", "/var/lib"] {
        if let Ok(rd) = fs::read_dir(base) {
            for ent in rd.flatten() {
                let path = ent.path();
                if path.is_dir() {
                    let uid = fs::metadata(&path).map(|m| m.uid()).unwrap_or(u32::MAX);
                    add(ent.file_name().to_string_lossy().into_owned(), path, uid);
                }
            }
        }
    }
    out
}

pub fn session_meta_dirs() -> Vec<(PathBuf, String)> {
    let mut dirs = Vec::new();
    let mut seen = std::collections::HashSet::new();
    let mut add = |p: PathBuf, owner: String| {
        if seen.insert(p.clone()) {
            dirs.push((p, owner));
        }
    };
    if let Ok(env_dir) = std::env::var("ATOOLS_SESSION_DIR") {
        if !env_dir.trim().is_empty() {
            add(PathBuf::from(env_dir), caller_user());
        }
    }
    add(
        atools_core::sessions_root::state_sessions_dir(),
        caller_user(),
    );
    if multi_uid_enabled() || std::env::var_os("ATOOLS_SESSION_DIR").is_none() {
        for (user, home, _) in discover_homes() {
            add(home.join(".atools/arouter/sessions"), user.clone());
            add(home.join(".atools/sessions"), user);
        }
        add(PathBuf::from("/var/log/atools/sessions"), "root".into());
        let actl = PathBuf::from(std::env::var("ACTL_ROOT").unwrap_or_else(|_| "/var/lib/actl".into()));
        if let Ok(sprints) = fs::read_dir(actl.join("sprints")) {
            for sprint in sprints.flatten() {
                if let Ok(stages) = fs::read_dir(sprint.path()) {
                    for stage in stages.flatten() {
                        if let Ok(runs) = fs::read_dir(stage.path().join("runs-sessions")) {
                            for run in runs.flatten() {
                                let owner = owner_user_for_path(&run.path());
                                add(run.path(), if owner.is_empty() { "root".into() } else { owner });
                            }
                        }
                    }
                }
            }
        }
    }
    dirs
}

pub fn pid_alive(pid: i32) -> bool {
    if pid <= 0 {
        return false;
    }
    Path::new(&format!("/proc/{pid}")).exists()
        || nix_kill0(pid)
}

fn nix_kill0(pid: i32) -> bool {
    std::process::Command::new("kill").args(["-0", &pid.to_string()]).status().map(|s| s.success()).unwrap_or(false)
        || Path::new(&format!("/proc/{pid}")).exists()
}

pub fn load_json_records(dir: &Path, owner: &str) -> Vec<Map<String, Value>> {
    let mut out = Vec::new();
    let Ok(rd) = fs::read_dir(dir) else { return out };
    for ent in rd.flatten() {
        let path = ent.path();
        let meta = if path.is_dir() { path.join("meta.json") } else { path.clone() };
        if !meta.is_file() || meta.extension().and_then(|s| s.to_str()) != Some("json") {
            continue;
        }
        let Ok(text) = fs::read_to_string(&meta) else { continue };
        let Ok(Value::Object(mut data)) = serde_json::from_str::<Value>(&text) else { continue };
        if data.get("session").or_else(|| data.get("label")).or_else(|| data.get("id")).is_none() {
            continue;
        }
        data.entry("owner_user".to_string()).or_insert_with(|| Value::String(if owner.is_empty() { owner_user_for_path(&meta) } else { owner.to_string() }));
        data.insert("_meta_path".into(), Value::String(meta.display().to_string()));
        out.push(data);
    }
    out
}

pub fn list_live_foreground() -> Vec<Map<String, Value>> {
    let mut live = Vec::new();
    let mut seen = std::collections::HashSet::new();
    let mut dirs = session_meta_dirs();
    if let Ok(home) = std::env::var("HOME") {
        dirs.push((PathBuf::from(home).join(".atools/arouter/sessions"), caller_user()));
    }
    for (dir, owner) in dirs {
        for rec in load_json_records(&dir, &owner) {
            let name = rec.get("session").or_else(|| rec.get("label")).or_else(|| rec.get("id")).and_then(|v| v.as_str()).unwrap_or("").to_string();
            if name.is_empty() || !seen.insert(name.clone()) {
                continue;
            }
            let stem = rec.get("_meta_path").and_then(|v| v.as_str()).map(PathBuf::from).and_then(|p| p.file_stem().map(|s| s.to_os_string()));
            if dir.join(format!("{name}.exit")).is_file() {
                continue;
            }
            if let Some(stem) = stem {
                if dir.join(format!("{}.exit", stem.to_string_lossy())).is_file() {
                    continue;
                }
            }
            let mode = rec.get("mode").and_then(|v| v.as_str()).unwrap_or("");
            let pid = rec.get("pid").and_then(|v| v.as_i64()).or_else(|| rec.get("pid").and_then(|v| v.as_u64()).map(|n| n as i64)).unwrap_or(0) as i32;
            if mode != "foreground" && pid <= 0 {
                continue;
            }
            if !pid_alive(pid) {
                continue;
            }
            live.push(rec);
        }
    }
    live
}

pub fn goose_db_paths() -> Vec<(PathBuf, String)> {
    let mut out = Vec::new();
    if let Ok(custom) = std::env::var("GOOSE_SESSIONS_DB") {
        if !custom.trim().is_empty() {
            out.push((PathBuf::from(custom), caller_user()));
        }
    }
    for (user, home, _) in discover_homes() {
        out.push((home.join(".local/share/goose/sessions/sessions.db"), user));
    }
    let pods = match std::env::var("ATOOLS_PODS_ROOT") {
        Ok(raw) if !raw.trim().is_empty() => PathBuf::from(raw),
        _ => atools_core::sessions_root::state_pods_dir(),
    };
    if let Ok(rd) = fs::read_dir(pods) {
        for ent in rd.flatten() {
            out.push((ent.path().join("home/.local/share/goose/sessions/sessions.db"), owner_user_for_path(&ent.path())));
        }
    }
    out
}
