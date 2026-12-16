//! Default-poster wrappers around the Telegram transport.

use std::collections::HashMap;
use std::path::Path;

use serde_json::{Map, Value};

use crate::notifiers::{send_bark as bark_send, send_push as push_send, NotifierError};
use crate::transports::telegram::{self as tg, SendOutcome};

use super::config::{self, load_notify_cfg, post};
use super::fields::session_meta;

fn push_post(url: &str, body: &[u8], headers: &HashMap<String, String>) -> Result<(), NotifierError> {
    post(url, body, headers, 8.0).map(|_| ()).map_err(|err| NotifierError::Contract(err.to_string()))
}

pub fn send_push(title: &str, message: &str, extra: Option<&Map<String, Value>>) -> bool {
    push_send(title, message, extra, load_notify_cfg, push_post)
}

pub fn send_bark(title: &str, message: &str, extra: Option<&Map<String, Value>>) -> bool {
    bark_send(title, message, extra, load_notify_cfg, push_post)
}

pub fn send_telegram(session: &str, sha: &str, text: &str, extra: Option<&Map<String, Value>>) -> SendOutcome {
    tg::send_telegram(session, sha, text, extra, &post)
}

pub fn outcome_id(outcome: &SendOutcome) -> Option<i64> {
    match outcome {
        SendOutcome::Id(n) if *n > 0 => Some(*n),
        _ => None,
    }
}

pub fn edit_telegram_reply_markup(message_id: i64, keyboard: Option<&Vec<Vec<Map<String, Value>>>>) -> bool {
    tg::edit_telegram_reply_markup(message_id, keyboard, None, &post)
}

pub fn edit_telegram_message(message_id: i64, text: &str, keyboard: Option<&Vec<Vec<Map<String, Value>>>>) -> bool {
    tg::edit_telegram_message(message_id, text, keyboard, None, &post)
}

pub fn delete_telegram_message(message_id: i64, cfg: Option<&Value>) -> bool {
    tg::delete_telegram_message(message_id, cfg, &post)
}

pub fn delete_telegram_messages(message_ids: &[i64], cfg: Option<&Value>) -> i64 {
    tg::delete_telegram_messages(message_ids, cfg, &post)
}

pub fn send_chat_action(session: &str, action: &str, cfg: Option<&Value>) -> bool {
    tg::send_chat_action(session, action, cfg, &post)
}

pub fn react_to_message(message_id: i64, emoji: &str, cfg: Option<&Value>) -> bool {
    tg::react_to_message(message_id, emoji, cfg, &post)
}

pub fn pin_telegram_message(message_id: i64, cfg: Option<&Value>) -> bool {
    tg::pin_telegram_message(message_id, cfg, &post)
}

pub fn acknowledge_incoming_message(message_id: i64, emoji: &str) -> bool {
    tg::acknowledge_incoming_message(message_id, emoji, &post)
}

pub fn get_or_create_forum_topic(session: &str, icon: &str, suffix: &str) -> Option<i64> {
    tg::get_or_create_forum_topic(session, None, icon, suffix, &post)
}

pub fn update_forum_topic_status(session: &str, icon: &str, suffix: &str, cfg: Option<&Value>) -> bool {
    tg::update_forum_topic_status(session, icon, suffix, cfg, &post)
}

pub fn reopen_forum_topic(session: &str, icon: &str, suffix: &str, cfg: Option<&Value>) -> bool {
    tg::reopen_forum_topic(session, icon, suffix, cfg, &post)
}

pub fn delete_forum_topic(session: &str, cfg: Option<&Value>) -> bool {
    tg::delete_forum_topic(session, cfg, &post)
}

pub fn purge_deep_level_topics(cfg: Option<&Value>) -> Vec<String> {
    tg::purge_deep_level_topics(cfg, &post)
}

pub fn set_topic_keep(session: &str, keep: Option<bool>, cfg: Option<&Value>) -> bool {
    if super::fields::get_topic_record(session).and_then(|r| r.get("state").and_then(|v| v.as_str()).map(|s| s == "letting_go")).unwrap_or(false)
    {
        super::autoclose::cancel_let_go_autoclose(session);
    }
    tg::set_topic_keep(session, keep, cfg, &post)
}

pub fn bind_resumed_topic(new_session: &str, resumed_from: &str, cfg: Option<&Value>) -> Option<i64> {
    tg::bind_resumed_topic(new_session, resumed_from, cfg, &post)
}

pub fn resolve_session_by_topic(thread_id: i64) -> Option<String> {
    tg::resolve_session_by_topic(thread_id)
}

pub fn close_forum_topic(session: &str, icon: &str, cfg: Option<&Value>) -> bool {
    tg::close_forum_topic(session, icon, cfg)
}

pub fn delete_all_forum_topics(include_kept: bool, pace_seconds: f64) -> Vec<i64> {
    tg::delete_all_forum_topics(include_kept, pace_seconds, None, &post, &tg::thread_sleep)
}

pub fn purge_unclosed_ledger_topics(keep: &[String], pace_seconds: f64) -> Vec<i64> {
    tg::purge_unclosed_ledger_topics(keep, pace_seconds, None, &post, &tg::thread_sleep)
}

pub fn clear_forum_topic_messages(session: &str, extra_ids: &[i64]) -> i64 {
    tg::clear_forum_topic_messages(session, extra_ids, None, &post)
}

