//! Pure TUI pane parsing and engine-specific adapters.

mod adapter;
mod composer;
mod engine;
mod extract;
mod grok_live;
mod hud;
mod question;
mod regexes;

#[cfg(test)]
mod oracle;
#[cfg(test)]
mod tests;

pub use adapter::{get_pane_adapter, pane_looks_idle_at_followup, GrokPaneAdapter};
pub use composer::{
    composer_draft_from_pane, composer_ready_for_inject, composer_ready_for_steer,
    goose_initial_prompt_ready, goose_tui_idle_composer,
};
pub use engine::PaneEngine;
pub use grok_live::{
    grok_composer_accepts_followup, grok_composer_draft, grok_visible_thoughts, GrokVisibleThought,
};
pub use extract::{
    extract_answer as extract_answer_for, extract_error, is_retryable_rate_limit_error,
    pane_chrome_excerpt, pane_progress_line, rate_limit_backoff_schedule,
};
pub use hud::{
    approval_overlay_live, approval_snippet, auto_approve_overlays_enabled,
    followup_composer_visible, followups_panel_open, hud_looks_busy, pane_approval_rejected,
    pane_needs_approval,
};
pub use question::{
    askquestion_payload_from_tool_block, build_approval_keyboard, build_question_keyboard,
    format_question_telegram, parse_askquestion_tool_input, parse_cursor_question, parse_grok_question,
    question_overlay_live, question_snippet, question_stable_key, resolve_question_inject_target,
    CursorQuestion, KeyboardButton, QuestionInjectTarget, QuestionOption, TelegramQuestionCard,
};

/// Pane parser failure. `Contract` is a violated input invariant; `Ambiguous` means two overlays matched.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PaneError {
    Contract(String),
    Ambiguous(String),
}

impl std::fmt::Display for PaneError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Contract(msg) | Self::Ambiguous(msg) => f.write_str(msg),
        }
    }
}

impl std::error::Error for PaneError {}

impl PaneError {
    pub fn contract(msg: impl Into<String>) -> Self {
        Self::Contract(msg.into())
    }

    pub fn ambiguous(msg: impl Into<String>) -> Self {
        Self::Ambiguous(msg.into())
    }
}

pub fn extract_pane_answer(pane_text: &str, prompt: &str, extra_stops: &[&str], engine: &str) -> String {
    let kind = get_pane_adapter(engine, pane_text);
    extract::extract_answer(kind, pane_text, prompt, extra_stops)
}

pub fn extract_pane_error(pane_text: &str, prompt: &str, engine: &str) -> String {
    let _engine = get_pane_adapter(engine, pane_text);
    extract::extract_error(pane_text, prompt)
}
