//! Transport-agnostic fleet daemon loop.

use std::sync::Arc;
use std::time::{Duration, Instant};

use serde_json::{Map, Value};

use crate::core::live_port::LivePort;
use crate::core::set_reconcile_port;
use crate::core::watcher::watch_turns_once;
use crate::hooks::{self, IntegrationHooks};
use crate::notify::{self, announce_session_started, has_pending_autoclose, mirror_user_turn_if_needed, notify_session_finished};
use crate::supervisor::fleet_log;
use crate::timeouts::load_fleet_timeouts;
use crate::transports::{default_transports, set_active_transports, Transport};

pub fn on_session_started(payload: &Map<String, Value>) {
    announce_session_started(
        payload.get("session").and_then(|v| v.as_str()).unwrap_or(""),
        payload.get("prompt").and_then(|v| v.as_str()).unwrap_or(""),
        payload.get("origin").and_then(|v| v.as_str()).unwrap_or(""),
        payload.get("resumed_from").and_then(|v| v.as_str()).unwrap_or(""),
    );
}

pub fn on_user_turn(payload: &Map<String, Value>) {
    let _ = mirror_user_turn_if_needed(
        payload.get("session").and_then(|v| v.as_str()).unwrap_or(""),
        payload.get("text").and_then(|v| v.as_str()).unwrap_or(""),
        payload.get("sha").and_then(|v| v.as_str()).unwrap_or(""),
        None,
        true,
        "vps",
        payload.get("launch").and_then(|v| v.as_bool()).unwrap_or(false),
    );
}

pub fn on_session_finished(payload: &Map<String, Value>) {
    let session = payload.get("session").and_then(|v| v.as_str()).unwrap_or("");
    let _ = notify_session_finished(session, None);
}

pub fn on_empty_turn_exhausted(payload: &Map<String, Value>) {
    let session = payload.get("session").and_then(|v| v.as_str()).unwrap_or("");
    if session.is_empty() {
        return;
    }
    let retries = payload.get("retries").and_then(crate::jsonutil::py_int).unwrap_or(0);
    let cfg = notify::load_notify_cfg();
    let (token, chat_id) = notify::telegram_creds(&cfg);
    if token.is_empty() || chat_id.is_empty() {
        return;
    }
    let mut body = Map::new();
    body.insert("chat_id".into(), Value::String(chat_id));
    body.insert(
        "text".into(),
        Value::String(format!("\u{26a0}\u{fe0f} [{session}] Goose returned an empty assistant turn ({retries}x retries exhausted) — paused at prompt.")),
    );
    if let Some(tid) = notify::dedicated_topic_id(session) {
        body.insert("message_thread_id".into(), Value::from(tid));
    }
    let url = format!("https://api.telegram.org/bot{token}/sendMessage");
    let bytes = serde_json::to_vec(&Value::Object(body)).unwrap_or_default();
    let mut headers = std::collections::HashMap::new();
    headers.insert("Content-Type".into(), "application/json; charset=utf-8".into());
    let _ = notify::post(&url, &bytes, &headers, 8.0);
}

pub fn register_fleet_hooks() {
    hooks::update_hooks(|h: &mut IntegrationHooks| {
        h.reasoning_hooks_ready = true;
        h.forward_thinking_enabled = Some(Arc::new(|session| notify::forward_thinking_enabled(session, None)));
        h.get_topic_record = Some(Arc::new(|session| notify::get_topic_record(session).map(Value::Object)));
        h.watch_emitted_thoughts = Some(Arc::new(crate::core::watcher::emitted_thought_count));
    });
    notify::set_guide_bumper(Arc::new(|| {
        let _ = crate::core::commands::bump_general_guide();
    }));
    crate::core::commands::install_command_bridge();
    set_reconcile_port(Arc::new(LivePort));
}

