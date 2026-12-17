//! Idempotent session-finished notification.

use std::sync::OnceLock;

use regex::Regex;
use serde_json::{Map, Value};

use crate::cards::{self, strip_legacy_turn_chrome};
use crate::formatting::excerpt;
use crate::hooks;
use crate::jsonutil::{py_str, py_str_or_empty};
use crate::state::turn_fingerprint;

use super::api::{self, send_bark, send_push};
use super::config::{configured_or_load, display_session_label, load_notify_cfg, telegram_transmit_allowed};
use super::fields::{self, is_session_killed};

fn ansi_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\x1b\[[0-9;]*[A-Za-z]").expect("ansi"))
}

pub fn notify_session_finished(session: &str, exit_code: Option<i64>) -> bool {
    if std::env::var("ATOOLS_NOTIFY_DISABLE").ok().as_deref() == Some("1") || is_session_killed(session) {
        return false;
    }
    let cfg = load_notify_cfg();
    if !configured_or_load(Some(&cfg)) {
        return false;
    }
    let tg_allowed = telegram_transmit_allowed(session);
    let has_existing_topic_pre = fields::dedicated_topic_id(session).is_some()
        || fields::get_topic_record(session).is_some_and(|rec| {
            let state = rec.get("state").and_then(|v| v.as_str()).unwrap_or("");
            let tid = rec.get("thread_id").and_then(crate::jsonutil::py_int).unwrap_or(0);
            state != "purged" && tid > 0
        });
    let stamp = fields::stamp_path(session);
    let flat = fields::session_meta().join(format!("{session}.notified"));
    if stamp.exists() || flat.exists() {
        return false;
    }
    if std::fs::create_dir_all(stamp.parent().unwrap_or(std::path::Path::new("."))).is_ok() {
        let _ = crate::atomic_file::atomic_write_text(&stamp, "1\n");
    } else {
        let _ = std::fs::create_dir_all(flat.parent().unwrap_or(std::path::Path::new(".")));
        let _ = crate::atomic_file::atomic_write_text(&flat, "1\n");
    }
    if !tg_allowed && !has_existing_topic_pre {
        return false;
    }

    let telemetry = hooks::get_session_turn_telemetry(session).and_then(|v| v.as_object().cloned()).unwrap_or_default();
    let sha = telemetry.get("sha").map(py_str).unwrap_or_default();
    let mut final_msg = telemetry.get("last_msg").map(py_str).filter(|s| !s.trim().is_empty());
    if final_msg.is_none() {
        if let Some(path) = hooks::router_log_path(session) {
            if path.is_file() {
                if let Ok(raw) = std::fs::read_to_string(&path) {
                    let cleaned = ansi_re().replace_all(&raw, "");
                    let answer = atools_tmux::pane::extract_pane_answer(&cleaned, "", &[], "");
                    if !answer.trim().is_empty() {
                        final_msg = Some(answer);
                    }
                }
            }
        }
    }
    let exit_code = exit_code.or_else(|| hooks::read_exit_code(session));
    let target = if sha.is_empty() { session.to_string() } else { sha.clone() };
    let sha_s: String = sha.chars().take(8).collect();
    let shown = display_session_label(session);
    let rec = fields::get_topic_record(session).unwrap_or_default();
    let is_starred = rec.get("keep").and_then(|v| v.as_bool()).unwrap_or(false);
    let hijacked = matches!(exit_code, Some(124 | 137));
    if is_starred && hijacked {
        let _ = api::update_forum_topic_status(session, "\u{2b50}\u{fe0f}", "starred", Some(&cfg));
        return true;
    }
    let (status, footer, topic_icon, topic_suffix, mut body) = if hijacked {
        let elapsed = cards::session_run_seconds(session);
        (
            "HIJACKED".to_string(),
            String::new(),
            "\u{1f3f4}\u{200d}\u{2620}\u{fe0f}".to_string(),
            "Hijacked".to_string(),
            super::config::format_hijacked_card(session, elapsed),
        )
    } else if exit_code.is_some_and(|c| c != 0) {
        let code = exit_code.unwrap_or(0);
        (
            format!("exited {code}"),
            format!("Exited ({code}) · {shown} · {}", if sha_s.is_empty() { target.clone() } else { sha_s.clone() }),
            "\u{1f3c1}".into(),
            "Finished".into(),
            String::new(),
        )
    } else {
        (
            "finished".into(),
            format!("Finished \u{1f3c1} · {shown} · {}", if sha_s.is_empty() { target.clone() } else { sha_s.clone() }),
            "\u{1f3c1}".into(),
            "Finished".into(),
            String::new(),
        )
    };
    let (topic_icon, topic_suffix) = if is_starred { ("\u{2b50}\u{fe0f}".into(), "starred".into()) } else { (topic_icon, topic_suffix) };
    let turn_stamp = fields::turn_stamp_path(session);
    if !hijacked && turn_stamp.is_file() && telemetry.get("last_msg").is_some() {
        if let Ok(prev) = std::fs::read_to_string(&turn_stamp) {
            let tel_val = Value::Object(telemetry.clone());
            if prev.trim() == turn_fingerprint(&tel_val) {
                let _ = api::update_forum_topic_status(session, &topic_icon, &topic_suffix, Some(&cfg));
                return true;
            }
        }
    }
    let last_u = py_str_or_empty(telemetry.get("last_user_msg"));
    if !last_u.trim().is_empty() && tg_allowed && !hijacked {
        let _ = api::mirror_user_turn_if_needed(session, last_u.trim(), &sha, None, true, "vps", false);
    }
    let title = format!("arouter {status}: {session}");
    if body.is_empty() {
        body = strip_legacy_turn_chrome(&final_msg.unwrap_or_default());
        if body.trim().is_empty() {
            body = format!("Session {session} {status}.\nOpen with: asessions {target}");
        }
    }
    let has_topic = fields::dedicated_topic_id(session).is_some() || fields::get_topic_record(session).is_some();
    if has_topic {
        let _ = api::update_forum_topic_status(session, &topic_icon, &topic_suffix, Some(&cfg));
    }
    let mut ok = false;
    if tg_allowed && has_topic {
        let mut extra = Map::new();
        extra.insert("mode".into(), Value::String("finished".into()));
        extra.insert("telemetry".into(), Value::Object(telemetry.clone()));
        extra.insert("footer".into(), Value::String(footer.clone()));
        if api::send_telegram(session, &sha, &body, Some(&extra)).is_truthy() {
            ok = true;
            let paths = api::collect_turn_attachments(session, &body);
            let mut doc_extra = Map::new();
            doc_extra.insert("mode".into(), Value::String("finished".into()));
            let _ = api::send_telegram_documents(session, &sha, &paths, Some(&doc_extra));
        }
    }
    if tg_allowed {
        if send_bark(&title, &excerpt(&body, 500), Some(&map_str(&[("session", session), ("copy", &format!("asessions {target}"))]))) {
            ok = true;
        }
        if !cfg.get("url").and_then(|v| v.as_str()).unwrap_or("").trim().is_empty() {
            let tag = if exit_code.is_none() || exit_code == Some(0) { "white_check_mark" } else { "warning" };
            if send_push(&title, &format!("{body}\n\n{footer}"), Some(&map_str(&[("tags", tag), ("session", session)]))) {
                ok = true;
            }
        }
    }
    ok
}

fn map_str(pairs: &[(&str, &str)]) -> Map<String, Value> {
    let mut map = Map::new();
    for (k, v) in pairs {
        map.insert((*k).into(), Value::String((*v).into()));
    }
    map
}
