//! Create a per-session Forum Topic, or reuse the id already on disk.

use std::path::Path;

use serde_json::{Map, Value};

use super::common::{dumps_bytes, json_f64, json_headers, Poster};
use super::config::{resolve_cfg, telegram_creds, telegram_transmit_allowed};
use super::icons::{forum_icon_custom_emoji_id, forum_topic_title, FORUM_ICON_COLOR_GREEN};
use super::ledger::append_topic_ledger;
use super::timefmt::now_epoch;
use super::topic_store::{
    ensure_topic_registry, get_topic_record, meta_dir, sync_tg_topic_file, topic_path, upsert_topic_record,
};
use crate::jsonutil::{py_falsy, py_int};

pub fn get_or_create_forum_topic<P: Poster>(
    session_name: &str,
    cfg: Option<&Value>,
    icon: &str,
    suffix: &str,
    post: &P,
) -> Option<i64> {
    if session_name.is_empty() || super::common::is_general_session(session_name) {
        return None;
    }
    if !telegram_transmit_allowed(session_name) {
        return None;
    }
    let meta = meta_dir();
    if let Some(val) = read_topic_file(session_name, &meta) {
        ensure_topic_registry(session_name, val, &Map::new(), &meta);
        return Some(val);
    }
    if let Some(existing) = existing_thread(session_name, &meta) {
        sync_tg_topic_file(session_name, existing, &meta);
        return Some(existing);
    }
    let cfg = resolve_cfg(cfg);
    let tg = cfg.get("telegram").and_then(|v| v.as_object())?;
    let static_topic = tg.get("topic_id").or_else(|| tg.get("message_thread_id"));
    if static_topic.is_some() && py_falsy(tg.get("auto_topics").unwrap_or(&Value::Null)) {
        return static_topic.and_then(py_int);
    }
    let (token, chat_id) = telegram_creds(&cfg);
    if token.is_empty() || chat_id.is_empty() {
        return None;
    }
    let auto = tg.get("auto_topics").cloned().unwrap_or(Value::Null);
    if auto == Value::Bool(false) {
        return None;
    }
    if py_falsy(&auto) && !chat_id.starts_with("-100") {
        return None;
    }
    let lock_path = meta.join(format!("{session_name}.tg_topic.lock"));
    if let Some(parent) = lock_path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let file = std::fs::OpenOptions::new().create(true).write(true).truncate(true).open(&lock_path).ok()?;
    if file.lock().is_err() {
        return None;
    }
    let result = (|| {
        if let Some(val) = read_topic_file(session_name, &meta) {
            ensure_topic_registry(session_name, val, &Map::new(), &meta);
            return Some(val);
        }
        if let Some(existing) = existing_thread(session_name, &meta) {
            sync_tg_topic_file(session_name, existing, &meta);
            return Some(existing);
        }
        let url = format!("https://api.telegram.org/bot{token}/createForumTopic");
        let name = forum_topic_title(session_name, icon, suffix);
        let mut payload = Map::new();
        payload.insert("chat_id".into(), Value::String(chat_id.clone()));
        payload.insert("name".into(), Value::String(name));
        payload.insert("icon_color".into(), Value::from(FORUM_ICON_COLOR_GREEN));
        if let Some(custom) = forum_icon_custom_emoji_id(icon, Some(&cfg), post) {
            payload.insert("icon_custom_emoji_id".into(), Value::String(custom));
        }
        let raw = match post.post(&url, &dumps_bytes(&Value::Object(payload.clone())), &json_headers(), 25.0) {
            Ok(raw) => raw,
            Err(exc) => {
                eprintln!("[arouter notify] createForumTopic failed for {session_name:?} (chat={chat_id}): {exc}");
                return None;
            }
        };
        let data: Value = serde_json::from_slice(&raw).ok()?;
        let thread_id = data.get("result")?.get("message_thread_id").and_then(py_int)?;
        if thread_id <= 0 {
            return None;
        }
        let title = payload.get("name").and_then(|v| v.as_str()).unwrap_or("");
        append_topic_ledger("created", &chat_id, thread_id, session_name, title, None);
        let tpath = topic_path(session_name, &meta);
        if let Some(parent) = tpath.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        let _ = crate::atomic_file::atomic_write_text(&tpath, &format!("{thread_id}\n"));
        let mut fields = Map::new();
        fields.insert("thread_id".into(), Value::from(thread_id));
        fields.insert("state".into(), Value::String("working".into()));
        fields.insert("closed_at".into(), Value::Null);
        fields.insert("last_active_at".into(), json_f64(now_epoch()));
        upsert_topic_record(session_name, &fields, &meta);
        Some(thread_id)
    })();
    let _ = file.unlock();
    result
}

fn read_topic_file(session_name: &str, meta: &Path) -> Option<i64> {
    let path = topic_path(session_name, meta);
    if !path.is_file() {
        return None;
    }
    let text = std::fs::read_to_string(path).ok()?;
    let val = text.trim().parse::<i64>().ok()?;
    if val > 0 {
        Some(val)
    } else {
        None
    }
}

fn existing_thread(session_name: &str, meta: &Path) -> Option<i64> {
    let rec = get_topic_record(session_name, meta)?;
    if rec.get("state").and_then(|v| v.as_str()) == Some("purged") {
        return None;
    }
    let existing = rec.get("thread_id").and_then(py_int).unwrap_or(0);
    if existing > 0 {
        Some(existing)
    } else {
        None
    }
}
