//! Key injection into Cursor and Goose composers.

use std::thread;
use std::time::Duration;

use serde_json::{Map, Value};

use crate::pane::{
    approval_overlay_live, composer_draft_from_pane, composer_ready_for_inject,
    composer_ready_for_steer, followups_panel_open, hud_looks_busy, pane_looks_idle_at_followup,
    parse_grok_question, question_overlay_live, resolve_question_inject_target, CursorQuestion,
    PaneEngine,
};

use super::{approval_state_stamp, capture_pane, tmux_available, tmux_send_hex, tmux_send_keys};

fn sleep_ms(ms: u64) {
    thread::sleep(Duration::from_millis(ms));
}

fn repeats(token: &str, n: usize) -> Vec<String> {
    vec![token.to_string(); n]
}

/// How a live Telegram reply should be typed into the pane.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LiveReplyRoute {
    Goose,
    Grok,
    Cursor,
}

/// Explicit engine wins. An empty engine infers Goose from pane chrome.
pub fn live_reply_route(engine: Option<&str>, pane: &str) -> LiveReplyRoute {
    match engine.unwrap_or("").trim().to_lowercase().as_str() {
        "goose" => LiveReplyRoute::Goose,
        "grok" | "grok-cli" => LiveReplyRoute::Grok,
        "cursor" | "cursor-agent" => LiveReplyRoute::Cursor,
        _ => match PaneEngine::detect(pane) {
            PaneEngine::Goose => LiveReplyRoute::Goose,
            _ => LiveReplyRoute::Cursor,
        },
    }
}

fn placeholder_draft(draft: &str) -> bool {
    matches!(
        draft.trim().to_lowercase().as_str(),
        "" | "add a follow-up" | "add a follow up"
    )
}

pub fn clear_live_composer(session_name: &str) -> bool {
    if session_name.is_empty() || !tmux_available() {
        return false;
    }
    let draft = composer_draft_from_pane(&capture_pane(session_name));
    let n = 2500.min(96.max(draft.chars().count() + 64));
    if !tmux_send_hex(session_name, &repeats("7f", n), Duration::from_secs(10)) {
        return false;
    }
    sleep_ms(50);
    let leftover = composer_draft_from_pane(&capture_pane(session_name));
    if !leftover.is_empty() && leftover.to_lowercase() != "add a follow-up" {
        let extra = 2500.min(leftover.chars().count() + 128);
        if !tmux_send_hex(session_name, &repeats("7f", extra), Duration::from_secs(10)) {
            return false;
        }
    }
    true
}

pub fn unstall_approval_prompt(
    session_name: &str,
    sess_state: Option<&mut Map<String, Value>>,
) -> bool {
    let fresh = capture_pane(session_name);
    if crate::pane::followup_composer_visible(&fresh) || !approval_overlay_live(&fresh) {
        return false;
    }
    let ok = tmux_send_hex(
        session_name,
        &["79".to_string(), "0d".to_string()],
        Duration::from_secs(10),
    );
    if ok {
        if let Some(state) = sess_state {
            approval_state_stamp(state);
        }
    }
    ok
}

pub fn clear_stale_composer_draft(session_name: &str, pane_text: Option<&str>) -> bool {
    let owned;
    let pane = match pane_text {
        Some(text) => text,
        None => {
            owned = capture_pane(session_name);
            owned.as_str()
        }
    };
    if pane.is_empty() || followups_panel_open(pane) || approval_overlay_live(pane) {
        return false;
    }
    let draft = composer_draft_from_pane(pane);
    if !placeholder_draft(&draft) {
        return clear_live_composer(session_name);
    }
    false
}

pub fn dismiss_followups_panel(session_name: &str) {
    if !followups_panel_open(&capture_pane(session_name)) {
        return;
    }
    for _ in 0..2 {
        let _ = tmux_send_hex(session_name, &["1b".to_string()], Duration::from_secs(10));
        sleep_ms(80);
        if !followups_panel_open(&capture_pane(session_name)) {
            return;
        }
    }
}

fn live_question(session_name: &str) -> Option<CursorQuestion> {
    parse_grok_question(&capture_pane(session_name))
}

fn option_label(opt: &crate::pane::QuestionOption) -> String {
    opt.label.trim().to_string()
}

fn labels_match(left: &str, right: &str) -> bool {
    let a = left.trim().to_lowercase();
    let b = right.trim().to_lowercase();
    if a.is_empty() || b.is_empty() {
        return false;
    }
    a == b || a.contains(&b) || b.contains(&a)
}

