//! Offline checks for the Telegram transport. No live Bot API calls.

use std::collections::HashMap;
use std::sync::Mutex;

use afleet::transports::telegram::{
    append_topic_ledger, attach_allow_any_path, audit_telegram_wire, build_context_keyboard,
    build_max_turns_keyboard, build_ready_options_menu, dedicated_topic_id, display_session_label,
    encode_multipart, extract_attachment_paths, forum_topic_title, get_topic_record, load_unclosed_ledger_topics,
    policy_for, post, remember_topic_message, resolve_category, resolve_session_by_topic, route_telegram_update,
    safe_attach_file, schedule_telegram_message_delete, send_telegram, set_fleet_setting, telegram_creds,
    telegram_transmit_allowed, update_bridge, upsert_topic_record, MessageCategory, SendOutcome,
};
use serde_json::{json, Map};

fn env_lock() -> std::sync::MutexGuard<'static, ()> {
    static LOCK: Mutex<()> = Mutex::new(());
    LOCK.lock().unwrap_or_else(|e| e.into_inner())
}

#[test]
fn taxonomy_and_keyboards() {
    assert_eq!(resolve_category("Thought", None, "").unwrap(), MessageCategory::Cognition);
    assert_eq!(
        resolve_category("turn", Some(&json!("micro_signal")), "").unwrap(),
        MessageCategory::MicroSignal
    );
    assert!(resolve_category("turn", Some(&json!("nope")), "").is_err());
    assert_eq!(
        resolve_category("turn", None, "createForumTopic").unwrap(),
        MessageCategory::TopicMutation
    );
    let policy = policy_for(MessageCategory::SessionPanel);
    assert_eq!(policy.default_ttl_s, Some(40.0));
    assert!(policy.track_in_tg_msgs);
    let kb = build_context_keyboard("sess", "abc", "spawn", None);
    let data = kb[0][0].get("callback_data").and_then(|v| v.as_str()).unwrap();
    assert_eq!(data, "opts:sess:abc");
    assert!(build_context_keyboard("arouter-fleet", "abc", "turn", None).is_empty());
    let ready = build_ready_options_menu("s", "", true, Some(false));
    assert_eq!(ready[1][1].get("text").and_then(|v| v.as_str()), Some("unstar \u{2606}"));
    assert_eq!(ready.len(), 3);
    let maxed = build_max_turns_keyboard("s", "sha");
    assert_eq!(maxed.len(), 2);
    assert_eq!(display_session_label("html2L2"), "html2");
    assert_eq!(forum_topic_title("html2L2", "\u{23f3}", "vibing"), "html2 \u{00b7} vibing");
}

#[test]
fn creds_and_transmit_gate() {
    let cfg = json!({"telegram": {"token": "abc", "chat_id": 42}});
    assert_eq!(telegram_creds(&cfg), ("abc".into(), "42".into()));
    assert!(!telegram_transmit_allowed("test-proof-x"));
    assert!(!telegram_transmit_allowed("job-L2"));
    assert!(telegram_transmit_allowed("job-L1"));
    assert!(attach_allow_any_path(None));
}

#[test]
fn topic_registry_and_messages() {
    let dir = tempfile::tempdir().unwrap();
    let meta = dir.path();
    let mut fields = Map::new();
    fields.insert("thread_id".into(), json!(42));
    fields.insert("state".into(), json!("working"));
    let rec = upsert_topic_record("alpha", &fields, meta);
    assert_eq!(rec.get("thread_id").and_then(|v| v.as_i64()), Some(42));
    assert_eq!(get_topic_record("alpha", meta).unwrap().get("session").and_then(|v| v.as_str()), Some("alpha"));
    set_fleet_setting("forward", json!(true), meta);
    remember_topic_message("alpha", 7, Some(42), meta);
    remember_topic_message("alpha", 7, Some(42), meta);
    let text = std::fs::read_to_string(meta.join("alpha.tg_msgs")).unwrap();
    assert_eq!(text.matches("\"id\": 7").count(), 1);
    std::fs::write(meta.join("alpha.tg_topic"), "42\n").unwrap();
    assert_eq!(dedicated_topic_id("alpha", meta), Some(42));
    assert_eq!(resolve_session_by_topic(42), None);
    let _guard = env_lock();
    std::env::set_var("ATOOLS_SESSION_DIR", meta);
    assert_eq!(resolve_session_by_topic(42).as_deref(), Some("alpha"));
    std::env::remove_var("ATOOLS_SESSION_DIR");
}

#[test]
fn ephemeral_roundtrip_and_ledger() {
    let dir = tempfile::tempdir().unwrap();
    schedule_telegram_message_delete(9, 5.0, "panel", Some(100.0), dir.path());
    schedule_telegram_message_delete(9, 2.0, "panel", Some(100.0), dir.path());
    let raw = std::fs::read_to_string(dir.path().join("tg_ephemeral.json")).unwrap();
    assert!(raw.contains("\"id\": 9"));
    assert!(raw.contains("102"));
    let ledger = dir.path().join("topics.jsonl");
    let _guard = env_lock();
    std::env::set_var("ATOOLS_TOPIC_LEDGER_PATH", &ledger);
    append_topic_ledger("created", "-100", 15, "alpha", "Alpha", None);
    let mut extra = Map::new();
    extra.insert("reason".into(), json!("gone"));
    append_topic_ledger("deleted", "-100", 15, "alpha", "", Some(&extra));
    append_topic_ledger("created", "-100", 16, "beta", "Beta", None);
    let open = load_unclosed_ledger_topics(Some("-100"));
    assert!(!open.contains_key(&15));
    assert!(open.contains_key(&16));
    std::env::remove_var("ATOOLS_TOPIC_LEDGER_PATH");
}

