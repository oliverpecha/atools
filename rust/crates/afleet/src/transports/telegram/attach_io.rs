//! Sidecar consumption, document upload, and inbound Telegram file ingest.

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use regex::Regex;
use serde_json::{Map, Value};

use super::attach_safe::{
    anchored_regular_file, approved_roots, attach_allow_any_path, extract_attachment_paths, lexical_abs,
    read_attach_bytes, safe_attach_file, session_cwd, telegram_inbound_dir, MAX_TG_ATTACH_BYTES,
    MAX_TG_ATTACH_COUNT,
};
use super::common::{is_general_session, Poster};
use super::config::{notify_fail, resolve_cfg, telegram_creds, telegram_transmit_allowed};
use super::http::{get_bytes, telegram_message_id};
use super::topic_msgs::remember_topic_message;
use super::topic_store::meta_dir;
use super::topics_create::get_or_create_forum_topic;
use crate::jsonutil::py_str;

fn mime_map() -> &'static HashMap<String, String> {
    static MAP: OnceLock<HashMap<String, String>> = OnceLock::new();
    MAP.get_or_init(|| {
        let mut map = HashMap::new();
        if let Ok(text) = std::fs::read_to_string("/etc/mime.types") {
            for line in text.lines() {
                let line = line.trim();
                if line.is_empty() || line.starts_with('#') {
                    continue;
                }
                let mut parts = line.split_whitespace();
                let Some(mime) = parts.next() else { continue };
                for ext in parts {
                    map.entry(ext.to_ascii_lowercase()).or_insert_with(|| mime.to_string());
                }
            }
        }
        map
    })
}

pub fn guess_type(filename: &str) -> String {
    let ext = filename.rsplit('.').next().unwrap_or("");
    if ext.is_empty() || ext.eq_ignore_ascii_case(filename) {
        return "application/octet-stream".into();
    }
    mime_map()
        .get(&ext.to_ascii_lowercase())
        .cloned()
        .unwrap_or_else(|| "application/octet-stream".into())
}

pub fn consume_attach_sidecar(session_name: &str) -> Vec<PathBuf> {
    let meta = meta_dir();
    let path = meta.join(format!("{session_name}.tg_attach"));
    let Some(norm) = lexical_abs(&path) else { return Vec::new() };
    if norm.components().count() < 2 {
        return Vec::new();
    }
    if !norm.is_file() {
        return Vec::new();
    }
    let meta_s = match std::fs::symlink_metadata(&norm) {
        Ok(m) if m.file_type().is_file() => m,
        _ => return Vec::new(),
    };
    let _ = meta_s;
    let Ok(raw) = std::fs::read_to_string(&norm) else { return Vec::new() };
    let _ = std::fs::remove_file(&norm);
    let mut roots = approved_roots(session_name, &meta);
    let base = roots.first().cloned().unwrap_or_else(|| PathBuf::from("."));
    if attach_allow_any_path(None) {
        roots.push(PathBuf::from("/"));
    }
    let mut out = Vec::new();
    for line in raw.lines() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let cand = PathBuf::from(line);
        let cand = if cand.is_absolute() { cand } else { base.join(line) };
        if let Some(found) = safe_attach_file(&cand, Some(&roots)) {
            out.push(found);
        }
    }
    out
}

fn tg_attach_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^\s*\.tg_attach\s+(.+?)\s*$").expect("tg attach directive"))
}