fn question_focus_idx(parsed: &CursorQuestion) -> usize {
    parsed
        .options
        .iter()
        .position(|opt| opt.focused)
        .unwrap_or(0)
}

fn focus_label(parsed: &CursorQuestion) -> String {
    parsed
        .options
        .iter()
        .find(|opt| opt.focused)
        .map(option_label)
        .unwrap_or_default()
}

fn label_selected(parsed: &CursorQuestion, want: &str) -> bool {
    parsed
        .options
        .iter()
        .any(|opt| opt.selected && labels_match(&option_label(opt), want))
}

fn nudge_question_focus(session_name: &str, target_idx: usize, want_label: &str) -> bool {
    let want = want_label.trim();
    for _ in 0..16 {
        let Some(parsed) = live_question(session_name) else {
            return false;
        };
        let labels: Vec<String> = parsed.options.iter().map(option_label).collect();
        let cur = question_focus_idx(&parsed);
        let focused = focus_label(&parsed);
        if !want.is_empty() && !focused.is_empty() && labels_match(&focused, want) {
            return true;
        }
        if want.is_empty() && cur == target_idx {
            return true;
        }
        let want_i = labels
            .iter()
            .position(|lab| !want.is_empty() && labels_match(lab, want))
            .unwrap_or(target_idx);
        let cur_label = labels.get(cur).map(String::as_str).unwrap_or("");
        if want_i == cur && (want.is_empty() || labels_match(cur_label, want)) {
            return true;
        }
        let down = want_i > cur;
        let hex = if down {
            ["1b".to_string(), "5b".to_string(), "42".to_string()]
        } else {
            ["1b".to_string(), "5b".to_string(), "41".to_string()]
        };
        if !tmux_send_hex(session_name, &hex, Duration::from_secs(10)) {
            let key = if down { "Down" } else { "Up" };
            if !tmux_send_keys(session_name, &[key.to_string()], false) {
                return false;
            }
        }
        sleep_ms(120);
        let again = live_question(session_name)
            .as_ref()
            .map(focus_label)
            .unwrap_or_default();
        if !focused.is_empty() && again == focused {
            let key = if down { "Down" } else { "Up" };
            let _ = tmux_send_keys(session_name, &[key.to_string()], false);
            sleep_ms(120);
        }
    }
    let Some(parsed) = live_question(session_name) else {
        return false;
    };
    if !want.is_empty() {
        return labels_match(&focus_label(&parsed), want);
    }
    question_focus_idx(&parsed) == target_idx
}

pub fn inject_question_overlay(session_name: &str, choice: &str) -> bool {
    if session_name.is_empty() || !tmux_available() {
        return false;
    }
    let payload = choice
        .lines()
        .map(str::trim)
        .filter(|ln| !ln.is_empty())
        .collect::<Vec<_>>()
        .join(" ");
    if payload.is_empty() || !question_overlay_live(&capture_pane(session_name)) {
        return false;
    }
    let Some(parsed) = live_question(session_name) else {
        return false;
    };
    let target = resolve_question_inject_target(&parsed, &payload);
    let want_label = parsed
        .options
        .get(target.idx)
        .map(option_label)
        .unwrap_or_else(|| payload.clone());
    if !nudge_question_focus(session_name, target.idx, &want_label) {
        return false;
    }
    if !target.free.is_empty() {
        if !send_free_text(session_name, &payload, target.idx, &want_label) {
            return false;
        }
    } else if !select_space(session_name, target.idx, &want_label) {
        return false;
    }
    tmux_send_keys(session_name, &["C-m".to_string()], false)
}

fn send_free_text(session_name: &str, payload: &str, idx: usize, want_label: &str) -> bool {
    if !tmux_send_keys(session_name, &[payload.to_string()], true) {
        return false;
    }
    sleep_ms(120);
    let labels = live_question(session_name)
        .map(|q| {
            q.options
                .iter()
                .map(option_label)
                .collect::<Vec<_>>()
                .join(" ")
        })
        .unwrap_or_default();
    let prefix: String = payload.to_lowercase().chars().take(12).collect();
    if !labels.to_lowercase().contains(&prefix) {
        if !nudge_question_focus(session_name, idx, want_label) {
            return false;
        }
        if !tmux_send_keys(session_name, &[payload.to_string()], true) {
            return false;
        }
        sleep_ms(120);
    }
    true
}

