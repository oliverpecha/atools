//! Resolve a CLI target to a transcript path or `goose:<id>` handle.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use serde_json::{Map, Value};

use super::goose::goose_db_path;
use super::goose_match::match_goose_session_for_arouter;
use super::ReaderError;
use crate::storage::primitives::get_sessions_root;
use crate::storage::transcripts::get_unique_session_files;

#[derive(Clone, Debug)]
pub struct LooseSession {
    pub dir: PathBuf,
    pub dir_name: String,
    pub id: String,
    pub canonical_id: String,
    pub label: String,
    pub session_name: String,
    pub name: String,
    pub engine: String,
    pub tier: String,
    pub model: String,
    pub native_id: String,
    pub created_at: String,
    pub updated_at: String,
    pub status: String,
    pub prompt: String,
    pub transcript_state: String,
    pub execution_class: String,
    pub pod_db: String,
    pub role: String,
}

fn pick_str(obj: &Map<String, Value>, keys: &[&str]) -> String {
    for key in keys {
        if let Some(s) = obj.get(*key).and_then(|v| v.as_str()) {
            let t = s.trim();
            if !t.is_empty() {
                return t.to_string();
            }
        }
    }
    String::new()
}

pub fn loose_canonical_sessions() -> Vec<LooseSession> {
    if crate::storage::primitives::is_legacy_flat_test_mode() {
        return Vec::new();
    }
    let Ok(root) = get_sessions_root() else {
        return Vec::new();
    };
    if !root.is_dir() {
        return Vec::new();
    }
    let Ok(rd) = fs::read_dir(&root) else {
        return Vec::new();
    };
    let mut ents: Vec<_> = rd.filter_map(|e| e.ok()).collect();
    ents.sort_by_key(|e| e.file_name());
    let mut out = Vec::new();
    for ent in ents {
        let path = ent.path();
        let Ok(meta) = fs::symlink_metadata(&path) else {
            continue;
        };
        if meta.file_type().is_symlink() || !meta.is_dir() {
            continue;
        }
        let mfile = path.join("meta.json");
        if !mfile.is_file() {
            continue;
        }
        let Ok(raw) = fs::read_to_string(&mfile) else {
            continue;
        };
        let Ok(Value::Object(obj)) = serde_json::from_str::<Value>(&raw) else {
            continue;
        };
        let dir_name = ent.file_name().to_string_lossy().into_owned();
        let canonical_id = pick_str(&obj, &["canonical_id", "id"]);
        let id = if canonical_id.is_empty() {
            pick_str(&obj, &["id"]).if_empty(&dir_name)
        } else if obj.get("id").and_then(|v| v.as_str()).is_some_and(|s| !s.trim().is_empty()) {
            pick_str(&obj, &["id"])
        } else {
            canonical_id.clone()
        };
        let session_name = pick_str(&obj, &["session_name", "session", "label", "name"]);
        let label = pick_str(&obj, &["label", "session", "session_name", "name"]);
        let label = if label.is_empty() { id.clone() } else { label };
        let artifacts = obj.get("artifacts").and_then(|v| v.as_object());
        let transcript_state = artifacts
            .and_then(|a| a.get("transcript_state"))
            .and_then(|v| v.as_str())
            .unwrap_or("metadata-only")
            .to_string();
        let native_raw = pick_str(&obj, &["engine_session_id", "native_session_id", "chat_id"]);
        let native_id = if !native_raw.is_empty() && (native_raw == id || native_raw == canonical_id) {
            String::new()
        } else {
            native_raw
        };
        out.push(LooseSession {
            dir: path,
            dir_name,
            id,
            canonical_id,
            session_name,
            name: pick_str(&obj, &["name", "title", "session_name", "label"]),
            engine: {
                let e = pick_str(&obj, &["engine"]);
                if e.is_empty() { "cursor".into() } else { e }
            },
            tier: {
                let t = pick_str(&obj, &["tier"]);
                if t.is_empty() { "—".into() } else { t }
            },
            model: {
                let m = pick_str(&obj, &["model"]);
                if m.is_empty() { "-".into() } else { m }
            },
            native_id,
            created_at: pick_str(&obj, &["created_at", "start_time"]),
            updated_at: pick_str(&obj, &["updated_at"]),
            status: {
                let s = pick_str(&obj, &["status"]);
                if s.is_empty() { "completed".into() } else { s }
            },
            prompt: pick_str(&obj, &["prompt"]),
            label,
            transcript_state,
            execution_class: pick_str(&obj, &["execution_class"]),
            pod_db: artifacts.and_then(|a| a.get("pod_db")).and_then(|v| v.as_str()).unwrap_or("").trim().to_string(),
            role: pick_str(&obj, &["role"]),
        });
    }
    out
}

trait IfEmpty {
    fn if_empty(self, fallback: &str) -> String;
}

