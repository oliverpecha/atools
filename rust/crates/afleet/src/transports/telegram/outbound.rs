//! Turn-ready and user-turn mirror paths used by `TelegramTransport`.

use std::collections::HashMap;
use std::sync::OnceLock;

use regex::Regex;
use serde_json::{Map, Value};

use super::api_send::send_telegram;
use super::attach_io::{collect_turn_attachments, send_telegram_documents};
use super::common::Poster;
use super::config::{configured, display_session_label, load_notify_cfg, notify_fail, telegram_creds, telegram_transmit_allowed};
use super::icons::launch_forum_icon_and_suffix;
use super::keyboards::build_max_turns_keyboard;
use super::topic_store::{dedicated_topic_id, meta_dir, upsert_topic_record};
use super::topics_status::update_forum_topic_status;
use crate::cards::{
    format_launch_card, format_vps_followup_card, is_max_turns_prompt_text, is_usable_turn_text,
    strip_legacy_turn_chrome, strip_tui_chrome_lines,
};
use crate::debrief::format_max_turns_pause_card;
use crate::formatting::excerpt;
use crate::jsonutil::{py_int, py_str};
use crate::notifiers::{send_bark, send_push, NotifierError};
use crate::state::{
    claim_user_prompt, outbox_has, outbox_record, prompts_match, ready_outbox_id, release_user_prompt,
    remember_user_prompt, turn_fingerprint, turn_stamp_path,
};

fn safe_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[^A-Za-z0-9._-]+").expect("awaiting name"))
}

fn awaiting_path(session: &str) -> std::path::PathBuf {
    let safe = safe_re().replace_all(session.trim(), "_");
    let safe = if safe.is_empty() { std::borrow::Cow::Borrowed("session") } else { safe };
    meta_dir().join(format!("{safe}.awaiting_prompt"))
}

pub fn clear_awaiting_prompt_card(session_name: &str) -> bool {
    if session_name.is_empty() {
        return false;
    }
    let path = awaiting_path(session_name);
    if !path.is_file() {
        return false;
    }
    std::fs::remove_file(path).is_ok()
}

#[allow(clippy::too_many_arguments)]
pub fn mirror_user_turn_if_needed<P: Poster>(
    session_name: &str,
    user_text: &str,
    sha: &str,
    skip_text: Option<&str>,
    set_status: bool,
    source: &str,
    launch: bool,
    post: &P,
) -> bool {
    let clean = user_text.trim();
    if clean.is_empty() {
        return false;
    }
    if clean.starts_with("<system_reminder>") || clean.starts_with("<user_info>") {
        return false;
    }
    clear_awaiting_prompt_card(session_name);
    if let Some(skip) = skip_text {
        if prompts_match(clean, skip) {
            let _ = remember_user_prompt(session_name, clean, Some(&meta_dir()));
            return false;
        }
    }
    if !claim_user_prompt(session_name, clean, Some(&meta_dir())) {
        return false;
    }
    let sha_s = if sha.trim().is_empty() { "-" } else { sha.trim() };
    let phone = source.trim().eq_ignore_ascii_case("phone");
    let mut header = String::new();
    let (mut icon, mut suffix, mut body) = if phone {
        header = format!("\u{1f4f1} Phone \u{00b7} {}", display_session_label(session_name));
        ("\u{1f4f1}".to_string(), "Phone".to_string(), clean.to_string())
    } else {
        ("\u{1f464}".to_string(), "VPS".to_string(), format_vps_followup_card(clean))
    };
    if launch {
        header.clear();
        body = format_launch_card(
            session_name,
            clean,
            if phone { "phone" } else { "vps" },
            &display_session_label,
        );
        let pair = launch_forum_icon_and_suffix(if phone { "telegram" } else { "" }, post);
        icon = pair.0;
        suffix = pair.1;
    }
    if set_status {
        let _ = update_forum_topic_status(session_name, &icon, &suffix, None, post);
    }
    let mut extra = Map::new();
    extra.insert("mode".into(), Value::String("user_turn".into()));
    if !header.is_empty() {
        extra.insert("header".into(), Value::String(header));
    }
    let ok = send_telegram(session_name, sha_s, &body, Some(&extra), post);
    if !ok.is_truthy() {
        release_user_prompt(session_name, clean, Some(&meta_dir()));
        return false;
    }
    true
}

fn turn_source_msg(telemetry: &Map<String, Value>) -> String {
    if let Some(bubbles) = telemetry.get("turn_bubbles").and_then(|v| v.as_array()) {
        if let Some(last) = bubbles.last() {
            return py_str(last);
        }
    }
    telemetry.get("last_msg").map(py_str).unwrap_or_default()
}

