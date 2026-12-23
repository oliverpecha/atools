//! Per-session Telegram message-id tracking (`*.tg_msgs`).

use std::collections::HashSet;
use std::path::{Path, PathBuf};

use serde_json::{Map, Value};

use super::api_actions::delete_telegram_messages;
use super::common::{is_general_session, Poster};
use super::config::resolve_cfg;
use super::ephemeral::{load_ephemeral_messages, save_ephemeral_messages};
use super::topic_store::{dedicated_topic_id, meta_dir};
use crate::jsonutil::py_int;
use crate::notifiers::python_json_dumps;

pub const MAX_TOPIC_MSG_IDS: usize = 4000;

pub fn topic_msgs_path(session_name: &str, meta: &Path) -> PathBuf {
    meta.join(format!("{session_name}.tg_msgs"))
}

fn row(id: i64, thread: i64) -> Map<String, Value> {
    let mut m = Map::new();
    m.insert("id".into(), Value::from(id));
    m.insert("thread".into(), Value::from(if thread > 0 { thread } else { 0 }));
    m
}

fn stored_row(item: &Map<String, Value>) -> Option<Map<String, Value>> {
    let mid = item.get("id").and_then(py_int)?;
    if mid <= 0 {
        return None;
    }
    let thread = item
        .get("thread")
        .or_else(|| item.get("message_thread_id"))
        .and_then(py_int)
        .unwrap_or(0)
        .max(0);
    let mut out = item.clone();
    out.insert("id".into(), Value::from(mid));
    out.insert("thread".into(), Value::from(thread));
    Some(out)
}

pub fn load_topic_message_records(session_name: &str, meta: &Path) -> Vec<Map<String, Value>> {
    if session_name.is_empty() {
        return Vec::new();
    }
    let Ok(text) = std::fs::read_to_string(topic_msgs_path(session_name, meta)) else {
        return Vec::new();
    };
    let Ok(data) = serde_json::from_str::<Value>(&text) else {
        return Vec::new();
    };
    let rows: Vec<Value> = if let Some(messages) = data.get("messages").and_then(|v| v.as_array()) {
        messages.clone()
    } else if let Some(ids) = data.get("ids").and_then(|v| v.as_array()) {
        let threads = data.get("threads").and_then(|v| v.as_object());
        ids.iter()
            .map(|item| {
                let key = crate::jsonutil::py_str(item);
                let thread = threads.and_then(|t| t.get(&key)).and_then(py_int).unwrap_or(0);
                Value::Object(row(py_int(item).unwrap_or(0), thread))
            })
            .collect()
    } else if let Some(list) = data.as_array() {
        list.clone()
    } else {
        return Vec::new();
    };
    let mut out = Vec::new();
    let mut seen = HashSet::new();
    for item in rows {
        let stored = if let Some(obj) = item.as_object() {
            stored_row(obj)
        } else {
            py_int(&item).and_then(|mid| stored_row(&row(mid, 0)))
        };
        let Some(stored) = stored else {
            continue;
        };
        let mid = stored.get("id").and_then(py_int).unwrap_or(0);
        if mid > 0 && seen.insert(mid) {
            out.push(stored);
        }
    }
    out
}

pub fn load_topic_message_ids(session_name: &str, meta: &Path) -> Vec<i64> {
    load_topic_message_records(session_name, meta)
        .into_iter()
        .filter_map(|r| r.get("id").and_then(py_int))
        .collect()
}

pub fn save_topic_message_records(session_name: &str, rows: &[Map<String, Value>], meta: &Path) {
    if session_name.is_empty() {
        return;
    }
    let mut uniq = Vec::new();
    let mut seen = HashSet::new();
    for item in rows {
        let Some(stored) = stored_row(item) else { continue };
        let mid = stored.get("id").and_then(py_int).unwrap_or(0);
        if mid > 0 && seen.insert(mid) {
            uniq.push(stored);
        }
    }
    if uniq.len() > MAX_TOPIC_MSG_IDS {
        uniq = uniq.split_off(uniq.len() - MAX_TOPIC_MSG_IDS);
    }
    let path = topic_msgs_path(session_name, meta);
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let body = serde_json::json!({"messages": uniq});
    let _ = crate::atomic_file::atomic_write_text(&path, &format!("{}\n", python_json_dumps(&body)));
}

