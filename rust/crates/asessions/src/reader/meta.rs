//! Cursor chat metadata, arouter name records, and legacy identity matching.

use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

use serde_json::{Map, Value};

use super::text::{format_pretty_utc, stream_embedded_timestamps};
use crate::storage::primitives::parse_utc_to_epoch;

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
fn chat_roots() -> Vec<PathBuf> {
    let cursor = std::env::var("ATOOLS_CURSOR_HOME").ok();
    let home = std::env::var("HOME").ok();
    chat_roots_from(cursor.as_deref(), home.as_deref())
}

/// Resolve chat roots from explicit env values so tests can prove the policy
/// without reading the host filesystem.
fn chat_roots_from(cursor_home: Option<&str>, home: Option<&str>) -> Vec<PathBuf> {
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

fn json_str<'a>(map: &'a Map<String, Value>, key: &str) -> Option<&'a str> {
    map.get(key).and_then(|v| v.as_str())
}

pub fn get_session_meta(uuid_str: &str) -> Map<String, Value> {
    let mut meta = Map::new();
    meta.insert("model".into(), Value::String("gemini-3.8-flash".into()));
    meta.insert("title".into(), Value::String("N/A".into()));
    meta.insert("duration".into(), Value::String("N/A".into()));
    meta.insert("created_ms".into(), Value::Null);
    meta.insert("updated_ms".into(), Value::Null);
    meta.insert("created_utc".into(), Value::String("N/A".into()));
    meta.insert("updated_utc".into(), Value::String("N/A".into()));
    meta.insert("cwd".into(), Value::String("unknown".into()));
    meta.insert("approval_mode".into(), Value::String("default".into()));

    let Some(cdir) = find_chat_dir(uuid_str) else {
        return meta;
    };
    let meta_json = Path::new(&cdir).join("meta.json");
    if let Ok(raw) = fs::read_to_string(&meta_json) {
        if let Ok(Value::Object(d)) = serde_json::from_str::<Value>(&raw) {
            if let Some(ms) = d.get("createdAtMs").and_then(|v| v.as_i64()) {
                meta.insert("created_ms".into(), Value::from(ms));
                meta.insert("created_utc".into(), Value::String(format_pretty_utc(Some(ms))));
            }
            if let Some(ms) = d.get("updatedAtMs").and_then(|v| v.as_i64()) {
                meta.insert("updated_ms".into(), Value::from(ms));
                meta.insert("updated_utc".into(), Value::String(format_pretty_utc(Some(ms))));
            }
            if let Some(cwd) = json_str(&d, "cwd") {
                meta.insert("cwd".into(), Value::String(cwd.to_string()));
            }
            if let Some(title) = json_str(&d, "title") {
                meta.insert("title".into(), Value::String(title.to_string()));
            }
            if let (Some(c), Some(u)) = (
                meta.get("created_ms").and_then(|v| v.as_i64()),
                meta.get("updated_ms").and_then(|v| v.as_i64()),
            ) {
                if u >= c {
                    let sec = ((u - c) / 1000) as f64;
                    meta.insert(
                        "duration".into(),
                        Value::String(atools_core::duration::format_compact_duration(sec)),
                    );
                }
            }
        }
    }
    let store_db = Path::new(&cdir).join("store.db");
    if store_db.is_file() {
        if let Some((model, approval, name)) = read_store_model(&store_db) {
            meta.insert("model".into(), Value::String(model));
            meta.insert("approval_mode".into(), Value::String(approval));
            if meta.get("title").and_then(|v| v.as_str()) == Some("N/A") {
                if let Some(name) = name {
                    meta.insert("title".into(), Value::String(name));
                }
            }
        }
    }
    meta
}

fn quote_ident(name: &str) -> String {
    format!("\"{}\"", name.replace('"', "\"\""))
}

