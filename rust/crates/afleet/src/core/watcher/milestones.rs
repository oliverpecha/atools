//! Milestone, thought, and draft cards posted before a turn is Ready.

use serde_json::{Map, Value};

use crate::cards::{format_thinking_card_body, is_max_turns_prompt_text, is_usable_turn_text, strip_tui_chrome_lines};
use crate::jsonutil::{json_f64, py_int, py_str};
use crate::notify::send_telegram;
use crate::sha256::sha256_hex16;
use crate::state::{bubble_fingerprint, outbox_has, outbox_record, turn_already_notified};

use super::helpers::{emit_typing, fingerprint_turn, is_prompt_echo, set_topic_phase};

const PHASE: &[(&str, &str, &str)] = &[
    ("pretool", "\u{1f4ad}", "Thinking"),
    ("thought", "\u{1f4ad}", "Thought"),
    ("draft", "\u{270d}\u{fe0f}", "Draft"),
    ("milestone", "\u{1f4cd}", "Milestone"),
    ("pane", "\u{1f5a5}", "Pane"),
    ("approval", "\u{1f510}", "Approval"),
    ("question", "\u{2753}", "Question"),
];

fn phase(kind: &str) -> (&str, &str) {
    PHASE.iter().find(|(k, _, _)| *k == kind).map(|(_, i, s)| (*i, *s)).unwrap_or(("\u{23f3}", "vibing"))
}

pub fn status_footer(kind: &str) -> String {
    let (icon, suffix) = match kind {
        "pretool" | "thought" => ("\u{1f4ad}", "Thought"),
        _ => phase(kind),
    };
    format!("{icon} {suffix}")
}

pub fn emit_kind_feedback(session: &str, sess: &mut Map<String, Value>, ts: f64, kind: &str) {
    let (icon, suffix) = phase(kind);
    if set_topic_phase(session, sess, icon, suffix) {
        emit_typing(session, sess, ts);
    }
}

pub fn emit_processing_feedback(session: &str, sess: &mut Map<String, Value>, ts: f64) {
    if crate::notify::is_awaiting_initial_prompt(session) {
        return;
    }
    if set_topic_phase(session, sess, "\u{23f3}", "vibing") {
        emit_typing(session, sess, ts);
    }
}

pub fn plan_excerpt(text: &str, limit: usize) -> String {
    let raw = text.trim();
    if raw.is_empty() {
        return String::new();
    }
    let mut taken = Vec::new();
    for ln in raw.lines().take(10) {
        taken.push(ln);
        let body = taken.join("\n");
        if taken.len() >= 3 && ln.trim().is_empty() {
            break;
        }
        if body.len() >= limit {
            break;
        }
    }
    let mut body = taken.join("\n").trim().to_string();
    if body.len() > limit {
        body = format!("{}…", body.chars().take(limit.saturating_sub(1)).collect::<String>());
    }
    body
}

fn bubbles(telemetry: &Map<String, Value>, user_prompt: &str) -> Vec<String> {
    if telemetry.get("is_error").and_then(|v| v.as_bool()).unwrap_or(false) {
        return Vec::new();
    }
    let mut out = Vec::new();
    if let Some(items) = telemetry.get("turn_bubbles").and_then(|v| v.as_array()) {
        for item in items {
            let text = py_str(item).trim().to_string();
            if !text.is_empty() && !is_prompt_echo(&text, user_prompt) && !text.contains("\u{26a0}\u{fe0f} **Engine / API Error**") {
                out.push(text);
            }
        }
        if !out.is_empty() {
            return out;
        }
    }
    let role = py_str(telemetry.get("last_role").unwrap_or(&Value::Null)).trim().to_ascii_lowercase();
    if !role.is_empty() && role != "assistant" {
        return Vec::new();
    }
    let trans = py_str(telemetry.get("last_msg").unwrap_or(&Value::Null)).trim().to_string();
    if !trans.is_empty() && !is_prompt_echo(&trans, user_prompt) && !trans.contains("\u{26a0}\u{fe0f} **Engine / API Error**") {
        return vec![trans];
    }
    Vec::new()
}

