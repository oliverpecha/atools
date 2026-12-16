//! Integration hooks for modules owned by later waves (router, sessions, notify, watcher).
//!
//! Unset hooks behave like a failed Python import: callers take the exception fallback.

use std::path::PathBuf;
use std::sync::{Arc, Mutex};

use serde_json::Value;

pub type ValueFn = Arc<dyn Fn(&str) -> Option<Value> + Send + Sync>;
pub type ValueFn0 = Arc<dyn Fn() -> Option<Value> + Send + Sync>;
pub type ExitFn = Arc<dyn Fn(&str) -> Option<i64> + Send + Sync>;
pub type PathFn = Arc<dyn Fn(&str) -> Option<PathBuf> + Send + Sync>;
pub type BoolFn = Arc<dyn Fn(&str) -> bool + Send + Sync>;
pub type ThoughtFn = Arc<dyn Fn(&str, i64) -> i64 + Send + Sync>;

#[derive(Default)]
pub struct IntegrationHooks {
    pub load_session_metadata: Option<ValueFn>,
    pub get_session_turn_telemetry: Option<ValueFn>,
    pub get_session_meta: Option<ValueFn>,
    pub read_exit_code: Option<ExitFn>,
    pub match_goose_session: Option<ValueFn>,
    pub load_modes_config: Option<ValueFn0>,
    pub load_router_config: Option<ValueFn0>,
    pub load_session_audit: Option<ValueFn>,
    pub router_exit_path: Option<PathFn>,
    pub router_metadata_path: Option<PathFn>,
    pub router_log_path: Option<PathFn>,
    pub get_topic_record: Option<ValueFn>,
    pub forward_thinking_enabled: Option<BoolFn>,
    pub watch_emitted_thoughts: Option<ThoughtFn>,
    /// When false, max-turns cards omit the reasoning block (watcher/notify not wired).
    pub reasoning_hooks_ready: bool,
}

fn state() -> &'static Mutex<IntegrationHooks> {
    static HOOKS: Mutex<IntegrationHooks> = Mutex::new(IntegrationHooks {
        load_session_metadata: None,
        get_session_turn_telemetry: None,
        get_session_meta: None,
        read_exit_code: None,
        match_goose_session: None,
        load_modes_config: None,
        load_router_config: None,
        load_session_audit: None,
        router_exit_path: None,
        router_metadata_path: None,
        router_log_path: None,
        get_topic_record: None,
        forward_thinking_enabled: None,
        watch_emitted_thoughts: None,
        reasoning_hooks_ready: false,
    });
    &HOOKS
}

fn lock() -> std::sync::MutexGuard<'static, IntegrationHooks> {
    state().lock().unwrap_or_else(|e| e.into_inner())
}

pub fn update_hooks(f: impl FnOnce(&mut IntegrationHooks)) {
    f(&mut lock());
}

pub fn load_session_metadata(session: &str) -> Option<Value> {
    lock().load_session_metadata.as_ref().and_then(|f| f(session))
}

pub fn get_session_turn_telemetry(session: &str) -> Option<Value> {
    lock()
        .get_session_turn_telemetry
        .as_ref()
        .and_then(|f| f(session))
}

pub fn get_session_meta(id: &str) -> Option<Value> {
    lock().get_session_meta.as_ref().and_then(|f| f(id))
}

pub fn read_exit_code(session: &str) -> Option<i64> {
    lock().read_exit_code.as_ref().and_then(|f| f(session))
}

pub fn match_goose_session(session: &str) -> Option<Value> {
    lock().match_goose_session.as_ref().and_then(|f| f(session))
}

pub fn load_modes_config() -> Option<Value> {
    lock().load_modes_config.as_ref().and_then(|f| f())
}

pub fn load_router_config() -> Option<Value> {
    lock().load_router_config.as_ref().and_then(|f| f())
}

pub fn load_session_audit(key: &str) -> Option<Value> {
    lock().load_session_audit.as_ref().and_then(|f| f(key))
}

pub fn router_exit_path(session: &str) -> Option<PathBuf> {
    lock().router_exit_path.as_ref().and_then(|f| f(session))
}

pub fn router_metadata_path(session: &str) -> Option<PathBuf> {
    lock().router_metadata_path.as_ref().and_then(|f| f(session))
}

pub fn router_log_path(session: &str) -> Option<PathBuf> {
    lock().router_log_path.as_ref().and_then(|f| f(session))
}

pub fn topic_record_hook_set() -> bool {
    lock().get_topic_record.is_some()
}

pub fn get_topic_record(session: &str) -> Option<Value> {
    lock().get_topic_record.as_ref().and_then(|f| f(session))
}

pub fn reasoning_hooks_ready() -> bool {
    lock().reasoning_hooks_ready
}

pub fn forward_thinking_enabled(session: &str) -> bool {
    lock()
        .forward_thinking_enabled
        .as_ref()
        .map(|f| f(session))
        .unwrap_or(false)
}

/// How many of the 14 `IntegrationHooks` callbacks are installed.
pub fn wired_hook_count() -> usize {
    let h = lock();
    let flags = [
        h.load_session_metadata.is_some(),
        h.get_session_turn_telemetry.is_some(),
        h.get_session_meta.is_some(),
        h.read_exit_code.is_some(),
        h.match_goose_session.is_some(),
        h.load_modes_config.is_some(),
        h.load_router_config.is_some(),
        h.load_session_audit.is_some(),
        h.router_exit_path.is_some(),
        h.router_metadata_path.is_some(),
        h.router_log_path.is_some(),
        h.get_topic_record.is_some(),
        h.forward_thinking_enabled.is_some(),
        h.watch_emitted_thoughts.is_some(),
    ];
    flags.into_iter().filter(|set| *set).count()
}

pub fn watch_emitted_thoughts(session: &str, user_turns: i64) -> i64 {
    lock()
        .watch_emitted_thoughts
        .as_ref()
        .map(|f| f(session, user_turns))
        .unwrap_or(0)
}