pub fn extract_explicit_attach_directives(text: &str, cwd: Option<&str>) -> Vec<PathBuf> {
    if !text.contains(".tg_attach") {
        return Vec::new();
    }
    let base = cwd
        .filter(|c| !c.is_empty() && Path::new(c).is_dir())
        .map(PathBuf::from)
        .or_else(|| std::env::current_dir().ok())
        .unwrap_or_else(|| PathBuf::from("."));
    let limited = if attach_allow_any_path(None) {
        None
    } else {
        Some(vec![base.clone(), telegram_inbound_dir()])
    };
    let mut out = Vec::new();
    let mut seen = HashSet::new();
    for line in text.lines() {
        let Some(caps) = tg_attach_re().captures(line) else { continue };
        let raw = caps.get(1).map(|m| m.as_str()).unwrap_or("").trim().trim_matches(|c| matches!(c, '`' | '"' | '\''));
        if raw.is_empty() {
            continue;
        }
        let cand = PathBuf::from(raw);
        let cand = if cand.is_absolute() { cand } else { base.join(raw) };
        let Some(found) = safe_attach_file(&cand, limited.as_deref()) else { continue };
        if seen.insert(found.display().to_string()) {
            out.push(found);
        }
    }
    out
}

pub fn collect_turn_attachments(session_name: &str, text: &str) -> Vec<PathBuf> {
    let mut files = consume_attach_sidecar(session_name);
    let mut seen: HashSet<String> = files.iter().map(|p| p.display().to_string()).collect();
    let cwd = session_cwd(session_name, &meta_dir());
    for path in extract_explicit_attach_directives(text, Some(&cwd)) {
        if seen.insert(path.display().to_string()) {
            files.push(path);
        }
    }
    let flag = std::env::var("ATOOLS_TG_AUTO_ATTACH_PATHS").unwrap_or_default();
    if !matches!(flag.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes" | "on") {
        files.truncate(MAX_TG_ATTACH_COUNT);
        return files;
    }
    for path in extract_attachment_paths(text, Some(&cwd)) {
        let key = path.display().to_string();
        if seen.insert(key) {
            files.push(path);
        }
        if files.len() >= MAX_TG_ATTACH_COUNT {
            break;
        }
    }
    files.truncate(MAX_TG_ATTACH_COUNT);
    files
}

pub fn encode_multipart(fields: &[(String, String)], filename: &str, data: &[u8], content_type: &str, field: &str) -> (Vec<u8>, String) {
    let mut rand = [0u8; 8];
    if let Ok(mut f) = std::fs::File::open("/dev/urandom") {
        use std::io::Read;
        let _ = f.read_exact(&mut rand);
    }
    let boundary = format!("----atools{}", hex_encode(&rand));
    let mut body = Vec::new();
    for (name, value) in fields {
        body.extend(format!("--{boundary}\r\n").into_bytes());
        body.extend(format!("Content-Disposition: form-data; name=\"{name}\"\r\n\r\n").into_bytes());
        body.extend(value.as_bytes());
        body.extend(b"\r\n");
    }
    let safe_name = filename.replace('"', "_").replace(['\r', '\n'], "_");
    body.extend(format!("--{boundary}\r\n").into_bytes());
    body.extend(
        format!("Content-Disposition: form-data; name=\"{field}\"; filename=\"{safe_name}\"\r\nContent-Type: {content_type}\r\n\r\n")
            .into_bytes(),
    );
    body.extend(data);
    body.extend(b"\r\n");
    body.extend(format!("--{boundary}--\r\n").into_bytes());
    (body, format!("multipart/form-data; boundary={boundary}"))
}

fn hex_encode(bytes: &[u8]) -> String {
    const HEX: &[u8] = b"0123456789abcdef";
    let mut out = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        out.push(HEX[(b >> 4) as usize] as char);
        out.push(HEX[(b & 0xf) as usize] as char);
    }
    out
}

