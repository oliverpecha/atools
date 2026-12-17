//! Swipe-reply inject, pending follow-up queue, and session/sha header parsing.

use std::sync::OnceLock;

use regex::Regex;
use serde_json::{Map, Value};

use crate::core::proc::{self, arouter_bin, run_cmd};
use crate::core::watch_state::{self, gstr};
use crate::core::watcher::{is_goose_session, session_engine, set_topic_phase};
use crate::jsonutil::now_epoch;
use crate::notify::{self, clear_awaiting_prompt_card, react_to_message, send_chat_action};
use crate::state::session_meta_dir;
use atools_tmux::pane::{
    composer_ready_for_inject, composer_ready_for_steer, grok_composer_accepts_followup, pane_looks_idle_at_followup,
    question_overlay_live,
};
use atools_tmux::tmux_io::{capture_pane, inject_live_reply_for_engine, inject_steer_reply, session_alive_for_inject};

fn header_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\[\s*[*`]*([A-Za-z0-9._-]+)[*`]*\s*\|\s*[*`]*([A-Za-z0-9_-]{6,64})[*`]*\s*\]").expect("header"))
}

fn footer_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"·\s*([A-Za-z][A-Za-z0-9._-]{1,80})\s*·\s*([0-9a-fA-F]{7,40})").expect("footer"))
}

pub fn parse_session_sha_header(text: &str) -> (Option<String>, Option<String>) {
    if text.is_empty() {
        return (None, None);
    }
    if let Some(c) = header_re().captures(text) {
        return (c.get(1).map(|m| m.as_str().trim().to_string()), c.get(2).map(|m| m.as_str().trim().to_string()));
    }
    if let Some(c) = footer_re().captures(text) {
        return (c.get(1).map(|m| m.as_str().trim().to_string()), c.get(2).map(|m| m.as_str().trim().to_string()));
    }
    (None, None)
}

fn pending_path(session: &str) -> std::path::PathBuf {
    let dir = session_meta_dir();
    if !crate::state::is_valid_session_key(session) {
        return dir.join(".invalid-session-key.pending_followups");
    }
    dir.join(format!("{session}.pending_followups"))
}

pub fn save_pending(session: &str, sess: &Map<String, Value>) {
    let path = pending_path(session);
    let items: Vec<String> = sess
        .get("pending_followups")
        .and_then(|v| v.as_array())
        .map(|a| a.iter().map(|v| crate::jsonutil::py_str(v).trim().to_string()).filter(|s| !s.is_empty()).collect())
        .unwrap_or_default();
    if items.is_empty() {
        let _ = std::fs::remove_file(path);
        return;
    }
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let _ = crate::atomic_file::atomic_write_text(&path, &serde_json::to_string(&items).unwrap_or_else(|_| "[]".into()));
}

pub fn hydrate_pending(session: &str, sess: &mut Map<String, Value>) {
    if sess.get("pending_loaded").and_then(|v| v.as_bool()).unwrap_or(false) {
        return;
    }
    sess.insert("pending_loaded".into(), Value::Bool(true));
    if sess.get("pending_followups").and_then(|v| v.as_array()).is_some_and(|a| !a.is_empty()) {
        return;
    }
    let Ok(raw) = std::fs::read_to_string(pending_path(session)) else { return };
    let Ok(Value::Array(items)) = serde_json::from_str::<Value>(&raw) else { return };
    let q: Vec<Value> = items.into_iter().map(|v| crate::jsonutil::py_str(&v)).filter(|s| !s.trim().is_empty()).map(Value::String).collect();
    if !q.is_empty() {
        sess.insert("pending_followups".into(), Value::Array(q));
    }
}

pub fn arm_live_followup(sess: &mut Map<String, Value>, text: &str) {
    sess.insert("await_assistant".into(), Value::Bool(true));
    sess.insert("armed_at".into(), crate::jsonutil::json_f64(now_epoch()));
    let fp = gstr(sess, "fp");
    let notified = gstr(sess, "notified_fp");
    let marker = if !fp.is_empty() { fp } else if !notified.is_empty() { notified } else { "pending".into() };
    sess.insert("await_change_from".into(), Value::String(marker));
    let turns = sess.get("last_seen_user_turns").and_then(crate::jsonutil::py_int).unwrap_or(0);
    sess.insert("armed_user_turns".into(), Value::from(turns));
    sess.remove("idle_since");
    sess.insert("last_tg_user_prompt".into(), Value::String(text.trim().to_string()));
}

pub fn queue_followup(sess: &mut Map<String, Value>, text: &str, session: &str) {
    let payload = text.trim();
    if payload.is_empty() {
        return;
    }
    let mut q = sess.get("pending_followups").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    if q.last().and_then(|v| v.as_str()) != Some(payload) {
        q.push(Value::String(payload.into()));
    }
    sess.insert("pending_followups".into(), Value::Array(q));
    sess.remove("pending_followup");
    if !session.is_empty() {
        save_pending(session, sess);
    }
}

