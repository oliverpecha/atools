//! Delete, purge, resume-bind, and resolve Forum Topics.

use std::collections::HashSet;
use std::path::Path;

use serde_json::{Map, Value};

use super::common::{dumps_bytes, json_f64, json_headers, Poster};
use super::config::{resolve_cfg, telegram_creds, telegram_transmit_allowed};
use super::ledger::append_topic_ledger;
use super::timefmt::now_epoch;
use super::topic_store::{
    aliases_for_thread, dedicated_topic_id, get_topic_record, load_topics_registry, meta_dir, sync_tg_topic_file,
    topic_path, upsert_topic_record,
};
use super::topics_status::reopen_forum_topic;
use crate::jsonutil::{py_float, py_int, py_str};

pub fn delete_forum_topic<P: Poster>(session_name: &str, cfg: Option<&Value>, post: &P) -> bool {
    let meta = meta_dir();
    let mut thread_id = dedicated_topic_id(session_name, &meta);
    if thread_id.is_none() {
        thread_id = get_topic_record(session_name, &meta)
            .and_then(|rec| rec.get("thread_id").and_then(py_int))
            .filter(|n| *n > 0);
    }
    if thread_id.is_none() {
        let chat = super::config::telegram_creds(&resolve_cfg(cfg)).1;
        for (tid, rec) in super::ledger::load_unclosed_ledger_topics(if chat.is_empty() { None } else { Some(chat.as_str()) }) {
            if rec.get("session").map(py_str).as_deref() == Some(session_name) && tid > 1 {
                thread_id = Some(tid);
                break;
            }
        }
    }
    let Some(thread_id) = thread_id else { return false };
    let cfg = resolve_cfg(cfg);
    let (token, chat_id) = telegram_creds(&cfg);
    let mut confirmed = false;
    if !token.is_empty() && !chat_id.is_empty() {
        let url = format!("https://api.telegram.org/bot{token}/deleteForumTopic");
        let payload = serde_json::json!({"chat_id": chat_id, "message_thread_id": thread_id});
        match post.post(&url, &dumps_bytes(&payload), &json_headers(), 8.0) {
            Ok(_) => {
                confirmed = true;
                append_topic_ledger("deleted", &chat_id, thread_id, session_name, "", None);
            }
            Err(err) => {
                let err_s = err.combined();
                if err_s.contains("TOPIC_ID_INVALID") || err_s.contains("TOPIC_DELETED") {
                    append_topic_ledger("invalid", &chat_id, thread_id, session_name, "", None);
                    confirmed = true;
                }
            }
        }
    }
    if confirmed {
        let mut aliases = aliases_for_thread(thread_id, &meta);
        if !aliases.iter().any(|n| n == session_name) {
            aliases.push(session_name.to_string());
        }
        for alias in aliases {
            let path = topic_path(&alias, &meta);
            if path.is_file() {
                let _ = std::fs::remove_file(path);
            }
            let mut fields = Map::new();
            fields.insert("thread_id".into(), Value::from(thread_id));
            fields.insert("state".into(), Value::String("purged".into()));
            fields.insert("kill_close_at".into(), Value::Null);
            fields.insert("close_kind".into(), Value::Null);
            upsert_topic_record(&alias, &fields, &meta);
        }
    }
    confirmed
}

fn reset_stale_purged_threads(meta: &Path) {
    let reg = load_topics_registry(meta);
    let Some(topics) = reg.get("topics").and_then(|v| v.as_object()) else {
        return;
    };
    let names: Vec<String> = topics
        .iter()
        .filter_map(|(name, rec)| {
            let rec = rec.as_object()?;
            if rec.get("state").and_then(|v| v.as_str()) != Some("purged") {
                return None;
            }
            let tid = rec.get("thread_id").and_then(py_int).unwrap_or(0);
            if tid <= 0 {
                None
            } else {
                Some(name.clone())
            }
        })
        .collect();
    for name in names {
        let mut fields = Map::new();
        fields.insert("thread_id".into(), Value::from(0));
        fields.insert("state".into(), Value::String("purged".into()));
        upsert_topic_record(&name, &fields, meta);
    }
}

pub fn purge_deep_level_topics<P: Poster>(cfg: Option<&Value>, post: &P) -> Vec<String> {
    let cfg = resolve_cfg(cfg);
    let meta = meta_dir();
    reset_stale_purged_threads(&meta);
    let mut names = Vec::new();
    let reg = load_topics_registry(&meta);
    if let Some(topics) = reg.get("topics").and_then(|v| v.as_object()) {
        for (name, rec) in topics {
            if let Some(rec) = rec.as_object() {
                if rec.get("state").and_then(|v| v.as_str()) == Some("purged") {
                    continue;
                }
                let sess = rec.get("session").map(py_str).unwrap_or_else(|| name.clone());
                names.push(if sess.is_empty() { name.clone() } else { sess });
            } else {
                names.push(name.clone());
            }
        }
    }
    if meta.is_dir() {
        if let Ok(rd) = std::fs::read_dir(&meta) {
            for ent in rd.flatten() {
                let name = ent.file_name();
                let Some(name) = name.to_str() else { continue };
                if let Some(stem) = name.strip_suffix(".tg_topic") {
                    names.push(stem.to_string());
                }
            }
        }
    }
    let mut seen = HashSet::new();
    let mut purged = Vec::new();
    for session in names {
        if session.is_empty() || !seen.insert(session.clone()) {
            continue;
        }
        if telegram_transmit_allowed(&session) {
            continue;
        }
        let rec = get_topic_record(&session, &meta).unwrap_or_default();
        if rec.get("state").and_then(|v| v.as_str()) == Some("purged") && !topic_path(&session, &meta).is_file() {
            let tid = rec.get("thread_id").and_then(py_int).unwrap_or(0);
            if tid <= 0 {
                continue;
            }
        }
        if delete_forum_topic(&session, Some(&cfg), post) {
            purged.push(session);
        }
    }
    purged
}