pub fn run_fleet(loop_sleep: Option<f64>, transports: Option<Vec<Arc<dyn Transport>>>, max_ticks: Option<u64>) {
    let t_cfg = load_fleet_timeouts(None, false).unwrap_or(crate::timeouts::DEFAULT_TIMEOUTS);
    register_fleet_hooks();
    let active = transports.unwrap_or_else(default_transports);
    set_active_transports(Some(active.clone()));
    let names = active.iter().map(|t| t.name().to_string()).collect::<Vec<_>>().join(", ");
    let ttl_env = std::env::var("ATOOLS_TOPIC_TTL_HOURS")
        .ok()
        .filter(|s| !s.is_empty())
        .or_else(|| std::env::var("ATOOLS_FLEET_TOPIC_TTL_HOURS").ok());
    fleet_log(&format!(
        "fleet daemon starting (pid={}, transports=[{names}], topic_ttl_hours={}, ttl_env={})",
        std::process::id(),
        t_cfg.topic_ttl_hours,
        ttl_env.as_deref().unwrap_or("")
    ));
    if t_cfg.topic_ttl_hours <= 0.0 {
        fleet_log("WARNING: topic_ttl_hours <= 0; idle forum topic auto-sweep is DISABLED");
    }
    for transport in &active {
        if let Err(err) = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| transport.start())) {
            fleet_log(&format!("transport {} start error: {err:?}", transport.name()));
        }
    }
    let mut last_reconcile = 0.0;
    let mut last_watch = 0.0;
    let mut ticks = 0u64;
    loop {
        let t_cfg = load_fleet_timeouts(None, false).unwrap_or(crate::timeouts::DEFAULT_TIMEOUTS);
        let effective_sleep = loop_sleep.unwrap_or(t_cfg.daemon_loop_sleep_s);
        let mut autoclose_active = has_pending_autoclose(None);
        let poll_to = if autoclose_active { t_cfg.daemon_autoclose_poll_timeout_s } else { t_cfg.daemon_poll_timeout_s };
        for transport in &active {
            let name = transport.name().to_string();
            if let Err(err) = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| transport.poll_tick(poll_to))) {
                fleet_log(&format!("transport {name} poll error: {err:?}"));
            }
        }
        let _ = notify::finalize_ephemeral_messages(None);
        let _ = notify::finalize_killed_topics(None);
        autoclose_active = has_pending_autoclose(None);
        let mut now = crate::jsonutil::now_epoch();
        if !autoclose_active || now - last_watch >= t_cfg.daemon_watch_interval_during_autoclose_s {
            let t0 = Instant::now();
            if let Err(err) = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                let _ = watch_turns_once(Some(now), 2.5, None, false);
            })) {
                fleet_log(&format!("watch_turns_once error: {err:?}"));
            }
            let dt = t0.elapsed().as_secs_f64();
            if dt >= 5.0 {
                fleet_log(&format!("slow daemon phase=watch duration={dt:.2}s"));
            }
            last_watch = now;
        }
        now = crate::jsonutil::now_epoch();
        if !autoclose_active && now - last_reconcile >= t_cfg.daemon_reconcile_interval_s {
            let t0 = Instant::now();
            if let Err(err) = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                let _ = crate::core::reconcile_forum_topics(Some(now), None, 0);
            })) {
                fleet_log(&format!("reconcile_forum_topics error: {err:?}"));
            }
            let dt = t0.elapsed().as_secs_f64();
            if dt >= 5.0 {
                fleet_log(&format!("slow daemon phase=reconcile duration={dt:.2}s"));
            }
            last_reconcile = now;
        }
        ticks += 1;
        if max_ticks.is_some_and(|n| ticks >= n) {
            break;
        }
        if autoclose_active {
            continue;
        }
        if effective_sleep > 0.0 {
            std::thread::sleep(Duration::from_secs_f64(effective_sleep));
        }
    }
}

/// Route argv that is not a help request.
/// `Ok(())` means the caller should enter [`run_fleet`].
/// `Err(code)` is a finished command (notify) or a usage failure.
pub fn route_non_help(args: &[std::ffi::OsString]) -> Result<(), i32> {
    for arg in args {
        if arg.to_str().is_none() {
            crate::stdio::stderr_line("afleet: argument is not valid UTF-8");
            return Err(2);
        }
    }
    let rest: Vec<&str> = args.iter().skip(1).filter_map(|s| s.to_str()).collect();
    if let Some(arg) = rest.first().copied() {
        let folded = arg.trim().to_ascii_lowercase();
        let kind = match folded.as_str() {
            "--guide" | "guide" => Some("guide"),
            "--readme" | "readme" => Some("readme"),
            _ => None,
        };
        if let Some(kind) = kind {
            return Err(crate::docs_cli::write_kind(kind));
        }
    }
    if rest.first().copied() == Some("notify") {
        return Err(notify::notify_main(&args[1..]));
    }
    if let Some(arg) = rest.first() {
        crate::stdio::stderr_line(&format!("afleet: unrecognized argument '{arg}'"));
        return Err(2);
    }
    Ok(())
}

pub fn main() {
    let args: Vec<std::ffi::OsString> = std::env::args_os().collect();
    if let Err(code) = route_non_help(&args) {
        std::process::exit(code);
    }
    run_fleet(None, None, None);
}
