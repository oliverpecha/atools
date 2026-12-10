//! Offline mirrors of `test_uat_regression_fixes.py` (e190fe8 + a28311f).

use std::collections::HashMap;
use std::ffi::OsString;
use std::sync::{Arc, Mutex};

use serde_json::{json, Map, Value};

use crate::core::commands::{format_sessions_card, handle_callback, handle_sessions_pick};
use crate::core::proc::set_running_sessions_fn;
use crate::core::watcher::{set_watch_capture_fn, set_watch_flush_fn, watch_turns_once};
use crate::daemon::route_non_help;
use crate::formatting::{chunk_text, markdown_to_telegram_html};
use crate::hooks;
use crate::jsonutil::{json_f64, py_float};
use crate::notify::{self, notify_main};
use crate::timeouts::DEFAULT_TIMEOUTS;
use crate::transports::telegram::{
    clear_forum_topic_messages, collect_turn_attachments, load_topic_message_ids, remember_topic_message, reopen_forum_topic,
    send_telegram, ApiError, SendOutcome,
};

fn restore(name: &str, prev: Option<String>) {
    match prev {
        Some(value) => std::env::set_var(name, value),
        None => std::env::remove_var(name),
    }
}

#[test]
fn markdown_escapes_angles_in_blockquotes_and_spans() {
    let md = "`demo` •\nremoved after letting it go 💨\n\n> Use `OnceLock<Regex>` or OnceLock<Regex> and as_chunks::<4>()\n> WAVE3B FAILED | <reason>\n**bold <tag>** *ital <tag>* ~~strike <tag>~~";
    let html = markdown_to_telegram_html(md);
    assert!(!html.contains("<reason>"));
    assert!(html.contains("&lt;reason&gt;"));
    assert!(html.contains("&lt;Regex&gt;"));
    assert!(html.contains("&lt;4&gt;"));
    assert!(html.contains("<b>bold &lt;tag&gt;</b>"));
    assert!(html.contains("<i>ital &lt;tag&gt;</i>"));
    assert!(html.contains("<s>strike &lt;tag&gt;</s>"));
    assert!(html.contains("<blockquote>") && html.contains("</blockquote>"));
}

#[test]
fn chunk_text_balances_code_fences() {
    let mut lines = vec![
        "from __future__ import annotations".to_string(),
        "class Demo:".into(),
        "    def __init__(self) -> None:".into(),
        "        self.x = 1".into(),
    ];
    for i in 0..45 {
        lines.push(format!("    # padding line {i:03} {}", "x".repeat(60)));
    }
    let md = format!("Intro text.\n\n```python\n{}\n```\n\nOutro with `__init__`.", lines.join("\n"));
    let chunks = chunk_text(&md, 1200);
    assert!(chunks.len() >= 2, "chunks={}", chunks.len());
    for ch in &chunks {
        let fences = ch.lines().filter(|ln| ln.trim_start().starts_with("```")).count();
        assert_eq!(fences % 2, 0, "unbalanced fences: {}", &ch[..ch.len().min(120)]);
        let html = markdown_to_telegram_html(ch);
        assert!(!html.contains("<b>future</b>"), "{html}");
        assert!(!html.contains("<b>init</b>"), "{html}");
    }
}

#[test]
fn fleet_options_ttl_defaults_to_15s() {
    assert_eq!(DEFAULT_TIMEOUTS.fleet_options_ttl_s, 15.0);
}