pub fn bind_resumed_topic<P: Poster>(new_session: &str, resumed_from: &str, cfg: Option<&Value>, post: &P) -> Option<i64> {
    let rf = resumed_from.trim();
    if new_session.is_empty() || rf.is_empty() || !telegram_transmit_allowed(new_session) {
        return None;
    }
    let meta = meta_dir();
    let data = load_topics_registry(&meta);
    let mut found: Option<i64> = None;
    let mut best_ts = -1.0;
    let mut was_tg_closed = false;
    if let Some(topics) = data.get("topics").and_then(|v| v.as_object()) {
        for (name, rec) in topics {
            let Some(rec) = rec.as_object() else { continue };
            if rec.get("state").and_then(|v| v.as_str()) == Some("purged") {
                continue;
            }
            let session = rec.get("session").map(py_str).unwrap_or_else(|| name.clone());
            let sha = rec.get("sha").map(py_str).unwrap_or_default();
            let full_id = rec.get("full_id").map(py_str).unwrap_or_default();
            let matched = session == rf
                || (!sha.is_empty() && (sha == rf || sha == super::common::trunc_chars(rf, 8) || rf.starts_with(&sha)))
                || (!full_id.is_empty() && (full_id == rf || full_id.starts_with(rf) || rf.starts_with(&full_id)));
            if !matched {
                continue;
            }
            let Some(tid) = rec.get("thread_id").and_then(py_int).filter(|n| *n > 0) else {
                continue;
            };
            let ts = py_float(rec.get("last_active_at").unwrap_or(&Value::Null))
                .or_else(|| py_float(rec.get("created_at").unwrap_or(&Value::Null)))
                .unwrap_or(0.0);
            if ts >= best_ts {
                found = Some(tid);
                best_ts = ts;
                was_tg_closed = rec.get("tg_closed").and_then(|v| v.as_bool()).unwrap_or(false);
            }
        }
    }
    if found.is_none() {
        let path = topic_path(rf, &meta);
        if path.is_file() {
            if let Ok(text) = std::fs::read_to_string(path) {
                if let Ok(tid) = text.trim().parse::<i64>() {
                    if tid > 0 {
                        found = Some(tid);
                    }
                }
            }
        }
        if found.is_none() {
            found = dedicated_topic_id(rf, &meta);
        }
    }
    let found = found?;
    sync_tg_topic_file(new_session, found, &meta);
    let mut fields = Map::new();
    fields.insert("thread_id".into(), Value::from(found));
    fields.insert("state".into(), Value::String("working".into()));
    fields.insert("closed_at".into(), Value::Null);
    fields.insert("last_active_at".into(), json_f64(now_epoch()));
    fields.insert("reopened_at".into(), Value::Null);
    fields.insert("sha".into(), Value::String(super::common::trunc_chars(rf, 8)));
    fields.insert(
        "full_id".into(),
        Value::String(if rf.chars().count() > 8 { rf.to_string() } else { String::new() }),
    );
    if was_tg_closed {
        fields.insert("tg_closed".into(), Value::Bool(true));
    }
    upsert_topic_record(new_session, &fields, &meta);
    if was_tg_closed {
        let _ = reopen_forum_topic(new_session, "\u{23f3}", "vibing", cfg, post);
    }
    Some(found)
}

pub fn resolve_session_by_topic(thread_id: i64) -> Option<String> {
    if thread_id <= 0 {
        return None;
    }
    let meta = meta_dir();
    let mut best_name: Option<String> = None;
    let mut best_ts = -1.0;
    let data = load_topics_registry(&meta);
    if let Some(topics) = data.get("topics").and_then(|v| v.as_object()) {
        for (name, rec) in topics {
            let Some(rec) = rec.as_object() else { continue };
            if rec.get("state").and_then(|v| v.as_str()) == Some("purged") {
                continue;
            }
            if rec.get("thread_id").and_then(py_int) != Some(thread_id) {
                continue;
            }
            let ts = py_float(rec.get("last_active_at").unwrap_or(&Value::Null))
                .or_else(|| py_float(rec.get("created_at").unwrap_or(&Value::Null)))
                .unwrap_or(0.0);
            if ts >= best_ts {
                let sess = rec.get("session").map(py_str).unwrap_or_else(|| name.clone());
                best_name = Some(if sess.is_empty() { name.clone() } else { sess });
                best_ts = ts;
            }
        }
    }
    if meta.is_dir() {
        if let Ok(rd) = std::fs::read_dir(&meta) {
            for ent in rd.flatten() {
                let name = ent.file_name();
                let Some(name) = name.to_str() else { continue };
                let Some(stem) = name.strip_suffix(".tg_topic") else { continue };
                let Ok(text) = std::fs::read_to_string(ent.path()) else { continue };
                if text.trim().parse::<i64>().ok() != Some(thread_id) {
                    continue;
                }
                let rec = get_topic_record(stem, &meta);
                if rec.as_ref().and_then(|r| r.get("state")).and_then(|v| v.as_str()) != Some("purged") && rec.is_some()
                {
                    let ts = rec
                        .as_ref()
                        .and_then(|r| py_float(r.get("last_active_at").unwrap_or(&Value::Null)))
                        .or_else(|| rec.as_ref().and_then(|r| py_float(r.get("created_at").unwrap_or(&Value::Null))))
                        .unwrap_or(0.0);
                    if ts >= best_ts {
                        best_name = Some(stem.to_string());
                        best_ts = ts;
                    }
                } else if best_name.is_none() {
                    best_name = Some(stem.to_string());
                }
            }
        }
    }
    best_name
}