impl IfEmpty for String {
    fn if_empty(self, fallback: &str) -> String {
        if self.is_empty() { fallback.to_string() } else { self }
    }
}

fn mtime_ns(path: &Path) -> u128 {
    fs::metadata(path)
        .and_then(|m| m.modified())
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_nanos())
        .unwrap_or(0)
}

fn live_cursor_transcript(session_dir: &Path) -> Option<PathBuf> {
    let raw = fs::read_to_string(session_dir.join("meta.json")).ok()?;
    let Value::Object(obj) = serde_json::from_str::<Value>(&raw).ok()? else {
        return None;
    };
    let eng = pick_str(&obj, &["engine"]).to_lowercase();
    if !eng.is_empty() && eng != "cursor" && eng != "cursor-agent" {
        return None;
    }
    if let Some(src) = obj
        .get("artifacts")
        .and_then(|v| v.as_object())
        .and_then(|a| a.get("transcript_source"))
        .and_then(|v| v.as_str())
    {
        let trimmed = src.trim();
        let path = PathBuf::from(trimmed);
        if !trimmed.is_empty() && path.is_file() {
            return Some(path);
        }
    }
    let bound = pick_str(&obj, &["engine_session_id", "chat_id", "session_id"]);
    if bound.is_empty() {
        return None;
    }
    for f in get_unique_session_files() {
        let parent = f.parent().and_then(|p| p.file_name()).and_then(|s| s.to_str()).unwrap_or("");
        let stem = f.file_stem().and_then(|s| s.to_str()).unwrap_or("");
        if parent == bound || stem == bound {
            return Some(f);
        }
    }
    None
}

fn prefer_live(session: &LooseSession, tx: &Path, full_id: String) -> (String, String) {
    if let Some(live) = live_cursor_transcript(&session.dir) {
        if live.is_file() && mtime_ns(&live) >= mtime_ns(tx) {
            return (live.display().to_string(), full_id);
        }
    }
    (tx.display().to_string(), full_id)
}

fn goose_native_exists(native: &str) -> bool {
    match_goose_session_for_arouter(native, true, None, None, None, true)
        .ok()
        .flatten()
        .is_some()
}

fn materialize(session: &LooseSession) -> (String, String) {
    let full_id = if !session.id.is_empty() {
        session.id.clone()
    } else {
        session.dir_name.clone()
    };
    let tx = session.dir.join("transcript.jsonl");
    let engine = session.engine.to_lowercase();
    let native = session.native_id.trim();
    let l2 = session.execution_class.eq_ignore_ascii_case("L2");
    let nonempty = tx.is_file() && fs::metadata(&tx).map(|m| m.len() > 0).unwrap_or(false);
    if l2 && nonempty {
        return prefer_live(session, &tx, full_id);
    }
    if engine == "goose" && !native.is_empty() && !l2 {
        let missing = !tx.is_file();
        let empty = tx.is_file() && !nonempty;
        let t_ns = mtime_ns(&tx);
        let db = goose_db_path();
        let wal = PathBuf::from(format!("{}-wal", db.display()));
        let db_newer = mtime_ns(&db) > t_ns || mtime_ns(&wal) > t_ns;
        if (missing || empty || db_newer) && goose_native_exists(native) {
            return (format!("goose:{native}"), full_id);
        }
    }
    if tx.is_file() {
        return prefer_live(session, &tx, full_id);
    }
    for name in ["authoritative.log", "console.log", "digest.txt", "meta.json"] {
        let path = session.dir.join(name);
        if path.is_file() {
            return (path.display().to_string(), full_id);
        }
    }
    if engine == "goose" && !native.is_empty() && !l2 && goose_native_exists(native) {
        return (format!("goose:{native}"), full_id);
    }
    if l2 && session.pod_db.ends_with(".jsonl") {
        let pod = PathBuf::from(&session.pod_db);
        if pod.is_file() && !tx.is_file() {
            return (pod.display().to_string(), full_id);
        }
    }
    (String::new(), full_id)
}

fn matches_loose(sessions: &[LooseSession], target: &str, name_only: bool) -> Vec<LooseSession> {
    let t = target.trim();
    if t.is_empty() {
        return Vec::new();
    }
    if name_only {
        return sessions
            .iter()
            .filter(|s| {
                (!s.label.is_empty() && s.label == t)
                    || (!s.session_name.is_empty() && s.session_name == t)
                    || (!s.name.is_empty() && s.name == t)
            })
            .cloned()
            .collect();
    }
    let exact: Vec<_> = sessions
        .iter()
        .filter(|s| s.id == t || s.dir_name == t || s.canonical_id == t || (!s.native_id.is_empty() && s.native_id == t))
        .cloned()
        .collect();
    if !exact.is_empty() {
        return exact;
    }
    let labels: Vec<_> = sessions
        .iter()
        .filter(|s| {
            (!s.label.is_empty() && s.label == t)
                || (!s.session_name.is_empty() && s.session_name == t)
                || (!s.name.is_empty() && s.name == t)
        })
        .cloned()
        .collect();
    if !labels.is_empty() {
        return labels;
    }
    if t.len() >= 4 {
        let tl = t.to_lowercase();
        return sessions
            .iter()
            .filter(|s| {
                s.id.to_lowercase().starts_with(&tl)
                    || s.dir_name.to_lowercase().starts_with(&tl)
                    || s.native_id.to_lowercase().starts_with(&tl)
            })
            .cloned()
            .collect();
    }
    Vec::new()
}

