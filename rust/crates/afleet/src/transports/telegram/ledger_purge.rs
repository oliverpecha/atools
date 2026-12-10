//! Bulk delete of Forum Topics from the registry, `*.tg_topic` files, and the ledger.

use std::collections::{HashMap, HashSet};

use serde_json::{Map, Value};

use super::bridge::list_active_tmux;
use super::common::{dumps_bytes, json_headers, Poster, Sleeper};
use super::config::{resolve_cfg, telegram_creds};
use super::ledger::{append_topic_ledger, load_unclosed_ledger_topics};
use super::topic_store::{aliases_for_thread, load_topics_registry, meta_dir, topic_path, upsert_topic_record};
use crate::jsonutil::py_int;

pub fn delete_all_forum_topics<P: Poster, S: Sleeper>(
    include_kept: bool,
    pace_seconds: f64,
    cfg: Option<&Value>,
    post: &P,
    sleep: &S,
) -> Vec<i64> {
    let cfg = resolve_cfg(cfg);
    let (token, chat_id) = telegram_creds(&cfg);
    if token.is_empty() || chat_id.is_empty() {
        return Vec::new();
    }
    let meta = meta_dir();
    let reg = load_topics_registry(&meta);
    let topics = reg.get("topics").and_then(|v| v.as_object());
    let mut tid_to_sess: HashMap<i64, String> = HashMap::new();
    let mut purged_tids = HashSet::new();
    let mut keep_sessions = HashSet::new();
    let active: HashSet<String> = list_active_tmux().into_iter().collect();
    if let Some(topics) = topics {
        for (name, rec) in topics {
            let Some(rec) = rec.as_object() else { continue };
            let sess = rec.get("session").and_then(|v| v.as_str()).unwrap_or(name);
            let tid = rec.get("thread_id").and_then(py_int).unwrap_or(0);
            if rec.get("state").and_then(|v| v.as_str()) == Some("purged") {
                if tid > 1 {
                    purged_tids.insert(tid);
                }
                continue;
            }
            if !include_kept && rec.get("keep").and_then(|v| v.as_bool()).unwrap_or(false) {
                keep_sessions.insert(sess.to_string());
                continue;
            }
            if active.contains(sess) {
                keep_sessions.insert(sess.to_string());
                continue;
            }
            if tid > 1 {
                tid_to_sess.insert(tid, sess.to_string());
            }
        }
    }
    if meta.is_dir() {
        if let Ok(rd) = std::fs::read_dir(&meta) {
            for ent in rd.flatten() {
                let name = ent.file_name();
                let Some(name) = name.to_str() else { continue };
                let Some(sess) = name.strip_suffix(".tg_topic") else { continue };
                if !include_kept && keep_sessions.contains(sess) {
                    continue;
                }
                let tid = std::fs::read_to_string(ent.path()).ok().and_then(|t| t.trim().parse::<i64>().ok()).unwrap_or(0);
                if tid > 1 && !purged_tids.contains(&tid) {
                    tid_to_sess.entry(tid).or_insert_with(|| sess.to_string());
                }
            }
        }
    }
    for (tid, lrec) in load_unclosed_ledger_topics(Some(&chat_id)) {
        let sess = lrec.get("session").and_then(|v| v.as_str()).unwrap_or("");
        if !include_kept && keep_sessions.contains(sess) {
            continue;
        }
        if tid > 1 && !purged_tids.contains(&tid) {
            tid_to_sess.entry(tid).or_insert_with(|| sess.to_string());
        }
    }
    let url = format!("https://api.telegram.org/bot{token}/deleteForumTopic");
    let headers = json_headers();
    let mut deleted = Vec::new();
    let mut tids: Vec<i64> = tid_to_sess.keys().copied().collect();
    tids.sort_by(|a, b| b.cmp(a));
    for tid in tids {
        let sess = tid_to_sess.get(&tid).cloned().unwrap_or_default();
        let payload = dumps_bytes(&serde_json::json!({"chat_id": chat_id, "message_thread_id": tid}));
        let mut confirmed = false;
        for _ in 0..3 {
            match post.post(&url, &payload, &headers, 8.0) {
                Ok(_) => {
                    let mut extra = Map::new();
                    extra.insert("reason".into(), Value::String("delete_all_topics".into()));
                    append_topic_ledger("deleted", &chat_id, tid, &sess, "", Some(&extra));
                    deleted.push(tid);
                    confirmed = true;
                    if pace_seconds > 0.0 {
                        sleep.sleep_secs(pace_seconds);
                    }
                    break;
                }
                Err(err) => {
                    if err.status == Some(429) {
                        let wait = serde_json::from_str::<Value>(&err.body_text())
                            .ok()
                            .and_then(|v| v.get("parameters")?.get("retry_after")?.as_f64())
                            .unwrap_or(5.0);
                        sleep.sleep_secs(wait + 0.5);
                        continue;
                    }
                    let blob = err.combined();
                    if blob.contains("TOPIC_ID_INVALID") || blob.contains("TOPIC_DELETED") {
                        let mut extra = Map::new();
                        extra.insert("reason".into(), Value::String("already_gone".into()));
                        append_topic_ledger("invalid", &chat_id, tid, &sess, "", Some(&extra));
                        confirmed = true;
                    }
                    break;
                }
            }
        }
        if confirmed {
            let mut aliases = aliases_for_thread(tid, &meta);
            if !sess.is_empty() {
                aliases.push(sess);
            }
            for alias in aliases {
                if alias.is_empty() {
                    continue;
                }
                let path = topic_path(&alias, &meta);
                let _ = std::fs::remove_file(path);
                let mut fields = Map::new();
                fields.insert("thread_id".into(), Value::from(tid));
                fields.insert("state".into(), Value::String("purged".into()));
                upsert_topic_record(&alias, &fields, &meta);
            }
        }
    }
    deleted
}

