//! Telegram command handlers: slash commands, callbacks, sessions, and the launch wizard.

mod callbacks;
mod callbacks_excerpts;
mod callbacks_util;
mod callbacks_pickers;
mod callbacks_session;
mod callbacks_wizard;
mod followups;
mod sessions;
mod session_pages;
mod slash;
mod wizard;

#[cfg(test)]
mod wave4c_tests;

use std::sync::Arc;

use crate::transports::telegram::{update_bridge, Bridge};

pub use callbacks::{handle_approval_callback, handle_callback, handle_question_callback};
pub use followups::{
    arm_live_followup, flush_pending_followup, handle_swipe_reply, hydrate_pending, parse_session_sha_header,
    queue_followup, spawn_resume_reply,
};
pub use callbacks_wizard::{destructive_confirm_card, present_destructive_confirm};
pub use sessions::{
    format_sessions_card, handle_sessions_pick, handle_sessions_query, l2_recap_for_session, refresh_sessions_catalog,
    send_sessions_card, sessions_catalog, sessions_topic_meta, topic_deeplink,
};
pub use slash::{forum_removal_entries, handle_slash, parse_slash_spawn_args, sync_bot_commands};
pub use wizard::{
    bump_general_guide, format_live_screen_body, handle_pending_general_prompt, has_pending_general_launch,
    post_general_readme_card,
};

pub fn install_command_bridge() {
    update_bridge(|b: &mut Bridge| {
        b.handle_callback = Some(Arc::new(handle_callback));
        b.handle_slash = Some(Arc::new(handle_slash));
        b.handle_swipe_reply = Some(Arc::new(handle_swipe_reply));
        b.has_pending_general_launch = Some(Arc::new(|| has_pending_general_launch(None)));
        b.handle_pending_general_prompt = Some(Arc::new(handle_pending_general_prompt));
        b.parse_session_sha_header = Some(Arc::new(parse_session_sha_header));
        b.sync_bot_commands = Some(Arc::new(sync_bot_commands));
        b.get_telemetry = Some(Arc::new(|session| {
            serde_json::Value::Object(crate::core::watcher::get_telemetry(session, ""))
        }));
        b.fleet_log = Some(Arc::new(crate::supervisor::fleet_log));
        b.format_live_screen_body = Some(Arc::new(format_live_screen_body));
        b.cancel_let_go = Some(Arc::new(crate::notify::cancel_let_go_autoclose));
        crate::transports::telegram::set_ephemeral_timeout_hook(Some(Arc::new(|data, mid| {
            let _ = handle_callback(data, Some(mid), None);
        })));
        b.list_active_tmux = Some(Arc::new(crate::core::proc::list_active_names));
        b.load_tier_config = Some(Arc::new(|| crate::hooks::load_router_config().unwrap_or(serde_json::Value::Null)));
        b.find_canonical_dirs = Some(Arc::new(|session| {
            let dir = crate::state::session_meta_dir().join(session);
            if dir.is_dir() { vec![dir] } else { Vec::new() }
        }));
    });
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CommandError {
    Contract(String),
    Ambiguous(String),
}
