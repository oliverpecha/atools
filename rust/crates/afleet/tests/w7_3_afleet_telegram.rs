//! W7-3b afleet Telegram regressions. Reverting the production edits fails these checks.

use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::sync::{Arc, Mutex};

use afleet::cards::format_params_card;
use afleet::core::commands::{
    destructive_confirm_card, format_sessions_card, forum_removal_entries, handle_callback, handle_sessions_pick,
    l2_recap_for_session, refresh_sessions_catalog, sessions_catalog,
};
use afleet::core::proc::set_running_sessions_fn;
use afleet::formatting::{chunk_text, utf16_len};
use afleet::hooks::{self, IntegrationHooks};
use afleet::notify::{get_topic_record, upsert_topic_record};
use afleet::transports::telegram::{
    bind_resumed_topic, classify_general_message, consolidate_expiring_general_messages, edit_telegram_message,
    finalize_ephemeral_messages, plan_group_digest_cards, poll_telegram_once, purge_deep_level_topics,
    register_ephemeral_timeout, resolve_category, save_topic_message_records, set_ephemeral_timeout_hook, upsert_topic_record as tg_upsert,
    ApiError, MessageCategory,
};
use serde_json::{json, Map, Value};

fn env_lock() -> std::sync::MutexGuard<'static, ()> {
    static LOCK: Mutex<()> = Mutex::new(());
    LOCK.lock().unwrap_or_else(|e| e.into_inner())
}

fn as_i64(value: &Value) -> Option<i64> {
    value.as_i64().or_else(|| value.as_u64().and_then(|n| i64::try_from(n).ok())).or_else(|| value.as_f64().and_then(|n| if n.is_finite() { Some(n as i64) } else { None }))
}

fn utf16_of(text: &str) -> usize {
    text.encode_utf16().count()
}

#[test]
fn utf16_edit_and_poll_clamp() {
    let _guard = env_lock();
    let prev_token = std::env::var("ATOOLS_TG_BOT_TOKEN").ok();
    let prev_chat = std::env::var("ATOOLS_TG_CHAT_ID").ok();
    let prev_disable = std::env::var("ATOOLS_NOTIFY_DISABLE").ok();
    std::env::set_var("ATOOLS_TG_BOT_TOKEN", "123:mock");
    std::env::set_var("ATOOLS_TG_CHAT_ID", "-1001");
    std::env::remove_var("ATOOLS_NOTIFY_DISABLE");
    let emoji = "\u{1F600}".repeat(2200);
    assert!(utf16_len(&emoji) > 4096);
    for chunk in chunk_text(&emoji, 4096) {
        assert!(utf16_len(&chunk) <= 4096, "{}", utf16_len(&chunk));
    }
    let bodies = Arc::new(Mutex::new(Vec::<Vec<u8>>::new()));
    let captured = bodies.clone();
    let post = move |_url: &str, body: &[u8], _headers: &std::collections::HashMap<String, String>, timeout: f64| {
        assert!(timeout.is_finite() && timeout <= 56.0, "{timeout}");
        captured.lock().unwrap_or_else(|e| e.into_inner()).push(body.to_vec());
        Err::<Vec<u8>, ApiError>(ApiError::http(400, b"MESSAGE_TOO_LONG".to_vec()))
    };
    assert!(!edit_telegram_message(55, &emoji, None, None, &post));
    let saved = bodies.lock().unwrap_or_else(|e| e.into_inner());
    assert!(!saved.is_empty());
    for body in saved.iter() {
        let value: Value = serde_json::from_slice(body).expect("payload");
        let text = value.get("text").and_then(|v| v.as_str()).unwrap_or("");
        assert!(utf16_of(text) <= 4096, "utf16={}", utf16_of(text));
        assert!(text.contains('\u{2026}'));
        assert!(value.get("parse_mode").is_none());
    }
    drop(saved);
    let seen = Arc::new(Mutex::new(0.0_f64));
    let seen2 = seen.clone();
    let post2 = move |_url: &str, body: &[u8], _headers: &std::collections::HashMap<String, String>, timeout: f64| {
        assert!(timeout.is_finite() && timeout <= 56.0);
        let value: Value = serde_json::from_slice(body).unwrap_or(Value::Null);
        assert_eq!(value.get("timeout").and_then(as_i64), Some(50));
        *seen2.lock().unwrap_or_else(|e| e.into_inner()) = timeout;
        Err::<Vec<u8>, ApiError>(ApiError::url("blocked"))
    };
    assert_eq!(poll_telegram_once(3, i64::MAX, false, &post2), 3);
    assert!((*seen.lock().unwrap_or_else(|e| e.into_inner()) - 56.0).abs() < 0.01);
    restore("ATOOLS_TG_BOT_TOKEN", prev_token);
    restore("ATOOLS_TG_CHAT_ID", prev_chat);
    restore("ATOOLS_NOTIFY_DISABLE", prev_disable);
}

