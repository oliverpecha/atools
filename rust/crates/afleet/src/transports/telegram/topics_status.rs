//! Forum topic title/chip updates, reopen, and keep/star.

use serde_json::{Map, Value};

use super::common::{dumps_bytes, json_f64, json_headers, trunc_chars, Poster};
use super::config::{resolve_cfg, telegram_creds, telegram_transmit_allowed};
use super::icons::{forum_icon_custom_emoji_id, forum_topic_title};
use super::timefmt::now_epoch;
use super::topic_store::{
    aliases_for_thread, dedicated_topic_id, get_topic_record, meta_dir, sync_tg_topic_file, topic_path,
    upsert_topic_record,
};
use crate::hooks::read_exit_code;
use crate::jsonutil::py_int;

pub fn close_forum_topic(_session_name: &str, _icon: &str, _cfg: Option<&Value>) -> bool {
    false
}

fn icon_in(icon: &str, set: &[&str]) -> bool {
    set.contains(&icon)
}

fn record_state<P: Poster>(session_name: &str, thread_id: i64, icon: &str, suffix: &str, _post: &P) {
    let meta = meta_dir();
    let rec = get_topic_record(session_name, &meta).unwrap_or_default();
    let mut state = rec
        .get("state")
        .and_then(|v| v.as_str())
        .filter(|s| !s.is_empty())
        .unwrap_or("working")
        .to_string();
    if icon_in(icon, &["\u{2705}", "\u{1f7e2}"]) {
        state = "ready".into();
    } else if icon_in(
        icon,
        &[
            "\u{23f3}",
            "\u{26a1}\u{fe0f}",
            "\u{1f9e0}",
            "\u{270d}\u{fe0f}",
            "\u{1f4bb}",
            "\u{1f510}",
            "\u{1f4a1}",
            "\u{1f464}",
            "\u{1f4f1}",
            "\u{1f504}",
            "\u{1f4ad}",
            "\u{1f5a5}",
            "\u{1f680}",
        ],
    ) {
        state = "working".into();
    } else if icon_in(icon, &["\u{26a0}\u{fe0f}", "\u{2757}\u{fe0f}"]) || suffix.trim().eq_ignore_ascii_case("error") {
        if state != "purged" {
            state = "error".into();
        }
    } else if icon_in(
        icon,
        &["\u{1f3c1}", "\u{203c}\u{fe0f}", "\u{1f6a8}", "\u{1f6d1}", "\u{1f3f4}\u{200d}\u{2620}\u{fe0f}"],
    ) && state != "purged"
    {
        state = "closed".into();
    }
    let mut fields = Map::new();
    fields.insert("thread_id".into(), Value::from(thread_id));
    fields.insert("last_active_at".into(), json_f64(now_epoch()));
    fields.insert("state".into(), Value::String(state));
    upsert_topic_record(session_name, &fields, &meta);
}

pub fn update_forum_topic_status<P: Poster>(
    session_name: &str,
    icon: &str,
    suffix: &str,
    cfg: Option<&Value>,
    post: &P,
) -> bool {
    let meta = meta_dir();
    let mut thread_id = dedicated_topic_id(session_name, &meta);
    if thread_id.is_none() {
        let path = topic_path(session_name, &meta);
        if !path.is_file() {
            return false;
        }
        let parsed = std::fs::read_to_string(path).ok().and_then(|t| t.trim().parse::<i64>().ok()).unwrap_or(0);
        if parsed <= 0 {
            return false;
        }
        thread_id = Some(parsed);
    }
    let Some(thread_id) = thread_id else { return false };
    let cfg = resolve_cfg(cfg);
    let (token, chat_id) = telegram_creds(&cfg);
    if token.is_empty() || chat_id.is_empty() {
        return false;
    }
    let label = trunc_chars(&forum_topic_title(session_name, icon, suffix), 120);
    let url = format!("https://api.telegram.org/bot{token}/editForumTopic");
    let mut payload = Map::new();
    payload.insert("chat_id".into(), Value::String(chat_id));
    payload.insert("message_thread_id".into(), Value::from(thread_id));
    payload.insert("name".into(), Value::String(label));
    if let Some(custom) = forum_icon_custom_emoji_id(icon, Some(&cfg), post) {
        payload.insert("icon_custom_emoji_id".into(), Value::String(custom));
    }
    match post.post(&url, &dumps_bytes(&Value::Object(payload)), &json_headers(), 5.0) {
        Ok(_) => {
            record_state(session_name, thread_id, icon, suffix, post);
            true
        }
        Err(err) => {
            if err.status == Some(400) && err.body_text().contains("TOPIC_NOT_MODIFIED") {
                record_state(session_name, thread_id, icon, suffix, post);
                return true;
            }
            false
        }
    }
}

