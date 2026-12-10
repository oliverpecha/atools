//! Fleet notifications: Telegram topic lifecycle, Bark, Push, and autoclose.

mod announce;
mod api;
mod autoclose;
mod cli;
mod config;
mod fields;
mod finished;

pub use announce::{
    announce_session_started, awaiting_prompt_marker_path, clear_awaiting_prompt_card, is_awaiting_initial_prompt,
    record_awaiting_prompt_card,
};
pub use api::*;
pub use autoclose::{
    begin_telegram_kill, begin_telegram_let_go, cancel_kill_autoclose, cancel_let_go_autoclose, finalize_killed_topics,
    has_any_autoclose_record, has_pending_autoclose, notify_topic_closed_from_kill, notify_topic_closed_from_let_go,
    notify_topic_purged, set_guide_bumper,
};
pub use cli::main_from as notify_main;
pub use config::*;
pub use fields::*;
pub use finished::notify_session_finished;

pub use crate::cards::{
    format_kill_autoclose_card, format_let_go_autoclose_card, format_telegram_header, format_turn_message_first,
    is_max_turns_prompt_text, is_usable_turn_text, kill_autoclose_s, md_quote_block, strip_legacy_turn_chrome,
    strip_tui_chrome_lines, strip_wrapping_quotes, KILL_AUTOCLOSE_S,
};
pub use crate::formatting::{chunk_text, excerpt, html_esc, markdown_to_telegram_html, split_utf16, utf16_len};
pub use crate::state::{bubble_fingerprint, ready_outbox_id, turn_fingerprint, user_prompt_hash};
pub use crate::timeouts::DEFAULT_TIMEOUTS;

pub const SESSION_PANEL_TTL_S: f64 = crate::timeouts::DEFAULT_TIMEOUTS.session_panel_ttl_s;
pub const SESSION_PANEL_SAFETY_S: f64 = crate::timeouts::DEFAULT_TIMEOUTS.session_panel_safety_s;
pub const REACTION_DELAY_S: f64 = crate::timeouts::DEFAULT_TIMEOUTS.reaction_delay_s;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum NotifyError {
    Contract(String),
    Ambiguous(String),
}