pub fn notify_turn_ready<P: Poster>(session_name: &str, telemetry: &Map<String, Value>, post: &P) -> bool {
    let cfg = load_notify_cfg();
    if !configured(&cfg) {
        return false;
    }
    let source_msg = turn_source_msg(telemetry);
    let eng = telemetry.get("engine").map(py_str).unwrap_or_default().trim().to_lowercase();
    let mut raw_msg = strip_tui_chrome_lines(&strip_legacy_turn_chrome(&source_msg), &eng);
    if !is_usable_turn_text(&raw_msg) {
        return false;
    }
    let tel_val = Value::Object(telemetry.clone());
    let fingerprint = turn_fingerprint(&tel_val);
    let stamp = turn_stamp_path(session_name, Some(&meta_dir()));
    if let Ok(prev) = std::fs::read_to_string(&stamp) {
        if prev.trim() == fingerprint {
            return false;
        }
    }
    let event_id = ready_outbox_id(&tel_val);
    if outbox_has(session_name, &event_id, Some(&meta_dir())) {
        return false;
    }
    let sha = telemetry.get("sha").map(py_str).unwrap_or_default();
    let is_max = telemetry.get("is_max_turns").and_then(|v| v.as_bool()).unwrap_or(false) || is_max_turns_prompt_text(&raw_msg);
    let is_error = telemetry.get("is_error").and_then(|v| v.as_bool()).unwrap_or(false)
        || raw_msg.contains("\u{26a0}\u{fe0f} **Engine / API Error**")
        || raw_msg.trim_start().starts_with("\u{1f6a8} [");
    let footer: String;
    let tab_icon: String;
    let tab_suffix: String;
    let mut custom: Option<Value> = None;
    if is_max {
        raw_msg = format_max_turns_pause_card(session_name, &tel_val);
        footer = "\u{23f8}\u{fe0f} Max turns reached \u{00b7} awaiting approval".into();
        tab_icon = "\u{1f510}".into();
        tab_suffix = "max-turns".into();
        custom = Some(Value::Array(
            build_max_turns_keyboard(session_name, &sha)
                .into_iter()
                .map(|row| Value::Array(row.into_iter().map(Value::Object).collect()))
                .collect(),
        ));
    } else if is_error {
        raw_msg = decorate_error(session_name, telemetry, raw_msg);
        footer = "\u{274c} Error \u{00b7} turn blocked".into();
        tab_icon = "\u{26a0}\u{fe0f}".into();
        tab_suffix = "error".into();
    } else {
        let mut turns = telemetry.get("user_turns").and_then(py_int).unwrap_or(0);
        if turns <= 0 {
            turns = telemetry.get("assistant_turns").and_then(py_int).unwrap_or(1);
        }
        footer = format!("Ready \u{2705} \u{00b7} turn {turns}");
        tab_icon = "\u{2705}".into();
        tab_suffix = "ready".into();
        let clipped: String = raw_msg.chars().take(1500).collect();
        let mut ready_fields = Map::new();
        ready_fields.insert("last_ready_msg".into(), Value::String(clipped));
        let _ = upsert_topic_record(session_name, &ready_fields, &meta_dir());
    }
    let (token, chat_id) = telegram_creds(&cfg);
    let tg_allowed = telegram_transmit_allowed(session_name);
    if !token.is_empty() && !chat_id.is_empty() && tg_allowed {
        let _ = update_forum_topic_status(session_name, &tab_icon, &tab_suffix, Some(&cfg), post);
        let mut extra = Map::new();
        extra.insert("mode".into(), Value::String("turn".into()));
        extra.insert(
            "category".into(),
            Value::String(if is_max || is_error { "error_approval" } else { "transcript" }.into()),
        );
        extra.insert("telemetry".into(), tel_val.clone());
        extra.insert("footer".into(), Value::String(footer));
        if let Some(kb) = custom {
            extra.insert("keyboard".into(), kb);
        }
        if !send_telegram(session_name, &sha, &raw_msg, Some(&extra), post).is_truthy() {
            let thread = dedicated_topic_id(session_name, &meta_dir());
            notify_fail(&format!("ready send false session={session_name} thread={thread:?}"));
            let _ = update_forum_topic_status(session_name, "\u{23f3}", "vibing", Some(&cfg), post);
            return false;
        }
        let paths = collect_turn_attachments(session_name, &raw_msg);
        let mut doc_extra = Map::new();
        doc_extra.insert("mode".into(), Value::String("turn".into()));
        let _ = send_telegram_documents(session_name, &sha, &paths, Some(&doc_extra), post);
    }
    if let Some(parent) = stamp.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let _ = crate::atomic_file::atomic_write_text(&stamp, &format!("{fingerprint}\n"));
    outbox_record(session_name, &event_id, Some(&meta_dir()));
    let note = |url: &str, body: &[u8], headers: &HashMap<String, String>| {
        super::http::post(url, body, headers, 8.0).map(|_| ()).map_err(|_| NotifierError::Contract("post".into()))
    };
    if tg_allowed {
        let _ = send_bark(
            &format!("arouter turn: {session_name}"),
            &excerpt(&raw_msg, 500),
            Some(&serde_json::json!({"copy": format!("asessions {}", if sha.is_empty() { session_name } else { sha.as_str() })}).as_object().cloned().unwrap_or_default()),
            load_notify_cfg,
            note,
        );
        if !cfg.get("url").and_then(|v| v.as_str()).unwrap_or("").trim().is_empty() {
            let note2 = |url: &str, body: &[u8], headers: &HashMap<String, String>| {
                super::http::post(url, body, headers, 8.0).map(|_| ()).map_err(|_| NotifierError::Contract("post".into()))
            };
            let mut push_extra = Map::new();
            push_extra.insert("tags".into(), Value::String("speech_balloon".into()));
            push_extra.insert("session".into(), Value::String(session_name.to_string()));
            let _ = send_push(
                &format!("arouter turn: {session_name}"),
                &excerpt(&raw_msg, 700),
                Some(&push_extra),
                || cfg.get("url").map(|_| {
                    let mut o = Map::new();
                    if let Some(url) = cfg.get("url") {
                        o.insert("url".into(), url.clone());
                    }
                    if let Some(token) = cfg.get("token") {
                        o.insert("token".into(), token.clone());
                    }
                    Value::Object(o)
                }).unwrap_or(Value::Null),
                note2,
            );
        }
    }
    tg_allowed
}