#[test]
fn sessions_pagination_cache_and_pattern_c() {
    let _guard = env_lock();
    let root = tempfile::tempdir().expect("temp");
    let sessions = root.path().join("sessions");
    let cursor = root.path().join("cursor");
    let home = root.path().join("home");
    fs::create_dir_all(&sessions).unwrap();
    fs::create_dir_all(&cursor).unwrap();
    fs::create_dir_all(&home).unwrap();
    let saved = [
        "HOME",
        "ATOOLS_SESSIONS_ROOT",
        "ATOOLS_SESSION_DIR",
        "ATOOLS_CURSOR_HOME",
        "GOOSE_SESSIONS_DB",
        "ATOOLS_TG_BOT_TOKEN",
        "ATOOLS_TG_CHAT_ID",
        "ATOOLS_NOTIFY_DISABLE",
    ]
    .map(|k| (k, std::env::var(k).ok()));
    std::env::set_var("HOME", &home);
    std::env::set_var("ATOOLS_SESSIONS_ROOT", &sessions);
    std::env::remove_var("ATOOLS_SESSION_DIR");
    std::env::set_var("ATOOLS_CURSOR_HOME", &cursor);
    std::env::set_var("GOOSE_SESSIONS_DB", root.path().join("no-goose.db"));
    std::env::set_var("ATOOLS_NOTIFY_DISABLE", "1");
    std::env::remove_var("ATOOLS_TG_BOT_TOKEN");
    std::env::remove_var("ATOOLS_TG_CHAT_ID");
    for idx in 0..11 {
        let id = format!("hist{idx:02}aaaaaaaaaaaaaaaaaaaaaaaaaa");
        let dir = sessions.join(&id);
        fs::create_dir_all(&dir).unwrap();
        fs::write(
            dir.join("meta.json"),
            format!(
                r#"{{"id":"{id}","label":"hist-{idx:02}","session":"hist-{idx:02}","status":"completed","engine":"cursor","tier":"cheap","prompt":"old {idx}","created_at":"2020-01-01T00:00:00Z","updated_at":"2020-01-01T00:01:00Z"}}"#
            ),
        )
        .unwrap();
    }
    set_running_sessions_fn(Some(Arc::new(|| {
        vec![json!({"session": "alpha_main", "tier": "cheap"}), json!({"session": "alpha_main-L2", "tier": "cheap"})]
    })));
    let catalog = refresh_sessions_catalog();
    let main = catalog.get("main").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    let sub = catalog.get("sub").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    let history = catalog.get("history").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    assert!(main.iter().any(|row| row.get("session").and_then(|v| v.as_str()) == Some("alpha_main")), "{main:?}");
    assert!(sub.iter().any(|row| row.get("session").and_then(|v| v.as_str()) == Some("alpha_main-L2")), "{sub:?}");
    assert_eq!(history.len(), 11, "{history:?}");
    let id = "hist11aaaaaaaaaaaaaaaaaaaaaaaaaa".to_string();
    let dir = sessions.join(&id);
    fs::create_dir_all(&dir).unwrap();
    fs::write(dir.join("meta.json"), format!(r#"{{"id":"{id}","label":"hist-11","session":"hist-11","status":"completed","engine":"cursor","prompt":"later"}}"#)).unwrap();
    assert_eq!(sessions_catalog().get("history").and_then(|v| v.as_array()).map(|a| a.len()), Some(11));
    assert_eq!(refresh_sessions_catalog().get("history").and_then(|v| v.as_array()).map(|a| a.len()), Some(12));
    let (_text, kb) = format_sessions_card(None, None);
    assert!(kb.iter().flatten().any(|btn| btn.get("callback_data").and_then(|v| v.as_str()) == Some("sessions:inactive")));
    assert_eq!(handle_callback("sessions:inactive", None, None), "sessions");
    let (inactive, kb) = format_sessions_card(None, None);
    assert!(inactive.contains("Inactive sessions"), "{inactive}");
    assert!(kb.iter().flatten().any(|btn| btn.get("callback_data").and_then(|v| v.as_str()) == Some("sessions:next")));
    assert_eq!(handle_callback("sessions:next", None, None), "sessions");
    let (page, kb) = format_sessions_card(None, None);
    assert!(page.contains("of 12"), "{page}");
    assert!(kb.iter().flatten().any(|btn| btn.get("callback_data").and_then(|v| v.as_str()) == Some("sessions:prev")));

    let (card, buttons) = destructive_confirm_card("Kill `alpha`?", "stops the session", "confirm kill", "kill_confirm:alpha", "fleetopt:close");
    assert!(card.contains("Auto-confirms in 15s"));
    assert_eq!(buttons[0][0].get("text").and_then(|v| v.as_str()), Some("\u{26a0}\u{fe0f} confirm kill"));
    assert_eq!(buttons[0][1].get("callback_data").and_then(|v| v.as_str()), Some("fleetopt:close"));
    let killed = Arc::new(Mutex::new(Vec::<String>::new()));
    let killed2 = killed.clone();
    set_running_sessions_fn(Some(Arc::new(Vec::<Value>::new)));
    afleet::core::proc::set_kill_session_fn(Some(Arc::new(move |name| {
        killed2.lock().unwrap_or_else(|e| e.into_inner()).push(name.to_string());
        0
    })));
    assert_eq!(handle_callback("kill:alpha_ok", None, None), "kill");
    assert!(killed.lock().unwrap_or_else(|e| e.into_inner()).is_empty());
    assert_eq!(handle_callback("kill_confirm:alpha_ok", None, None), "kill");
    assert_eq!(killed.lock().unwrap_or_else(|e| e.into_inner()).as_slice(), ["alpha_ok"]);
    std::env::set_var("ATOOLS_SESSION_DIR", &sessions);
    register_ephemeral_timeout(77, "confirm body", 15.0, None, "countdown", Some(1.0), "", "kill_confirm:alpha_ok", &sessions);
    let fired = Arc::new(Mutex::new(String::new()));
    let fired2 = fired.clone();
    set_ephemeral_timeout_hook(Some(Arc::new(move |data, _mid| {
        *fired2.lock().unwrap_or_else(|e| e.into_inner()) = data.to_string();
    })));
    let gone = finalize_ephemeral_messages(Some(100.0), &sessions, &|_id, _emoji| true, &|_id| true, None::<&fn(i64, &str, Option<&Value>) -> bool>);
    assert_eq!(gone, vec![77]);
    assert_eq!(fired.lock().unwrap_or_else(|e| e.into_inner()).as_str(), "kill_confirm:alpha_ok");
    set_ephemeral_timeout_hook(None);
    set_running_sessions_fn(None);
    afleet::core::proc::set_kill_session_fn(None);
    for (key, val) in saved {
        restore(key, val);
    }
}

#[test]
fn radio_consolidator_l2_and_resume_binding() {
    let _guard = env_lock();
    let root = tempfile::tempdir().expect("temp");
    let bin = root.path().join("bin");
    let sessions = root.path().join("sessions");
    fs::create_dir_all(&bin).unwrap();
    fs::create_dir_all(&sessions).unwrap();
    let pane = root.path().join("pane.txt");
    let keys = root.path().join("keys.txt");
    fs::write(&pane, "Goose would like to call the above tool, do you allow?\nallow (allow the tool call once)\n").unwrap();
    let script = bin.join("tmux");
    fs::write(
        &script,
        "#!/bin/sh\nif [ \"$1\" = \"capture-pane\" ]; then cat \"$FAKE_PANE\"; exit 0; fi\nif [ \"$1\" = \"send-keys\" ]; then printf '%s\\n' \"$*\" >> \"$FAKE_KEYS\"; exit 0; fi\nexit 0\n",
    )
    .unwrap();
    let mut perms = fs::metadata(&script).unwrap().permissions();
    perms.set_mode(0o755);
    fs::set_permissions(&script, perms).unwrap();
    let saved = ["PATH", "FAKE_PANE", "FAKE_KEYS", "ATOOLS_SESSION_DIR", "ATOOLS_TG_BOT_TOKEN", "ATOOLS_TG_CHAT_ID", "ATOOLS_NOTIFY_DISABLE", "HOME"]
        .map(|k| (k, std::env::var(k).ok()));
    std::env::set_var("FAKE_PANE", &pane);
    std::env::set_var("FAKE_KEYS", &keys);
    std::env::set_var("PATH", format!("{}:/usr/bin:/bin", bin.display()));
    std::env::set_var("ATOOLS_SESSION_DIR", &sessions);
    std::env::set_var("HOME", root.path());
    std::env::set_var("ATOOLS_NOTIFY_DISABLE", "1");
    std::env::remove_var("ATOOLS_TG_BOT_TOKEN");
    assert_eq!(handle_callback("appr:y:radio_sess", None, None), "approval:y");
    let sent = fs::read_to_string(&keys).unwrap_or_default();
    assert!(sent.contains("0d"), "{sent}");
    assert!(!sent.contains(" 79"), "{sent}");
    fs::write(&pane, "tab:next option\nyes, proceed\nno, reject (type to add feedback)\n").unwrap();
    fs::write(&keys, "").unwrap();
    assert_eq!(handle_callback("appr:n:radio_sess", None, None), "approval:n");
    let sent = fs::read_to_string(&keys).unwrap_or_default();
    assert!(sent.contains("1b 5b 42"), "{sent}");
    assert!(sent.contains("0d"), "{sent}");
    assert!(!sent.contains(" 6e"), "{sent}");

    let removal = classify_general_message("alpha", "topic\nremoved after idle", &Map::new(), false);
    assert_eq!(removal.get("group").and_then(|v| v.as_str()), Some("removal_recap"));
    let long = "x".repeat(80);
    let plan = plan_group_digest_cards("ops_error", &[long.clone(), long.clone(), long], 180);
    assert!(!plan.archived.is_empty(), "{:?}", plan.active_text);
    assert!(plan.archived[0].0.contains("Archived overflow"));
    let mut row = Map::new();
    row.insert("id".into(), json!(4));
    row.insert("thread".into(), json!(0));
    row.insert("ts".into(), json!(10.0));
    row.insert("group".into(), json!("ops_error"));
    row.insert("summary".into(), json!("disk full"));
    save_topic_message_records("arouter-fleet", &[row], &sessions);
    let result = consolidate_expiring_general_messages(10.0 + 40.0 * 3600.0, 36.0 * 3600.0, &sessions, &|_g, text, items| {
        assert!(text.contains("disk full") || text.contains("Consolidated"));
        assert_eq!(items, &["disk full".to_string()]);
        Some(90)
    }, &|ids| ids.to_vec());
    assert_eq!(result.get("anomalies").and_then(as_i64), Some(0));
    let groups = result.get("consolidated_groups").and_then(|v| v.as_object()).cloned().unwrap_or_default();
    assert!(groups.contains_key("ops_error"), "{groups:?}");

    hooks::update_hooks(|h: &mut IntegrationHooks| {
        h.load_session_metadata = Some(Arc::new(|name| {
            if name == "pod-l2" {
                Some(json!({"execution_class": "L2", "prompt": "inspect files", "single_shot": true}))
            } else {
                None
            }
        }));
    });
    let mut fields = Map::new();
    fields.insert("thread_id".into(), json!(0));
    fields.insert("state".into(), json!("closed"));
    fields.insert("last_ready_msg".into(), json!("ready fallback line"));
    upsert_topic_record("pod-l2", &fields);
    let recap = l2_recap_for_session("pod-l2");
    assert!(recap.contains("FILES:"), "{recap}");
    assert!(recap.contains("ready fallback line"), "{recap}");
    let one_shot = json!({"execution_class": "L2", "single_shot": true, "label": "pod-l2"});
    let params = format_params_card("pod-l2", one_shot.as_object(), "abc");
    assert!(params.contains("one-shot run"), "{params}");
    let session_meta = json!({"label": "pod-l2"});
    let params_session = format_params_card("pod-l2", session_meta.as_object(), "abc");
    assert!(params_session.contains("type: `session`"), "{params_session}");
    let catalog = json!({"main": [{"session": "pod-l2", "sha": "abc", "open": false, "thread_id": 0}], "sub": [], "history": []});
    format_sessions_card(catalog.as_object(), None);
    assert_eq!(handle_sessions_pick(1), "go-l2");

    let mut stale = Map::new();
    stale.insert("thread_id".into(), json!(99));
    stale.insert("state".into(), json!("purged"));
    tg_upsert("gone-topic", &stale, &sessions);
    let reject = |_u: &str, _b: &[u8], _h: &std::collections::HashMap<String, String>, _t: f64| {
        Err::<Vec<u8>, ApiError>(ApiError::url("no"))
    };
    let _ = purge_deep_level_topics(None, &reject);
    let cleared = get_topic_record("gone-topic").unwrap_or_default();
    assert_eq!(cleared.get("thread_id").and_then(as_i64), Some(0));
    assert_eq!(cleared.get("state").and_then(|v| v.as_str()), Some("purged"));

    std::env::set_var("ATOOLS_TG_BOT_TOKEN", "123:mock");
    std::env::set_var("ATOOLS_TG_CHAT_ID", "-1001");
    std::env::remove_var("ATOOLS_NOTIFY_DISABLE");
    let mut open = Map::new();
    open.insert("thread_id".into(), json!(15));
    open.insert("state".into(), json!("working"));
    open.insert("session".into(), json!("src-sess"));
    open.insert("sha".into(), json!("abcd1234"));
    open.insert("last_ready_msg".into(), json!("batch ready"));
    open.insert("tg_closed".into(), json!(false));
    tg_upsert("src-sess", &open, &sessions);
    hooks::update_hooks(|h: &mut IntegrationHooks| {
        h.load_session_metadata = Some(Arc::new(|name| {
            if name == "src-sess" {
                Some(json!({"prompt": "please batch"}))
            } else {
                None
            }
        }));
    });
    let entries = forum_removal_entries(&[15]);
    assert_eq!(entries[0].get("session").and_then(|v| v.as_str()), Some("src-sess"));
    assert_eq!(entries[0].get("user").and_then(|v| v.as_str()), Some("please batch"));
    assert_eq!(entries[0].get("ready").and_then(|v| v.as_str()), Some("batch ready"));
    let urls = Arc::new(Mutex::new(Vec::<String>::new()));
    let urls2 = urls.clone();
    let bound = bind_resumed_topic(
        "new-sess",
        "src-sess",
        None,
        &move |url: &str, _b: &[u8], _h: &std::collections::HashMap<String, String>, _t: f64| {
            urls2.lock().unwrap_or_else(|e| e.into_inner()).push(url.to_string());
            Ok::<Vec<u8>, ApiError>(b"{}".to_vec())
        },
    );
    assert_eq!(bound, Some(15));
    let hit = urls.lock().unwrap_or_else(|e| e.into_inner());
    assert!(hit.iter().all(|u| !u.contains("reopenForumTopic") && !u.contains("editForumTopic")), "{hit:?}");
    let bound_rec = get_topic_record("new-sess").unwrap_or_default();
    assert!(bound_rec.get("reopened_at").is_some_and(|v| v.is_null()));

    assert_eq!(resolve_category("destructive_confirm", None, "").unwrap(), MessageCategory::DestructiveConfirm);

    let awaiting = sessions.join("mirror.awaiting_prompt");
    fs::write(&awaiting, "1\n").unwrap();
    let post = |_u: &str, _b: &[u8], _h: &std::collections::HashMap<String, String>, _t: f64| Ok::<Vec<u8>, ApiError>(b"{}".to_vec());
    assert!(!afleet::transports::telegram::mirror_user_turn_if_needed("mirror", "<system_reminder> hidden", "", None, false, "vps", false, &post));
    assert!(awaiting.is_file(), "system reminder must not clear the awaiting card");

    hooks::update_hooks(|h: &mut IntegrationHooks| {
        h.load_session_metadata = None;
    });
    for (key, val) in saved {
        restore(key, val);
    }
}

fn restore(key: &str, val: Option<String>) {
    match val {
        Some(v) => std::env::set_var(key, v),
        None => std::env::remove_var(key),
    }
}
