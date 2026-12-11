//! Lifecycle hook dispatcher. Emissions are no-ops until a listener is registered.

use std::collections::HashMap;
use std::env;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::{Arc, Mutex, OnceLock};

use serde_json::{json, Value};

use crate::io_util::writeln_stderr;

pub type HookFn = Arc<dyn Fn(&Value) + Send + Sync>;

fn hooks() -> &'static Mutex<HashMap<String, Vec<HookFn>>> {
    static HOOKS: OnceLock<Mutex<HashMap<String, Vec<HookFn>>>> = OnceLock::new();
    HOOKS.get_or_init(|| {
        let mut map = HashMap::new();
        for name in ["session_started", "session_finished", "user_turn", "empty_turn_exhausted"] {
            map.insert(name.to_string(), Vec::new());
        }
        Mutex::new(map)
    })
}

pub fn clear_hooks(event: Option<&str>) {
    let mut guard = hooks().lock().unwrap_or_else(|e| e.into_inner());
    match event {
        None => {
            for list in guard.values_mut() {
                list.clear();
            }
        }
        Some(name) => {
            if let Some(list) = guard.get_mut(name) {
                list.clear();
            }
        }
    }
}

pub fn register_hook<F>(event: &str, func: F)
where
    F: Fn(&Value) + Send + Sync + 'static,
{
    let mut guard = hooks().lock().unwrap_or_else(|e| e.into_inner());
    let list = guard.entry(event.to_string()).or_default();
    list.push(Arc::new(func));
}

fn dispatch(event: &str, payload: Value) {
    if env::var("ATOOLS_NOTIFY_DISABLE").ok().as_deref() == Some("1") {
        return;
    }
    let list = {
        let guard = hooks().lock().unwrap_or_else(|e| e.into_inner());
        guard.get(event).cloned().unwrap_or_default()
    };
    for func in list {
        if catch_unwind(AssertUnwindSafe(|| func(&payload))).is_err() {
            warn_hook_failure(event, "hook panicked");
        }
    }
}

pub fn emit_session_finished(session_name: &str) {
    dispatch("session_finished", json!({"session": session_name}));
}

pub fn emit_session_started(session_name: &str, prompt: &str, origin: &str, resumed_from: &str) {
    dispatch(
        "session_started",
        json!({
            "session": session_name,
            "prompt": prompt,
            "origin": origin,
            "resumed_from": resumed_from
        }),
    );
}

pub fn emit_user_turn(session_name: &str, text: &str, sha: &str, launch: bool) {
    dispatch(
        "user_turn",
        json!({"session": session_name, "text": text, "sha": sha, "launch": launch}),
    );
}

pub fn emit_empty_turn_exhausted(session_name: &str, retries: i64) {
    dispatch(
        "empty_turn_exhausted",
        json!({"session": session_name, "retries": retries}),
    );
}

pub fn warn_hook_failure(event: &str, err: &str) {
    let _ = writeln_stderr(&format!("warning: router hook '{event}' failed: {err}"));
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_lock::env_guard;
    use std::sync::atomic::{AtomicUsize, Ordering};

    #[test]
    fn dispatch_and_disable() {
        let _g = env_guard();
        clear_hooks(None);
        env::remove_var("ATOOLS_NOTIFY_DISABLE");
        static HITS: AtomicUsize = AtomicUsize::new(0);
        HITS.store(0, Ordering::SeqCst);
        register_hook("session_finished", |_p| {
            HITS.fetch_add(1, Ordering::SeqCst);
        });
        emit_session_finished("s1");
        assert_eq!(HITS.load(Ordering::SeqCst), 1);
        env::set_var("ATOOLS_NOTIFY_DISABLE", "1");
        emit_session_started("s", "p", "o", "r");
        emit_user_turn("s", "t", "abc", true);
        emit_empty_turn_exhausted("s", 2);
        emit_session_finished("s1");
        assert_eq!(HITS.load(Ordering::SeqCst), 1);
        env::remove_var("ATOOLS_NOTIFY_DISABLE");
        clear_hooks(Some("session_finished"));
        emit_session_finished("s1");
        assert_eq!(HITS.load(Ordering::SeqCst), 1);
    }
}
