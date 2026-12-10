//! Shared keyboard and send helpers for callback modules.

use serde_json::{Map, Value};

use crate::core::FLEET_SESSION_NAME;
use crate::jsonutil::json_f64;
use crate::notify;

use super::followups::send_telegram_cmd;
use super::wizard::timeout_s;

pub fn clip_tg(text: &str, width: usize) -> String {
    let raw = text.split_whitespace().collect::<Vec<_>>().join(" ");
    if raw.chars().count() <= width {
        return raw;
    }
    let keep = width.saturating_sub(1);
    format!("{}…", raw.chars().take(keep).collect::<String>().trim_end())
}

pub fn btn(text: &str, data: &str) -> Map<String, Value> {
    let mut row = Map::new();
    row.insert("text".into(), Value::String(text.to_string()));
    row.insert("callback_data".into(), Value::String(data.chars().take(64).collect()));
    row
}

pub fn kb_value(rows: &[Vec<Map<String, Value>>]) -> Value {
    Value::Array(rows.iter().map(|row| Value::Array(row.iter().cloned().map(Value::Object).collect())).collect())
}

pub fn system_extra() -> Map<String, Value> {
    let mut extra = Map::new();
    extra.insert("mode".into(), Value::String("system".into()));
    extra.insert("category".into(), Value::String("lifecycle_controls".into()));
    extra
}

pub fn send_fleet(text: &str, extra: &Map<String, Value>) -> crate::transports::telegram::SendOutcome {
    send_telegram_cmd(FLEET_SESSION_NAME, "-", text, Some(extra))
}

pub fn edit_or_send(message_id: Option<i64>, text: &str, kb: &[Vec<Map<String, Value>>]) -> Option<i64> {
    if let Some(id) = message_id.filter(|n| *n > 0) {
        let _ = notify::edit_telegram_message(id, text, Some(&kb.to_vec()));
        return Some(id);
    }
    let mut extra = system_extra();
    extra.insert("keyboard".into(), kb_value(kb));
    notify::outcome_id(&send_fleet(text, &extra))
}

pub fn post_ephemeral(text: &str, base: &str, kb: &[Vec<Map<String, Value>>], ttl_name: &str, live_session: &str) -> Option<i64> {
    let ttl = timeout_s(ttl_name);
    let rendered = crate::cards::format_ephemeral_card_with_bar(text, ttl, ttl, 8);
    let kb_val = kb_value(kb);
    let mut extra = system_extra();
    extra.insert("ttl_s".into(), json_f64(ttl));
    extra.insert("keyboard".into(), kb_val.clone());
    let id = notify::outcome_id(&send_fleet(&rendered, &extra)).filter(|n| *n > 0)?;
    notify::register_ephemeral_bar(id, base, ttl, Some(&kb_val), "countdown", None, live_session);
    Some(id)
}

pub fn edit_ephemeral(message_id: i64, base: &str, kb: &[Vec<Map<String, Value>>], ttl_name: &str, live_session: &str) {
    let ttl = timeout_s(ttl_name);
    let rendered = crate::cards::format_ephemeral_card_with_bar(base, ttl, ttl, 8);
    let kb_val = kb_value(kb);
    let _ = notify::edit_telegram_message(message_id, &rendered, Some(&kb.to_vec()));
    notify::register_ephemeral_bar(message_id, base, ttl, Some(&kb_val), "countdown", None, live_session);
}