pub fn reopen_forum_topic<P: Poster>(session_name: &str, icon: &str, suffix: &str, cfg: Option<&Value>, post: &P) -> bool {
    if !telegram_transmit_allowed(session_name) {
        return false;
    }
    let meta = meta_dir();
    let mut thread_id = dedicated_topic_id(session_name, &meta);
    if thread_id.is_none() {
        thread_id = get_topic_record(session_name, &meta)
            .and_then(|rec| rec.get("thread_id").and_then(py_int))
            .filter(|n| *n > 0);
    }
    let Some(thread_id) = thread_id else { return false };
    let cfg = resolve_cfg(cfg);
    let (token, chat_id) = telegram_creds(&cfg);
    let mut ok = false;
    let mut dead_topic = false;
    if !token.is_empty() && !chat_id.is_empty() {
        let url = format!("https://api.telegram.org/bot{token}/reopenForumTopic");
        let payload = serde_json::json!({"chat_id": chat_id, "message_thread_id": thread_id});
        match post.post(&url, &dumps_bytes(&payload), &json_headers(), 8.0) {
            Ok(_) => ok = true,
            Err(err) => {
                let err_s = err.combined().to_lowercase();
                if err_s.contains("topic_not_modified") || err_s.contains("not modified") {
                    ok = true;
                } else if ["not found", "topic_id_invalid", "topic_deleted", "message_thread_not_found"]
                    .iter()
                    .any(|k| err_s.contains(k))
                {
                    dead_topic = true;
                }
                ok = ok && !dead_topic;
            }
        }
    }
    if dead_topic {
        let mut fields = Map::new();
        fields.insert("thread_id".into(), Value::from(0));
        fields.insert("state".into(), Value::String("purged".into()));
        fields.insert("closed_at".into(), Value::Null);
        upsert_topic_record(session_name, &fields, &meta);
        return false;
    }
    let now_ts = now_epoch();
    sync_tg_topic_file(session_name, thread_id, &meta);
    let mut fields = Map::new();
    fields.insert("thread_id".into(), Value::from(thread_id));
    fields.insert("state".into(), Value::String("working".into()));
    fields.insert("closed_at".into(), Value::Null);
    fields.insert("last_active_at".into(), json_f64(now_ts));
    fields.insert("reopened_at".into(), json_f64(now_ts));
    upsert_topic_record(session_name, &fields, &meta);
    let _ = update_forum_topic_status(session_name, icon, suffix, Some(&cfg), post);
    ok
}

pub fn exit_code_int(rec: &Map<String, Value>) -> Option<i64> {
    let raw = rec.get("exit_code")?;
    if raw.is_null() || raw.as_str().is_some_and(|s| s.is_empty()) {
        return None;
    }
    py_int(raw)
}

pub fn topic_tab_icon_suffix(rec: Option<&Map<String, Value>>, keep: Option<bool>) -> (String, String) {
    let state = rec.and_then(|r| r.get("state")).and_then(|v| v.as_str()).unwrap_or("closed");
    let kept = keep.unwrap_or_else(|| rec.and_then(|r| r.get("keep")).and_then(|v| v.as_bool()).unwrap_or(false));
    let code = rec.and_then(exit_code_int);
    let (icon, base) = if state == "working" {
        ("\u{23f3}", "vibing")
    } else if state == "ready" {
        ("\u{2705}", "ready")
    } else if matches!(code, Some(124 | 137)) {
        ("\u{1f3f4}\u{200d}\u{2620}\u{fe0f}", "Hijacked")
    } else {
        ("\u{1f3c1}", "Finished")
    };
    if kept {
        ("\u{2b50}\u{fe0f}".to_string(), "starred".to_string())
    } else {
        (icon.to_string(), base.to_string())
    }
}

pub fn set_topic_keep<P: Poster>(session_name: &str, keep: Option<bool>, cfg: Option<&Value>, post: &P) -> bool {
    let meta = meta_dir();
    let mut rec = get_topic_record(session_name, &meta);
    let mut thread_id = dedicated_topic_id(session_name, &meta);
    if thread_id.is_none() {
        thread_id = rec.as_ref().and_then(|r| r.get("thread_id").and_then(py_int)).filter(|n| *n > 0);
    }
    if rec.is_none() && thread_id.is_none() {
        return false;
    }
    if rec.as_ref().and_then(|r| r.get("state")).and_then(|v| v.as_str()) == Some("letting_go") {
        super::bridge::cancel_let_go(session_name);
        rec = get_topic_record(session_name, &meta).or(rec);
    }
    if let Some(rec_ref) = rec.as_ref() {
        if exit_code_int(rec_ref).is_none() {
            if let Some(code) = read_exit_code(session_name) {
                let mut fields = Map::new();
                fields.insert("exit_code".into(), Value::from(code));
                upsert_topic_record(session_name, &fields, &meta);
                let mut updated = rec_ref.clone();
                updated.insert("exit_code".into(), Value::from(code));
                rec = Some(updated);
            }
        }
    }
    let current = rec.as_ref().and_then(|r| r.get("keep")).and_then(|v| v.as_bool()).unwrap_or(false);
    let new_keep = keep.unwrap_or(!current);
    let mut names = thread_id.map(|tid| aliases_for_thread(tid, &meta)).unwrap_or_else(|| vec![session_name.to_string()]);
    if !names.iter().any(|n| n == session_name) {
        names.push(session_name.to_string());
    }
    for name in &names {
        let mut fields = Map::new();
        fields.insert("keep".into(), Value::Bool(new_keep));
        if let Some(tid) = thread_id {
            fields.insert("thread_id".into(), Value::from(tid));
        }
        upsert_topic_record(name, &fields, &meta);
    }
    let rec = get_topic_record(session_name, &meta).unwrap_or_default();
    let (icon, suffix) = topic_tab_icon_suffix(Some(&rec), Some(new_keep));
    let _ = update_forum_topic_status(session_name, &icon, &suffix, cfg, post);
    true
}
