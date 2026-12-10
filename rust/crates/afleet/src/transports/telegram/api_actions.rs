//! Edit, delete, react, pin, and typing helpers for the Bot API.

use serde_json::{Map, Value};

use super::common::{dumps_bytes, json_headers, strip_vs16, Poster};
use super::config::{notify_fail, resolve_cfg, telegram_creds};
use super::topic_store::{dedicated_topic_id, meta_dir};

const REACTION_EMOJI: &[&str] = &["\u{26a1}", "\u{1f525}", "\u{1f44d}", "\u{1f440}", "\u{2764}", "\u{1f389}"];

fn creds(cfg: Option<&Value>) -> Option<(String, String, Value)> {
    let owned = resolve_cfg(cfg);
    let (token, chat) = telegram_creds(&owned);
    if token.is_empty() || chat.is_empty() {
        return None;
    }
    Some((token, chat, owned))
}

pub fn edit_telegram_reply_markup<P: Poster>(
    message_id: i64,
    keyboard: Option<&Vec<Vec<Map<String, Value>>>>,
    cfg: Option<&Value>,
    post: &P,
) -> bool {
    if message_id <= 0 {
        return false;
    }
    let Some((token, chat, _)) = creds(cfg) else { return false };
    let url = format!("https://api.telegram.org/bot{token}/editMessageReplyMarkup");
    let kb = keyboard.cloned().unwrap_or_default();
    let mut payload = Map::new();
    payload.insert("chat_id".into(), Value::String(chat));
    payload.insert("message_id".into(), Value::from(message_id));
    payload.insert("reply_markup".into(), serde_json::json!({"inline_keyboard": kb}));
    match post.post(&url, &dumps_bytes(&Value::Object(payload)), &json_headers(), 5.0) {
        Ok(_) => true,
        Err(err) => {
            let combined = err.combined().to_lowercase();
            if combined.contains("message is not modified") {
                return true;
            }
            let snip: String = err.body_text().chars().take(180).collect();
            notify_fail(&format!(
                "editMessageReplyMarkup failed mid={message_id} err={err} body={}",
                super::common::py_repr(&snip)
            ));
            false
        }
    }
}

pub fn delete_telegram_message<P: Poster>(message_id: i64, cfg: Option<&Value>, post: &P) -> bool {
    if message_id <= 0 {
        return false;
    }
    let Some((token, chat, _)) = creds(cfg) else { return false };
    let url = format!("https://api.telegram.org/bot{token}/deleteMessage");
    let mut payload = Map::new();
    payload.insert("chat_id".into(), Value::String(chat));
    payload.insert("message_id".into(), Value::from(message_id));
    let ok = match post.post(&url, &dumps_bytes(&Value::Object(payload)), &json_headers(), 5.0) {
        Ok(_) => true,
        Err(err) => delete_error_is_pruned(&err.combined()),
    };
    if ok {
        let _ = super::ephemeral::unregister_ephemeral_message(message_id, &meta_dir());
    }
    ok
}

fn delete_error_is_pruned(err_s: &str) -> bool {
    let err_s = err_s.to_lowercase();
    err_s.contains("message to delete not found")
        || err_s.contains("message_id_invalid")
        || err_s.contains("message can't be deleted")
        || err_s.contains("message can’t be deleted")
}

fn clean_ids(message_ids: &[i64]) -> Vec<i64> {
    let mut cleaned = Vec::new();
    for mid in message_ids {
        if *mid > 0 && !cleaned.contains(mid) {
            cleaned.push(*mid);
        }
    }
    cleaned
}

pub fn delete_telegram_messages_ids<P: Poster>(message_ids: &[i64], cfg: Option<&Value>, post: &P) -> Vec<i64> {
    let cleaned = clean_ids(message_ids);
    if cleaned.is_empty() {
        return Vec::new();
    }
    let Some((token, chat, cfg_v)) = creds(cfg) else { return Vec::new() };
    let url = format!("https://api.telegram.org/bot{token}/deleteMessages");
    let headers = json_headers();
    let mut confirmed = Vec::new();
    for batch in cleaned.chunks(100) {
        if batch.len() == 1 {
            if delete_telegram_message(batch[0], Some(&cfg_v), post) {
                confirmed.push(batch[0]);
            }
            continue;
        }
        let mut payload = Map::new();
        payload.insert("chat_id".into(), Value::String(chat.clone()));
        payload.insert("message_ids".into(), Value::Array(batch.iter().copied().map(Value::from).collect()));
        let ok = post
            .post(&url, &dumps_bytes(&Value::Object(payload)), &headers, 8.0)
            .ok()
            .and_then(|raw| serde_json::from_slice::<Value>(&raw).ok())
            .and_then(|data| data.get("ok").and_then(|v| v.as_bool()))
            .unwrap_or(false);
        if ok {
            confirmed.extend_from_slice(batch);
            continue;
        }
        for mid in batch {
            if delete_telegram_message(*mid, Some(&cfg_v), post) {
                confirmed.push(*mid);
            }
        }
    }
    confirmed
}