pub fn send_telegram_document<P: Poster>(
    session_name: &str,
    path: &Path,
    caption: &str,
    extra: Option<&Map<String, Value>>,
    post: &P,
) -> bool {
    let cfg = resolve_cfg(None);
    let (token, chat_id) = telegram_creds(&cfg);
    if token.is_empty() || chat_id.is_empty() {
        return false;
    }
    let extra = extra.cloned().unwrap_or_default();
    let mode = extra.get("mode").map(py_str).unwrap_or_else(|| "turn".into());
    let skip_topic = matches!(mode.as_str(), "system" | "ps") || is_general_session(session_name);
    if !skip_topic && !telegram_transmit_allowed(session_name) {
        return false;
    }
    let mut thread_id = extra.get("message_thread_id").and_then(super::common::loose_i64);
    if thread_id.is_none() && !skip_topic {
        thread_id = get_or_create_forum_topic(session_name, Some(&cfg), "\u{23f3}", "vibing", post);
    }
    if !skip_topic && thread_id.unwrap_or(0) == 0 {
        return false;
    }
    let meta = meta_dir();
    let mut roots = approved_roots(session_name, &meta);
    if attach_allow_any_path(Some(&cfg)) {
        roots.push(PathBuf::from("/"));
    }
    let Some(found) = anchored_regular_file(path, Some(&roots)) else { return false };
    let Some(data) = read_attach_bytes(&found, Some(&roots)) else { return false };
    if data.is_empty() || data.len() as u64 > MAX_TG_ATTACH_BYTES {
        return false;
    }
    let ctype = guess_type(found.file_name().and_then(|s| s.to_str()).unwrap_or("file"));
    let mut fields = vec![("chat_id".into(), chat_id)];
    if let Some(tid) = thread_id.filter(|n| *n != 0) {
        fields.push(("message_thread_id".into(), tid.to_string()));
    }
    let cap_src = if caption.is_empty() { found.display().to_string() } else { caption.to_string() };
    let cap = super::common::trunc_chars(&cap_src, 1024);
    if !cap.is_empty() {
        fields.push(("caption".into(), cap));
    }
    let name = found.file_name().and_then(|s| s.to_str()).unwrap_or("file");
    let (body, content_type) = encode_multipart(&fields, name, &data, &ctype, "document");
    let url = format!("https://api.telegram.org/bot{token}/sendDocument");
    let mut headers = super::common::HeaderMap::new();
    headers.insert("Content-Type".into(), content_type);
    let raw = match post.post(&url, &body, &headers, 60.0) {
        Ok(raw) => raw,
        Err(exc) => {
            notify_fail(&format!("sendDocument failed session={session_name} err={exc}"));
            return false;
        }
    };
    if let Some(mid) = telegram_message_id(&raw) {
        remember_topic_message(session_name, mid, thread_id, &meta);
    }
    true
}

pub fn send_telegram_documents<P: Poster>(
    session_name: &str,
    _sha: &str,
    paths: &[PathBuf],
    extra: Option<&Map<String, Value>>,
    post: &P,
) -> i64 {
    let mut sent = 0i64;
    for path in paths {
        let cap = lexical_abs(path).unwrap_or_else(|| path.clone()).display().to_string();
        if send_telegram_document(session_name, path, &cap, extra, post) {
            sent += 1;
        }
    }
    sent
}

