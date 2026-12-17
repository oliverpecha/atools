//! One pass over running sessions: mirror prompts, overlays, then Ready.

use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex};

use serde_json::{Map, Value};

use crate::core::proc::get_running_sessions;
use crate::core::watch_state::{self, ensure_sess, gint, gstr};
use crate::core::FLEET_SESSION_NAME;
use crate::jsonutil::{json_f64, now_epoch, py_int, py_str};
use crate::state::{outbox_has, ready_outbox_id};
use atools_tmux::pane::{
    approval_overlay_live, extract_pane_answer, extract_pane_error, is_retryable_rate_limit_error, pane_approval_rejected,
    pane_looks_idle_at_followup, question_overlay_live,
};
use atools_tmux::tmux_io::{capture_pane, inject_live_reply, unstall_approval_prompt};

use super::helpers::{
    auto_approve_overlays_enabled, fingerprint_turn, get_telemetry, is_goose_session, is_prompt_echo, is_usable_turn_text,
    mirror_user_prompt, notify_turn, transcript_still_writing,
};
use super::grok_cards::{emit_grok_pane_milestones, grok_milestone_hold};
use super::milestones::{emit_kind_feedback, emit_native_thoughts, emit_plan_status, emit_processing_feedback, flush_unposted_milestones_before_ready};
use super::overlays::{emit_approval_status, emit_question_status};
use super::{pane_since_prompt, rate_limit_backoff};

type CaptureFn = Arc<dyn Fn(&str) -> String + Send + Sync>;
type FlushFn = Arc<dyn Fn(&str, &Map<String, Value>, &str) -> bool + Send + Sync>;

fn capture_slot() -> &'static Mutex<Option<CaptureFn>> {
    static SLOT: Mutex<Option<CaptureFn>> = Mutex::new(None);
    &SLOT
}

fn flush_slot() -> &'static Mutex<Option<FlushFn>> {
    static SLOT: Mutex<Option<FlushFn>> = Mutex::new(None);
    &SLOT
}

#[cfg(test)]
pub(crate) fn set_watch_capture_fn(f: Option<CaptureFn>) {
    *capture_slot().lock().unwrap_or_else(|e| e.into_inner()) = f;
}

#[cfg(test)]
pub(crate) fn set_watch_flush_fn(f: Option<FlushFn>) {
    *flush_slot().lock().unwrap_or_else(|e| e.into_inner()) = f;
}

fn capture_watch(session: &str) -> String {
    if let Some(f) = capture_slot().lock().unwrap_or_else(|e| e.into_inner()).clone() {
        return f(session);
    }
    capture_pane(session)
}

fn flush_watch(session: &str, sess: &mut Map<String, Value>, sha: &str) -> bool {
    if let Some(f) = flush_slot().lock().unwrap_or_else(|e| e.into_inner()).clone() {
        return f(session, sess, sha);
    }
    crate::core::commands::flush_pending_followup(session, sess, sha)
}

fn flush_queued_boot(session: &str, sess: &mut Map<String, Value>, sha: &str) {
    crate::core::commands::hydrate_pending(session, sess);
    let queued = sess.get("pending_followups").and_then(|v| v.as_array()).is_some_and(|a| !a.is_empty())
        || sess.get("pending_followup").and_then(|v| v.as_str()).is_some_and(|s| !s.is_empty());
    if queued {
        let _ = flush_watch(session, sess, sha);
    }
}