fn decorate_error(session_name: &str, telemetry: &Map<String, Value>, mut raw_msg: String) -> String {
    let smeta = crate::hooks::load_session_metadata(session_name).and_then(|v| v.as_object().cloned()).unwrap_or_default();
    let err_engine = telemetry
        .get("engine")
        .map(py_str)
        .filter(|s| !s.trim().is_empty())
        .or_else(|| smeta.get("engine").map(py_str))
        .unwrap_or_default();
    let err_engine = err_engine.trim().to_string();
    let raw_model = smeta
        .get("model")
        .map(py_str)
        .filter(|s| !s.trim().is_empty())
        .or_else(|| telemetry.get("model").map(py_str))
        .unwrap_or_default();
    let raw_model = raw_model.trim().to_string();
    let mut err_provider = telemetry
        .get("provider")
        .map(py_str)
        .filter(|s| !s.trim().is_empty())
        .or_else(|| smeta.get("provider").map(py_str))
        .unwrap_or_default();
    err_provider = err_provider.trim().to_string();
    let mut err_model = raw_model.clone();
    if let Some((p, m)) = raw_model.split_once(':') {
        if err_provider.is_empty() {
            err_provider = p.trim().to_string();
        }
        err_model = m.trim().to_string();
    }
    if err_provider.is_empty() && err_engine == "goose" {
        err_provider = "google".into();
    }
    let err_tier = telemetry
        .get("tier")
        .map(py_str)
        .filter(|s| !s.trim().is_empty())
        .or_else(|| smeta.get("tier").map(py_str))
        .unwrap_or_default();
    let err_tier = err_tier.trim();
    let mut bits = Vec::new();
    if !err_engine.is_empty() {
        bits.push(format!("engine: `{err_engine}`"));
    }
    if !err_provider.is_empty() {
        bits.push(format!("provider: `{err_provider}`"));
    }
    if !err_model.is_empty() {
        bits.push(format!("model: `{err_model}`"));
    }
    if !err_tier.is_empty() {
        bits.push(format!("tier: `{err_tier}`"));
    }
    if !bits.is_empty() && !raw_msg.contains("provider: `") {
        let meta_line = bits.join(" \u{00b7} ");
        let needle = "\u{26a0}\u{fe0f} **Engine / API Error**";
        if let Some(idx) = raw_msg.find(needle) {
            let insert_at = idx + needle.len();
            raw_msg.insert_str(insert_at, &format!("\n{meta_line}"));
        } else {
            raw_msg = format!("{meta_line}\n\n{raw_msg}");
        }
    }
    raw_msg
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn turn_source_uses_last_bubble_or_last_msg() {
        let with_last = json!({"turn_bubbles": ["one", "two"], "last_msg": "fallback"});
        let map = with_last.as_object().expect("obj");
        assert_eq!(turn_source_msg(map), "two");
        let empty = json!({"turn_bubbles": [], "last_msg": "fallback"});
        assert_eq!(turn_source_msg(empty.as_object().expect("obj")), "fallback");
        let missing = json!({"last_msg": "only"});
        assert_eq!(turn_source_msg(missing.as_object().expect("obj")), "only");
        let none = json!({});
        assert_eq!(turn_source_msg(none.as_object().expect("obj")), "");
    }
}
