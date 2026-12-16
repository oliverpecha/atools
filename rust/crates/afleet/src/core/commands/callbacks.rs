//! Inline-keyboard callback router.

use crate::core::proc::tmux_send_hex;
use crate::core::watch_state;
use crate::notify;
use atools_tmux::pane::{approval_overlay_live, followup_composer_visible, parse_cursor_question, question_overlay_live};
use atools_tmux::tmux_io::{capture_pane, inject_question_overlay};

pub fn handle_approval_callback(session: &str, action: &str, message_id: Option<i64>) -> String {
    let pane = capture_pane(session);
    if followup_composer_visible(&pane) || !approval_overlay_live(&pane) {
        if let Some(id) = message_id.filter(|n| *n > 0) {
            let _ = notify::edit_telegram_reply_markup(id, Some(&Vec::new()));
        }
        return "approval:already_resolved".into();
    }
    let act = action.trim().to_ascii_lowercase();
    let low = pane.to_ascii_lowercase();
    let goose = low.contains("goose would like to call the above tool") || low.contains("allow (allow the tool call once)");
    let grok = low.contains("no, reject (type to add feedback)")
        || low.contains("yes, and don't ask again for anything")
        || (low.contains("tab:next option") && low.contains("yes, proceed"));
    let batches: Vec<Vec<&str>> = if goose {
        match act.as_str() {
            "y" => vec![vec!["0d"]],
            "tab" => vec![vec!["1b", "5b", "42"], vec!["0d"]],
            "n" => vec![vec!["1b", "5b", "42"], vec!["1b", "5b", "42"], vec!["0d"]],
            _ => Vec::new(),
        }
    } else if grok {
        match act.as_str() {
            "y" => vec![vec!["0d"]],
            "tab" => vec![vec!["09"], vec!["09"], vec!["09"], vec!["0d"]],
            "n" => vec![vec!["1b", "5b", "42"], vec!["0d"]],
            _ => Vec::new(),
        }
    } else {
        match act.as_str() {
            "y" => vec![vec!["79"]],
            "tab" => vec![vec!["09"]],
            "n" => vec![vec!["6e"]],
            _ => Vec::new(),
        }
    };
    for (idx, batch) in batches.iter().enumerate() {
        if idx > 0 {
            std::thread::sleep(std::time::Duration::from_millis(60));
        }
        let _ = tmux_send_hex(session, batch);
    }
    if !goose && !grok && act == "n" {
        std::thread::sleep(std::time::Duration::from_millis(120));
        let after = capture_pane(session);
        if after.to_ascii_lowercase().contains("tell the agent what to do instead") {
            let _ = tmux_send_hex(session, &["0d"]);
        }
    }
    if let Some(id) = message_id.filter(|n| *n > 0) {
        let _ = notify::edit_telegram_reply_markup(id, Some(&Vec::new()));
    }
    let mut state = watch_state::lock_watch();
    if let Some(sess) = state.get_mut(session) {
        sess.remove("approval_notice_open");
    }
    format!("approval:{act}")
}

pub fn handle_question_callback(session: &str, action: &str, message_id: Option<i64>) -> String {
    let pane = capture_pane(session);
    if !question_overlay_live(&pane) {
        if let Some(id) = message_id.filter(|n| *n > 0) {
            let _ = notify::edit_telegram_reply_markup(id, Some(&Vec::new()));
        }
        return "question:already_resolved".into();
    }
    let act = action.trim();
    let mut answer = act.to_string();
    if let Ok(idx) = act.parse::<usize>() {
        let state = watch_state::lock_watch();
        if let Some(labels) = state.get(session).and_then(|s| s.get("question_choices")).and_then(|v| v.as_array()) {
            if let Some(label) = labels.get(idx).and_then(|v| v.as_str()) {
                answer = label.trim().to_string();
            }
        } else if let Some(parsed) = parse_cursor_question(&pane) {
            if let Some(opt) = parsed.options.get(idx) {
                answer = opt.label.trim().to_string();
            }
        }
    }
    if answer.is_empty() {
        return "question:empty".into();
    }
    if !inject_question_overlay(session, &answer) {
        return "question:inject_failed".into();
    }
    if let Some(id) = message_id.filter(|n| *n > 0) {
        let _ = notify::edit_telegram_reply_markup(id, Some(&Vec::new()));
    }
    let mut state = watch_state::lock_watch();
    if let Some(sess) = state.get_mut(session) {
        sess.remove("question_notice_open");
    }
    format!("question:{act}")
}

pub fn handle_callback(data: &str, message_id: Option<i64>, thread_id: Option<i64>) -> String {
    let raw = data.trim();
    if raw.is_empty() {
        return "empty".into();
    }
    if let Some(res) = super::callbacks_wizard::handle_wizard_callback(raw, message_id) {
        return res;
    }
    if let Some(res) = super::callbacks_session::handle_session_callback(raw, message_id, thread_id) {
        return res;
    }
    "unknown".into()
}
