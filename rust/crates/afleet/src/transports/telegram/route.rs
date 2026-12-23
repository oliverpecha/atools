//! Poll `getUpdates`, persist the offset, and route one update.

use std::sync::atomic::{AtomicI64, Ordering};

use serde_json::{Map, Value};

use super::bridge::{
    fleet_log_hook, handle_callback, handle_pending_general_prompt, handle_slash, handle_swipe_reply,
    has_pending_general_launch, parse_session_sha_header, sync_bot_commands, telemetry_for,
};
use super::common::{as_i64, dumps_bytes, json_headers, py_repr, Poster};
use super::config::{configured_chat_id, tg_token};
use super::topic_msgs::remember_topic_message;
use super::topic_store::meta_dir;
use super::topics_bind::resolve_session_by_topic;
use crate::core::{reconcile_inbound_topic, FLEET_SESSION_NAME};
use crate::jsonutil::py_str;

pub struct TelegramRuntime {
    offset: AtomicI64,
}

impl TelegramRuntime {
    pub fn new() -> Self {
        Self { offset: AtomicI64::new(0) }
    }

    pub fn offset(&self) -> i64 {
        self.offset.load(Ordering::Relaxed)
    }

    pub fn start<P: Poster>(&self, post: &P) {
        let token = tg_token();
        if !token.is_empty() {
            let registered = std::panic::catch_unwind(std::panic::AssertUnwindSafe(sync_bot_commands));
            if let Err(exc) = registered {
                fleet_log_hook(&format!("register_bot_commands failed: {exc:?}"));
            }
        }
        let mut offset = load_tg_offset();
        if offset <= 0 {
            offset = poll_telegram_once(0, 0, false, post);
            if offset > 0 {
                save_tg_offset(offset);
            }
        }
        self.offset.store(offset, Ordering::Relaxed);
    }

    pub fn poll_tick<P: Poster>(&self, timeout: i64, post: &P) {
        let current = self.offset.load(Ordering::Relaxed);
        let new_offset = poll_telegram_once(current, timeout, true, post);
        if new_offset > current {
            self.offset.store(new_offset, Ordering::Relaxed);
            save_tg_offset(new_offset);
        }
    }
}

impl Default for TelegramRuntime {
    fn default() -> Self {
        Self::new()
    }
}

pub fn tg_offset_path() -> std::path::PathBuf {
    meta_dir().join("arouter-fleet.tg_offset")
}

pub fn load_tg_offset() -> i64 {
    std::fs::read_to_string(tg_offset_path())
        .ok()
        .and_then(|t| t.trim().parse().ok())
        .unwrap_or(0)
}

pub fn save_tg_offset(offset: i64) {
    let path = tg_offset_path();
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let _ = crate::atomic_file::atomic_write_text(&path, &offset.to_string());
}

pub fn answer_callback_query<P: Poster>(callback_query_id: &str, post: &P) {
    if std::env::var("ATOOLS_NOTIFY_DISABLE").ok().as_deref() == Some("1") {
        return;
    }
    let token = tg_token();
    if token.is_empty() || callback_query_id.is_empty() {
        return;
    }
    let url = format!("https://api.telegram.org/bot{token}/answerCallbackQuery");
    let body = dumps_bytes(&serde_json::json!({"callback_query_id": callback_query_id}));
    let _ = post.post(&url, &body, &json_headers(), 8.0);
}

pub fn route_telegram_update<P: Poster>(update: &Value, post: &P) -> String {
    let Some(update) = update.as_object() else {
        return "ignored".into();
    };
    let expected = configured_chat_id();
    if let Some(cb) = update.get("callback_query").and_then(|v| v.as_object()) {
        return route_callback(cb, expected.as_deref(), post);
    }
    let message = update.get("message").or_else(|| update.get("edited_message")).and_then(|v| v.as_object());
    let Some(message) = message else {
        return "ignored".into();
    };
    let chat_id = message.get("chat").and_then(|v| v.as_object()).and_then(|c| c.get("id"));
    if let Some(expected) = &expected {
        if chat_id.map(py_str).as_deref().unwrap_or("None") != expected {
            return "ignored".into();
        }
    }
    let msg_id = message.get("message_id").and_then(as_i64);
    let thread_id = message.get("message_thread_id").and_then(as_i64);
    if thread_id.is_some_and(|t| t > 0) {
        let chat_val = chat_id.cloned().unwrap_or(Value::Null);
        let _ = reconcile_inbound_topic(&Value::Object(message.clone()), &chat_val);
    }
    if msg_id.is_some_and(|id| id > 0) && thread_id.unwrap_or(0) <= 1 {
        if let Some(id) = msg_id {
            remember_topic_message(FLEET_SESSION_NAME, id, Some(0), &meta_dir());
        }
    }
    let text = message_text(message);
    if text.starts_with('/') {
        let (command, args) = split_cmd(&text);
        return handle_slash(command, args, msg_id, thread_id);
    }
    if thread_id.is_some_and(|t| t > 0) && !text.trim().is_empty() {
        if let Some(tid) = thread_id {
            if let Some(topic_sess) = resolve_session_by_topic(tid) {
                let tel = telemetry_for(&topic_sess);
                let sha = tel.get("sha").map(py_str).filter(|s| !s.is_empty()).unwrap_or_else(|| "-".into());
                return handle_swipe_reply(&topic_sess, &sha, &text, msg_id);
            }
        }
    }
    if let Some(reply) = message.get("reply_to_message").and_then(|v| v.as_object()) {
        let header = reply
            .get("text")
            .or_else(|| reply.get("caption"))
            .and_then(|v| v.as_str())
            .unwrap_or("");
        let (session, sha) = parse_session_sha_header(header);
        if let Some(session) = session {
            if !text.trim().is_empty() {
                return handle_swipe_reply(&session, sha.as_deref().unwrap_or("-"), &text, msg_id);
            }
        }
    }
    if thread_id.unwrap_or(0) <= 1 && !text.trim().is_empty() && has_pending_general_launch() {
        return handle_pending_general_prompt(&text, msg_id);
    }
    "unhandled".into()
}