pub fn watch_turns_once(
    now: Option<f64>,
    idle_grace: f64,
    state: Option<&mut HashMap<String, Map<String, Value>>>,
    reconcile: bool,
) -> Vec<String> {
    let mut owned;
    let state = match state {
        Some(map) => map,
        None => {
            owned = watch_state::lock_watch();
            &mut *owned
        }
    };
    let ts = now.unwrap_or_else(now_epoch);
    if reconcile {
        let _ = crate::core::reconcile_forum_topics(Some(ts), None, 0);
    }
    let mut notified = Vec::new();
    let mut seen = HashSet::new();
    for entry in get_running_sessions() {
        let Some(entry) = entry.as_object() else { continue };
        let session = entry.get("session").or_else(|| entry.get("name")).map(py_str).unwrap_or_default();
        if session.is_empty() || session == FLEET_SESSION_NAME {
            continue;
        }
        seen.insert(session.clone());
        if !crate::notify::telegram_transmit_allowed(&session) {
            continue;
        }
        let sess = ensure_sess(state, &session);
        crate::core::commands::hydrate_pending(&session, sess);
        let mut eng = gstr(entry, "engine").to_ascii_lowercase();
        let pane_txt = capture_watch(&session);
        if eng.is_empty() && is_goose_session(&session, &pane_txt) {
            eng = "goose".into();
        }
        let pane_idle = pane_looks_idle_at_followup(&pane_txt, &eng);
        let mut telemetry = get_telemetry(&session, &eng);
        if eng.is_empty() {
            eng = gstr(&telemetry, "engine").to_ascii_lowercase();
        }
        let mut cur_user_turns = telemetry.get("user_turns").and_then(py_int).unwrap_or(0);
        let init_prompt = gstr(entry, "prompt");
        let followup = gstr(entry, "followup");
        let resumed_from = gstr(entry, "resumed_from");
        if gstr(&telemetry, "last_user_msg").is_empty() {
            if !followup.is_empty() {
                telemetry.insert("last_user_msg".into(), Value::String(followup.clone()));
            } else if !init_prompt.is_empty() && resumed_from.is_empty() {
                telemetry.insert("last_user_msg".into(), Value::String(init_prompt.clone()));
            }
        }
        if let Some(tg) = sess.get("last_tg_user_prompt").cloned() {
            telemetry.insert("last_tg_user_prompt".into(), tg);
        }
        let mut last_role = gstr(&telemetry, "last_role");
        let armed = sess.get("armed_user_turns").and_then(py_int);
        if armed.is_some() && cur_user_turns > armed.unwrap_or(0) && last_role == "assistant" && telemetry.get("turn_bubbles").and_then(|v| v.as_array()).is_some_and(|a| !a.is_empty()) {
            sess.remove("await_change_from");
        }
        sess.insert("last_seen_user_turns".into(), Value::from(cur_user_turns));
        if let Some(bubbles) = telemetry.get("turn_bubbles").and_then(|v| v.as_array()) {
            if let Some(last) = bubbles.last() {
                telemetry.insert("last_msg".into(), last.clone());
            }
        }
        let tg_prompt = gstr(sess, "last_tg_user_prompt");
        let user_prompt = if !tg_prompt.is_empty() {
            tg_prompt.clone()
        } else {
            let last_u = gstr(&telemetry, "last_user_msg");
            if !last_u.is_empty() { last_u } else if !followup.is_empty() { followup.clone() } else { init_prompt.clone() }
        };
        mirror_turns(sess, &session, cur_user_turns, &init_prompt, &resumed_from, &telemetry, &tg_prompt);
        let live_pane = pane_since_prompt(&pane_txt, &user_prompt);
        let overlay = approval_overlay_live(&live_pane);
        let question = question_overlay_live(&live_pane) || question_overlay_live(&pane_txt);
        if emit_approval_status(&session, &live_pane, sess, &telemetry) {
            emit_kind_feedback(&session, sess, ts, "approval");
        }
        let qpane = if question_overlay_live(&live_pane) { &live_pane } else { &pane_txt };
        if emit_question_status(&session, qpane, sess, &telemetry) {
            emit_kind_feedback(&session, sess, ts, "question");
        }
        if overlay && auto_approve_overlays_enabled() {
            let _ = unstall_approval_prompt(&session, Some(sess));
        }
        if (overlay && !pane_approval_rejected(&live_pane)) || question {
            sess.remove("idle_since");
            busy_tick(&session, sess, &telemetry, &pane_txt, &user_prompt, ts, &eng);
            continue;
        }
        if let Some(handled) = rate_limit(&session, sess, &mut telemetry, &pane_txt, &user_prompt, pane_idle, &mut last_role, &mut cur_user_turns, ts, &eng) {
            if handled {
                continue;
            }
        }
        if crate::notify::is_awaiting_initial_prompt(&session) && cur_user_turns <= 0 && init_prompt.is_empty() && tg_prompt.is_empty() && !sess.get("await_assistant").and_then(|v| v.as_bool()).unwrap_or(false) {
            sess.remove("idle_since");
            continue;
        }
        if is_goose_session(&session, &pane_txt) && pane_idle && gstr(&telemetry, "last_msg").is_empty() && last_role != "assistant" {
            let scraped = extract_pane_answer(&pane_txt, &user_prompt, &[], &eng);
            if !scraped.is_empty() && !is_prompt_echo(&scraped, &user_prompt) {
                last_role = "assistant".into();
                telemetry.insert("last_role".into(), Value::String("assistant".into()));
                telemetry.insert("last_msg".into(), Value::String(scraped.clone()));
                telemetry.insert("turn_bubbles".into(), Value::Array(vec![Value::String(scraped)]));
                if cur_user_turns <= 0 {
                    cur_user_turns = 1;
                    telemetry.insert("user_turns".into(), Value::from(1));
                }
            }
        }
        let idle = last_role == "assistant" && pane_idle;
        let body_now = gstr(&telemetry, "last_msg");
        let armed_ut = sess.get("armed_user_turns").and_then(py_int);
        let turn_not_advanced = sess.get("await_assistant").and_then(|v| v.as_bool()).unwrap_or(false) && armed_ut.is_some_and(|n| n > 0 && cur_user_turns <= n);
        if sess.get("await_assistant").and_then(|v| v.as_bool()).unwrap_or(false) && (!idle || is_prompt_echo(&body_now, &user_prompt) || body_now.trim().is_empty() || turn_not_advanced) {
            let armed_at = sess.get("armed_at").and_then(crate::jsonutil::py_float).unwrap_or(0.0);
            if pane_idle && armed_at > 0.0 && ts - armed_at > 15.0 && sess.get("pending_followups").and_then(|v| v.as_array()).is_some_and(|a| !a.is_empty()) {
                sess.remove("await_assistant");
                let sha = gstr(&telemetry, "sha");
                let _ = flush_watch(&session, sess, &sha);
            }
            sess.remove("idle_since");
            busy_tick(&session, sess, &telemetry, &pane_txt, &user_prompt, ts, &eng);
            continue;
        }
        if sess.get("await_assistant").and_then(|v| v.as_bool()).unwrap_or(false) && idle && !is_prompt_echo(&body_now, &user_prompt) && !turn_not_advanced {
            sess.remove("await_assistant");
        }
        if !idle {
            if pane_idle && !sess.get("await_assistant").and_then(|v| v.as_bool()).unwrap_or(false) {
                let sha = gstr(&telemetry, "sha");
                flush_queued_boot(&session, sess, &sha);
            }
            sess.remove("idle_since");
            busy_tick(&session, sess, &telemetry, &pane_txt, &user_prompt, ts, &eng);
            continue;
        }
        let fp = fingerprint_turn(&telemetry);
        let mut force_ready = false;
        if gstr(sess, "await_change_from") == fp {
            if gstr(sess, "notified_fp") != fp {
                force_ready = true;
                sess.remove("await_change_from");
            } else {
                emit_processing_feedback(&session, sess, ts);
                continue;
            }
        } else {
            sess.remove("await_change_from");
        }
        if gstr(sess, "fp") != fp {
            sess.insert("fp".into(), Value::String(fp.clone()));
            sess.insert("idle_since".into(), json_f64(ts));
        }
        if sess.get("idle_since").is_none() {
            sess.insert("idle_since".into(), json_f64(ts));
        }
        let idle_since = sess.get("idle_since").and_then(crate::jsonutil::py_float).unwrap_or(ts);
        let still = transcript_still_writing(&telemetry, ts, 4.0);
        if (ts - idle_since < idle_grace || still) && !force_ready {
            emit_processing_feedback(&session, sess, ts);
            continue;
        }
        let sha = gstr(&telemetry, "sha");
        if gstr(sess, "notified_fp") == fp {
            let _ = flush_watch(&session, sess, &sha);
            continue;
        }
        let ready_body = gstr(&telemetry, "last_msg");
        if !is_usable_turn_text(&ready_body) || is_prompt_echo(&ready_body, &user_prompt) {
            flush_queued_boot(&session, sess, &sha);
            emit_processing_feedback(&session, sess, ts);
            continue;
        }
        let ready_id = ready_outbox_id(&Value::Object(telemetry.clone()));
        if outbox_has(&session, &ready_id, Some(&crate::state::session_meta_dir())) {
            sess.insert("notified_fp".into(), Value::String(fp));
            let _ = flush_watch(&session, sess, &sha);
            continue;
        }
        if matches!(eng.as_str(), "grok" | "grok-cli") {
            let _ = emit_grok_pane_milestones(&session, &pane_txt, sess, &telemetry);
        }
        flush_unposted_milestones_before_ready(&session, sess, &telemetry, &user_prompt);
        sess.remove("topic_working_icon");
        sess.remove("topic_phase");
        if notify_turn(&session, &telemetry) {
            sess.insert("notified_fp".into(), Value::String(fp));
            notified.push(session.clone());
        }
        let _ = flush_watch(&session, sess, &sha);
    }
    state.retain(|k, _| seen.contains(k));
    notified
}

