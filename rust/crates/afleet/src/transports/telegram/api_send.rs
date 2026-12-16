//! `sendMessage` / `editMessageText` with topic routing, HTML, and retry.

use serde_json::{Map, Value};

use super::common::{dumps_bytes, is_general_session, json_headers, Poster};
use super::config::{notify_fail, resolve_cfg, telegram_creds, telegram_transmit_allowed};
use super::ephemeral::schedule_telegram_message_delete;
use super::http::telegram_message_id;
use super::keyboards::build_context_keyboard;
use super::taxonomy::{policy_for, resolve_category};
use super::topic_msgs::remember_topic_message;
use super::topic_store::meta_dir;
use super::topics_create::get_or_create_forum_topic;
use crate::cards::{format_turn_message_first, strip_legacy_turn_chrome};
use crate::formatting::{chunk_text, markdown_to_telegram_html, utf16_len};
use crate::jsonutil::{py_falsy, py_float, py_str};
use crate::timeouts::{load_fleet_timeouts, DEFAULT_TIMEOUTS};

#[derive(Clone, Debug, PartialEq)]
pub enum SendOutcome {
    False,
    True,
    Id(i64),
}

impl SendOutcome {
    pub fn is_truthy(&self) -> bool {
        match self {
            Self::False => false,
            Self::True => true,
            Self::Id(n) => *n != 0,
        }
    }
}