pub fn save_topic_message_ids(session_name: &str, ids: &[i64], meta: &Path) {
    let existing = load_topic_message_records(session_name, meta);
    let mut rows = Vec::new();
    for mid in ids {
        let thread = existing
            .iter()
            .find(|r| r.get("id").and_then(py_int) == Some(*mid))
            .and_then(|r| r.get("thread").and_then(py_int))
            .unwrap_or(0);
        rows.push(row(*mid, thread));
    }
    save_topic_message_records(session_name, &rows, meta);
}

pub fn remember_topic_message(session_name: &str, message_id: i64, thread_id: Option<i64>, meta: &Path) {
    if session_name.is_empty() || message_id <= 0 {
        return;
    }
    let thread = thread_id.unwrap_or(0).max(0);
    let mut rows = load_topic_message_records(session_name, meta);
    for row in &mut rows {
        if row.get("id").and_then(py_int) == Some(message_id) {
            if thread_id.is_some() {
                row.insert("thread".into(), Value::from(thread));
                save_topic_message_records(session_name, &rows, meta);
            }
            return;
        }
    }
    rows.push(row(message_id, thread));
    save_topic_message_records(session_name, &rows, meta);
}

pub fn topic_owned_message_ids(meta: &Path) -> HashSet<i64> {
    let mut owned = HashSet::new();
    let mut names = HashSet::new();
    if meta.is_dir() {
        if let Ok(rd) = std::fs::read_dir(meta) {
            for ent in rd.flatten() {
                let name = ent.file_name();
                let Some(name) = name.to_str() else { continue };
                let Some(stem) = name.strip_suffix(".tg_msgs") else { continue };
                if !stem.is_empty() && !is_general_session(stem) {
                    names.insert(stem.to_string());
                }
            }
        }
    }
    for name in names {
        if let Some(skip) = dedicated_topic_id(&name, meta) {
            if skip > 0 {
                owned.insert(skip);
            }
        }
        for rec in load_topic_message_records(&name, meta) {
            let thread = rec.get("thread").and_then(py_int).unwrap_or(0);
            if thread > 1 {
                if let Some(id) = rec.get("id").and_then(py_int) {
                    owned.insert(id);
                }
            }
        }
    }
    owned
}

pub fn clear_forum_topic_messages<P: Poster>(
    session_name: &str,
    extra_ids: &[i64],
    cfg: Option<&Value>,
    post: &P,
) -> i64 {
    if session_name.is_empty() {
        return 0;
    }
    let meta = meta_dir();
    let cfg_owned = resolve_cfg(cfg);
    let cfg = cfg.unwrap_or(&cfg_owned);
    let mut extras = Vec::new();
    for extra in extra_ids {
        if *extra > 0 {
            extras.push(*extra);
        }
    }
    if is_general_session(session_name) {
        return clear_general(session_name, &extras, cfg, &meta, post);
    }
    let skip = dedicated_topic_id(session_name, &meta).unwrap_or(0);
    let mut recs = load_topic_message_records(session_name, &meta);
    let mut have: HashSet<i64> = recs.iter().filter_map(|r| r.get("id").and_then(py_int)).collect();
    for mid in extras {
        if have.insert(mid) {
            recs.push(row(mid, skip));
        }
    }
    let wipe: Vec<i64> = recs
        .iter()
        .filter_map(|r| r.get("id").and_then(py_int))
        .filter(|id| *id != skip)
        .collect();
    let deleted = delete_telegram_messages(&wipe, Some(cfg), post);
    let wipe_set: HashSet<i64> = wipe.iter().copied().collect();
    let wiped: HashSet<i64> = if !wipe.is_empty() && deleted >= wipe.len() as i64 {
        wipe_set
    } else {
        HashSet::new()
    };
    let remaining: Vec<_> = recs
        .into_iter()
        .filter(|r| r.get("id").and_then(py_int).is_none_or(|id| !wiped.contains(&id)))
        .collect();
    save_topic_message_records(session_name, &remaining, &meta);
    deleted
}