pub fn emit_status_card(session: &str, excerpt: &str, sess: &mut Map<String, Value>, telemetry: &Map<String, Value>, kind: &str, event_id: &str) -> bool {
    if excerpt.is_empty() || outbox_has(session, event_id, Some(&crate::state::session_meta_dir())) {
        return false;
    }
    let mut tel_fp = Map::new();
    tel_fp.insert("sha".into(), telemetry.get("sha").cloned().unwrap_or(Value::Null));
    tel_fp.insert("last_msg".into(), Value::String(excerpt.into()));
    tel_fp.insert("user_turns".into(), Value::from(telemetry.get("user_turns").and_then(py_int).unwrap_or(0)));
    if sess.get("notified_fp").and_then(|v| v.as_str()) == Some(fingerprint_turn(&tel_fp).as_str()) {
        return false;
    }
    if turn_already_notified(session, &Value::Object(tel_fp), Some(&crate::state::session_meta_dir())) {
        return false;
    }
    if PHASE.iter().any(|(k, _, _)| *k == kind) && kind != "thought" {
        emit_kind_feedback(session, sess, crate::jsonutil::now_epoch(), kind);
    }
    let sha = py_str(telemetry.get("sha").unwrap_or(&Value::Null));
    let mut extra = Map::new();
    let cat = if matches!(kind, "plan" | "thought" | "pretool" | "milestone") { "cognition" } else { "lifecycle_controls" };
    extra.insert("mode".into(), Value::String("status".into()));
    extra.insert("category".into(), Value::String(cat.into()));
    extra.insert("footer".into(), Value::String(status_footer(kind)));
    if cat == "cognition" {
        extra.insert("disable_notification".into(), Value::Bool(true));
    }
    if kind == "thought" {
        extra.insert("keyboard".into(), serde_json::json!([[{"text": "🔕 mute thoughts", "callback_data": format!("think:off:{session}").chars().take(64).collect::<String>()}]]));
    }
    let ok = send_telegram(session, if sha.is_empty() { "" } else { sha.as_str() }, excerpt, Some(&extra));
    if !ok.is_truthy() {
        return false;
    }
    outbox_record(session, event_id, Some(&crate::state::session_meta_dir()));
    sess.insert("last_status_kind".into(), Value::String(kind.into()));
    let _ = json_f64;
    true
}