pub fn send_telegram<P: Poster>(
    session_name: &str,
    sha: &str,
    text: &str,
    extra: Option<&Map<String, Value>>,
    post: &P,
) -> SendOutcome {
    if std::env::var("ATOOLS_NOTIFY_DISABLE").ok().as_deref() == Some("1") {
        return SendOutcome::False;
    }
    let cfg = resolve_cfg(None);
    let (token, chat_id) = telegram_creds(&cfg);
    if token.is_empty() || chat_id.is_empty() {
        return SendOutcome::False;
    }
    let extra_owned = extra.cloned().unwrap_or_default();
    let mode = extra_owned.get("mode").map(py_str).unwrap_or_else(|| "turn".into());
    let category = match resolve_category(&mode, extra_owned.get("category"), "") {
        Ok(cat) => cat,
        Err(_) => return SendOutcome::False,
    };
    let cat_policy = policy_for(category);
    let telemetry = extra_owned.get("telemetry").and_then(|v| v.as_object());
    let mut thread_id = extra_owned.get("message_thread_id").and_then(super::common::loose_i64);
    let skip_topic = matches!(mode.as_str(), "system" | "ps") || is_general_session(session_name);
    if !skip_topic && !telegram_transmit_allowed(session_name) {
        return SendOutcome::False;
    }
    if thread_id.is_none() && !skip_topic {
        thread_id = get_or_create_forum_topic(session_name, Some(&cfg), "\u{23f3}", "vibing", post);
    }
    if !skip_topic && thread_id.unwrap_or(0) == 0 {
        notify_fail(&format!("send_telegram no forum thread session={session_name}"));
        return SendOutcome::False;
    }
    let footer = extra_owned.get("footer").map(py_str).unwrap_or_default();
    let footer = footer.trim().to_string();
    let header = extra_owned.get("header").map(py_str).unwrap_or_default();
    let header = header.trim().to_string();
    let body_text = strip_legacy_turn_chrome(text);
    let chunks = chunk_text(&body_text, 3600);
    let keyboard = if extra_owned.get("keyboard").is_some_and(|v| !v.is_null()) {
        extra_owned.get("keyboard").cloned()
    } else {
        Some(Value::Array(
            build_context_keyboard(session_name, sha, &mode, telemetry)
                .into_iter()
                .map(|row| Value::Array(row.into_iter().map(Value::Object).collect()))
                .collect(),
        ))
    };
    let forced = extra_owned.get("parse_mode").filter(|v| !py_falsy(v)).map(py_str);
    let url = format!("https://api.telegram.org/bot{token}/sendMessage");
    let headers = json_headers();
    let mut ok = false;
    let mut last_mid: Option<i64> = None;
    for (idx, chunk) in chunks.iter().enumerate() {
        let is_last = idx + 1 == chunks.len();
        let use_header = if idx == 0 { header.as_str() } else { "" };
        let use_footer = if is_last { footer.as_str() } else { "" };
        let plain = if !use_header.is_empty() || !use_footer.is_empty() {
            format_turn_message_first(chunk, use_footer, use_header)
        } else {
            chunk.clone()
        };
        let html_body = markdown_to_telegram_html(&plain);
        let use_html = !html_body.is_empty() && utf16_len(&html_body) <= 4096;
        let (send_text, send_mode) = if forced.as_deref().is_some_and(|m| m != "HTML") {
            (plain.clone(), forced.clone().unwrap_or_default())
        } else if use_html {
            (html_body, "HTML".to_string())
        } else {
            (plain.clone(), String::new())
        };
        let mut payload = Map::new();
        payload.insert("chat_id".into(), Value::String(chat_id.clone()));
        payload.insert("text".into(), Value::String(send_text));
        payload.insert("disable_web_page_preview".into(), Value::Bool(true));
        if let Some(tid) = thread_id.filter(|n| *n != 0) {
            payload.insert("message_thread_id".into(), Value::from(tid));
        }
        if is_last {
            if let Some(Value::Array(rows)) = &keyboard {
                if !rows.is_empty() {
                    payload.insert("reply_markup".into(), serde_json::json!({"inline_keyboard": rows}));
                }
            }
        }
        if !send_mode.is_empty() {
            payload.insert("parse_mode".into(), Value::String(send_mode));
        }
        if extra_owned.get("disable_notification").is_some_and(|v| !py_falsy(v)) {
            payload.insert("disable_notification".into(), Value::Bool(true));
        }
        match post.post(&url, &dumps_bytes(&Value::Object(payload.clone())), &headers, 8.0) {
            Ok(raw) => {
                ok = true;
                if let Some(mid) = telegram_message_id(&raw) {
                    last_mid = Some(mid);
                    if cat_policy.track_in_tg_msgs {
                        remember_topic_message(session_name, mid, thread_id, &meta_dir());
                    }
                }
            }
            Err(err) => {
                let err_body = err.body_text();
                let mut retry_payload = payload;
                if err.is_http() && err.status == Some(429) {
                    let retry_after = serde_json::from_str::<Value>(&err_body)
                        .ok()
                        .and_then(|v| v.get("parameters")?.get("retry_after")?.as_f64())
                        .unwrap_or(1.0);
                    let wait = retry_after.clamp(0.5, 35.0);
                    std::thread::sleep(std::time::Duration::from_secs_f64(wait));
                } else if err.is_http() {
                    retry_payload.remove("parse_mode");
                    let err_low = err.combined().to_lowercase();
                    if err_low.contains("reply_markup") || err_low.contains("inline_keyboard") || err_low.contains("button_") {
                        retry_payload.remove("reply_markup");
                    }
                    retry_payload.insert("text".into(), Value::String(plain.clone()));
                } else {
                    retry_payload.remove("parse_mode");
                    retry_payload.insert("text".into(), Value::String(plain.clone()));
                }
                match post.post(&url, &dumps_bytes(&Value::Object(retry_payload)), &headers, 8.0) {
                    Ok(raw) => {
                        ok = true;
                        if let Some(mid) = telegram_message_id(&raw) {
                            last_mid = Some(mid);
                            if cat_policy.track_in_tg_msgs {
                                remember_topic_message(session_name, mid, thread_id, &meta_dir());
                            }
                        }
                    }
                    Err(exc2) => {
                        let snip: String = err_body.chars().take(180).collect();
                        notify_fail(&format!(
                            "sendMessage failed session={session_name} thread={thread_id:?} err={err} body={} retry={exc2}",
                            super::common::py_repr(&snip)
                        ));
                        return SendOutcome::False;
                    }
                }
            }
        }
    }
    if let Some(mid) = last_mid {
        if mode == "user_turn" {
            let _ = super::api_actions::acknowledge_incoming_message(mid, "\u{26a1}", post);
        }
    }
    if let Some(mid) = last_mid {
        let mut ttl = extra_owned.get("ttl_s").and_then(py_float);
        if ttl.is_none() && cat_policy.persistence == "ephemeral" {
            ttl = if cat_policy.ephemeral_kind == Some("panel") {
                Some(
                    load_fleet_timeouts(None, false)
                        .map(|t| t.session_panel_ttl_s)
                        .unwrap_or(DEFAULT_TIMEOUTS.session_panel_ttl_s),
                )
            } else {
                cat_policy.default_ttl_s
            };
        }
        if let Some(ttl) = ttl {
            let kind = cat_policy.ephemeral_kind.unwrap_or("panel");
            schedule_telegram_message_delete(mid, ttl, kind, None, &meta_dir());
        }
    }
    if let Some(mid) = last_mid {
        return SendOutcome::Id(mid);
    }
    if ok {
        SendOutcome::True
    } else {
        SendOutcome::False
    }
}