pub fn flush_pending_followup(session: &str, sess: &mut Map<String, Value>, _sha: &str) -> bool {
    let mut q = sess.get("pending_followups").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    if q.is_empty() {
        let legacy = gstr(sess, "pending_followup");
        sess.remove("pending_followup");
        if legacy.is_empty() {
            return false;
        }
        q.push(Value::String(legacy));
    }
    let pending = q.first().map(crate::jsonutil::py_str).unwrap_or_default();
    let pending = pending.trim().to_string();
    if pending.is_empty() {
        q.remove(0);
        sess.insert("pending_followups".into(), Value::Array(q));
        save_pending(session, sess);
        return false;
    }
    let pane_txt = capture_pane(session);
    let goose = is_goose_session(session, &pane_txt);
    let eng = if goose { "goose".into() } else { session_engine(session) };
    let is_grok = matches!(eng.as_str(), "grok" | "grok-cli");
    let grok_live = is_grok && grok_composer_accepts_followup(&pane_txt);
    let ready = if goose || is_grok {
        pane_looks_idle_at_followup(&pane_txt, if goose { "goose" } else { eng.as_str() }) || grok_live
    } else {
        composer_ready_for_inject(&pane_txt, &eng)
    };
    if !ready || !inject_live_reply_for_engine(session, &pending, Some(eng.as_str())) {
        return false;
    }
    let meta_engine = if matches!(eng.as_str(), "" | "cursor" | "cursor-agent") { String::new() } else { eng.clone() };
    let logged = if !meta_engine.is_empty() {
        meta_engine
    } else if goose {
        "goose".into()
    } else {
        "grok".into()
    };
    crate::supervisor::fleet_log(&format!(
        "pending followup flushed session={session} engine={logged} len={}",
        pending.len()
    ));
    q.remove(0);
    if q.is_empty() {
        sess.remove("pending_followups");
    } else {
        sess.insert("pending_followups".into(), Value::Array(q));
    }
    save_pending(session, sess);
    arm_live_followup(sess, &pending);
    true
}

pub fn spawn_resume_reply(sha: &str, text: &str, full_id: Option<&str>) -> bool {
    if text.trim().is_empty() {
        return false;
    }
    let resolved = full_id.filter(|s| !s.is_empty()).unwrap_or(sha);
    if resolved.is_empty() || resolved == "-" {
        return false;
    }
    let argv = vec![arouter_bin(), "resume".into(), "--detach".into(), resolved.into(), text.into()];
    matches!(run_cmd(&argv, std::time::Duration::from_secs(30), None), Ok((0, _, _)))
}

pub fn handle_swipe_reply(session: &str, sha: &str, text: &str, message_id: Option<i64>) -> String {
    if session_alive_for_inject(session) {
        let mut state = watch_state::lock_watch();
        let sess = watch_state::ensure_sess(&mut state, session);
        hydrate_pending(session, sess);
        sess.insert("last_tg_user_prompt".into(), Value::String(text.trim().into()));
        let _ = notify::remember_user_prompt(session, text);
        let _ = clear_awaiting_prompt_card(session);
        let _ = set_topic_phase(session, sess, "\u{23f3}", "vibing");
        let pane_txt = capture_pane(session);
        let goose = is_goose_session(session, &pane_txt);
        let eng = if goose { "goose".into() } else { session_engine(session) };
        let is_grok = matches!(eng.as_str(), "grok" | "grok-cli");
        let question_live = question_overlay_live(&pane_txt);
        let grok_live = is_grok && grok_composer_accepts_followup(&pane_txt);
        let busy = if question_live {
            false
        } else if goose {
            !pane_looks_idle_at_followup(&pane_txt, "goose")
        } else if is_grok {
            !(pane_looks_idle_at_followup(&pane_txt, &eng) || grok_live)
        } else {
            !composer_ready_for_inject(&pane_txt, &eng)
        };
        if busy {
            if !goose && composer_ready_for_steer(&pane_txt) && inject_steer_reply(session, text) {
                arm_live_followup(sess, text);
                ack(session, message_id);
                return "steered".into();
            }
            queue_followup(sess, text, session);
            ack(session, message_id);
            return "queued".into();
        }
        arm_live_followup(sess, text);
        if inject_live_reply_for_engine(session, text, Some(eng.as_str())) {
            ack(session, message_id);
            return "live".into();
        }
        queue_followup(sess, text, session);
        return "queued".into();
    }
    if proc::list_active_names().iter().any(|n| n == session) {
        let _ = proc::kill_session(session);
    }
    let full_id = notify::get_topic_record(session).and_then(|r| r.get("full_id").map(crate::jsonutil::py_str)).unwrap_or_default();
    let target = if sha.is_empty() || sha == "-" { session } else { sha };
    let resume_key = if full_id.is_empty() { target } else { full_id.as_str() };
    if spawn_resume_reply(target, text, if full_id.is_empty() { None } else { Some(full_id.as_str()) }) {
        if let Some(id) = message_id {
            let _ = react_to_message(id, "\u{1f525}", None);
        }
        if notify::bind_resumed_topic(session, resume_key, None).is_none() {
            let _ = notify::reopen_forum_topic(session, "\u{1f504}", "Reopened", None);
        }
        let short: String = resume_key.chars().take(8).collect();
        let _ = notify::send_telegram(session, sha, &format!("\u{25b6}\u{fe0f} Resumed `{short}` with your follow-up."), Some(&mode_map("spawn")));
        return "resume".into();
    }
    let _ = notify::send_telegram(session, sha, &format!("\u{26a0}\u{fe0f} Could not resume `{session}` — agent missing or spawn failed. Try again."), Some(&mode_map("spawn")));
    "resume-failed".into()
}

fn ack(session: &str, message_id: Option<i64>) {
    if let Some(id) = message_id {
        let _ = react_to_message(id, "\u{26a1}", None);
    }
    let _ = send_chat_action(session, "typing", None);
}

fn mode_map(mode: &str) -> Map<String, Value> {
    let mut m = Map::new();
    m.insert("mode".into(), Value::String(mode.into()));
    m
}

pub fn send_telegram_cmd(session: &str, sha: &str, text: &str, extra: Option<&Map<String, Value>>) -> crate::transports::telegram::SendOutcome {
    notify::send_telegram(session, sha, text, extra)
}
