//! Cursor chat-directory roots and the cached directory scan.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

struct CachedChatDirs {
    cursor_home: Option<String>,
    home: Option<String>,
    dirs: Vec<String>,
}

static CHAT_DIRS: Mutex<Option<CachedChatDirs>> = Mutex::new(None);

/// Trim surrounding whitespace and a trailing slash so `/root` and `/root/` match.
fn normalized_home(raw: &str) -> String {
    let trimmed = raw.trim().trim_end_matches('/');
    if trimmed.is_empty() && raw.trim().starts_with('/') {
        "/".to_string()
    } else {
        trimmed.to_string()
    }
}

/// Host Cursor chats live at `/root/.cursor/chats`. Skip that tree when
/// `ATOOLS_CURSOR_HOME` is set, or when `HOME` is any path other than `/root`.
pub(super) fn chat_roots() -> Vec<PathBuf> {
    let cursor = std::env::var("ATOOLS_CURSOR_HOME").ok();
    let home = std::env::var("HOME").ok();
    chat_roots_from(cursor.as_deref(), home.as_deref())
}

/// Resolve chat roots from explicit env values so tests can prove the policy
/// without reading the host filesystem.
pub(super) fn chat_roots_from(cursor_home: Option<&str>, home: Option<&str>) -> Vec<PathBuf> {
    if let Some(raw) = cursor_home {
        let cursor = raw.trim();
        if !cursor.is_empty() {
            return vec![PathBuf::from(cursor).join("chats")];
        }
    }
    let scan_host = home.is_none_or(|h| normalized_home(h) == "/root");
    let mut roots = Vec::new();
    if scan_host {
        roots.push(PathBuf::from("/root/.cursor/chats"));
    }
    if let Some(raw) = home {
        let home = normalized_home(raw);
        if !home.is_empty() {
            let home_chats = PathBuf::from(&home).join(".cursor").join("chats");
            if roots.iter().all(|root| root != &home_chats) {
                roots.push(home_chats);
            }
        }
    }
    roots
}

pub fn invalidate_chat_dir_cache() {
    if let Ok(mut guard) = CHAT_DIRS.lock() {
        *guard = None;
    }
}

pub fn chat_dir_list() -> Vec<String> {
    let cursor_home = std::env::var("ATOOLS_CURSOR_HOME").ok();
    let home = std::env::var("HOME").ok();
    let mut guard = CHAT_DIRS.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(cached) = guard.as_ref() {
        if cached.cursor_home == cursor_home && cached.home == home {
            return cached.dirs.clone();
        }
    }
    let dirs = scan_chat_dirs(&chat_roots());
    *guard = Some(CachedChatDirs {
        cursor_home,
        home,
        dirs: dirs.clone(),
    });
    dirs
}

fn scan_chat_dirs(roots: &[PathBuf]) -> Vec<String> {
    let mut out = Vec::new();
    for root in roots {
        let Ok(level1) = fs::read_dir(root) else {
            continue;
        };
        let mut dirs: Vec<_> = level1.filter_map(|e| e.ok()).collect();
        dirs.sort_by_key(|e| e.file_name());
        for ent in dirs {
            let path = ent.path();
            if !path.is_dir() {
                continue;
            }
            let Ok(level2) = fs::read_dir(&path) else {
                continue;
            };
            let mut kids: Vec<_> = level2.filter_map(|e| e.ok()).collect();
            kids.sort_by_key(|e| e.file_name());
            for kid in kids {
                if kid.path().is_dir() {
                    out.push(kid.path().to_string_lossy().into_owned());
                }
            }
        }
    }
    out
}

pub fn find_chat_dir(uuid_str: &str) -> Option<String> {
    if uuid_str.is_empty() {
        return None;
    }
    chat_dir_list()
        .into_iter()
        .find(|path| {
            Path::new(path)
                .file_name()
                .and_then(|n| n.to_str())
                .is_some_and(|name| name.contains(uuid_str))
        })
}
