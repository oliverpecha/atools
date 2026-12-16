//! Telegram card formatters and TUI chrome strippers.

mod general;
mod lifecycle;
mod regexes;
mod sanitize;
mod session;
mod thoughts;

pub use general::{
    format_general_engines_card, format_general_expert_card, format_general_modes_card,
    format_general_options_card, format_general_readme_card, format_general_sessions_guide_card,
    format_general_tiers_card, format_general_wiki_card,
};
pub use lifecycle::{
    effective_kill_autoclose_s, format_autoclose_bar, format_ephemeral_card_with_bar,
    format_inactive_topic_purged_card, format_kill_autoclose_card, format_killed_topic_closed_card,
    format_let_go_autoclose_card, format_let_go_topic_closed_card, format_removal_header,
    format_l2_general_recap, format_removal_recap_card, format_removed_all_summary_chunks,
    format_removed_inactive_entry_block, format_removed_inactive_summary_card,
    format_removed_inactive_summary_chunks, kill_autoclose_s, set_kill_autoclose_s, KILL_AUTOCLOSE_S,
};
pub use sanitize::{
    balance_md_code, is_max_turns_prompt_text, is_usable_turn_text, md_quote_block,
    strip_legacy_turn_chrome, strip_tui_chrome_lines, strip_wrapping_quotes,
};
pub use session::{
    format_hijacked_card, format_launch_card, format_launch_header, format_launch_prompt_body,
    format_params_card, format_telegram_header, format_turn_message_first, format_vps_followup_card,
    is_l2_execution, ready_summary_lines, session_run_seconds,
};
pub fn session_name_is_l2(name: &str) -> bool {
    regexes::l2_name_re().is_match(name)
}

pub use thoughts::{
    compact_thought_step, format_approval_reasoning_section, format_thinking_card_body,
    split_thought_heading_and_body,
};

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CardsError {
    Contract(String),
    Ambiguous(String),
}