pub fn send_telegram_document(session: &str, path: &Path, caption: &str, extra: Option<&Map<String, Value>>) -> bool {
    tg::send_telegram_document(session, path, caption, extra, &post)
}

pub fn send_telegram_documents(session: &str, sha: &str, paths: &[std::path::PathBuf], extra: Option<&Map<String, Value>>) -> i64 {
    tg::send_telegram_documents(session, sha, paths, extra, &post)
}

pub fn mirror_user_turn_if_needed(
    session: &str,
    user_text: &str,
    sha: &str,
    skip_text: Option<&str>,
    set_status: bool,
    source: &str,
    launch: bool,
) -> bool {
    tg::mirror_user_turn_if_needed(session, user_text, sha, skip_text, set_status, source, launch, &post)
}

pub fn notify_turn_ready(session: &str, telemetry: &Map<String, Value>) -> bool {
    tg::notify_turn_ready(session, telemetry, &post)
}

pub fn finalize_ephemeral_messages(now: Option<f64>) -> Vec<i64> {
    let edit = |id: i64, text: &str, kb: Option<&Value>| -> bool {
        let rows = kb.and_then(|v| v.as_array()).map(|rows| {
            rows.iter()
                .filter_map(|row| row.as_array())
                .map(|row| row.iter().filter_map(|b| b.as_object().cloned()).collect())
                .collect::<Vec<Vec<Map<String, Value>>>>()
        });
        edit_telegram_message(id, text, rows.as_ref())
    };
    tg::finalize_ephemeral_messages(now, &session_meta(), &|id, emoji| react_to_message(id, emoji, None), &|id| delete_telegram_message(id, None), Some(&edit))
}

pub fn schedule_telegram_message_delete(message_id: i64, delay_s: f64, kind: &str, now: Option<f64>) {
    tg::schedule_telegram_message_delete(message_id, delay_s, kind, now, &session_meta());
}

pub fn schedule_telegram_reaction(message_id: i64, emoji: &str, delay_s: Option<f64>, now: Option<f64>) {
    tg::schedule_telegram_reaction(message_id, emoji, delay_s, now, &session_meta());
}

pub fn note_sessions_panel(message_id: i64, ttl_s: Option<f64>, now: Option<f64>) {
    tg::note_sessions_panel(message_id, ttl_s, now, &session_meta());
}

pub fn retire_sessions_panels(delay_s: Option<f64>, now: Option<f64>) {
    tg::retire_sessions_panels(delay_s, now, &session_meta());
}

pub fn is_sessions_panel_message(message_id: i64) -> bool {
    tg::is_sessions_panel_message(message_id, &session_meta())
}

pub fn register_ephemeral_bar(
    message_id: i64,
    base_text: &str,
    total_s: f64,
    keyboard: Option<&Value>,
    kind: &str,
    now: Option<f64>,
    live_session: &str,
) {
    tg::register_ephemeral_bar(message_id, base_text, total_s, keyboard, kind, now, live_session, &session_meta());
}

#[allow(clippy::too_many_arguments)]
pub fn register_ephemeral_timeout(
    message_id: i64,
    base_text: &str,
    total_s: f64,
    keyboard: Option<&Value>,
    kind: &str,
    now: Option<f64>,
    live_session: &str,
    on_timeout_callback: &str,
) {
    tg::register_ephemeral_timeout(
        message_id,
        base_text,
        total_s,
        keyboard,
        kind,
        now,
        live_session,
        on_timeout_callback,
        &session_meta(),
    );
}

pub fn load_ephemeral_messages() -> Vec<Map<String, Value>> {
    tg::load_ephemeral_messages(&session_meta())
}

pub fn configured_chat_id() -> Option<String> {
    tg::configured_chat_id()
}

pub fn telegram_message_id(raw: &[u8]) -> Option<i64> {
    tg::telegram_message_id(raw)
}

pub fn is_pytest_running() -> bool {
    tg::default_is_pytest()
}

pub fn cross_check_ledger_sessions(chat_id: Option<&str>) -> Vec<Map<String, Value>> {
    tg::cross_check_ledger_sessions(chat_id)
}

pub fn load_unclosed_ledger_topics(chat_id: Option<&str>) -> std::collections::BTreeMap<i64, Map<String, Value>> {
    tg::load_unclosed_ledger_topics(chat_id)
}

pub fn append_topic_ledger(kind: &str, chat_id: &str, thread_id: i64, session: &str, title: &str) {
    tg::append_topic_ledger(kind, chat_id, thread_id, session, title, None);
}

pub fn collect_turn_attachments(session: &str, text: &str) -> Vec<std::path::PathBuf> {
    tg::collect_turn_attachments(session, text)
}

pub fn topic_tab_icon_suffix(rec: Option<&Map<String, Value>>, keep: Option<bool>) -> (String, String) {
    tg::topic_tab_icon_suffix(rec, keep)
}

pub fn exit_code_int(rec: &Map<String, Value>) -> Option<i64> {
    let raw = rec.get("exit_code")?;
    if raw.is_null() || raw.as_str().is_some_and(|s| s.is_empty()) {
        return None;
    }
    crate::jsonutil::py_int(raw)
}

pub fn load_notify_cfg_value() -> Value {
    config::load_notify_cfg()
}