fn mirror_turns(sess: &mut Map<String, Value>, session: &str, cur: i64, init_prompt: &str, resumed: &str, telemetry: &Map<String, Value>, tg_prompt: &str) {
    let prev = sess.get("last_mirrored_user_turns").and_then(py_int);
    let sha = gstr(telemetry, "sha");
    let last_u = gstr(telemetry, "last_user_msg");
    match prev {
        None => {
            if cur > 1 || !resumed.is_empty() {
                sess.insert("last_mirrored_user_turns".into(), Value::from(cur));
            } else if cur == 1 && init_prompt.is_empty() && !last_u.is_empty() {
                let _ = mirror_user_prompt(session, &last_u, &sha, Some(tg_prompt).filter(|s| !s.is_empty()), None);
                sess.insert("last_mirrored_user_turns".into(), Value::from(1));
            } else {
                sess.insert("last_mirrored_user_turns".into(), Value::from(if init_prompt.is_empty() { 0 } else { 1 }));
            }
        }
        Some(prev) if cur > prev => {
            let is_vps = cur > 1 || (cur == 1 && init_prompt.is_empty());
            let follow = gstr(telemetry, "followup");
            if is_vps && !last_u.is_empty() && !( !resumed.is_empty() && (last_u == init_prompt || last_u == follow)) {
                let _ = mirror_user_prompt(session, &last_u, &sha, Some(tg_prompt).filter(|s| !s.is_empty()), None);
            }
            sess.insert("last_mirrored_user_turns".into(), Value::from(cur));
        }
        _ => {}
    }
}

