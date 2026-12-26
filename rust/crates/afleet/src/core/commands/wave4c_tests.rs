//! Offline coverage for Wave 4C command, watcher, notify, and supervisor helpers.

use std::sync::Arc;

use serde_json::{json, Map};

use crate::core::watcher::{emit_approval_status, emit_question_status, plan_excerpt, status_footer};
use crate::hooks;
use crate::notify::notify_session_finished;

use super::callbacks::handle_callback;
use super::slash::{format_topics_listing, handle_slash};
use super::wizard::{format_live_screen_body, store_removed_batch};

fn restore_var(name: &str, prev: Option<String>) {
    match prev {
        Some(value) => std::env::set_var(name, value),
        None => std::env::remove_var(name),
    }
}

/// Serializes tests that mutate process-global env, hooks, and watch state.
fn wave4c_lock() -> std::sync::MutexGuard<'static, ()> {
    crate::test_env::lock()
}

#[test]
fn callbacks_dispatch_log_diff_tools_opts_think() {
    let _guard = wave4c_lock();
    let dir = tempfile::tempdir().expect("temp");
    let cwd = dir.path().display().to_string();
    let prev_dir = std::env::var("ATOOLS_SESSION_DIR").ok();
    std::env::set_var("ATOOLS_SESSION_DIR", dir.path());
    hooks::update_hooks(|h| {
        let cwd = cwd.clone();
        h.get_session_turn_telemetry = Some(Arc::new(move |_| {
            Some(json!({"cwd": cwd, "recent_tools": ["rg", "shell"], "sha": "abc123", "last_msg": "wave5 log line"}))
        }));
    });
    let log = handle_callback("log:wave5:abc123", None, Some(1));
    let diff = handle_callback("diff:wave5:abc123", None, None);
    let tools = handle_callback("tools:wave5:abc123", None, None);
    let opts = handle_callback("opts:wave5:abc123", None, None);
    let think = handle_callback("think:off:wave5:abc123", Some(9), None);
    let params = handle_callback("params:wave5:abc123", None, None);
    let screen = handle_callback("screen:", None, None);
    hooks::update_hooks(|h| h.get_session_turn_telemetry = None);
    restore_var("ATOOLS_SESSION_DIR", prev_dir);
    assert_eq!(log, "log");
    assert_eq!(diff, "diff");
    assert_eq!(tools, "tools");
    assert_eq!(opts, "opts");
    assert_eq!(think, "think:off");
    assert_eq!(params, "params");
    assert_eq!(screen, "screen");
}

#[test]
fn callbacks_dispatch_fleetopt_remopts_and_new() {
    let _guard = wave4c_lock();
    let id = store_removed_batch(&[json!({"session": "wave5-resume", "sha": "abcdef12", "user": "fix the gate"})]);
    assert_eq!(handle_callback("new:start", None, None), "new:start");
    assert_eq!(handle_callback("new:eng:goose", None, None), "new:eng:goose");
    assert_eq!(handle_callback("new:mode:pennies", None, None), "new:mode:pennies");
    assert_eq!(handle_callback("new:cancel", None, None), "new:cancel");
    assert_eq!(handle_callback("new:skip", None, None), "new:skip:expired");
    assert_eq!(handle_callback("new:nope", None, None), "unknown");
    assert_eq!(handle_callback("fleetopt:close", Some(4), None), "fleetopt:close");
    assert!(handle_callback("fleetopt:toggle_thoughts", None, None).starts_with("fleetopt:toggle_thoughts:"));
    assert_eq!(handle_callback("fleetopt:not-a-real-action", None, None), "unknown");
    assert_eq!(handle_callback(&format!("remopts:{id}"), None, None), format!("remopts:{id}"));
    assert_eq!(handle_callback(&format!("remgo:{id}:9"), None, None), "remgo:missing");
    assert_eq!(handle_callback(&format!("remgo:{id}:1"), None, None), "reopen");
    assert_eq!(handle_callback("new:modes_readme", None, None), "new:modes_readme");
}

#[test]
fn topics_slash_lists_open_and_closed() {
    let _guard = wave4c_lock();
    let now = 1_700_000_000.0;
    let mut topics = Map::new();
    topics.insert("alpha".into(), json!({"state": "working", "keep": true, "last_active_at": now - 120.0}));
    topics.insert("beta".into(), json!({"state": "closed", "last_active_at": now - 7200.0}));
    topics.insert("ready-one".into(), json!({"state": "ready", "created_at": now - 30.0}));
    topics.insert("gone".into(), json!({"state": "purged", "last_active_at": now}));
    let text = format_topics_listing(&topics, now);
    assert!(text.starts_with("\u{1f4c2} Forum Topics\nOpen:"));
    assert!(text.contains("• alpha [working] \u{1f4cc} · 2m"));
    assert!(text.contains("• ready-one [ready] · 0m"));
    assert!(text.contains("Closed:"));
    assert!(text.contains("• beta [closed] · 2.0h"));
    assert!(!text.contains("gone"));
    assert_eq!(handle_slash("topics", "", None, None), "topics");
    assert_eq!(handle_slash("sessions", "", None, None), "sessions");
}

#[test]
fn watcher_milestones_excerpt_and_footer() {
    let _guard = wave4c_lock();
    assert_eq!(plan_excerpt("   ", 40), "");
    let body = plan_excerpt("first line\nsecond\n\nthird should stop", 900);
    assert!(body.starts_with("first line"));
    assert!(!body.contains("third"));
    assert_eq!(status_footer("thought"), "\u{1f4ad} Thought");
    assert_eq!(status_footer("pretool"), "\u{1f4ad} Thought");
    assert_eq!(status_footer("approval"), "\u{1f510} Approval");
    assert_eq!(status_footer("question"), "\u{2753} Question");
    let long = plan_excerpt(&"x".repeat(50), 10);
    assert!(long.ends_with('…'));
    assert!(long.chars().count() <= 10);
}