pub fn emit_plan_status(session: &str, sess: &mut Map<String, Value>, telemetry: &Map<String, Value>, user_prompt: &str) -> bool {
    let cleaned: Vec<String> = bubbles(telemetry, user_prompt)
        .into_iter()
        .map(|raw| strip_tui_chrome_lines(&raw, ""))
        .filter(|body| is_usable_turn_text(body) && !is_max_turns_prompt_text(body))
        .collect();
    if cleaned.is_empty() {
        return false;
    }
    let sha = py_str(telemetry.get("sha").unwrap_or(&Value::Null));
    let user_turns = telemetry.get("user_turns").and_then(py_int).unwrap_or(0);
    if sess.get("plan_user_turns").and_then(py_int) != Some(user_turns) {
        sess.insert("plan_full".into(), Value::String(String::new()));
        sess.insert("plan_text".into(), Value::String(String::new()));
        sess.remove("plan_bubble_idx");
        sess.insert("plan_user_turns".into(), Value::from(user_turns));
    }
    let mut posted = false;
    let first = &cleaned[0];
    let first_excerpt = plan_excerpt(first, 900);
    let pre_id = format!("pretool:{sha}:{user_turns}:{}", bubble_fingerprint(&first_excerpt));
    if cleaned.len() == 1 && sess.get("pretool_turn").and_then(py_int) != Some(user_turns) {
        if outbox_has(session, &pre_id, Some(&crate::state::session_meta_dir())) {
            sess.insert("pretool_turn".into(), Value::from(user_turns));
            sess.entry("plan_full").or_insert_with(|| Value::String(first.clone()));
            sess.entry("plan_text").or_insert_with(|| Value::String(first_excerpt.clone()));
        } else if emit_status_card(session, &first_excerpt, sess, telemetry, "pretool", &pre_id) {
            sess.insert("pretool_turn".into(), Value::from(user_turns));
            sess.insert("plan_full".into(), Value::String(first.clone()));
            sess.insert("plan_text".into(), Value::String(first_excerpt));
            posted = true;
        }
    }
    let active = cleaned.last().cloned().unwrap_or_default();
    let cur_idx = cleaned.len() as i64 - 1;
    let prev_idx = sess.get("plan_bubble_idx").and_then(py_int);
    if Some(cur_idx) != prev_idx {
        sess.insert("plan_bubble_idx".into(), Value::from(cur_idx));
        sess.insert("plan_full".into(), Value::String(active.clone()));
        sess.insert("plan_text".into(), Value::String(plan_excerpt(&active, 900)));
    } else if emit_status_card(session, &plan_excerpt(&active, 900), sess, telemetry, "draft", &format!("draft:{sha}:{user_turns}:{cur_idx}:{}", bubble_fingerprint(&plan_excerpt(&active, 900)))) {
        sess.insert("plan_full".into(), Value::String(active));
        posted = true;
    }
    posted
}

/// Index of the first unposted thought. Negative counts must not wrap to `usize::MAX`.
pub fn thought_index_skip(emitted: i64) -> usize {
    usize::try_from(emitted.max(0)).unwrap_or(0)
}

pub fn emit_native_thoughts(session: &str, sess: &mut Map<String, Value>, telemetry: &Map<String, Value>) -> bool {
    if !crate::notify::forward_thinking_enabled(session, None) {
        return false;
    }
    let thoughts: Vec<String> = telemetry
        .get("turn_thoughts")
        .and_then(|v| v.as_array())
        .map(|a| a.iter().map(py_str).map(|s| s.trim().to_string()).filter(|s| !s.is_empty()).collect())
        .unwrap_or_default();
    if thoughts.is_empty() || turn_already_notified(session, &Value::Object(telemetry.clone()), Some(&crate::state::session_meta_dir())) {
        return false;
    }
    let sha = py_str(telemetry.get("sha").unwrap_or(&Value::Null));
    let user_turns = telemetry.get("user_turns").and_then(py_int).unwrap_or(0);
    if sess.get("emitted_thought_turn").and_then(py_int) != Some(user_turns) {
        sess.insert("emitted_thought_turn".into(), Value::from(user_turns));
        sess.insert("emitted_thought_count".into(), Value::from(0));
    }
    let mut emitted = sess.get("emitted_thought_count").and_then(py_int).unwrap_or(0);
    let mut posted = false;
    for (idx, raw) in thoughts.iter().enumerate().skip(thought_index_skip(emitted)) {
        let card = format_thinking_card_body(raw, 1200);
        if card.is_empty() {
            emitted = idx as i64 + 1;
            continue;
        }
        let event_id = format!("thought:{sha}:{user_turns}:{idx}:{}", sha256_hex16(raw.as_bytes()));
        if outbox_has(session, &event_id, Some(&crate::state::session_meta_dir())) {
            emitted = idx as i64 + 1;
            continue;
        }
        if emit_status_card(session, &card, sess, telemetry, "thought", &event_id) {
            emitted = idx as i64 + 1;
            posted = true;
        }
    }
    sess.insert("emitted_thought_count".into(), Value::from(emitted));
    posted
}

pub fn flush_unposted_milestones_before_ready(session: &str, sess: &mut Map<String, Value>, telemetry: &Map<String, Value>, user_prompt: &str) {
    let _ = (session, sess, telemetry, user_prompt);
}
