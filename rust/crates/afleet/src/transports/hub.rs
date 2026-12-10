//! Active transport list and outbound broadcast. Telegram is registered by Wave 4B.

use std::sync::{Arc, Mutex, OnceLock};

use serde_json::{Map, Value};

use super::base::Transport;

type Factory = Arc<dyn Fn() -> Arc<dyn Transport> + Send + Sync>;

struct Hub {
    active: Option<Vec<Arc<dyn Transport>>>,
    telegram_factory: Option<Factory>,
    /// Set when a caller picks a factory, including an explicit `None`.
    factory_set: bool,
}

fn hub() -> &'static Mutex<Hub> {
    static HUB: OnceLock<Mutex<Hub>> = OnceLock::new();
    HUB.get_or_init(|| {
        Mutex::new(Hub {
            active: None,
            telegram_factory: None,
            factory_set: false,
        })
    })
}

fn lock() -> std::sync::MutexGuard<'static, Hub> {
    hub().lock().unwrap_or_else(|e| e.into_inner())
}

/// Wave 4B installs the concrete `TelegramTransport` constructor here.
pub fn set_telegram_transport_factory(factory: Option<Factory>) {
    let mut guard = lock();
    guard.telegram_factory = factory;
    guard.factory_set = true;
}

pub fn default_transports() -> Vec<Arc<dyn Transport>> {
    if !lock().factory_set {
        super::telegram::install_default_factory();
    }
    let guard = lock();
    match &guard.telegram_factory {
        Some(f) => vec![f()],
        None => Vec::new(),
    }
}

pub fn get_active_transports() -> Vec<Arc<dyn Transport>> {
    let guard = lock();
    if let Some(list) = &guard.active {
        return list.clone();
    }
    drop(guard);
    default_transports()
}

pub fn set_active_transports(transports: Option<Vec<Arc<dyn Transport>>>) {
    lock().active = transports;
}

pub fn broadcast_message(
    session: &str,
    sha: &str,
    text: &str,
    extra: Option<&Map<String, Value>>,
) -> bool {
    let mut ok = false;
    for t in get_active_transports() {
        if t.send_message(session, sha, text, extra) {
            ok = true;
        }
    }
    ok
}

pub fn broadcast_turn_ready(session: &str, telemetry: &Map<String, Value>) -> bool {
    let mut ok = false;
    for t in get_active_transports() {
        if t.notify_turn_ready(session, telemetry) {
            ok = true;
        }
    }
    ok
}

pub fn broadcast_mirror_user_turn(
    session: &str,
    user_text: &str,
    sha: &str,
    skip_text: Option<&str>,
) -> bool {
    let mut ok = false;
    for t in get_active_transports() {
        if t.mirror_user_turn(session, user_text, sha, skip_text) {
            ok = true;
        }
    }
    ok
}

pub fn broadcast_status(session: &str, icon: &str, suffix: &str) -> bool {
    let mut ok = false;
    for t in get_active_transports() {
        if t.update_status(session, icon, suffix) {
            ok = true;
        }
    }
    ok
}

pub fn broadcast_typing(session: &str) {
    for t in get_active_transports() {
        t.send_typing(session);
    }
}