pub fn delete_telegram_messages<P: Poster>(message_ids: &[i64], cfg: Option<&Value>, post: &P) -> i64 {
    let cleaned = clean_ids(message_ids);
    if cleaned.is_empty() {
        return 0;
    }
    let Some((token, chat, cfg_v)) = creds(cfg) else { return 0 };
    let headers = json_headers();
    let url = format!("https://api.telegram.org/bot{token}/deleteMessages");
    let mut deleted = 0i64;
    for chunk in cleaned.chunks(100) {
        let mut payload = Map::new();
        payload.insert("chat_id".into(), Value::String(chat.clone()));
        payload.insert("message_ids".into(), Value::Array(chunk.iter().copied().map(Value::from).collect()));
        if post.post(&url, &dumps_bytes(&Value::Object(payload)), &headers, 8.0).is_ok() {
            deleted += chunk.len() as i64;
            continue;
        }
        for mid in chunk {
            if delete_telegram_message(*mid, Some(&cfg_v), post) {
                deleted += 1;
            }
        }
    }
    deleted
}

pub fn send_chat_action<P: Poster>(session_name: &str, action: &str, cfg: Option<&Value>, post: &P) -> bool {
    let Some(thread_id) = dedicated_topic_id(session_name, &meta_dir()) else {
        return false;
    };
    let Some((token, chat, _)) = creds(cfg) else { return false };
    let mut payload = Map::new();
    payload.insert("chat_id".into(), Value::String(chat));
    payload.insert("action".into(), Value::String(if action.is_empty() { "typing" } else { action }.to_string()));
    payload.insert("message_thread_id".into(), Value::from(thread_id));
    let url = format!("https://api.telegram.org/bot{token}/sendChatAction");
    post.post(&url, &dumps_bytes(&Value::Object(payload)), &json_headers(), 2.0).is_ok()
}

pub fn react_to_message<P: Poster>(message_id: i64, emoji: &str, cfg: Option<&Value>, post: &P) -> bool {
    if message_id <= 0 {
        return false;
    }
    let Some((token, chat, _)) = creds(cfg) else { return false };
    let wanted = {
        let raw = strip_vs16(if emoji.is_empty() { "\u{26a1}" } else { emoji });
        if raw.is_empty() { "\u{26a1}".to_string() } else { raw }
    };
    let mut tried = Vec::new();
    let mut cands = vec![wanted];
    cands.extend(REACTION_EMOJI.iter().map(|s| (*s).to_string()));
    for cand in cands {
        if cand.is_empty() || tried.iter().any(|t: &String| t == &cand) {
            continue;
        }
        tried.push(cand.clone());
        let url = format!("https://api.telegram.org/bot{token}/setMessageReaction");
        let payload = serde_json::json!({
            "chat_id": chat,
            "message_id": message_id,
            "reaction": [{"type": "emoji", "emoji": cand}],
        });
        if post.post(&url, &dumps_bytes(&payload), &json_headers(), 5.0).is_ok() {
            return true;
        }
    }
    false
}

pub fn pin_telegram_message<P: Poster>(message_id: i64, cfg: Option<&Value>, post: &P) -> bool {
    if message_id <= 0 {
        return false;
    }
    let Some((token, chat, _)) = creds(cfg) else { return false };
    let url = format!("https://api.telegram.org/bot{token}/pinChatMessage");
    let payload = serde_json::json!({
        "chat_id": chat,
        "message_id": message_id,
        "disable_notification": true,
    });
    post.post(&url, &dumps_bytes(&payload), &json_headers(), 5.0).is_ok()
}

pub fn acknowledge_incoming_message<P: Poster>(message_id: i64, emoji: &str, post: &P) -> bool {
    if message_id <= 0 {
        return false;
    }
    let _ = pin_telegram_message(message_id, None, post);
    super::ephemeral::schedule_telegram_reaction(message_id, emoji, None, None, &meta_dir());
    true
}
