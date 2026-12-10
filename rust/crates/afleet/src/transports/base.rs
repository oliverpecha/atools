//! Messaging transport trait. Telegram's concrete adapter arrives in Wave 4B.

use serde_json::{Map, Value};

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TransportError {
    Contract(String),
    Ambiguous(String),
}

pub trait Transport: Send + Sync {
    fn name(&self) -> &str;

    fn start(&self) {}

    fn poll_tick(&self, _timeout: i64) {}

    fn route_update(&self, _update: &Value) -> String {
        String::new()
    }

    fn send_message(
        &self,
        session: &str,
        sha: &str,
        text: &str,
        extra: Option<&Map<String, Value>>,
    ) -> bool;

    fn notify_turn_ready(&self, session: &str, telemetry: &Map<String, Value>) -> bool;

    fn mirror_user_turn(
        &self,
        session: &str,
        user_text: &str,
        sha: &str,
        skip_text: Option<&str>,
    ) -> bool;

    fn update_status(&self, session: &str, icon: &str, suffix: &str) -> bool;

    fn send_typing(&self, session: &str);
}