fn clear_general<P: Poster>(session_name: &str, extras: &[i64], cfg: &Value, meta: &Path, post: &P) -> i64 {
    let skip_owned = topic_owned_message_ids(meta);
    let mut wipe = Vec::new();
    let mut seen = HashSet::new();
    let mut other_general: Vec<String> = Vec::new();
    let push = |mid: i64, thread: i64, wipe: &mut Vec<i64>, seen: &mut HashSet<i64>| {
        if skip_owned.contains(&mid) || thread > 1 || !seen.insert(mid) {
            return;
        }
        wipe.push(mid);
    };
    for rec in load_topic_message_records(session_name, meta) {
        let mid = rec.get("id").and_then(py_int).unwrap_or(0);
        let thread = rec.get("thread").and_then(py_int).unwrap_or(0);
        push(mid, thread, &mut wipe, &mut seen);
    }
    if meta.is_dir() {
        if let Ok(rd) = std::fs::read_dir(meta) {
            for ent in rd.flatten() {
                let name = ent.file_name();
                let Some(name) = name.to_str() else { continue };
                let Some(sname) = name.strip_suffix(".tg_msgs") else { continue };
                if sname == session_name {
                    continue;
                }
                let mut has_gen = false;
                for rec in load_topic_message_records(sname, meta) {
                    let mid = rec.get("id").and_then(py_int).unwrap_or(0);
                    let thread = rec.get("thread").and_then(py_int).unwrap_or(0);
                    if skip_owned.contains(&mid) || thread > 1 {
                        continue;
                    }
                    has_gen = true;
                    push(mid, thread, &mut wipe, &mut seen);
                }
                if has_gen {
                    other_general.push(sname.to_string());
                }
            }
        }
    }
    for rec in load_ephemeral_messages(meta) {
        let mid = rec.get("id").and_then(py_int).unwrap_or(0);
        if mid > 0 && !skip_owned.contains(&mid) && seen.insert(mid) {
            wipe.push(mid);
        }
    }
    for mid in extras {
        if !skip_owned.contains(mid) && seen.insert(*mid) {
            wipe.push(*mid);
        }
    }
    let deleted = delete_telegram_messages(&wipe, Some(cfg), post);
    let confirmed: HashSet<i64> = if !wipe.is_empty() && deleted >= wipe.len() as i64 {
        wipe.iter().copied().collect()
    } else {
        HashSet::new()
    };
    if !confirmed.is_empty() {
        let remaining: Vec<_> = load_topic_message_records(session_name, meta)
            .into_iter()
            .filter(|r| r.get("id").and_then(py_int).is_none_or(|id| !confirmed.contains(&id)))
            .collect();
        save_topic_message_records(session_name, &remaining, meta);
        for sname in &other_general {
            let rem_other: Vec<_> = load_topic_message_records(sname, meta)
                .into_iter()
                .filter(|r| r.get("id").and_then(py_int).is_none_or(|id| !confirmed.contains(&id)))
                .collect();
            save_topic_message_records(sname, &rem_other, meta);
        }
        let keep: Vec<_> = load_ephemeral_messages(meta)
            .into_iter()
            .filter(|r| r.get("id").and_then(py_int).is_none_or(|id| !confirmed.contains(&id)))
            .collect();
        save_ephemeral_messages(&keep, meta);
    }
    deleted
}
