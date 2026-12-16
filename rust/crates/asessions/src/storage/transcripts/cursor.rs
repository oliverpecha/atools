//! Cursor native-id discovery and transcript file enumeration.

use std::collections::{HashMap, HashSet};
use std::env;
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::thread;
use std::time::{Duration, Instant, UNIX_EPOCH};

use atools_core::config::TRANSCRIPTS_GLOB;

use crate::storage::primitives::uuid_re;

fn find_in_path(bin: &str) -> Option<PathBuf> {
    let path_var = env::var_os("PATH")?;
    for dir in env::split_paths(&path_var) {
        let cand = dir.join(bin);
        if let Ok(meta) = fs::metadata(&cand) {
            if meta.is_file() && (meta.permissions().mode() & 0o111 != 0) {
                return Some(cand);
            }
        }
    }
    None
}

pub fn discover_proven_cursor_native_id_from_proc(session_label: &str) -> Option<String> {
    if session_label.is_empty() {
        return None;
    }
    let tmux_bin = find_in_path("tmux")?;
    let mut child = Command::new(tmux_bin)
        .args(["list-panes", "-t", session_label, "-F", "#{pane_pid}"])
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .ok()?;

    let deadline = Instant::now() + Duration::from_secs(2);
    let status = loop {
        match child.try_wait() {
            Ok(Some(st)) => break st,
            Ok(None) => {
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    return None;
                }
                thread::sleep(Duration::from_millis(25));
            }
            Err(_) => return None,
        }
    };
    if !status.success() {
        return None;
    }
    let mut out_str = String::new();
    if let Some(mut stdout) = child.stdout.take() {
        use std::io::Read;
        let _ = stdout.read_to_string(&mut out_str);
    }
    let root_pids: HashSet<u32> = out_str
        .split_whitespace()
        .filter_map(|s| s.parse::<u32>().ok())
        .collect();
    if root_pids.is_empty() {
        return None;
    }

    let proc_entries = fs::read_dir("/proc").ok()?;
    let all_pids: Vec<u32> = proc_entries
        .filter_map(|e| e.ok())
        .filter_map(|e| e.file_name().to_str()?.parse::<u32>().ok())
        .collect();

    let mut parent_map: HashMap<u32, u32> = HashMap::new();
    for &pid in &all_pids {
        if let Ok(stat_txt) = fs::read_to_string(format!("/proc/{pid}/stat")) {
            if let Some(rparen) = stat_txt.rfind(')') {
                let rest = stat_txt.get(rparen + 2..).unwrap_or("");
                if let Some(ppid_str) = rest.split_whitespace().nth(1) {
                    if let Ok(ppid) = ppid_str.parse::<u32>() {
                        parent_map.insert(pid, ppid);
                    }
                }
            }
        }
    }

    let under_pane = |pid: u32| -> bool {
        let mut cur = Some(pid);
        let mut seen = HashSet::new();
        for _ in 0..40 {
            let Some(c) = cur else {
                return false;
            };
            if c <= 1 || seen.contains(&c) {
                return false;
            }
            if root_pids.contains(&c) {
                return true;
            }
            seen.insert(c);
            cur = parent_map.get(&c).copied();
        }
        false
    };

    let mut found_uuids: HashSet<String> = HashSet::new();
    for pid in all_pids {
        if !under_pane(pid) {
            continue;
        }
        let fd_dir = format!("/proc/{pid}/fd");
        let Ok(fds) = fs::read_dir(&fd_dir) else {
            continue;
        };
        for fd_entry in fds.flatten() {
            if let Ok(target) = fs::read_link(fd_entry.path()) {
                let t_str = target.to_string_lossy();
                if t_str.contains("agent-transcripts") || t_str.contains("/chats/") {
                    if let Some(m) = uuid_re().find(&t_str) {
                        found_uuids.insert(m.as_str().to_lowercase());
                    }
                }
            }
        }
    }

    if found_uuids.len() == 1 {
        found_uuids.into_iter().next()
    } else {
        None
    }
}

