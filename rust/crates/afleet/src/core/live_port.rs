//! Live reconcile port backed by the notify facade.

use std::path::PathBuf;

use serde_json::{Map, Value};

use crate::core::port::ReconcilePort;
use crate::hooks;
use crate::jsonutil::py_int;
use crate::notify::{self, session_meta};
use crate::state;

pub struct LivePort;

impl ReconcilePort for LivePort {
    fn purge_deep_level_topics(&self) -> Vec<String> {
        notify::purge_deep_level_topics(None)
    }
    fn get_running_sessions(&self) -> Vec<Value> {
        crate::core::proc::get_running_sessions()
    }
    fn telegram_transmit_allowed(&self, session: &str) -> bool {
        notify::telegram_transmit_allowed(session)
    }
    fn session_meta_dir(&self) -> PathBuf {
        session_meta()
    }
    fn topic_path(&self, session: &str) -> PathBuf {
        notify::topic_file(session)
    }
    fn bind_resumed_topic(&self, session: &str, resumed_from: &str) -> Option<i64> {
        notify::bind_resumed_topic(session, resumed_from, None)
    }
    fn get_topic_record(&self, session: &str) -> Option<Value> {
        notify::get_topic_record(session).map(Value::Object)
    }
    fn dedicated_topic_id(&self, session: &str) -> Option<i64> {
        notify::dedicated_topic_id(session)
    }
    fn get_telemetry(&self, session: &str) -> Value {
        hooks::get_session_turn_telemetry(session).unwrap_or(Value::Null)
    }
    fn upsert_topic_record(&self, session: &str, fields: &Map<String, Value>) {
        let _ = notify::upsert_topic_record(session, fields);
    }
    fn load_topics_registry(&self) -> Map<String, Value> {
        notify::load_topics_registry()
    }
    fn list_active_tmux_sessions(&self) -> Vec<String> {
        crate::core::proc::list_active_names()
    }
    fn clamp_stale_topic_timestamps(&self, session: &str, rec: Value) -> Value {
        let map = rec.as_object().cloned();
        Value::Object(notify::clamp_stale_topic_timestamps(session, map))
    }
    fn read_exit_code(&self, session: &str) -> Option<i64> {
        hooks::read_exit_code(session)
    }
    fn notify_session_finished(&self, session: &str, exit_code: Option<i64>) {
        let _ = notify::notify_session_finished(session, exit_code);
    }
    fn session_last_activity_ts(&self, session: &str, include_transcript: bool) -> f64 {
        state::session_last_activity_ts(session, Some(&session_meta()), None, include_transcript)
    }
    fn topic_ttl_seconds(&self) -> f64 {
        notify::topic_ttl_seconds(None)
    }
    fn delete_forum_topic(&self, session: &str) -> bool {
        notify::delete_forum_topic(session, None)
    }
    fn notify_topic_purged(&self, session: &str, sha: &str, inactive_seconds: f64) {
        let _ = notify::notify_topic_purged(session, sha, inactive_seconds);
    }
    fn resolve_session_by_topic(&self, thread_id: i64) -> Option<String> {
        notify::resolve_session_by_topic(thread_id)
    }
    fn append_topic_ledger(&self, kind: &str, chat_id: &str, thread_id: i64, session: &str, title: &str) {
        notify::append_topic_ledger(kind, chat_id, thread_id, session, title);
    }
    fn topic_file_exists(&self, session: &str) -> bool {
        self.topic_path(session).is_file()
    }
}

pub fn thread_of(rec: &Map<String, Value>) -> i64 {
    rec.get("thread_id").and_then(py_int).unwrap_or(0)
}
