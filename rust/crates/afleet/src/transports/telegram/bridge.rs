//! Overridable command and router hooks. Unset hooks follow the Python import fallback.

use std::path::PathBuf;
use std::sync::{Arc, Mutex};

use serde_json::Value;

type CallbackFn = Arc<dyn Fn(&str, Option<i64>, Option<i64>) -> String + Send + Sync>;
type SlashFn = Arc<dyn Fn(&str, &str, Option<i64>, Option<i64>) -> String + Send + Sync>;
type SwipeFn = Arc<dyn Fn(&str, &str, &str, Option<i64>) -> String + Send + Sync>;
type BoolFn = Arc<dyn Fn() -> bool + Send + Sync>;
type PromptFn = Arc<dyn Fn(&str, Option<i64>) -> String + Send + Sync>;
type HeaderFn = Arc<dyn Fn(&str) -> (Option<String>, Option<String>) + Send + Sync>;
type SyncFn = Arc<dyn Fn() -> bool + Send + Sync>;
type TelemetryFn = Arc<dyn Fn(&str) -> Value + Send + Sync>;
type LogFn = Arc<dyn Fn(&str) + Send + Sync>;
type ScreenFn = Arc<dyn Fn(&str) -> String + Send + Sync>;
type CancelFn = Arc<dyn Fn(&str) + Send + Sync>;
type TmuxFn = Arc<dyn Fn() -> Vec<String> + Send + Sync>;
type TierFn = Arc<dyn Fn() -> Value + Send + Sync>;
type CanonFn = Arc<dyn Fn(&str) -> Vec<PathBuf> + Send + Sync>;

#[derive(Default)]
pub struct Bridge {
    pub handle_callback: Option<CallbackFn>,
    pub handle_slash: Option<SlashFn>,
    pub handle_swipe_reply: Option<SwipeFn>,
    pub has_pending_general_launch: Option<BoolFn>,
    pub handle_pending_general_prompt: Option<PromptFn>,
    pub parse_session_sha_header: Option<HeaderFn>,
    pub sync_bot_commands: Option<SyncFn>,
    pub get_telemetry: Option<TelemetryFn>,
    pub fleet_log: Option<LogFn>,
    pub format_live_screen_body: Option<ScreenFn>,
    pub cancel_let_go: Option<CancelFn>,
    pub list_active_tmux: Option<TmuxFn>,
    pub load_tier_config: Option<TierFn>,
    pub find_canonical_dirs: Option<CanonFn>,
}

fn state() -> &'static Mutex<Bridge> {
    static BRIDGE: Mutex<Bridge> = Mutex::new(Bridge {
        handle_callback: None,
        handle_slash: None,
        handle_swipe_reply: None,
        has_pending_general_launch: None,
        handle_pending_general_prompt: None,
        parse_session_sha_header: None,
        sync_bot_commands: None,
        get_telemetry: None,
        fleet_log: None,
        format_live_screen_body: None,
        cancel_let_go: None,
        list_active_tmux: None,
        load_tier_config: None,
        find_canonical_dirs: None,
    });
    &BRIDGE
}

fn lock() -> std::sync::MutexGuard<'static, Bridge> {
    state().lock().unwrap_or_else(|e| e.into_inner())
}

pub fn update_bridge(f: impl FnOnce(&mut Bridge)) {
    f(&mut lock());
}

pub fn handle_callback(data: &str, message_id: Option<i64>, thread_id: Option<i64>) -> String {
    let guard = lock();
    match &guard.handle_callback {
        Some(f) => f(data, message_id, thread_id),
        None => "unhandled".to_string(),
    }
}

pub fn handle_slash(command: &str, args: &str, message_id: Option<i64>, thread_id: Option<i64>) -> String {
    let guard = lock();
    match &guard.handle_slash {
        Some(f) => f(command, args, message_id, thread_id),
        None => "unhandled".to_string(),
    }
}

pub fn handle_swipe_reply(session: &str, sha: &str, text: &str, message_id: Option<i64>) -> String {
    let guard = lock();
    match &guard.handle_swipe_reply {
        Some(f) => f(session, sha, text, message_id),
        None => "unhandled".to_string(),
    }
}

pub fn has_pending_general_launch() -> bool {
    lock().has_pending_general_launch.as_ref().map(|f| f()).unwrap_or(false)
}

pub fn handle_pending_general_prompt(text: &str, message_id: Option<i64>) -> String {
    let guard = lock();
    match &guard.handle_pending_general_prompt {
        Some(f) => f(text, message_id),
        None => "unhandled".to_string(),
    }
}

pub fn parse_session_sha_header(text: &str) -> (Option<String>, Option<String>) {
    let guard = lock();
    match &guard.parse_session_sha_header {
        Some(f) => f(text),
        None => (None, None),
    }
}

pub fn sync_bot_commands() -> bool {
    lock().sync_bot_commands.as_ref().map(|f| f()).unwrap_or(false)
}

pub fn telemetry_for(session: &str) -> Value {
    if let Some(f) = lock().get_telemetry.clone() {
        return f(session);
    }
    crate::hooks::get_session_turn_telemetry(session).unwrap_or_else(|| serde_json::json!({}))
}

pub fn fleet_log_hook(msg: &str) {
    if let Some(f) = lock().fleet_log.clone() {
        f(msg);
        return;
    }
    super::config::fleet_log(msg);
}

pub fn format_live_screen_body(session: &str) -> Option<String> {
    lock().format_live_screen_body.as_ref().map(|f| f(session))
}

pub fn cancel_let_go(session: &str) {
    if let Some(f) = lock().cancel_let_go.clone() {
        f(session);
    }
}

pub fn list_active_tmux() -> Vec<String> {
    lock().list_active_tmux.as_ref().map(|f| f()).unwrap_or_default()
}

pub fn load_tier_config() -> Value {
    lock()
        .load_tier_config
        .as_ref()
        .map(|f| f())
        .unwrap_or(Value::Null)
}

pub fn find_canonical_dirs(session: &str) -> Vec<PathBuf> {
    lock()
        .find_canonical_dirs
        .as_ref()
        .map(|f| f(session))
        .unwrap_or_default()
}