fn route_callback<P: Poster>(cb: &Map<String, Value>, expected: Option<&str>, post: &P) -> String {
    let msg = cb.get("message").and_then(|v| v.as_object());
    let chat_id = msg.and_then(|m| m.get("chat")).and_then(|v| v.as_object()).and_then(|c| c.get("id"));
    if let Some(expected) = expected {
        if chat_id.map(py_str).as_deref().unwrap_or("None") != expected {
            return "ignored".into();
        }
    }
    let data = match cb.get("data") {
        Some(v) if !crate::jsonutil::py_falsy(v) => py_str(v),
        _ => String::new(),
    };
    let cb_msg_id = msg.and_then(|m| m.get("message_id")).and_then(as_i64);
    let cb_thread = msg.and_then(|m| m.get("message_thread_id")).and_then(as_i64);
    let label = handle_callback(&data, cb_msg_id, cb_thread);
    let id = cb.get("id").map(py_str).unwrap_or_default();
    answer_callback_query(&id, post);
    label
}

fn message_text(message: &Map<String, Value>) -> String {
    for key in ["text", "caption"] {
        if let Some(Value::String(s)) = message.get(key) {
            if !s.is_empty() {
                return s.clone();
            }
        }
    }
    String::new()
}

fn split_cmd(text: &str) -> (&str, &str) {
    match text.find(char::is_whitespace) {
        Some(idx) => (&text[..idx], text[idx..].trim_start()),
        None => (text, ""),
    }
}

pub fn poll_telegram_once<P: Poster>(offset: i64, timeout: i64, apply: bool, post: &P) -> i64 {
    if std::env::var("ATOOLS_NOTIFY_DISABLE").ok().as_deref() == Some("1") {
        return offset;
    }
    let token = tg_token();
    if token.is_empty() {
        return offset;
    }
    let url = format!("https://api.telegram.org/bot{token}/getUpdates");
    let bounded = timeout.clamp(0, 50);
    let payload = serde_json::json!({
        "offset": offset,
        "timeout": bounded,
        "allowed_updates": ["message", "callback_query", "edited_message"],
    });
    let http_timeout = (8.0_f64).max(bounded as f64 + 6.0);
    let raw = match post.post(&url, &dumps_bytes(&payload), &json_headers(), http_timeout) {
        Ok(raw) => raw,
        Err(_) => return offset,
    };
    let Ok(data) = serde_json::from_slice::<Value>(&raw) else {
        return offset;
    };
    if data.get("ok") != Some(&Value::Bool(true)) {
        return offset;
    }
    let Some(items) = data.get("result").and_then(|v| v.as_array()) else {
        return offset;
    };
    let mut new_offset = offset;
    for item in items {
        let Some(item) = item.as_object() else { continue };
        let uid = item.get("update_id").and_then(as_i64);
        if apply {
            let label = route_telegram_update(&Value::Object(item.clone()), post);
            let msg = item.get("message").or_else(|| item.get("edited_message")).and_then(|v| v.as_object());
            let thread = msg.and_then(|m| m.get("message_thread_id")).map(py_str).unwrap_or_else(|| "None".into());
            let snippet = msg
                .and_then(|m| m.get("text").or_else(|| m.get("caption")))
                .and_then(|v| v.as_str())
                .unwrap_or("");
            let snippet: String = snippet.chars().take(80).collect();
            let uid_s = uid.map(|n| n.to_string()).unwrap_or_else(|| "None".into());
            fleet_log_hook(&format!(
                "tg update={uid_s} thread={thread} result={label} text={}",
                py_repr(&snippet)
            ));
        }
        if let Some(uid) = uid {
            new_offset = new_offset.max(uid + 1);
        }
    }
    new_offset
}