#[test]
fn wiretap_redacts_token() {
    let dir = tempfile::tempdir().unwrap();
    let log = dir.path().join("audit.jsonl");
    let _guard = env_lock();
    std::env::set_var("ATOOLS_TELEGRAM_AUDIT_LOG", &log);
    let mut headers = HashMap::new();
    headers.insert("Content-Type".into(), "application/json".into());
    let body = br#"{"chat_id":"1","text":"hi"}"#;
    audit_telegram_wire(
        "https://api.telegram.org/botSECRET/sendMessage",
        body,
        &headers,
        Some(200),
        br#"{"ok":true}"#,
        "",
        "",
    );
    audit_telegram_wire("https://example.invalid/x", b"{}", &headers, Some(200), b"", "", "");
    std::env::remove_var("ATOOLS_TELEGRAM_AUDIT_LOG");
    let text = std::fs::read_to_string(log).unwrap();
    assert!(text.contains("<REDACTED>"));
    assert!(!text.contains("SECRET"));
    assert_eq!(text.lines().count(), 1);
}

#[test]
fn route_respects_chat_and_slash_hook() {
    let _guard = env_lock();
    std::env::set_var("ATOOLS_TG_CHAT_ID", "-100");
    std::env::remove_var("ATOOLS_TG_BOT_TOKEN");
    let foreign = json!({"message": {"chat": {"id": 5}, "text": "/ps"}});
    let post = |_u: &str, _b: &[u8], _h: &HashMap<String, String>, _t: f64| Ok(Vec::new());
    assert_eq!(route_telegram_update(&foreign, &post), "ignored");
    update_bridge(|b| {
        b.handle_slash = Some(std::sync::Arc::new(|cmd, args, _m, _t| format!("{cmd}|{args}")));
    });
    let update = json!({"message": {"chat": {"id": -100}, "message_id": 3, "text": "/ps now"}});
    assert_eq!(route_telegram_update(&update, &post), "/ps|now");
    update_bridge(|b| b.handle_slash = None);
    std::env::remove_var("ATOOLS_TG_CHAT_ID");
}

#[test]
fn send_telegram_uses_mock_post() {
    let dir = tempfile::tempdir().unwrap();
    let _guard = env_lock();
    std::env::set_var("ATOOLS_SESSION_DIR", dir.path());
    std::env::set_var("ATOOLS_TG_BOT_TOKEN", "tok");
    std::env::set_var("ATOOLS_TG_CHAT_ID", "-1001");
    std::env::remove_var("ATOOLS_NOTIFY_DISABLE");
    let post = |_u: &str, body: &[u8], _h: &HashMap<String, String>, _t: f64| {
        let text = String::from_utf8_lossy(body);
        assert!(text.contains("hello"));
        Ok(br#"{"ok":true,"result":{"message_id":77}}"#.to_vec())
    };
    let mut extra = Map::new();
    extra.insert("mode".into(), json!("system"));
    extra.insert("keyboard".into(), json!([]));
    let outcome = send_telegram("arouter-fleet", "sha", "hello", Some(&extra), &post);
    assert_eq!(outcome, SendOutcome::Id(77));
    std::env::remove_var("ATOOLS_TG_BOT_TOKEN");
    std::env::remove_var("ATOOLS_TG_CHAT_ID");
    std::env::remove_var("ATOOLS_SESSION_DIR");
}

#[test]
fn attachments_reject_symlinks_and_proc() {
    let dir = tempfile::tempdir().unwrap();
    let file = dir.path().join("note.txt");
    std::fs::write(&file, b"hello").unwrap();
    let roots = vec![dir.path().to_path_buf()];
    assert_eq!(safe_attach_file(&file, Some(&roots)).as_deref(), Some(file.as_path()));
    let link = dir.path().join("link.txt");
    std::os::unix::fs::symlink(&file, &link).unwrap();
    assert!(safe_attach_file(&link, Some(&roots)).is_none());
    assert!(safe_attach_file(std::path::Path::new("/proc/self/cmdline"), None).is_none());
    let found = extract_attachment_paths(
        &format!("see `{}`", file.display()),
        Some(dir.path().to_str().unwrap()),
    );
    assert_eq!(found.len(), 1);
    let (body, ctype) = encode_multipart(&[("chat_id".into(), "1".into())], "a.txt", b"xyz", "text/plain", "document");
    let text = String::from_utf8(body).unwrap();
    assert!(ctype.contains("multipart/form-data"));
    assert!(text.contains("filename=\"a.txt\""));
    assert!(text.contains("xyz"));
}

#[test]
fn live_telegram_post_is_blocked() {
    let err = post("https://api.telegram.org/botTOK/getMe", b"{}", &HashMap::new(), 1.0).unwrap_err();
    assert!(err.to_string().contains("blocked"));
}
