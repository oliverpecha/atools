//! Detached tmux session lifecycle.

pub mod agents;
pub mod family;
pub mod foreground;
mod notify_meta;
pub mod resume;
pub mod sandbox;
pub mod script;
pub mod spawn;
pub mod store;
pub mod store_log;
pub mod stream;
pub mod stream_fg;
mod stream_live_format;
pub mod stream_live;

pub use agents::{chat_id_from_agent_argv, chat_id_from_fd_path, format_active_tier, is_cursor_agent_argv, tick_session_clocks};
pub use notify_meta::notify_emit_allowed;
pub use resume::{build_resume_dispatch, classify_resume_engine, ids_match, resume_tier_and_model, resume_tracked_session, resolve_resume_session_name};
pub use family::{execution_class_for_session, resolved_family};
pub use spawn::{
    goose_default_provider, parse_max_turns_env, prompt_from_dispatch, resolve_goose_auto_compact_threshold, spawn_detached_session,
    write_foreground_session_audit, SpawnRequest, RESUME_WATCHDOG_DEFAULT,
};
pub use store::{
    cleanup_session_metadata, format_duration, get_exit_path, get_log_path, get_metadata_path, is_legacy_flat_test_mode, list_active_tmux_sessions,
    load_session_metadata, read_exit_code, record_exit, save_session_metadata, ProcessError,
};
pub use stream::{attach_session, echo_forwarded_keys, filter_console_log, kill_session, pane_snapshot_text, print_sessions, tail_logs};
pub use stream_live::{handle_post_session_flow, prepare_live_tmux, stream_session, wait_for_followup_prompt};

pub fn print_sessions_facade() -> i32 {
    stream::print_sessions()
}
