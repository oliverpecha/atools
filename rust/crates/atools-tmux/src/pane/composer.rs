//! Composer draft text and inject/steer readiness.

use super::adapter::pane_looks_idle_at_followup;
use super::hud::{
    approval_overlay_live, followups_panel_open, is_followup_or_prompt_line,
    line_has_active_status_word,
};
use super::question::question_overlay_live;
use super::regexes::res;

const EMPTY_DRAFTS: &[&str] = &[
    "add a follow-up",
    "add a follow up",
    "plan, search, build anything",
    "enter to send · ctrl+j newline",
    "enter to send",
];

const STEER_PLACEHOLDERS: &[&str] = &["add a follow-up", "add a follow up"];

pub fn composer_draft_from_pane(pane_text: &str) -> String {
    let lines: Vec<String> = pane_text.lines().map(|ln| ln.trim_end().to_string()).collect();
    let mut start = None;
    for (idx, ln) in lines.iter().enumerate() {
        if is_followup_or_prompt_line(ln) {
            start = Some(idx);
        }
    }
    let Some(start) = start else {
        return String::new();
    };
    let mut chunk = Vec::new();
    for ln in &lines[start..] {
        let mut s = ln.trim().to_string();
        if s.is_empty() {
            if !chunk.is_empty() {
                break;
            }
            continue;
        }
        if s.to_lowercase().contains("ctrl+c to stop") {
            s = res().ctrl_c_stop_tail.replace(&s, "").trim().to_string();
            if s.is_empty() {
                continue;
            }
        }
        let low = s.to_lowercase();
        if line_has_active_status_word(&s)
            || low.contains("auto-review")
            || s.starts_with('🟢')
            || s.starts_with('~')
            || res().task_count.is_match(&low)
        {
            break;
        }
        chunk.push(s);
    }
    if chunk.is_empty() {
        return String::new();
    }
    let first = res().prompt_lead.replace(&chunk[0], "").trim().to_string();
    let mut text = first;
    for rest in chunk.iter().skip(1) {
        text.push_str(rest);
    }
    text = res().strip_follow_up.replace_all(&text, "").into_owned();
    text = res().strip_ctrl_c.replace_all(&text, "").into_owned();
    text = res().strip_enter_hint.replace_all(&text, "").into_owned();
    text.trim().to_string()
}

pub fn composer_ready_for_inject(pane_text: &str, engine: &str) -> bool {
    if question_overlay_live(pane_text) || approval_overlay_live(pane_text) {
        return false;
    }
    if !pane_looks_idle_at_followup(pane_text, engine) {
        return false;
    }
    if followups_panel_open(pane_text) {
        return false;
    }
    let draft = composer_draft_from_pane(pane_text);
    let draft = draft.trim();
    draft.is_empty() || EMPTY_DRAFTS.iter().any(|item| draft.eq_ignore_ascii_case(item))
}

pub fn composer_ready_for_steer(pane_text: &str) -> bool {
    if pane_text.is_empty() {
        return false;
    }
    if approval_overlay_live(pane_text) || question_overlay_live(pane_text) {
        return false;
    }
    if !super::hud::followup_composer_visible(pane_text) {
        return false;
    }
    let draft = composer_draft_from_pane(pane_text);
    let draft = draft.trim();
    draft.is_empty() || STEER_PLACEHOLDERS.iter().any(|item| draft.eq_ignore_ascii_case(item))
}

fn is_ignorable_format_char(ch: char) -> bool {
    matches!(
        ch,
        '\u{200b}' | '\u{200c}' | '\u{200d}' | '\u{feff}' | '\u{2060}' | '\u{00ad}'
    )
}

/// Pane text as Goose's readiness checks see it: ANSI and zero-width marks removed,
/// and CR/CRLF folded to `\n` so a `>` prompt is a real line.
fn goose_view(text: &str) -> String {
    let plain = res().ansi.replace_all(text, "");
    let mut out = String::with_capacity(plain.len());
    let mut chars = plain.chars().filter(|ch| !is_ignorable_format_char(*ch)).peekable();
    while let Some(ch) = chars.next() {
        if ch == '\r' {
            out.push('\n');
            if chars.peek() == Some(&'\n') {
                chars.next();
            }
        } else {
            out.push(ch);
        }
    }
    out
}

fn has_empty_angle_prompt(text: &str) -> bool {
    res().goose_empty_prompt.is_match(text)
}

pub fn goose_tui_idle_composer(pane_text: &str) -> bool {
    let pane_text = goose_view(pane_text);
    if pane_text.is_empty() {
        return false;
    }
    let low = pane_text.to_lowercase();
    if low.contains("press ctrl+c again to exit") || low.contains("session closed") {
        return false;
    }
    if !low.contains("goose is ready") && !low.contains("extensions ready") {
        return false;
    }
    if !low.contains("enter to send") && !has_empty_angle_prompt(&pane_text) {
        return false;
    }
    composer_ready_for_inject(&pane_text, "goose")
}

pub fn goose_initial_prompt_ready(pane_text: &str) -> bool {
    let pane_text = goose_view(pane_text);
    if !goose_tui_idle_composer(&pane_text) {
        return false;
    }
    let low = pane_text.to_lowercase();
    // An idle composer with no extension banner is ready. A later
    // "loading extensions" line means the load has not finished.
    match (low.rfind("extensions ready"), low.rfind("loading extensions")) {
        (Some(ready_idx), Some(load_idx)) => load_idx <= ready_idx,
        (None, Some(_)) => false,
        (Some(_), None) => true,
        (None, None) => false,
    }
}
