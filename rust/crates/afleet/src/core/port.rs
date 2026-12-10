//! Overridable notify/router surface used by the reconciler.
//! Wave 4B/4C replace [`NullPort`] with the live Telegram and process adapters.

use std::path::PathBuf;
use std::sync::{Arc, Mutex, OnceLock};

use serde_json::{Map, Value};

use crate::jsonutil::{py_int, read_json_value};
use crate::state::{self, session_meta_dir};
use crate::timeouts::load_fleet_timeouts;

fn ports() -> &'static Mutex<Arc<dyn ReconcilePort>> {
    static PORT: OnceLock<Mutex<Arc<dyn ReconcilePort>>> = OnceLock::new();
    PORT.get_or_init(|| Mutex::new(Arc::new(NullPort)))
}

pub fn set_reconcile_port(port: Arc<dyn ReconcilePort>) {
    *ports().lock().unwrap_or_else(|e| e.into_inner()) = port;
}

pub fn current_port() -> Arc<dyn ReconcilePort> {
    ports().lock().unwrap_or_else(|e| e.into_inner()).clone()
}

pub struct NullPort;

pub trait ReconcilePort: Send + Sync {
    fn purge_deep_level_topics(&self) -> Vec<String> {
        Vec::new()
    }
    fn get_running_sessions(&self) -> Vec<Value> {
        Vec::new()
    }
    fn telegram_transmit_allowed(&self, _session: &str) -> bool {
        true
    }
    fn session_meta_dir(&self) -> PathBuf {
        session_meta_dir()
    }
    fn topic_path(&self, session: &str) -> PathBuf {
        self.session_meta_dir().join(format!("{session}.tg_topic"))
    }
    fn bind_resumed_topic(&self, _session: &str, _resumed_from: &str) -> Option<i64> {
        None
    }
    fn get_topic_record(&self, session: &str) -> Option<Value> {
        let reg = self.load_topics_registry();
        reg.get("topics")
            .and_then(|v| v.as_object())
            .and_then(|t| t.get(session))
            .filter(|v| v.is_object())
            .cloned()
    }
    fn dedicated_topic_id(&self, session: &str) -> Option<i64> {
        if session.is_empty() {
            return None;
        }
        let path = self.topic_path(session);
        if path.is_file() {
            if let Ok(text) = std::fs::read_to_string(&path) {
                if let Ok(val) = text.trim().parse::<i64>() {
                    if val > 0 {
                        return Some(val);
                    }
                }
            }
        }
        let rec = self.get_topic_record(session)?;
        let obj = rec.as_object()?;
        if obj.get("state").and_then(|v| v.as_str()) == Some("purged") {
            return None;
        }
        let val = obj.get("thread_id").and_then(py_int).unwrap_or(0);
        if val > 0 {
            Some(val)
        } else {
            None
        }
    }
    fn get_telemetry(&self, session: &str) -> Value {
        crate::hooks::get_session_turn_telemetry(session).unwrap_or(Value::Null)
    }
    fn upsert_topic_record(&self, _session: &str, _fields: &Map<String, Value>) {}
    fn load_topics_registry(&self) -> Map<String, Value> {
        let path = self.session_meta_dir().join("arouter-fleet.topics.json");
        match read_json_value(&path) {
            Some(Value::Object(mut data)) => {
                if !data.get("topics").is_some_and(|v| v.is_object()) {
                    data.insert("topics".to_string(), Value::Object(Map::new()));
                }
                data
            }
            _ => {
                let mut data = Map::new();
                data.insert("topics".to_string(), Value::Object(Map::new()));
                data
            }
        }
    }
    fn list_active_tmux_sessions(&self) -> Vec<String> {
        Vec::new()
    }
    fn clamp_stale_topic_timestamps(&self, _session: &str, rec: Value) -> Value {
        rec
    }
    fn read_exit_code(&self, session: &str) -> Option<i64> {
        crate::hooks::read_exit_code(session)
    }
    fn notify_session_finished(&self, _session: &str, _exit_code: Option<i64>) {}
    fn session_last_activity_ts(&self, session: &str, include_transcript: bool) -> f64 {
        state::session_last_activity_ts(session, Some(&self.session_meta_dir()), None, include_transcript)
    }
    fn topic_ttl_seconds(&self) -> f64 {
        let hours = load_fleet_timeouts(None, false)
            .map(|t| t.topic_ttl_hours)
            .unwrap_or(0.0);
        if hours <= 0.0 {
            0.0
        } else {
            hours * 3600.0
        }
    }
    fn delete_forum_topic(&self, _session: &str) -> bool {
        false
    }
    fn notify_topic_purged(&self, _session: &str, _sha: &str, _inactive_seconds: f64) {}
    fn resolve_session_by_topic(&self, _thread_id: i64) -> Option<String> {
        None
    }
    fn append_topic_ledger(&self, _kind: &str, _chat_id: &str, _thread_id: i64, _session: &str, _title: &str) {}
    fn topic_file_exists(&self, session: &str) -> bool {
        self.topic_path(session).is_file()
    }
    fn meta_dir_is_dir(&self) -> bool {
        self.session_meta_dir().is_dir()
    }
    fn topic_files(&self) -> Vec<(String, PathBuf)> {
        let dir = self.session_meta_dir();
        let Ok(rd) = std::fs::read_dir(&dir) else {
            return Vec::new();
        };
        let mut out = Vec::new();
        for ent in rd.flatten() {
            let name = ent.file_name();
            let Some(name) = name.to_str() else { continue };
            if let Some(stem) = name.strip_suffix(".tg_topic") {
                out.push((stem.to_string(), ent.path()));
            }
        }
        out
    }
}

impl ReconcilePort for NullPort {}
