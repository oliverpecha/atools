//! Topic-registry and forward-thinking helpers with the default meta directory.

use std::path::{Path, PathBuf};

use serde_json::{Map, Value};

use crate::jsonutil::{json_f64, py_int, py_str};
use crate::state::{self, session_meta_dir};
use crate::transports::telegram as tg;

pub const AUTOCLOSE_PENDING_STATES: &[&str] = &["killed", "letting_go"];

pub fn session_meta() -> PathBuf {
    session_meta_dir()
}

pub fn stamp_path(session: &str) -> PathBuf {
    state::stamp_path(session, Some(&session_meta()))
}

pub fn turn_stamp_path(session: &str) -> PathBuf {
    state::turn_stamp_path(session, Some(&session_meta()))
}

pub fn origin_path(session: &str) -> PathBuf {
    state::origin_path(session, Some(&session_meta()))
}

pub fn killed_path(session: &str) -> PathBuf {
    state::killed_path(session, Some(&session_meta()))
}

pub fn user_stamp_path(session: &str) -> PathBuf {
    state::user_stamp_path(session, Some(&session_meta()))
}

pub fn topic_file(session: &str) -> PathBuf {
    tg::topic_path(session, &session_meta())
}

pub fn topics_registry_file() -> PathBuf {
    tg::topics_registry_path(&session_meta())
}

pub fn outbox_file(session: &str) -> PathBuf {
    state::outbox_path(session, Some(&session_meta()))
}

pub fn user_turn_claim_file(session: &str, text: &str) -> PathBuf {
    state::user_turn_claim_path(session, text, Some(&session_meta()))
}

pub fn set_session_origin(session: &str, origin: &str) {
    state::set_session_origin(session, origin, Some(&session_meta()));
}

pub fn get_session_origin(session: &str) -> String {
    state::get_session_origin(session, Some(&session_meta()))
}

pub fn is_session_killed(session: &str) -> bool {
    state::is_session_killed(session, Some(&session_meta()))
}

pub fn mark_session_killed(session: &str) {
    state::mark_session_killed(session, Some(&session_meta()));
}

pub fn clear_session_killed(session: &str) {
    state::clear_session_killed(session, Some(&session_meta()));
}

pub fn session_last_activity_ts(session: &str, include_transcript: bool) -> f64 {
    state::session_last_activity_ts(session, Some(&session_meta()), None, include_transcript)
}

pub fn load_topics_registry() -> Map<String, Value> {
    tg::load_topics_registry(&session_meta())
}

pub fn save_topics_registry(data: &Map<String, Value>) {
    tg::save_topics_registry(data, &session_meta());
}

pub fn get_topic_record(session: &str) -> Option<Map<String, Value>> {
    tg::get_topic_record(session, &session_meta())
}

pub fn upsert_topic_record(session: &str, fields: &Map<String, Value>) -> Map<String, Value> {
    tg::upsert_topic_record(session, fields, &session_meta())
}

pub fn upsert_pairs(session: &str, pairs: &[(&str, Value)]) -> Map<String, Value> {
    let mut fields = Map::new();
    for (key, value) in pairs {
        fields.insert((*key).to_string(), value.clone());
    }
    upsert_topic_record(session, &fields)
}

pub fn now() -> f64 {
    crate::jsonutil::now_epoch()
}

pub fn now_val() -> Value {
    json_f64(now())
}

pub fn topic_ttl_seconds(cfg: Option<&Value>) -> f64 {
    tg::topic_ttl_seconds(cfg)
}

pub fn clamp_stale_topic_timestamps(session: &str, rec: Option<Map<String, Value>>) -> Map<String, Value> {
    tg::clamp_stale_topic_timestamps(session, rec, &session_meta())
}

pub fn dedicated_topic_id(session: &str) -> Option<i64> {
    tg::dedicated_topic_id(session, &session_meta())
}

pub fn is_dedicated_topic(session: &str, thread_id: Option<&Value>) -> bool {
    tg::is_dedicated_topic(session, thread_id, &session_meta())
}

pub fn aliases_for_thread(thread_id: i64) -> Vec<String> {
    tg::aliases_for_thread(thread_id, &session_meta())
}

