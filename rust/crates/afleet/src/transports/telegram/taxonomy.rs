//! Seven-category Telegram message taxonomy.

use serde_json::Value;

use crate::jsonutil::{py_falsy, py_str};
use crate::timeouts::DEFAULT_TIMEOUTS;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum MessageCategory {
    Transcript,
    Cognition,
    ErrorApproval,
    LifecycleControls,
    SessionPanel,
    MicroSignal,
    TopicMutation,
    DestructiveConfirm,
}

impl MessageCategory {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Transcript => "transcript",
            Self::Cognition => "cognition",
            Self::ErrorApproval => "error_approval",
            Self::LifecycleControls => "lifecycle_controls",
            Self::SessionPanel => "session_panel",
            Self::MicroSignal => "micro_signal",
            Self::TopicMutation => "topic_mutation",
            Self::DestructiveConfirm => "destructive_confirm",
        }
    }

    pub fn all() -> [MessageCategory; 8] {
        [
            Self::Transcript,
            Self::Cognition,
            Self::ErrorApproval,
            Self::LifecycleControls,
            Self::SessionPanel,
            Self::MicroSignal,
            Self::TopicMutation,
            Self::DestructiveConfirm,
        ]
    }

    pub fn parse(raw: &str) -> Option<Self> {
        Self::all().into_iter().find(|cat| cat.as_str() == raw)
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct CategoryPolicy {
    pub category: MessageCategory,
    pub origin: &'static str,
    pub scope: &'static str,
    pub persistence: &'static str,
    pub track_in_tg_msgs: bool,
    pub ephemeral_kind: Option<&'static str>,
    pub default_ttl_s: Option<f64>,
}

pub fn policy_for(category: MessageCategory) -> CategoryPolicy {
    match category {
        MessageCategory::Transcript => CategoryPolicy {
            category,
            origin: "user_or_engine",
            scope: "session_topic",
            persistence: "persistent",
            track_in_tg_msgs: true,
            ephemeral_kind: None,
            default_ttl_s: None,
        },
        MessageCategory::Cognition => CategoryPolicy {
            category,
            origin: "engine_watcher",
            scope: "session_topic",
            persistence: "persistent",
            track_in_tg_msgs: true,
            ephemeral_kind: None,
            default_ttl_s: None,
        },
        MessageCategory::ErrorApproval => CategoryPolicy {
            category,
            origin: "engine_watcher",
            scope: "session_topic",
            persistence: "persistent_editable",
            track_in_tg_msgs: true,
            ephemeral_kind: None,
            default_ttl_s: None,
        },
        MessageCategory::LifecycleControls => CategoryPolicy {
            category,
            origin: "fleet_or_router",
            scope: "topic_and_general",
            persistence: "persistent_or_countdown",
            track_in_tg_msgs: true,
            ephemeral_kind: Some("countdown"),
            default_ttl_s: None,
        },
        MessageCategory::SessionPanel => CategoryPolicy {
            category,
            origin: "fleet",
            scope: "general",
            persistence: "ephemeral",
            track_in_tg_msgs: true,
            ephemeral_kind: Some("panel"),
            default_ttl_s: Some(DEFAULT_TIMEOUTS.session_panel_ttl_s),
        },
        MessageCategory::MicroSignal => CategoryPolicy {
            category,
            origin: "fleet",
            scope: "chat_or_topic",
            persistence: "transient",
            track_in_tg_msgs: false,
            ephemeral_kind: Some("react"),
            default_ttl_s: None,
        },
        MessageCategory::TopicMutation => CategoryPolicy {
            category,
            origin: "fleet",
            scope: "session_topic",
            persistence: "stateful",
            track_in_tg_msgs: false,
            ephemeral_kind: None,
            default_ttl_s: None,
        },
        MessageCategory::DestructiveConfirm => CategoryPolicy {
            category,
            origin: "fleet",
            scope: "topic_and_general",
            persistence: "ephemeral",
            track_in_tg_msgs: true,
            ephemeral_kind: Some("countdown"),
            default_ttl_s: Some(15.0),
        },
    }
}

fn mode_category(mode: &str) -> MessageCategory {
    match mode {
        "turn" | "user_turn" | "attachment" | "document" => MessageCategory::Transcript,
        "thought" | "plan" | "cognition" => MessageCategory::Cognition,
        "error" | "approval" | "question" | "max_turns" => MessageCategory::ErrorApproval,
        "spawn" | "finished" | "status" | "system" | "lifecycle" | "controls" | "countdown" | "readme" | "none" => {
            MessageCategory::LifecycleControls
        }
        "ps" | "sessions_panel" => MessageCategory::SessionPanel,
        "destructive_confirm" => MessageCategory::DestructiveConfirm,
        _ => MessageCategory::Transcript,
    }
}

fn method_category(method: &str) -> Option<MessageCategory> {
    match method {
        "setMessageReaction" | "pinChatMessage" | "sendChatAction" | "setMyCommands" => Some(MessageCategory::MicroSignal),
        "createForumTopic" | "editForumTopic" | "closeForumTopic" | "reopenForumTopic" | "deleteForumTopic"
        | "getForumTopicIconStickers" => Some(MessageCategory::TopicMutation),
        _ => None,
    }
}

pub fn resolve_category(mode: &str, explicit: Option<&Value>, method: &str) -> Result<MessageCategory, String> {
    if let Some(value) = explicit {
        if !py_falsy(value) {
            let raw = py_str(value).trim().to_lowercase();
            if !raw.is_empty() {
                return MessageCategory::parse(&raw).ok_or_else(|| {
                    format!(
                        "Unknown Telegram MessageCategory: {}",
                        super::common::py_repr(&py_str(value))
                    )
                });
            }
        }
    }
    if !method.is_empty() {
        if let Some(cat) = method_category(method) {
            return Ok(cat);
        }
    }
    let mode = if mode.trim().is_empty() { "turn" } else { mode.trim() };
    Ok(mode_category(&mode.to_lowercase()))
}