fn glob_match_segment(pattern: &str, name: &str) -> bool {
    if pattern == "*" {
        return true;
    }
    if !pattern.contains('*') && !pattern.contains('?') {
        return pattern == name;
    }
    let p_chars: Vec<char> = pattern.chars().collect();
    let n_chars: Vec<char> = name.chars().collect();
    let mut pi = 0;
    let mut ni = 0;
    let mut star_idx: Option<usize> = None;
    let mut match_idx = 0;
    while ni < n_chars.len() {
        if pi < p_chars.len() && (p_chars[pi] == '?' || p_chars[pi] == n_chars[ni]) {
            pi += 1;
            ni += 1;
        } else if pi < p_chars.len() && p_chars[pi] == '*' {
            star_idx = Some(pi);
            match_idx = ni;
            pi += 1;
        } else if let Some(si) = star_idx {
            pi = si + 1;
            match_idx += 1;
            ni = match_idx;
        } else {
            return false;
        }
    }
    while pi < p_chars.len() && p_chars[pi] == '*' {
        pi += 1;
    }
    pi == p_chars.len()
}

fn expand_simple_glob(pattern: &str) -> Vec<PathBuf> {
    let p = Path::new(pattern);
    let mut comps = p.components().peekable();
    let mut current: Vec<PathBuf> = if p.is_absolute() {
        let _ = comps.next();
        vec![PathBuf::from("/")]
    } else {
        vec![PathBuf::from(".")]
    };

    for comp in comps {
        let seg = comp.as_os_str().to_string_lossy();
        let mut next = Vec::new();
        for base in current {
            if !seg.contains('*') && !seg.contains('?') {
                let cand = base.join(comp.as_os_str());
                if cand.exists() {
                    next.push(cand);
                }
            } else if let Ok(entries) = fs::read_dir(&base) {
                for entry in entries.flatten() {
                    let fname = entry.file_name();
                    let fname_str = fname.to_string_lossy();
                    if fname_str.starts_with('.') && !seg.starts_with('.') {
                        continue;
                    }
                    if glob_match_segment(&seg, &fname_str) {
                        next.push(entry.path());
                    }
                }
            }
        }
        current = next;
        if current.is_empty() {
            break;
        }
    }
    current
}

fn cursor_home_isolated() -> bool {
    if env::var("ATOOLS_CURSOR_HOME").ok().is_some_and(|v| !v.trim().is_empty()) {
        return true;
    }
    match env::var("HOME") {
        Ok(home) => {
            let norm = home.trim().trim_end_matches('/');
            !norm.is_empty() && norm != "/root"
        }
        Err(_) => false,
    }
}

fn resolve_cursor_home() -> PathBuf {
    if let Ok(v) = env::var("ATOOLS_CURSOR_HOME") {
        let t = v.trim();
        if !t.is_empty() {
            return PathBuf::from(t);
        }
    }
    if let Ok(home) = env::var("HOME") {
        if !home.is_empty() {
            return PathBuf::from(home).join(".cursor");
        }
    }
    PathBuf::from("/root/.cursor")
}

pub fn get_unique_session_files() -> Vec<PathBuf> {
    let mut all_files = if let Ok(ov) = env::var("ATOOLS_TRANSCRIPTS_GLOB") {
        if !ov.is_empty() {
            expand_simple_glob(&ov)
        } else {
            Vec::new()
        }
    } else {
        let home = resolve_cursor_home();
        let pattern = home
            .join("projects")
            .join("*")
            .join("agent-transcripts")
            .join("*")
            .join("*.jsonl");
        let mut files = expand_simple_glob(&pattern.to_string_lossy());
        if files.is_empty() && !cursor_home_isolated() {
            files = expand_simple_glob(TRANSCRIPTS_GLOB);
        }
        files
    };

    all_files.sort_by(|a, b| {
        let ma = fs::metadata(a)
            .and_then(|m| m.modified())
            .ok()
            .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
            .unwrap_or_default();
        let mb = fs::metadata(b)
            .and_then(|m| m.modified())
            .ok()
            .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
            .unwrap_or_default();
        mb.cmp(&ma)
    });

    let mut seen: HashMap<String, PathBuf> = HashMap::new();
    let mut order: Vec<String> = Vec::new();
    for f in all_files {
        let uid = f
            .parent()
            .and_then(|p| p.file_name())
            .map(|s| s.to_string_lossy().into_owned())
            .unwrap_or_default();
        let is_tx = f.file_name().and_then(|s| s.to_str()) == Some("transcript.jsonl");
        use std::collections::hash_map::Entry;
        match seen.entry(uid.clone()) {
            Entry::Vacant(e) => {
                order.push(uid);
                e.insert(f);
            }
            Entry::Occupied(mut e) if is_tx => {
                e.insert(f);
            }
            Entry::Occupied(_) => {}
        }
    }

    order.into_iter().filter_map(|k| seen.remove(&k)).collect()
}
