//! Approval and question overlay cards.

use serde_json::{Map, Value};

use crate::cards::format_approval_reasoning_section;
use crate::jsonutil::py_str;
use crate::notify::{forward_thinking_enabled, send_telegram};
use crate::state::{outbox_has, outbox_record};
use atools_tmux::pane::{
    approval_overlay_live, approval_snippet, build_approval_keyboard, build_question_keyboard, format_question_telegram,
    parse_cursor_question, question_overlay_live, question_snippet,
};

use super::milestones::status_footer;

fn kb_buttons(rows: &[Vec<atools_tmux::pane::KeyboardButton>]) -> Value {
    Value::Array(
        rows.iter()
            .map(|row| {
                Value::Array(
                    row.iter()
                        .map(|b| serde_json::json!({"text": b.text, "callback_data": b.callback_data}))
                        .collect(),
                )
            })
            .collect(),
    )
}

pub fn emit_approval_status(session: &str, pane_txt: &str, sess: &mut Map<String, Value>, telemetry: &Map<String, Value>) -> bool {
    if !approval_overlay_live(pane_txt) {
        return false;
    }
    let sha = py_str(telemetry.get("sha").unwrap_or(&Value::Null));
    let snippet = approval_snippet(pane_txt);
    let event_id = format!("approval:{sha}:waiting:{}", crate::sha256::sha256_hex16(snippet.as_bytes()));
    if outbox_has(session, &event_id, Some(&crate::state::session_meta_dir())) {
        sess.insert("approval_sent".into(), Value::String("waiting".into()));
        return false;
    }
    let mut notice = if snippet.is_empty() {
        "\u{1f510} **Permission Required**".to_string()
    } else {
        format!("\u{1f510} **Permission Required**\n```\n{snippet}\n```")
    };
    if forward_thinking_enabled(session, None) {
        let section = format_approval_reasoning_section(None, None, 0, true);
        if !section.is_empty() {
            notice = format!("{notice}\n\n{section}");
        }
    }
    let mut extra = Map::new();
    extra.insert("mode".into(), Value::String("status".into()));
    extra.insert("category".into(), Value::String("error_approval".into()));
    extra.insert("footer".into(), Value::String(status_footer("approval")));
    extra.insert("keyboard".into(), kb_buttons(&build_approval_keyboard(session, &sha)));
    let ok = send_telegram(session, &sha, &notice, Some(&extra));
    if !ok.is_truthy() {
        return false;
    }
    if let Some(id) = crate::notify::outcome_id(&ok) {
        sess.insert("approval_msg_id".into(), Value::from(id));
    }
    outbox_record(session, &event_id, Some(&crate::state::session_meta_dir()));
    sess.insert("approval_sent".into(), Value::String("waiting".into()));
    sess.insert("last_status_kind".into(), Value::String("approval".into()));
    sess.insert("approval_notice_open".into(), Value::Bool(true));
    true
}

pub fn emit_question_status(session: &str, pane_txt: &str, sess: &mut Map<String, Value>, telemetry: &Map<String, Value>) -> bool {
    if !question_overlay_live(pane_txt) {
        return false;
    }
    let Some(parsed) = parse_cursor_question(pane_txt) else { return false };
    let sha = py_str(telemetry.get("sha").unwrap_or(&Value::Null));
    let card = format_question_telegram(&parsed);
    let body = if card.header.is_empty() { question_snippet(pane_txt) } else { format!("{}\n{}", card.header, card.body) };
    let event_id = format!("question:{sha}:{}", crate::sha256::sha256_hex16(body.as_bytes()));
    if outbox_has(session, &event_id, Some(&crate::state::session_meta_dir())) {
        return false;
    }
    let mut extra = Map::new();
    extra.insert("mode".into(), Value::String("status".into()));
    extra.insert("category".into(), Value::String("error_approval".into()));
    extra.insert("footer".into(), Value::String(status_footer("question")));
    extra.insert("keyboard".into(), kb_buttons(&build_question_keyboard(session, &parsed.options)));
    let ok = send_telegram(session, &sha, &body, Some(&extra));
    if !ok.is_truthy() {
        return false;
    }
    if let Some(id) = crate::notify::outcome_id(&ok) {
        sess.insert("question_msg_id".into(), Value::from(id));
    }
    let labels: Vec<Value> = parsed.options.iter().map(|o| Value::String(o.label.clone())).collect();
    sess.insert("question_choices".into(), Value::Array(labels));
    sess.insert("question_notice_open".into(), Value::Bool(true));
    sess.insert("last_status_kind".into(), Value::String("question".into()));
    outbox_record(session, &event_id, Some(&crate::state::session_meta_dir()));
    true
}