/// Header columns only. `substr` keeps a multi-megabyte meta blob off the heap.
fn bounded_meta_columns(conn: &rusqlite::Connection) -> Option<Vec<String>> {
    let mut info = conn.prepare("PRAGMA table_info(\"meta\")").ok()?;
    let names: Vec<String> = info
        .query_map([], |row| row.get::<_, String>(1))
        .ok()?
        .filter_map(|name| name.ok())
        .collect();
    if names.is_empty() {
        return None;
    }
    let proj = names
        .iter()
        .map(|name| {
            let q = quote_ident(name);
            format!("substr({q}, 1, 16384)")
        })
        .collect::<Vec<_>>()
        .join(", ");
    let sql = format!("SELECT {proj} FROM \"meta\" LIMIT 1");
    let mut stmt = conn.prepare(&sql).ok()?;
    let mut rows = stmt.query([]).ok()?;
    let row = rows.next().ok()??;
    let mut out = Vec::with_capacity(names.len());
    for idx in 0..names.len() {
        match row.get::<_, String>(idx) {
            Ok(text) => out.push(text),
            Err(_) => break,
        }
    }
    Some(out)
}

fn read_store_model(path: &Path) -> Option<(String, String, Option<String>)> {
    let conn = crate::storage::transcripts::open_sqlite_readonly(path).ok()?;
    let texts = bounded_meta_columns(&conn)?;
    for mut text in texts {
        let lower = text.to_ascii_lowercase();
        if lower.starts_with("7b") {
            if let Ok(bytes) = hex_decode(&text) {
                text = String::from_utf8_lossy(&bytes).into_owned();
            }
        }
        if text.contains("lastUsedModel") {
            let parsed: Value = serde_json::from_str(&text).ok()?;
            let model = parsed
                .get("lastUsedModel")
                .and_then(|v| v.as_str())
                .unwrap_or("gemini-3.8-flash")
                .to_string();
            let approval = parsed
                .get("approvalMode")
                .and_then(|v| v.as_str())
                .unwrap_or("default")
                .to_string();
            let name = parsed
                .get("name")
                .and_then(|v| v.as_str())
                .map(|s| s.to_string());
            return Some((model, approval, name));
        }
    }
    None
}

fn hex_decode(s: &str) -> Result<Vec<u8>, ()> {
    if !s.len().is_multiple_of(2) {
        return Err(());
    }
    let mut out = Vec::with_capacity(s.len() / 2);
    let bytes = s.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        let hi = hex_val(bytes[i])?;
        let lo = hex_val(bytes[i + 1])?;
        out.push((hi << 4) | lo);
        i += 2;
    }
    Ok(out)
}

fn hex_val(b: u8) -> Result<u8, ()> {
    match b {
        b'0'..=b'9' => Ok(b - b'0'),
        b'a'..=b'f' => Ok(b - b'a' + 10),
        b'A'..=b'F' => Ok(b - b'A' + 10),
        _ => Err(()),
    }
}

pub fn enrich_meta_from_transcript(meta: &mut Map<String, Value>, fpath: &str) -> Map<String, Value> {
    let path = Path::new(fpath);
    if fpath.is_empty() || !path.is_file() {
        return meta.clone();
    }
    let timestamps = stream_embedded_timestamps(path);
    let st = fs::metadata(path).ok();
    let file_mtime = st.as_ref().and_then(|m| m.modified().ok()).and_then(|t| {
        t.duration_since(std::time::UNIX_EPOCH)
            .ok()
            .map(|d| d.as_millis() as i64)
    });
    let file_ctime = st.as_ref().and_then(|m| m.created().ok()).and_then(|t| {
        t.duration_since(std::time::UNIX_EPOCH)
            .ok()
            .map(|d| d.as_millis() as i64)
    });
    let start_ms = timestamps.first().copied().or(file_ctime);
    let mut end_ms = if timestamps.len() > 1 {
        timestamps.last().copied()
    } else {
        file_mtime
    };
    if let (Some(s), Some(e)) = (start_ms, end_ms) {
        if e < s {
            end_ms = file_mtime;
        }
    }
    let created_missing = meta.get("created_utc").and_then(|v| v.as_str()).unwrap_or("N/A") == "N/A"
        || meta.get("created_utc").is_none();
    if created_missing {
        if let Some(ms) = start_ms {
            meta.insert("created_utc".into(), Value::String(format_pretty_utc(Some(ms))));
            meta.insert("created_ms".into(), Value::from(ms));
        }
    }
    let updated_missing = meta.get("updated_utc").and_then(|v| v.as_str()).unwrap_or("N/A") == "N/A"
        || meta.get("updated_utc").is_none();
    if updated_missing {
        if let Some(ms) = end_ms {
            meta.insert("updated_utc".into(), Value::String(format_pretty_utc(Some(ms))));
            meta.insert("updated_ms".into(), Value::from(ms));
        }
    }
    let dur_missing = meta.get("duration").and_then(|v| v.as_str()).unwrap_or("N/A") == "N/A"
        || meta.get("duration").is_none();
    if dur_missing {
        if let (Some(s), Some(e)) = (start_ms, end_ms) {
            if e >= s {
                let sec = ((e - s) as f64) / 1000.0;
                meta.insert(
                    "duration".into(),
                    Value::String(atools_core::duration::format_compact_duration(sec)),
                );
            }
        }
    }
    meta.clone()
}