pub fn busy_tick(
    session: &str,
    sess: &mut Map<String, Value>,
    telemetry: &Map<String, Value>,
    pane: &str,
    user_prompt: &str,
    ts: f64,
    engine: &str,
) {
    let live = pane_since_prompt(pane, user_prompt);
    let mut posted = emit_approval_status(session, &live, sess, telemetry);
    posted = emit_question_status(session, &live, sess, telemetry) || posted;
    let mut topic_ready = sess.get("topic_ready").and_then(|v| v.as_bool()).unwrap_or(false);
    if !topic_ready {
        topic_ready = crate::notify::dedicated_topic_id(session).is_some();
        if topic_ready {
            sess.insert("topic_ready".into(), Value::Bool(true));
        } else {
            topic_ready = true;
        }
    }
    if topic_ready {
        posted = emit_native_thoughts(session, sess, telemetry) || posted;
        posted = emit_plan_status(session, sess, telemetry, user_prompt) || posted;
    }
    let eng = engine.trim().to_ascii_lowercase();
    if eng == "grok" || eng == "grok-cli" {
        posted = emit_grok_pane_milestones(session, pane, sess, telemetry) || posted;
    }
    let kind = gstr(sess, "last_status_kind");
    let overlay_live = approval_overlay_live(&live) || question_overlay_live(&live) || question_overlay_live(pane);
    let phase_kind = matches!(kind.as_str(), "pretool" | "draft" | "milestone" | "pane" | "approval" | "question");
    let overlay_kind = matches!(kind.as_str(), "approval" | "question");
    if (posted && phase_kind) || (overlay_live && overlay_kind) {
        emit_kind_feedback(session, sess, ts, &kind);
    } else if grok_milestone_hold(&eng, sess, telemetry) {
        emit_kind_feedback(session, sess, ts, "milestone");
    } else {
        emit_processing_feedback(session, sess, ts);
    }
}