#[test]
fn watcher_overlays_skip_idle_pane() {
    let _guard = wave4c_lock();
    let mut sess = Map::new();
    let tel = Map::new();
    assert!(!emit_approval_status("wave5", "idle composer\n", &mut sess, &tel));
    assert!(!emit_question_status("wave5", "no question here\n", &mut sess, &tel));
    assert!(sess.get("approval_notice_open").is_none());
}

#[test]
fn notify_finished_second_call_is_idempotent() {
    let _guard = wave4c_lock();
    let dir = tempfile::tempdir().expect("temp");
    let cfg = dir.path().join("empty-config.json");
    std::fs::write(&cfg, "{}\n").unwrap();
    let meta = dir.path().join("meta");
    std::fs::create_dir_all(&meta).unwrap();
    let prev = [
        "ATOOLS_CONFIG",
        "ATOOLS_SESSION_DIR",
        "ATOOLS_TG_BOT_TOKEN",
        "ATOOLS_TG_CHAT_ID",
        "ATOOLS_NOTIFY_URL",
        "ATOOLS_NOTIFY_DISABLE",
        "ATOOLS_BARK_URL",
    ]
    .map(|name| (name, std::env::var(name).ok()));
    std::env::set_var("ATOOLS_CONFIG", &cfg);
    std::env::set_var("ATOOLS_SESSION_DIR", &meta);
    std::env::set_var("ATOOLS_TG_BOT_TOKEN", "wave5-offline-token");
    std::env::set_var("ATOOLS_TG_CHAT_ID", "-1001");
    std::env::remove_var("ATOOLS_NOTIFY_URL");
    std::env::remove_var("ATOOLS_NOTIFY_DISABLE");
    std::env::remove_var("ATOOLS_BARK_URL");
    let session = "test-proof-wave5-finished";
    let _first = notify_session_finished(session, Some(0));
    let stamp = meta.join(format!("{session}.notified"));
    assert!(stamp.is_file(), "first finished call should record the stamp");
    assert!(!notify_session_finished(session, Some(0)));
    for (name, value) in prev {
        restore_var(name, value);
    }
}

#[test]
fn supervisor_log_and_path_helpers() {
    let _guard = wave4c_lock();
    assert_eq!(crate::supervisor::FLEET_UNIT, "arouter-fleet.service");
    assert_eq!(crate::supervisor::FLEET_SESSION_NAME, "arouter-fleet");
    let path_env = crate::supervisor::fleet_path_env();
    assert!(path_env.split(':').any(|p| !p.is_empty()));
    let dir = tempfile::tempdir().expect("temp");
    let prev = std::env::var("ATOOLS_LOG_DIR").ok();
    std::env::set_var("ATOOLS_LOG_DIR", dir.path());
    crate::supervisor::fleet_log("wave5 supervisor helper");
    restore_var("ATOOLS_LOG_DIR", prev);
    let text = std::fs::read_to_string(dir.path().join("arouter-fleet.log")).unwrap();
    assert!(text.contains("wave5 supervisor helper"));
    assert!(!crate::supervisor::atools_root().as_os_str().is_empty());
}

#[test]
fn log_excerpt_falls_back_to_sha_telemetry() {
    let _guard = wave4c_lock();
    hooks::update_hooks(|h| {
        h.get_session_turn_telemetry = Some(Arc::new(|key| {
            if key == "abc123" {
                Some(json!({"last_msg": "from sha telemetry", "recent_tools": ["cargo"]}))
            } else {
                None
            }
        }));
    });
    let text = super::callbacks_excerpts::session_log_excerpt("no-such-session", "abc123", 200);
    let tools = handle_callback("tools:no-such-session:abc123", None, None);
    hooks::update_hooks(|h| h.get_session_turn_telemetry = None);
    assert!(text.contains("from sha telemetry"), "{text}");
    assert_eq!(tools, "tools");
}

#[test]
fn topics_age_uses_closed_at_when_active_missing() {
    let _guard = wave4c_lock();
    let now = 1_800_000_000.0;
    let mut topics = Map::new();
    topics.insert("old".into(), json!({"state": "killed", "closed_at": now - 90_000.0}));
    let text = format_topics_listing(&topics, now);
    assert!(text.contains("• old [killed] · 1.0d"));
    let bogus = json!({"state": "ready", "last_active_at": "nope"});
    let mut bad = Map::new();
    bad.insert("bad".into(), bogus);
    let text = format_topics_listing(&bad, now);
    assert!(text.contains("• bad [ready] · 0m"));
}

#[test]
fn live_screen_falls_back_to_foreground_log_and_strips_chrome() {
    let _guard = wave4c_lock();
    let dir = tempfile::tempdir().expect("temp");
    let prev = std::env::var("ATOOLS_SESSION_DIR").ok();
    std::env::set_var("ATOOLS_SESSION_DIR", dir.path());
    std::fs::write(
        dir.path().join("fg-live.log"),
        "foreground compiler line\nsecond live line\n╭──╮\n│ Type a message │\n╰──╯\nCtrl+C interrupt\n",
    )
    .unwrap();
    let body = format_live_screen_body("fg-live");
    restore_var("ATOOLS_SESSION_DIR", prev);
    assert!(body.contains("foreground compiler line"));
    assert!(!body.to_lowercase().contains("type a message"));
    assert!(!body.contains("(session pane no longer active)"));
}