#[test]
fn send_telegram_keeps_reply_markup_on_html_fallback() {
    let _guard = crate::test_env::lock();
    let prev_disable = std::env::var("ATOOLS_NOTIFY_DISABLE").ok();
    let prev_token = std::env::var("ATOOLS_TG_BOT_TOKEN").ok();
    let prev_chat = std::env::var("ATOOLS_TG_CHAT_ID").ok();
    std::env::remove_var("ATOOLS_NOTIFY_DISABLE");
    std::env::set_var("ATOOLS_TG_BOT_TOKEN", "T");
    std::env::set_var("ATOOLS_TG_CHAT_ID", "-1001");
    let calls = Mutex::new(Vec::<Value>::new());
    let post = |_: &str, body: &[u8], _: &HashMap<String, String>, _: f64| {
        let payload: Value = serde_json::from_slice(body).unwrap_or(Value::Null);
        let n = {
            let mut guard = calls.lock().unwrap_or_else(|e| e.into_inner());
            guard.push(payload);
            guard.len()
        };
        if n == 1 {
            Err(ApiError::http(
                400,
                br#"{"ok":false,"error_code":400,"description":"Bad Request: can't parse entities"}"#.to_vec(),
            ))
        } else {
            Ok(br#"{"ok":true,"result":{"message_id":77}}"#.to_vec())
        }
    };
    let kb = json!([[{"text": "▶️ resume", "callback_data": "reopen:s1:-"}]]);
    let mut extra = Map::new();
    extra.insert("mode".into(), Value::String("system".into()));
    extra.insert("keyboard".into(), kb.clone());
    let mid = send_telegram("arouter-fleet", "-", "bad <tag>", Some(&extra), &post);
    restore("ATOOLS_NOTIFY_DISABLE", prev_disable);
    restore("ATOOLS_TG_BOT_TOKEN", prev_token);
    restore("ATOOLS_TG_CHAT_ID", prev_chat);
    assert_eq!(mid, SendOutcome::Id(77));
    let calls = calls.into_inner().unwrap_or_else(|e| e.into_inner());
    assert_eq!(calls.len(), 2);
    assert!(calls[1].get("parse_mode").is_none());
    assert_eq!(calls[1].get("reply_markup"), Some(&json!({"inline_keyboard": kb})));
}

#[test]
fn delete_prunes_undeletable_ids_across_general_files() {
    let _guard = crate::test_env::lock();
    let dir = tempfile::tempdir().expect("temp");
    let prev = std::env::var("ATOOLS_SESSION_DIR").ok();
    std::env::set_var("ATOOLS_SESSION_DIR", dir.path());
    remember_topic_message("arouter-fleet", 101, Some(0), dir.path());
    remember_topic_message("other-sess", 202, Some(0), dir.path());
    let cfg = json!({"telegram": {"bot_token": "T", "chat_id": "1"}});
    let post = |_: &str, _: &[u8], _: &HashMap<String, String>, _: f64| {
        Err(ApiError::http(
            400,
            br#"{"ok":false,"error_code":400,"description":"Bad Request: message can't be deleted"}"#.to_vec(),
        ))
    };
    let deleted = clear_forum_topic_messages("arouter-fleet", &[], Some(&cfg), &post);
    let fleet_ids = load_topic_message_ids("arouter-fleet", dir.path());
    let other_ids = load_topic_message_ids("other-sess", dir.path());
    restore("ATOOLS_SESSION_DIR", prev);
    assert_eq!(deleted, 2);
    assert!(fleet_ids.is_empty(), "{fleet_ids:?}");
    assert!(other_ids.is_empty(), "{other_ids:?}");
}

#[test]
fn reopen_dead_topic_purges_and_reopened_at_wins_clamp() {
    let _guard = crate::test_env::lock();
    let dir = tempfile::tempdir().expect("temp");
    let prev = std::env::var("ATOOLS_SESSION_DIR").ok();
    std::env::set_var("ATOOLS_SESSION_DIR", dir.path());
    let now = 2_000_000_000.0;
    let old_ts = now - 80_000.0;
    let mut rec = Map::new();
    rec.insert("session".into(), Value::String("old-sess".into()));
    rec.insert("thread_id".into(), Value::from(999));
    rec.insert("state".into(), Value::String("working".into()));
    rec.insert("last_active_at".into(), json_f64(now));
    rec.insert("reopened_at".into(), json_f64(now));
    notify::upsert_topic_record("old-sess", &rec);
    hooks::update_hooks(|h| {
        h.get_session_turn_telemetry = Some(Arc::new(move |_| Some(json!({"sha": "old-sess", "mtime": old_ts}))));
    });
    let clamped = crate::transports::telegram::clamp_stale_topic_timestamps("old-sess", Some(rec), dir.path());
    let kept = clamped.get("last_active_at").and_then(py_float).unwrap_or(0.0);
    let urls = Mutex::new(Vec::<String>::new());
    let cfg = json!({"telegram": {"bot_token": "T", "chat_id": "1"}});
    let post = |url: &str, _: &[u8], _: &HashMap<String, String>, _: f64| {
        urls.lock().unwrap_or_else(|e| e.into_inner()).push(url.to_string());
        Err(ApiError::http(
            400,
            br#"{"ok":false,"error_code":400,"description":"Bad Request: MESSAGE_THREAD_NOT_FOUND"}"#.to_vec(),
        ))
    };
    let ok = reopen_forum_topic("old-sess", "\u{1f504}", "Reopened", Some(&cfg), &post);
    let state = notify::get_topic_record("old-sess").and_then(|r| r.get("state").and_then(|v| v.as_str()).map(str::to_string));
    let urls = urls.into_inner().unwrap_or_else(|e| e.into_inner());
    hooks::update_hooks(|h| h.get_session_turn_telemetry = None);
    restore("ATOOLS_SESSION_DIR", prev);
    assert_eq!(kept, now);
    assert!(!ok);
    assert!(urls.iter().all(|u| !u.contains("editForumTopic")), "{urls:?}");
    assert_eq!(state.as_deref(), Some("purged"));
}

#[test]
fn reconciler_floors_idle_sweep_at_reopened_at() {
    let _guard = crate::test_env::lock();
    let dir = tempfile::tempdir().expect("temp");
    let prev = std::env::var("ATOOLS_SESSION_DIR").ok();
    std::env::set_var("ATOOLS_SESSION_DIR", dir.path());
    let now = crate::jsonutil::now_epoch();
    let old = now - 80_000.0;
    let mut fields = Map::new();
    fields.insert("state".into(), Value::String("closed".into()));
    fields.insert("closed_at".into(), json_f64(old));
    fields.insert("last_active_at".into(), json_f64(old));
    fields.insert("reopened_at".into(), json_f64(now));
    fields.insert("thread_id".into(), Value::from(0));
    notify::upsert_topic_record("reopen-guard", &fields);
    let report = crate::core::reconcile_forum_topics(Some(now), None, 0);
    let state = notify::get_topic_record("reopen-guard").and_then(|r| r.get("state").and_then(|v| v.as_str()).map(str::to_string));
    restore("ATOOLS_SESSION_DIR", prev);
    assert!(!report.purged.iter().any(|s| s == "reopen-guard"), "{report:?}");
    assert_eq!(state.as_deref(), Some("closed"));
}

#[test]
fn purged_pick_reopens_with_reopened_at() {
    let _guard = crate::test_env::lock();
    let dir = tempfile::tempdir().expect("temp");
    let prev = std::env::var("ATOOLS_SESSION_DIR").ok();
    let prev_token = std::env::var("ATOOLS_TG_BOT_TOKEN").ok();
    std::env::set_var("ATOOLS_SESSION_DIR", dir.path());
    std::env::remove_var("ATOOLS_TG_BOT_TOKEN");
    let mut fields = Map::new();
    fields.insert("state".into(), Value::String("purged".into()));
    fields.insert("thread_id".into(), Value::from(0));
    notify::upsert_topic_record("pick-sess", &fields);
    let catalog = json!({
        "main": [{"session": "pick-sess", "sha": "abc", "open": false, "thread_id": 0}],
        "sub": [],
        "history": []
    });
    format_sessions_card(catalog.as_object(), None);
    assert_eq!(handle_sessions_pick(1), "go-reopen");
    let rec = notify::get_topic_record("pick-sess").unwrap_or_default();
    restore("ATOOLS_SESSION_DIR", prev);
    restore("ATOOLS_TG_BOT_TOKEN", prev_token);
    assert_eq!(rec.get("state").and_then(|v| v.as_str()), Some("working"));
    assert!(rec.get("reopened_at").and_then(py_float).unwrap_or(0.0) > 0.0);
    assert_eq!(rec.get("manual_attach").and_then(|v| v.as_bool()), Some(true));
}

#[test]
fn explicit_tg_attach_directive_only() {
    let _guard = crate::test_env::lock();
    let dir = tempfile::tempdir().expect("temp");
    let prev_dir = std::env::var("ATOOLS_SESSION_DIR").ok();
    let prev_auto = std::env::var("ATOOLS_TG_AUTO_ATTACH_PATHS").ok();
    std::env::set_var("ATOOLS_SESSION_DIR", dir.path());
    std::env::remove_var("ATOOLS_TG_AUTO_ATTACH_PATHS");
    let report = dir.path().join("uat8_report.txt");
    let prose = dir.path().join("hostname.txt");
    std::fs::write(&report, "line1\nline2\nline3\n").unwrap();
    std::fs::write(&prose, "MochiClaw\n").unwrap();
    let text = format!("Summary written and mentioned {} in prose only.\n\n.tg_attach {}\n", prose.display(), report.display());
    let files = collect_turn_attachments("uat8-sess", &text);
    restore("ATOOLS_SESSION_DIR", prev_dir);
    restore("ATOOLS_TG_AUTO_ATTACH_PATHS", prev_auto);
    assert_eq!(files.len(), 1, "{files:?}");
    assert_eq!(files[0].file_name().and_then(|s| s.to_str()), Some("uat8_report.txt"));
}

#[test]
fn star_toggle_and_kill_abort_buttons() {
    let _guard = crate::test_env::lock();
    let dir = tempfile::tempdir().expect("temp");
    let log = dir.path().join("audit.jsonl");
    let prevs = ["ATOOLS_SESSION_DIR", "ATOOLS_TG_BOT_TOKEN", "ATOOLS_TG_CHAT_ID", "ATOOLS_TELEGRAM_AUDIT_LOG", "ATOOLS_NOTIFY_DISABLE"]
        .map(|k| (k, std::env::var(k).ok()));
    std::env::set_var("ATOOLS_SESSION_DIR", dir.path());
    std::env::set_var("ATOOLS_TG_BOT_TOKEN", "T");
    std::env::set_var("ATOOLS_TG_CHAT_ID", "-1001");
    std::env::set_var("ATOOLS_TELEGRAM_AUDIT_LOG", &log);
    std::env::remove_var("ATOOLS_NOTIFY_DISABLE");
    std::fs::write(dir.path().join("uat2-l1.tg_topic"), "42\n").unwrap();
    assert_eq!(handle_callback("star:uat2-l1", None, None), "star");
    assert_eq!(handle_callback("star:uat2-l1", None, None), "star");
    std::fs::write(dir.path().join("uat9-sess.tg_topic"), "43\n").unwrap();
    let _ = notify::begin_telegram_kill("uat9-sess", "64e83bdd");
    let mut killed = Map::new();
    killed.insert("state".into(), Value::String("killed".into()));
    killed.insert("close_kind".into(), Value::String("kill".into()));
    killed.insert("thread_id".into(), Value::from(43));
    notify::upsert_topic_record("uat9-sess", &killed);
    assert_eq!(handle_callback("abort:uat9-sess", None, None), "abort");
    let after = notify::get_topic_record("uat9-sess").unwrap_or_default();
    let audit = std::fs::read_to_string(&log).unwrap_or_default();
    for (k, prev) in prevs {
        restore(k, prev);
    }
    assert!(audit.contains("unstar"), "{audit}");
    assert!(audit.contains("\\u2b50"), "{audit}");
    assert!(audit.contains("abort:uat9-sess"), "{audit}");
    assert!(audit.contains("Aborted topic removal"), "{audit}");
    assert!(!audit.contains("Resumed"), "{audit}");
    assert_eq!(after.get("state").and_then(|v| v.as_str()), Some("working"));
}

#[test]
fn confirm_copy_mentions_auto_cancel() {
    let _guard = crate::test_env::lock();
    let dir = tempfile::tempdir().expect("temp");
    let log = dir.path().join("audit.jsonl");
    let prevs = ["ATOOLS_SESSION_DIR", "ATOOLS_TG_BOT_TOKEN", "ATOOLS_TG_CHAT_ID", "ATOOLS_TELEGRAM_AUDIT_LOG"]
        .map(|k| (k, std::env::var(k).ok()));
    std::env::set_var("ATOOLS_SESSION_DIR", dir.path());
    std::env::set_var("ATOOLS_TG_BOT_TOKEN", "T");
    std::env::set_var("ATOOLS_TG_CHAT_ID", "-1001");
    std::env::set_var("ATOOLS_TELEGRAM_AUDIT_LOG", &log);
    assert!(handle_callback("fleetopt:remove_inactive_confirm", Some(5), None).starts_with("fleetopt:remove_inactive_confirm"));
    assert!(handle_callback("fleetopt:remove_all_confirm", Some(6), None).starts_with("fleetopt:remove_all_confirm"));
    let audit = std::fs::read_to_string(&log).unwrap_or_default();
    for (k, prev) in prevs {
        restore(k, prev);
    }
    assert!(audit.contains("Tap confirm before timeout"), "{audit}");
}

#[test]
fn watcher_flushes_pending_on_idle_pane_before_first_turn() {
    let _guard = crate::test_env::lock();
    let flushed = Arc::new(Mutex::new(Vec::<(String, Value)>::new()));
    let slot = flushed.clone();
    set_watch_capture_fn(Some(Arc::new(|_| "→ Plan, search, build anything".into())));
    set_watch_flush_fn(Some(Arc::new(move |session, st, _sha| {
        let q = st.get("pending_followups").cloned().unwrap_or(Value::Null);
        slot.lock().unwrap_or_else(|e| e.into_inner()).push((session.to_string(), q));
        true
    })));
    set_running_sessions_fn(Some(Arc::new(|| {
        vec![json!({"session": "cursor-wizard", "name": "cursor-wizard", "engine": "cursor"})]
    })));
    hooks::update_hooks(|h| {
        h.get_session_turn_telemetry = Some(Arc::new(|_| {
            Some(json!({"sha": "abc12345", "last_role": "", "last_msg": "", "turn": 0}))
        }));
    });
    let mut state = std::collections::HashMap::new();
    let mut sess = Map::new();
    sess.insert("pending_followups".into(), json!(["What is the darkest color in earth"]));
    state.insert("cursor-wizard".into(), sess);
    watch_turns_once(Some(1000.0), 0.0, Some(&mut state), false);
    set_watch_capture_fn(None);
    set_watch_flush_fn(None);
    set_running_sessions_fn(None);
    hooks::update_hooks(|h| h.get_session_turn_telemetry = None);
    let flushed = flushed.lock().unwrap_or_else(|e| e.into_inner()).clone();
    assert_eq!(
        flushed,
        vec![(
            "cursor-wizard".into(),
            json!(["What is the darkest color in earth"])
        )]
    );
}

#[test]
fn rejects_non_utf8_and_unrecognized_top_level_args() {
    let _guard = crate::test_env::lock();
    let prev = std::env::var("ATOOLS_NOTIFY_DISABLE").ok();
    std::env::set_var("ATOOLS_NOTIFY_DISABLE", "1");
    use std::os::unix::ffi::OsStringExt;
    let bad = OsString::from_vec(vec![0x61, 0xff]);
    assert_eq!(route_non_help(&[OsString::from("afleet"), bad.clone()]).unwrap_err(), 2);
    assert_eq!(notify_main(&[OsString::from("notify"), bad]), 2);
    assert_eq!(route_non_help(&[OsString::from("afleet"), OsString::from("--bogus")]).unwrap_err(), 2);
    assert_eq!(route_non_help(&[OsString::from("afleet"), OsString::from("not-a-command")]).unwrap_err(), 2);
    assert!(route_non_help(&[OsString::from("afleet")]).is_ok());
    assert_eq!(
        notify_main(&[
            OsString::from("notify"),
            OsString::from("announce-started"),
            OsString::from("demo-label"),
            OsString::from("hello"),
        ]),
        0
    );
    assert_eq!(notify_main(&[OsString::from("notify"), OsString::from("--announce-started")]), 2);
    restore("ATOOLS_NOTIFY_DISABLE", prev);
}