pub fn edit_telegram_message<P: Poster>(
    message_id: i64,
    text: &str,
    keyboard: Option<&Vec<Vec<Map<String, Value>>>>,
    cfg: Option<&Value>,
    post: &P,
) -> bool {
    if message_id <= 0 {
        return false;
    }
    let cfg = resolve_cfg(cfg);
    let (token, chat_id) = telegram_creds(&cfg);
    if token.is_empty() || chat_id.is_empty() {
        return false;
    }
    let url = format!("https://api.telegram.org/bot{token}/editMessageText");
    let html_body = markdown_to_telegram_html(text);
    let mut payload = Map::new();
    payload.insert("chat_id".into(), Value::String(chat_id.clone()));
    payload.insert("message_id".into(), Value::from(message_id));
    let html_ok = !html_body.is_empty() && utf16_len(&html_body) <= 4096;
    let shown = if html_ok {
        html_body.clone()
    } else {
        super::common::trunc_utf16(text, 4096)
    };
    payload.insert("text".into(), Value::String(shown));
    payload.insert("disable_web_page_preview".into(), Value::Bool(true));
    if html_ok {
        payload.insert("parse_mode".into(), Value::String("HTML".into()));
    }
    if let Some(kb) = keyboard {
        payload.insert("reply_markup".into(), serde_json::json!({"inline_keyboard": kb}));
    }
    let headers = json_headers();
    match post.post(&url, &dumps_bytes(&Value::Object(payload.clone())), &headers, 5.0) {
        Ok(_) => true,
        Err(err) => {
            let err_l = err.combined().to_lowercase();
            if err_l.contains("message is not modified") {
                return true;
            }
            if err_l.contains("message to edit not found") || err_l.contains("message_id_invalid") {
                return false;
            }
            if payload.get("parse_mode").and_then(|v| v.as_str()) == Some("HTML") {
                let mut plain = Map::new();
                plain.insert("chat_id".into(), Value::String(chat_id));
                plain.insert("message_id".into(), Value::from(message_id));
                plain.insert("text".into(), Value::String(super::common::trunc_utf16(text, 4096)));
                plain.insert("disable_web_page_preview".into(), Value::Bool(true));
                if let Some(kb) = keyboard {
                    plain.insert("reply_markup".into(), serde_json::json!({"inline_keyboard": kb}));
                }
                match post.post(&url, &dumps_bytes(&Value::Object(plain)), &headers, 5.0) {
                    Ok(_) => true,
                    Err(exc2) => exc2.combined().to_lowercase().contains("message is not modified"),
                }
            } else {
                false
            }
        }
    }
}
