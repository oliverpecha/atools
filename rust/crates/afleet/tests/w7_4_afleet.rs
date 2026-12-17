//! W7-4 afleet: Grok pane milestones, silent notify policy, live outbound block.

use std::sync::{Arc, Mutex};

use afleet::core::watcher::{busy_tick, emit_grok_pane_milestones, set_grok_status_card_fn};
use afleet::hooks;
use afleet::notify::{notify_session_finished, upsert_topic_record};
use afleet::state::bubble_fingerprint;
use afleet::transports::telegram::{is_live_outbound_blocked, is_loopback_url, post, telegram_transmit_allowed};
use serde_json::{json, Map, Value};

fn env_lock() -> std::sync::MutexGuard<'static, ()> {
    static LOCK: Mutex<()> = Mutex::new(());
    LOCK.lock().unwrap_or_else(|e| e.into_inner())
}

struct Restore(Vec<(&'static str, Option<String>)>);

impl Restore {
    fn set(key: &'static str, value: Option<&str>) -> Self {
        let prev = std::env::var(key).ok();
        match value {
            Some(v) => std::env::set_var(key, v),
            None => std::env::remove_var(key),
        }
        Self(vec![(key, prev)])
    }

    fn push(&mut self, key: &'static str, value: Option<&str>) {
        let prev = std::env::var(key).ok();
        match value {
            Some(v) => std::env::set_var(key, v),
            None => std::env::remove_var(key),
        }
        self.0.push((key, prev));
    }
}

impl Drop for Restore {
    fn drop(&mut self) {
        for (key, prev) in self.0.drain(..).rev() {
            match prev {
                Some(v) => std::env::set_var(key, v),
                None => std::env::remove_var(key),
            }
        }
        set_grok_status_card_fn(None);
        hooks::update_hooks(|h| h.load_session_metadata = None);
    }
}

#[test]
fn grok_pane_milestones_post_when_thought_leaves_and_hold_phase() {
    let _guard = env_lock();
    let dir = tempfile::tempdir().expect("temp");
    let mut env = Restore::set("ATOOLS_SESSION_DIR", Some(dir.path().to_str().unwrap_or(".")));
    env.push("ATOOLS_TG_BOT_TOKEN", None);
    env.push("ATOOLS_TG_CHAT_ID", None);
    let posted = Arc::new(Mutex::new(Vec::<(String, String, String)>::new()));
    let captured = posted.clone();
    set_grok_status_card_fn(Some(Arc::new(move |_session, excerpt, _sess, _telemetry, kind, event_id| {
        captured.lock().unwrap_or_else(|e| e.into_inner()).push((excerpt.to_string(), kind.to_string(), event_id.to_string()));
        true
    })));
    let mut state = Map::new();
    let mut telemetry = Map::new();
    telemetry.insert("sha".into(), json!("abcd1234"));
    telemetry.insert("user_turns".into(), json!(2));
    let open_pane = "Thinking...\nThe cutover branch is on f8219f2 and follow-ups stay queued.\n│ ❯ │\n";
    assert!(!emit_grok_pane_milestones("sess", open_pane, &mut state, &telemetry));
    let open = state.get("grok_open_thought").and_then(|v| v.as_str()).unwrap_or("");
    assert!(open.contains("f8219f2"), "{open}");
    assert!(posted.lock().unwrap_or_else(|e| e.into_inner()).is_empty());

    let gone = "◆ Thought for 1.1s\nThe final answer is ready.\nWorked for 2s\n│ ❯ │\n";
    assert!(emit_grok_pane_milestones("sess", gone, &mut state, &telemetry));
    let saved = posted.lock().unwrap_or_else(|e| e.into_inner());
    assert_eq!(saved.len(), 1);
    let (excerpt, kind, event_id) = &saved[0];
    assert_eq!(kind, "milestone");
    let fp = bubble_fingerprint("The cutover branch is on f8219f2 and follow-ups stay queued.");
    assert_eq!(event_id, &format!("milestone:abcd1234:2:grok:{fp}"));
    assert!(excerpt.contains("f8219f2"));
    assert!(!excerpt.contains("final answer"));
    assert!(state.get("grok_open_thought").is_none());
    drop(saved);

    let mut fields = Map::new();
    fields.insert("thread_id".into(), json!(42));
    fields.insert("state".into(), json!("working"));
    let _ = upsert_topic_record("hold-sess", &fields);
    let mut hold = Map::new();
    hold.insert("topic_ready".into(), Value::Bool(true));
    hold.insert("grok_milestone_fps".into(), json!(["abc"]));
    hold.insert("grok_milestone_turn".into(), json!(1));
    let mut tel = Map::new();
    tel.insert("user_turns".into(), json!(1));
    busy_tick("hold-sess", &mut hold, &tel, "pane", "", 0.0, "grok");
    assert_eq!(hold.get("topic_phase").and_then(|v| v.as_str()), Some("\u{1f4cd}|Milestone"));
    hold.insert("grok_milestone_fps".into(), json!([]));
    busy_tick("hold-sess", &mut hold, &tel, "pane", "", 1.0, "grok");
    assert_eq!(hold.get("topic_phase").and_then(|v| v.as_str()), Some("\u{23f3}|vibing"));
}

#[test]
fn silent_notify_policy_blocks_transmit_and_finished_stamp() {
    let _guard = env_lock();
    let dir = tempfile::tempdir().expect("temp");
    let mut env = Restore::set("ATOOLS_SESSION_DIR", Some(dir.path().to_str().unwrap_or(".")));
    env.push("ATOOLS_NOTIFY_DISABLE", None);
    env.push("ATOOLS_TG_BOT_TOKEN", Some("123:fake"));
    env.push("ATOOLS_TG_CHAT_ID", Some("-1001"));
    env.push("ATOOLS_BARK_URL", Some("https://api.day.app/fake"));
    hooks::update_hooks(|h| {
        h.load_session_metadata = Some(Arc::new(|name| {
            if name == "s3-worker-silent" {
                Some(json!({"notify_policy": "silent", "engine": "grok", "cwd": "/var/tmp/work", "execution_class": "L1"}))
            } else if name == "s3-normal-grok" {
                Some(json!({"engine": "grok", "cwd": "/var/tmp/work", "execution_class": "L1"}))
            } else {
                None
            }
        }));
    });
    assert!(telegram_transmit_allowed("s3-normal-grok"));
    assert!(!telegram_transmit_allowed("s3-worker-silent"));
    let mut fields = Map::new();
    fields.insert("thread_id".into(), json!(4242));
    fields.insert("state".into(), json!("working"));
    fields.insert("manual_attach".into(), json!(true));
    let _ = upsert_topic_record("s3-worker-silent", &fields);
    assert!(telegram_transmit_allowed("s3-worker-silent"));

    hooks::update_hooks(|h| {
        h.load_session_metadata = Some(Arc::new(|name| {
            if name == "s3-silent-anchor" {
                Some(json!({"notify_policy": "rollup", "notify_disabled": true, "engine": "goose", "cwd": "/var/tmp/work"}))
            } else {
                None
            }
        }));
    });
    assert!(!notify_session_finished("s3-silent-anchor", Some(0)));
    let stamp = dir.path().join("s3-silent-anchor.notified");
    assert!(stamp.is_file() || dir.path().join("s3-silent-anchor").exists() || stamp_exists(dir.path(), "s3-silent-anchor"), "stamp missing under {}", dir.path().display());
}

fn stamp_exists(dir: &std::path::Path, session: &str) -> bool {
    let name = format!("{session}.notified");
    if dir.join(&name).is_file() {
        return true;
    }
    let mut found = false;
    if let Ok(rd) = std::fs::read_dir(dir) {
        for ent in rd.flatten() {
            if ent.file_name().to_string_lossy().contains(&name) {
                found = true;
            }
        }
    }
    found
}

#[test]
fn live_outbound_blocked_except_loopback() {
    let _guard = env_lock();
    let mut env = Restore::set("ATOOLS_ALLOW_LIVE_TG_IN_PYTEST", None);
    env.push("ATOOLS_TEST_MODE", Some("1"));
    assert!(is_live_outbound_blocked("https://api.telegram.org/botFAKE/sendMessage"));
    assert!(is_live_outbound_blocked("https://api.day.app/fake-device-key"));
    assert!(is_live_outbound_blocked("https://ntfy.sh/fake-topic"));
    assert!(is_live_outbound_blocked("https://127.0.0.1.evil.test/push"));
    assert!(!is_live_outbound_blocked("http://127.0.0.1:9/push"));
    assert!(!is_live_outbound_blocked("http://localhost:9/push"));
    assert!(!is_live_outbound_blocked("http://[::1]:9/push"));
    assert!(is_loopback_url("http://[::1]:9/push"));
    let err = post("https://api.day.app/fake", b"{}", &std::collections::HashMap::new(), 1.0).expect_err("blocked");
    assert!(err.to_string().contains("blocked under pytest"));
    assert!(err.to_string().contains("outbound notification"));
    let tg = afleet::transports::telegram::get_bytes("https://api.telegram.org/file/botFAKE/doc.txt", 1.0).expect_err("blocked");
    assert!(tg.to_string().contains("blocked under pytest"));
    std::env::set_var("ATOOLS_ALLOW_LIVE_TG_IN_PYTEST", "1");
    assert!(!is_live_outbound_blocked("https://api.day.app/fake"));
    std::env::set_var("ATOOLS_NOTIFY_DISABLE", "1");
    let calls = Arc::new(Mutex::new(0_i64));
    let seen = calls.clone();
    let post = move |_url: &str, _body: &[u8], _headers: &std::collections::HashMap<String, String>, _timeout: f64| {
        *seen.lock().unwrap_or_else(|e| e.into_inner()) += 1;
        Ok(Vec::new())
    };
    assert_eq!(afleet::transports::telegram::poll_telegram_once(4, 0, false, &post), 4);
    assert_eq!(*calls.lock().unwrap_or_else(|e| e.into_inner()), 0);
}
