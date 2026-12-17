//! Turn watcher: milestones, overlays, and the idle-to-ready loop.

mod grok_cards;
mod helpers;
mod loop_once;
mod milestones;
mod overlays;

pub use helpers::{
    auto_approve_overlays_enabled, emit_typing, emitted_thought_count, fingerprint_turn, get_telemetry, is_goose_session,
    is_prompt_echo, is_usable_turn_text, mirror_user_prompt, notify_turn, same_turn_answer, session_engine, set_topic_phase,
    transcript_still_writing,
};
pub use grok_cards::{emit_grok_pane_milestones, grok_milestone_hold, set_grok_status_card_fn, GrokStatusCardFn};
pub use loop_once::{busy_tick, watch_turns_once};
#[cfg(test)]
pub(crate) use loop_once::{set_watch_capture_fn, set_watch_flush_fn};
pub use milestones::{
    emit_kind_feedback, emit_processing_feedback, flush_unposted_milestones_before_ready, plan_excerpt, status_footer,
    thought_index_skip,
};
pub use overlays::{emit_approval_status, emit_question_status};

use std::sync::OnceLock;

pub fn rate_limit_backoff() -> &'static [f64] {
    atools_tmux::pane::rate_limit_backoff_schedule()
}

pub fn pane_since_prompt(pane_txt: &str, prompt: &str) -> String {
    let pn = prompt.trim().to_lowercase();
    let lines: Vec<&str> = pane_txt.lines().collect();
    let mut last = None;
    for (i, ln) in lines.iter().enumerate() {
        let stripped = ln.trim();
        if stripped.is_empty() {
            continue;
        }
        let low = stripped.to_lowercase();
        if low.contains("add a follow-up") || low.contains("ctrl+c to stop") {
            continue;
        }
        if stripped.starts_with('→') || stripped.starts_with('❯') {
            last = Some(i);
            continue;
        }
        if !pn.is_empty() && (low == pn || low == pn.lines().last().unwrap_or("").trim()) {
            last = Some(i);
        }
    }
    match last {
        None => pane_txt.to_string(),
        Some(i) => lines[i + 1..].join("\n"),
    }
}

pub fn dash_flag_re() -> &'static regex::Regex {
    static RE: OnceLock<regex::Regex> = OnceLock::new();
    RE.get_or_init(|| regex::Regex::new(r"(^|\s)[\u{2014}\u{2013}\u{2212}]([A-Za-z])").expect("dash"))
}
