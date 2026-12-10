//! `TelegramTransport` — the fleet `Transport` adapter for the Bot API.

use serde_json::{Map, Value};

use super::api_actions::send_chat_action;
use super::api_send::send_telegram;
use super::http::post as live_post;
use super::outbound::{mirror_user_turn_if_needed, notify_turn_ready};
use super::route::{route_telegram_update, TelegramRuntime};
use super::topics_status::update_forum_topic_status;
use crate::transports::Transport;

pub struct TelegramTransport {
    runtime: TelegramRuntime,
}

impl TelegramTransport {
    pub fn new() -> Self {
        Self { runtime: TelegramRuntime::new() }
    }

    pub fn offset(&self) -> i64 {
        self.runtime.offset()
    }
}

impl Default for TelegramTransport {
    fn default() -> Self {
        Self::new()
    }
}

impl Transport for TelegramTransport {
    fn name(&self) -> &str {
        "telegram"
    }

    fn start(&self) {
        self.runtime.start(&live_post);
    }

    fn poll_tick(&self, timeout: i64) {
        self.runtime.poll_tick(timeout, &live_post);
    }

    fn route_update(&self, update: &Value) -> String {
        route_telegram_update(update, &live_post)
    }

    fn send_message(&self, session: &str, sha: &str, text: &str, extra: Option<&Map<String, Value>>) -> bool {
        send_telegram(session, sha, text, extra, &live_post).is_truthy()
    }

    fn notify_turn_ready(&self, session: &str, telemetry: &Map<String, Value>) -> bool {
        notify_turn_ready(session, telemetry, &live_post)
    }

    fn mirror_user_turn(&self, session: &str, user_text: &str, sha: &str, skip_text: Option<&str>) -> bool {
        mirror_user_turn_if_needed(session, user_text, sha, skip_text, true, "vps", false, &live_post)
    }

    fn update_status(&self, session: &str, icon: &str, suffix: &str) -> bool {
        update_forum_topic_status(session, icon, suffix, None, &live_post)
    }

    fn send_typing(&self, session: &str) {
        let _ = send_chat_action(session, "typing", None, &live_post);
    }
}