pub fn resolve_session_path(target: &str, name_only: bool) -> Result<Option<(String, String)>, ReaderError> {
    let target = target.trim();
    if target.is_empty() {
        return Ok(None);
    }
    let sessions = loose_canonical_sessions();
    let hits = matches_loose(&sessions, target, name_only);
    if hits.len() > 1 {
        return Err(ReaderError::Ambiguous(format!(
            "Ambiguous session target '{target}' matches {} canonical sessions",
            hits.len()
        )));
    }
    if let Some(hit) = hits.first() {
        let (path, id) = materialize(hit);
        if !path.is_empty() {
            return Ok(Some((path, id)));
        }
    }
    let strict = !name_only;
    let mut goose_targets = Vec::new();
    if !name_only {
        goose_targets.extend(expand_goose_mmdd_candidates(target));
    }
    goose_targets.push(target.to_string());
    for cand in &goose_targets {
        match match_goose_session_for_arouter(cand, strict, None, None, None, false) {
            Ok(Some(g)) => return Ok(Some((format!("goose:{}", g.id), g.id))),
            Ok(None) => {}
            Err(err) => return Err(err),
        }
    }
    if let Some(hit) = resolve_transcript_file(target, name_only)? {
        return Ok(Some(hit));
    }
    if !name_only {
        match crate::storage::grok::find_grok_transcript_file(target) {
            Ok(Some(path)) => {
                let id = path
                    .parent()
                    .and_then(|p| p.file_name())
                    .map(|s| s.to_string_lossy().into_owned())
                    .unwrap_or_default();
                return Ok(Some((path.display().to_string(), id)));
            }
            Ok(None) => {}
            Err(msg) => return Err(ReaderError::Ambiguous(msg)),
        }
    }
    Ok(None)
}

fn expand_goose_mmdd_candidates(target: &str) -> Vec<String> {
    let Some((head, tail)) = target.split_once('_') else {
        return Vec::new();
    };
    if head.len() != 4 || tail.is_empty() {
        return Vec::new();
    }
    if !head.bytes().all(|b| b.is_ascii_digit()) || !tail.bytes().all(|b| b.is_ascii_digit()) {
        return Vec::new();
    }
    let iso = crate::storage::primitives::utc_now_iso();
    let Some(year_str) = iso.get(..4) else {
        return Vec::new();
    };
    let Ok(year) = year_str.parse::<u32>() else {
        return Vec::new();
    };
    let mut out = vec![format!("{year:04}{target}")];
    if year > 0 {
        out.push(format!("{:04}{target}", year - 1));
    }
    out
}

fn file_names(path: &Path) -> (String, String) {
    let parent = path
        .parent()
        .and_then(|p| p.file_name())
        .map(|s| s.to_string_lossy().into_owned())
        .unwrap_or_default();
    let stem = path.file_stem().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
    (parent, stem)
}

fn resolve_transcript_file(target: &str, name_only: bool) -> Result<Option<(String, String)>, ReaderError> {
    let files = get_unique_session_files();
    let tl = target.to_lowercase();
    if !name_only && (tl == "latest" || tl == "last") {
        if let Some(path) = files.first() {
            let (parent, _) = file_names(path);
            return Ok(Some((path.display().to_string(), parent)));
        }
        return Ok(None);
    }
    let mut exact = Vec::new();
    let mut prefix = Vec::new();
    let mut sub = Vec::new();
    for path in &files {
        let (parent, stem) = file_names(path);
        let pl = parent.to_lowercase();
        let sl = stem.to_lowercase();
        if pl == tl || sl == tl {
            exact.push(path);
        } else if !name_only && (pl.starts_with(&tl) || sl.starts_with(&tl)) {
            prefix.push(path);
        } else if !name_only && (pl.contains(&tl) || sl.contains(&tl)) {
            sub.push(path);
        }
    }
    let chosen = if !exact.is_empty() {
        exact
    } else if !prefix.is_empty() {
        prefix
    } else {
        sub
    };
    if chosen.len() > 1 {
        return Err(ReaderError::Ambiguous(format!(
            "Ambiguous transcript target '{target}' matches {} files",
            chosen.len()
        )));
    }
    if let Some(path) = chosen.first() {
        let (parent, _) = file_names(path);
        return Ok(Some((path.display().to_string(), parent)));
    }
    Ok(None)
}