fn select_space(session_name: &str, idx: usize, want_label: &str) -> bool {
    if !tmux_send_keys(session_name, &["Space".to_string()], false) {
        return false;
    }
    sleep_ms(120);
    let checked = live_question(session_name);
    if checked.as_ref().is_some_and(|q| label_selected(q, want_label)) {
        return true;
    }
    if !nudge_question_focus(session_name, idx, want_label) {
        return false;
    }
    if !tmux_send_keys(session_name, &["Space".to_string()], false) {
        return false;
    }
    sleep_ms(120);
    live_question(session_name).is_some_and(|q| label_selected(&q, want_label))
}

fn inject_goose_reply(session_name: &str, payload: &str) -> bool {
    let flat = payload
        .lines()
        .map(str::trim)
        .filter(|ln| !ln.is_empty())
        .collect::<Vec<_>>()
        .join(" ");
    if flat.is_empty() {
        return false;
    }
    if !tmux_send_keys(session_name, &[flat], true) {
        return false;
    }
    sleep_ms(80);
    tmux_send_keys(session_name, &["C-m".to_string()], false)
}

pub fn inject_live_reply(session_name: &str, text: &str) -> bool {
    inject_live_reply_for_engine(session_name, text, None)
}

/// Engine-aware live reply. Grok 2.0 uses a literal send plus Enter, like Goose.
pub fn inject_live_reply_for_engine(session_name: &str, text: &str, engine: Option<&str>) -> bool {
    if session_name.is_empty() || !tmux_available() {
        return false;
    }
    let payload = text.trim();
    if payload.is_empty() {
        return false;
    }
    let pane_before = capture_pane(session_name);
    if question_overlay_live(&pane_before) {
        return inject_question_overlay(session_name, payload);
    }
    let route = live_reply_route(engine, &pane_before);
    if route == LiveReplyRoute::Goose {
        if !pane_looks_idle_at_followup(&pane_before, "goose") {
            return false;
        }
        return inject_goose_reply(session_name, payload);
    }
    if route == LiveReplyRoute::Grok {
        if !pane_looks_idle_at_followup(&pane_before, "grok")
            && !crate::pane::grok_composer_accepts_followup(&pane_before)
        {
            return false;
        }
        return inject_goose_reply(session_name, payload);
    }
    let eng = engine.unwrap_or("").trim();
    if !composer_ready_for_inject(&pane_before, eng) {
        dismiss_followups_panel(session_name);
        return false;
    }
    dismiss_followups_panel(session_name);
    if !clear_live_composer(session_name) {
        return false;
    }
    let pane_clear = capture_pane(session_name);
    if !composer_ready_for_inject(&pane_clear, eng) {
        return false;
    }
    let mut leftover = composer_draft_from_pane(&pane_clear);
    if matches!(
        leftover.trim().to_lowercase().as_str(),
        "add a follow-up" | "add a follow up"
    ) {
        leftover.clear();
    }
    if !leftover.trim().is_empty() {
        return false;
    }
    if !tmux_send_keys(session_name, &[payload.to_string()], true) {
        return false;
    }
    let pane_mid = capture_pane(session_name);
    let mid: Vec<&str> = pane_mid.lines().filter(|ln| !ln.trim().is_empty()).collect();
    let start = mid.len().saturating_sub(14);
    if followups_panel_open(&pane_mid) || hud_looks_busy(&mid[start..].join("\n")) {
        dismiss_followups_panel(session_name);
        let _ = clear_live_composer(session_name);
        return false;
    }
    tmux_send_hex(session_name, &["0d".to_string()], Duration::from_secs(10))
}

pub fn inject_steer_reply(session_name: &str, text: &str) -> bool {
    if session_name.is_empty() || !tmux_available() {
        return false;
    }
    let payload = text.trim();
    if payload.is_empty() {
        return false;
    }
    let pane_before = capture_pane(session_name);
    if !composer_ready_for_steer(&pane_before) {
        return false;
    }
    let leftover = composer_draft_from_pane(&pane_before);
    if !placeholder_draft(&leftover) {
        return false;
    }
    if !tmux_send_keys(session_name, &[payload.to_string()], true) {
        return false;
    }
    let pane_mid = capture_pane(session_name);
    if approval_overlay_live(&pane_mid) {
        let _ = clear_live_composer(session_name);
        return false;
    }
    if !tmux_send_hex(session_name, &["0d".to_string()], Duration::from_secs(10)) {
        return false;
    }
    sleep_ms(150);
    let pane_queued = capture_pane(session_name);
    let draft = composer_draft_from_pane(&pane_queued);
    if !approval_overlay_live(&pane_queued)
        && pane_queued.to_lowercase().contains("enter steer")
        && placeholder_draft(&draft)
    {
        let _ = tmux_send_hex(session_name, &["0d".to_string()], Duration::from_secs(10));
        sleep_ms(100);
    }
    true
}