pub fn sync_tg_topic_file(session: &str, thread_id: i64) {
    tg::sync_tg_topic_file(session, thread_id, &session_meta());
}

pub fn ensure_topic_registry(session: &str, thread_id: i64, extra: &Map<String, Value>) {
    tg::ensure_topic_registry(session, thread_id, extra, &session_meta());
}

fn parse_bool_env(name: &str) -> Option<bool> {
    let raw = std::env::var(name).ok()?;
    let low = raw.trim().to_ascii_lowercase();
    if low.is_empty() {
        return None;
    }
    match low.as_str() {
        "1" | "true" | "yes" | "on" => Some(true),
        "0" | "false" | "no" | "off" => Some(false),
        _ => None,
    }
}

pub fn global_forward_thinking_enabled(cfg: Option<&Value>) -> bool {
    if let Some(v) = parse_bool_env("ATOOLS_FLEET_FORWARD_THINKING") {
        return v;
    }
    let stored = tg::get_fleet_setting("forward_thinking", Value::Null, &session_meta());
    if let Some(b) = stored.as_bool() {
        return b;
    }
    let effective = cfg.cloned().unwrap_or_else(super::config::load_notify_cfg);
    if let Some(tg) = effective.get("telegram").and_then(|v| v.as_object()) {
        if let Some(b) = tg.get("forward_thinking").and_then(|v| v.as_bool()) {
            return b;
        }
    }
    true
}

pub fn set_global_forward_thinking(enabled: bool) -> bool {
    tg::set_fleet_setting("forward_thinking", Value::Bool(enabled), &session_meta());
    enabled
}

pub fn topic_forward_thinking_override(session: &str) -> Option<bool> {
    tg::get_topic_forward_thinking(session, &session_meta())
}

pub fn set_topic_forward_thinking(session: &str, value: Option<bool>) -> Option<bool> {
    tg::set_topic_forward_thinking(session, value, &session_meta())
}

pub fn forward_thinking_enabled(session: &str, cfg: Option<&Value>) -> bool {
    if !session.is_empty() {
        if let Some(v) = topic_forward_thinking_override(session) {
            return v;
        }
    }
    global_forward_thinking_enabled(cfg)
}

pub fn remember_user_prompt(session: &str, text: &str) -> bool {
    state::remember_user_prompt(session, text, Some(&session_meta()))
}

pub fn launch_prompt_already_mirrored(session: &str) -> bool {
    state::launch_prompt_already_mirrored(session, Some(&session_meta()))
}

pub fn claim_user_prompt(session: &str, text: &str) -> bool {
    state::claim_user_prompt(session, text, Some(&session_meta()))
}

pub fn release_user_prompt(session: &str, text: &str) {
    state::release_user_prompt(session, text, Some(&session_meta()));
}

pub fn user_prompt_recorded(session: &str, text: &str) -> bool {
    state::user_prompt_recorded(session, text, Some(&session_meta()))
}

pub fn prompts_match(a: &str, b: &str) -> bool {
    state::prompts_match(a, b)
}

pub fn turn_already_notified(session: &str, telemetry: &Value) -> bool {
    state::turn_already_notified(session, telemetry, Some(&session_meta()))
}

pub fn outbox_has(session: &str, event_id: &str) -> bool {
    state::outbox_has(session, event_id, Some(&session_meta()))
}

pub fn outbox_record(session: &str, event_id: &str) {
    state::outbox_record(session, event_id, Some(&session_meta()));
}

pub fn file_mtime(path: &Path) -> f64 {
    state::file_mtime(path)
}

pub fn thread_id_of(rec: &Map<String, Value>) -> i64 {
    rec.get("thread_id").and_then(py_int).unwrap_or(0)
}

pub fn rec_session<'a>(name: &'a str, rec: &'a Map<String, Value>) -> &'a str {
    rec.get("session").and_then(|v| v.as_str()).unwrap_or(name)
}

pub fn py_text(v: &Value) -> String {
    py_str(v)
}

pub fn meta_dir_alias() -> PathBuf {
    session_meta_dir()
}