#[allow(clippy::too_many_arguments)]
fn rate_limit(
    session: &str,
    sess: &mut Map<String, Value>,
    telemetry: &mut Map<String, Value>,
    pane: &str,
    user_prompt: &str,
    pane_idle: bool,
    last_role: &mut String,
    cur_user_turns: &mut i64,
    ts: f64,
    eng: &str,
) -> Option<bool> {
    let pane_err = if pane_idle { extract_pane_error(pane, user_prompt, eng) } else { String::new() };
    if !pane_err.is_empty() && (*last_role != "assistant" || gstr(telemetry, "last_msg").is_empty() || gstr(telemetry, "last_msg").contains("\u{26a0}\u{fe0f} **Engine / API Error**")) {
        *last_role = "assistant".into();
        telemetry.insert("last_role".into(), Value::String("assistant".into()));
        telemetry.insert("last_msg".into(), Value::String(pane_err.clone()));
        telemetry.insert("is_error".into(), Value::Bool(true));
        telemetry.insert("turn_bubbles".into(), Value::Array(vec![Value::String(pane_err.clone())]));
        if *cur_user_turns <= 0 {
            *cur_user_turns = 1;
            telemetry.insert("user_turns".into(), Value::from(1));
        }
    }
    let err_candidate = if !pane_err.is_empty() {
        pane_err
    } else if telemetry.get("is_error").and_then(|v| v.as_bool()).unwrap_or(false) {
        gstr(telemetry, "last_msg")
    } else {
        String::new()
    };
    if !(pane_idle && is_retryable_rate_limit_error(&err_candidate)) {
        return None;
    }
    let max_rl = std::env::var("ATOOLS_RATE_LIMIT_MAX_RETRIES").ok().and_then(|s| s.parse().ok()).unwrap_or(5);
    let key = format!("u{cur_user_turns}:a{}", telemetry.get("assistant_turns").and_then(py_int).unwrap_or(0));
    if gstr(sess, "rl_turn_key") != key {
        sess.insert("rl_turn_key".into(), Value::String(key));
        sess.insert("rl_retries".into(), Value::from(0));
        sess.remove("rl_retry_at");
    }
    let rl_retries = gint(sess, "rl_retries");
    if rl_retries >= max_rl {
        return None;
    }
    if sess.get("rl_retry_at").is_none() {
        let sched = rate_limit_backoff();
        let delay = sched[rl_retries.min(sched.len() as i64 - 1).max(0) as usize];
        sess.insert("rl_retry_at".into(), json_f64(ts + delay));
        let _ = super::helpers::set_topic_phase(session, sess, "\u{23f3}", &format!("backoff {}s ({}/{})", delay as i64, rl_retries + 1, max_rl));
        return Some(true);
    }
    let retry_at = sess.get("rl_retry_at").and_then(crate::jsonutil::py_float).unwrap_or(0.0);
    if ts < retry_at {
        return Some(true);
    }
    sess.remove("rl_retry_at");
    sess.insert("rl_retries".into(), Value::from(rl_retries + 1));
    if inject_live_reply(session, "Continue from where you left off.") {
        crate::core::commands::arm_live_followup(sess, "Continue from where you left off.");
        let _ = super::helpers::set_topic_phase(session, sess, "\u{23f3}", "vibing");
    }
    Some(true)
}