fn meta_dirs() -> Vec<PathBuf> {
    if let Ok(env_dir) = std::env::var("ATOOLS_SESSION_DIR") {
        if !env_dir.trim().is_empty() {
            return vec![PathBuf::from(env_dir)];
        }
    }
    let sess_root = std::env::var("ATOOLS_SESSIONS_ROOT")
        .ok()
        .filter(|s| !s.trim().is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/var/log/atools/sessions"));
    let custom = std::env::var("ATOOLS_LEGACY_META_DIRS").unwrap_or_default();
    let custom = custom.trim();
    let mut dirs = vec![sess_root];
    if !custom.is_empty() {
        for p in std::env::split_paths(custom) {
            if !p.as_os_str().is_empty() {
                dirs.push(p);
            }
        }
    } else if let Ok(home) = std::env::var("HOME") {
        let home = PathBuf::from(home);
        dirs.push(home.join(".atools/arouter/sessions"));
        dirs.push(home.join(".atools/sessions"));
        dirs.push(home.join(".cursor/sessions"));
    }
    dirs
}

fn list_meta_files(dir: &Path) -> Vec<PathBuf> {
    let mut out = Vec::new();
    let Ok(rd) = fs::read_dir(dir) else {
        return out;
    };
    let mut ents: Vec<_> = rd.filter_map(|e| e.ok()).collect();
    ents.sort_by_key(|e| e.file_name());
    for ent in ents {
        let path = ent.path();
        let name = ent.file_name().to_string_lossy().into_owned();
        if path.is_file() && name.ends_with(".json") {
            out.push(path);
        } else if path.is_dir() {
            let meta = path.join("meta.json");
            if meta.is_file() {
                out.push(meta);
            }
        }
    }
    out
}

pub fn load_all_session_names() -> Vec<Map<String, Value>> {
    let env_locked = std::env::var("ATOOLS_SESSION_DIR")
        .ok()
        .is_some_and(|v| !v.trim().is_empty());
    let mut results = Vec::new();
    let mut seen = std::collections::HashSet::new();
    let mut topics_backfill = Vec::new();
    for dir in meta_dirs() {
        if !dir.is_dir() {
            continue;
        }
        for f in list_meta_files(&dir) {
            let bname = f.file_name().and_then(|s| s.to_str()).unwrap_or("");
            if matches!(bname, "topics.json" | "arouter-fleet.topics.json" | "tg_ephemeral.json") {
                if !env_locked && bname == "arouter-fleet.topics.json" {
                    topics_backfill.extend(read_topics_backfill(&f));
                }
                continue;
            }
            let real = fs::canonicalize(&f).unwrap_or_else(|_| f.clone());
            if !seen.insert(f.clone()) || !seen.insert(real) {
                continue;
            }
            let Ok(raw) = fs::read_to_string(&f) else {
                continue;
            };
            let Ok(Value::Object(mut data)) = serde_json::from_str::<Value>(&raw) else {
                continue;
            };
            let has_id = ["session", "label", "id"]
                .iter()
                .any(|k| data.get(*k).and_then(|v| v.as_str()).is_some_and(|s| !s.is_empty()));
            if !has_id {
                continue;
            }
            let session_empty = data
                .get("session")
                .and_then(|v| v.as_str())
                .is_none_or(|s| s.is_empty());
            if session_empty {
                if let Some(label) = data.get("label").and_then(|v| v.as_str()) {
                    if !label.is_empty() {
                        data.insert("session".into(), Value::String(label.to_string()));
                    }
                }
            }
            results.push(data);
        }
    }
    let mut by_label: std::collections::HashMap<String, usize> = std::collections::HashMap::new();
    for (i, rec) in results.iter().enumerate() {
        let lbl = rec
            .get("label")
            .or_else(|| rec.get("session"))
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        by_label.entry(lbl).or_insert(i);
    }
    for tb in topics_backfill {
        let lbl = tb
            .get("label")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        if let Some(&idx) = by_label.get(&lbl) {
            let rec = &mut results[idx];
            let chat_missing = rec.get("chat_id").and_then(|v| v.as_str()).is_none_or(|s| s.is_empty());
            let sid = rec.get("session_id").and_then(|v| v.as_str()).unwrap_or("");
            if chat_missing && (sid.is_empty() || sid == lbl) {
                if let Some(v) = tb.get("session_id").cloned() {
                    rec.insert("session_id".into(), v);
                }
                if let Some(v) = tb.get("chat_id").cloned() {
                    rec.insert("chat_id".into(), v);
                }
            }
        } else {
            results.push(tb);
        }
    }
    results
}

fn read_topics_backfill(path: &Path) -> Vec<Map<String, Value>> {
    let mut out = Vec::new();
    let Ok(raw) = fs::read_to_string(path) else {
        return out;
    };
    let Ok(data) = serde_json::from_str::<Value>(&raw) else {
        return out;
    };
    let Some(topics) = data.get("topics").and_then(|v| v.as_object()) else {
        return out;
    };
    for (tkey, tval) in topics {
        let Some(tval) = tval.as_object() else {
            continue;
        };
        let sess = tval
            .get("session")
            .and_then(|v| v.as_str())
            .filter(|s| !s.trim().is_empty())
            .unwrap_or(tkey)
            .trim()
            .to_string();
        let fid = tval
            .get("full_id")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim()
            .to_string();
        if sess.is_empty()
            || fid.is_empty()
            || sess.starts_with("none-")
            || sess.starts_with("resume-")
            || sess.starts_with("agent-resumed")
        {
            continue;
        }
        let mut rec = Map::new();
        rec.insert("session".into(), Value::String(sess.clone()));
        rec.insert("label".into(), Value::String(sess.clone()));
        rec.insert("name".into(), Value::String(sess));
        rec.insert("session_id".into(), Value::String(fid.clone()));
        rec.insert("chat_id".into(), Value::String(fid));
        if let Some(c) = tval.get("created_at").cloned() {
            rec.insert("start_time".into(), c);
        }
        out.push(rec);
    }
    out
}

pub fn cursor_chat_title(meta: &Map<String, Value>) -> String {
    let title = meta.get("title").and_then(|v| v.as_str()).unwrap_or("").trim();
    if title.is_empty() || title.eq_ignore_ascii_case("N/A") {
        String::new()
    } else {
        title.to_string()
    }
}

pub fn pick_display_name(arouter_name: &str, meta: &Map<String, Value>, uid: &str) -> String {
    let title = meta.get("title").and_then(|v| v.as_str()).unwrap_or("").trim();
    if !title.is_empty() && !title.eq_ignore_ascii_case("N/A") {
        return title.to_string();
    }
    let an = arouter_name.trim();
    let uid8: String = uid.chars().take(8).collect();
    let generated = an.starts_with("resume-") || an.starts_with("agent-resumed") || an.starts_with("none-");
    if !an.is_empty() && an != uid && an != uid8 && !generated {
        return an.to_string();
    }
    if !uid8.is_empty() {
        uid8
    } else if !an.is_empty() {
        an.to_string()
    } else {
        "-".to_string()
    }
}

pub fn parse_record_start_time(start_time: Option<&Value>) -> Option<f64> {
    match start_time {
        None | Some(Value::Null) => None,
        Some(Value::Number(n)) => n.as_f64(),
        Some(Value::String(s)) => {
            let s = s.trim();
            if s.is_empty() {
                return None;
            }
            if let Ok(f) = s.parse::<f64>() {
                return Some(f);
            }
            parse_utc_to_epoch(Some(&Value::String(s.to_string())))
        }
        _ => None,
    }
}

pub fn is_synthetic_label(name: &str) -> bool {
    let n = name.trim();
    n.is_empty() || n.starts_with("none-") || n.starts_with("resume-") || n.starts_with("agent-resumed")
}

#[cfg(test)]
#[path = "meta_hermetic.rs"]
mod hermetic_tests;