pub fn purge_unclosed_ledger_topics<P: Poster, S: Sleeper>(
    keep_sessions: &[String],
    pace_seconds: f64,
    cfg: Option<&Value>,
    post: &P,
    sleep: &S,
) -> Vec<i64> {
    let cfg = resolve_cfg(cfg);
    let (token, chat_id) = telegram_creds(&cfg);
    if token.is_empty() || chat_id.is_empty() {
        return Vec::new();
    }
    let keep: HashSet<&str> = keep_sessions.iter().map(String::as_str).collect();
    let unclosed = load_unclosed_ledger_topics(Some(&chat_id));
    let mut tids: Vec<i64> = unclosed.keys().copied().collect();
    tids.sort_by(|a, b| b.cmp(a));
    let url = format!("https://api.telegram.org/bot{token}/deleteForumTopic");
    let headers = json_headers();
    let mut purged = Vec::new();
    for tid in tids {
        let rec = unclosed.get(&tid);
        let sess = rec.and_then(|r| r.get("session")).and_then(|v| v.as_str()).unwrap_or("");
        if !sess.is_empty() && keep.contains(sess) {
            continue;
        }
        let payload = dumps_bytes(&serde_json::json!({"chat_id": chat_id, "message_thread_id": tid}));
        match post.post(&url, &payload, &headers, 8.0) {
            Ok(_) => {
                let mut extra = Map::new();
                extra.insert("reason".into(), Value::String("ledger_purge".into()));
                append_topic_ledger("deleted", &chat_id, tid, sess, "", Some(&extra));
                purged.push(tid);
                if pace_seconds > 0.0 {
                    sleep.sleep_secs(pace_seconds);
                }
            }
            Err(err) => {
                let blob = err.combined();
                if blob.contains("TOPIC_ID_INVALID") || blob.contains("TOPIC_DELETED") {
                    let mut extra = Map::new();
                    extra.insert("reason".into(), Value::String("already_gone".into()));
                    append_topic_ledger("invalid", &chat_id, tid, sess, "", Some(&extra));
                }
            }
        }
    }
    purged
}
