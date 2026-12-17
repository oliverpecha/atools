//! Telegram Bot API transport: polling, forum topics, attachments, and the wiretap.
//!
//! Network calls go through [`http::post`]. Test binaries refuse `api.telegram.org`
//! unless `ATOOLS_ALLOW_LIVE_TG_IN_PYTEST=1`.

mod api_actions;
mod api_send;
mod attach_io;
mod attach_safe;
mod bridge;
mod common;
mod config;
mod ephemeral;
mod general_consolidator;
mod error;
mod http;
mod icons;
mod jsonfmt;
mod keyboards;
mod ledger;
mod ledger_purge;
mod outbound;
mod route;
mod taxonomy;
mod timefmt;
mod topic_msgs;
mod topic_store;
mod topics_bind;
mod topics_create;
mod topics_status;
mod transport;
mod wiretap;

pub use api_actions::{
    acknowledge_incoming_message, delete_telegram_message, delete_telegram_messages, delete_telegram_messages_ids,
    edit_telegram_reply_markup, pin_telegram_message, react_to_message, send_chat_action,
};
pub use api_send::{edit_telegram_message, send_telegram, SendOutcome};
pub use attach_io::{
    collect_turn_attachments, consume_attach_sidecar, encode_multipart, guess_type, ingest_telegram_media,
    save_inbound_telegram_file, save_inbound_with_default, send_telegram_document, send_telegram_documents,
};
pub use attach_safe::{
    attach_allow_any_path, extract_attachment_paths, safe_attach_file, session_cwd, telegram_inbound_dir,
    MAX_TG_ATTACH_BYTES, MAX_TG_ATTACH_COUNT,
};
pub use bridge::{update_bridge, Bridge};
pub use common::thread_sleep;
pub use config::{
    configured, configured_chat_id, display_session_label, load_notify_cfg, telegram_creds, telegram_transmit_allowed,
};
pub use ephemeral::{
    finalize_ephemeral_messages, is_sessions_panel_message, load_ephemeral_messages, note_sessions_panel,
    register_ephemeral_bar, register_ephemeral_timeout, retire_sessions_panels, schedule_telegram_message_delete,
    schedule_telegram_reaction, set_ephemeral_timeout_hook, set_reaction_delay_s, set_session_panel_safety_s,
    set_session_panel_ttl_s, unregister_ephemeral_message,
};
pub use general_consolidator::{
    classify_general_message, compact_general_summary, consolidate_expiring_general_messages, general_consolidate_age_s,
    general_consolidate_interval_s, plan_group_digest_cards, DigestPlan,
};
pub use error::{ApiError, ApiErrorKind};
pub use http::{default_is_pytest, get_bytes, is_live_outbound_blocked, is_loopback_url, post, telegram_message_id};
pub use icons::{
    clear_forum_icon_cache, fetch_forum_topic_icon_ids, forum_icon_custom_emoji_id, forum_sticker_emoji,
    forum_topic_title, launch_forum_icon_and_suffix, FORUM_ICON_COLOR_GREEN,
};
pub use keyboards::{
    build_context_keyboard, build_general_options_keyboard, build_general_readme_keyboard,
    build_general_readme_submenu_keyboard, build_kill_autoclose_keyboard, build_let_go_autoclose_keyboard,
    build_max_turns_keyboard, build_options_keyboard, build_purged_topic_keyboard, build_readme_card_keyboard,
    build_ready_options_menu,
};
pub use ledger::{append_topic_ledger, cross_check_ledger_sessions, load_unclosed_ledger_topics, TOPIC_LEDGER_PATH};
pub use ledger_purge::{delete_all_forum_topics, purge_unclosed_ledger_topics};
pub use outbound::{clear_awaiting_prompt_card, mirror_user_turn_if_needed, notify_turn_ready};
pub use route::{poll_telegram_once, route_telegram_update, TelegramRuntime};
pub use taxonomy::{policy_for, resolve_category, CategoryPolicy, MessageCategory};
pub use topic_msgs::{
    clear_forum_topic_messages, load_topic_message_ids, load_topic_message_records, remember_topic_message,
    save_topic_message_ids, save_topic_message_records, MAX_TOPIC_MSG_IDS,
};
pub use topic_store::{
    aliases_for_thread, clamp_stale_topic_timestamps, dedicated_topic_id, ensure_topic_registry, get_fleet_setting,
    get_topic_forward_thinking, get_topic_record, is_dedicated_topic, load_topics_registry, save_topics_registry,
    set_fleet_setting, set_topic_forward_thinking, sync_tg_topic_file, topic_path, topic_ttl_seconds,
    topics_registry_path, upsert_topic_record,
};
pub use topics_bind::{bind_resumed_topic, delete_forum_topic, purge_deep_level_topics, resolve_session_by_topic};
pub use topics_create::get_or_create_forum_topic;
pub use topics_status::{
    close_forum_topic, reopen_forum_topic, set_topic_keep, topic_tab_icon_suffix, update_forum_topic_status,
};
pub use transport::TelegramTransport;
pub use wiretap::{audit_telegram_wire, resolve_canonical_id_for_wire, MAX_WIRETAP_BYTES};

use std::sync::Arc;

use crate::transports::{set_telegram_transport_factory, Transport};

pub fn install_default_factory() {
    set_telegram_transport_factory(Some(Arc::new(|| Arc::new(TelegramTransport::new()) as Arc<dyn Transport>)));
}