pub fn save_inbound_telegram_file<P: Poster, G>(
    file_id: &str,
    dest_name: &str,
    session_name: &str,
    cfg: Option<&Value>,
    post: &P,
    get_bytes_fn: &G,
) -> Option<PathBuf>
where
    G: Fn(&str, f64) -> Result<Vec<u8>, super::error::ApiError>,
{
    let file_id = file_id.trim();
    if file_id.is_empty() {
        return None;
    }
    let cfg = resolve_cfg(cfg);
    let (token, _) = telegram_creds(&cfg);
    if token.is_empty() {
        return None;
    }
    let url = format!("https://api.telegram.org/bot{token}/getFile");
    let raw = post
        .post(&url, serde_json::json!({"file_id": file_id}).to_string().as_bytes(), &super::common::json_headers(), 12.0)
        .ok()?;
    let data: Value = serde_json::from_slice(&raw).ok()?;
    let file_path = data.get("result")?.get("file_path")?.as_str()?.trim();
    if file_path.is_empty() {
        return None;
    }
    let base_name = Path::new(dest_name).file_name().or_else(|| Path::new(file_path).file_name());
    let mut safe = base_name.map(|s| s.to_string_lossy().to_string()).unwrap_or_else(|| "attachment".into());
    safe = safe_name_re().replace_all(&safe, "_").chars().take(120).collect();
    if safe.is_empty() {
        safe = "attachment".into();
    }
    let folder = telegram_inbound_dir();
    std::fs::create_dir_all(&folder).ok()?;
    let mut dest = folder.join(&safe);
    if dest.exists() {
        let stem = dest.file_stem().and_then(|s| s.to_str()).unwrap_or("file");
        let suffix = dest.extension().and_then(|s| s.to_str()).map(|s| format!(".{s}")).unwrap_or_default();
        let sess = if session_name.is_empty() { "general" } else { session_name };
        dest = folder.join(format!("{stem}_{sess}_{}{suffix}", super::timefmt::now_epoch() as i64));
    }
    let blob = get_bytes_fn(&format!("https://api.telegram.org/file/bot{token}/{file_path}"), 20.0).ok()?;
    crate::atomic_file::atomic_write_bytes(&dest, &blob).ok()?;
    dest.canonicalize().ok().or(Some(dest))
}

fn safe_name_re() -> &'static regex::Regex {
    static RE: OnceLock<regex::Regex> = OnceLock::new();
    RE.get_or_init(|| regex::Regex::new(r"[^A-Za-z0-9._-]+").expect("safe name"))
}

pub fn save_inbound_with_default<P: Poster>(
    file_id: &str,
    dest_name: &str,
    session_name: &str,
    cfg: Option<&Value>,
    post: &P,
) -> Option<PathBuf> {
    save_inbound_telegram_file(file_id, dest_name, session_name, cfg, post, &get_bytes)
}

pub fn ingest_telegram_media<F>(message: &Value, session_name: &str, save_file: &F) -> String
where
    F: Fn(&str, &str, &str) -> Option<PathBuf>,
{
    let Some(message) = message.as_object() else { return String::new() };
    let session = if session_name.is_empty() { "arouter-fleet" } else { session_name };
    let mut items: Vec<(String, String)> = Vec::new();
    if let Some(doc) = message.get("document").and_then(|v| v.as_object()) {
        if let Some(id) = doc.get("file_id").and_then(|v| v.as_str()) {
            let name = doc.get("file_name").and_then(|v| v.as_str()).unwrap_or("document");
            items.push((id.to_string(), name.to_string()));
        }
    }
    if let Some(photos) = message.get("photo").and_then(|v| v.as_array()) {
        if let Some(best) = photos.last().and_then(|v| v.as_object()) {
            if let Some(id) = best.get("file_id").and_then(|v| v.as_str()) {
                items.push((id.to_string(), "photo.jpg".into()));
            }
        }
    }
    for (key, default) in [("video", "video.mp4"), ("audio", "audio"), ("voice", "voice.ogg"), ("animation", "animation.gif")] {
        if let Some(blob) = message.get(key).and_then(|v| v.as_object()) {
            if let Some(id) = blob.get("file_id").and_then(|v| v.as_str()) {
                let name = blob.get("file_name").and_then(|v| v.as_str()).unwrap_or(default);
                items.push((id.to_string(), name.to_string()));
            }
        }
    }
    if items.is_empty() {
        return String::new();
    }
    let mut lines = Vec::new();
    for (file_id, name) in items.into_iter().take(MAX_TG_ATTACH_COUNT) {
        if let Some(saved) = save_file(&file_id, &name, session) {
            let shown = saved.canonicalize().unwrap_or(saved);
            lines.push(shown.display().to_string());
        }
    }
    if lines.is_empty() {
        String::new()
    } else {
        format!("[Telegram attachment]\n{}", lines.join("\n"))
    }
}
