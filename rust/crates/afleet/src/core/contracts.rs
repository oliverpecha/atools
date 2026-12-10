//! Typed domain contracts for fleet events and inbound commands.

use serde_json::{Map, Value};

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ContractError {
    Contract(String),
    Ambiguous(String),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EventKind {
    SessionStarted,
    UserTurn,
    TurnReady,
    TurnPretool,
    TurnDraft,
    MaxTurnsPause,
    SessionFinished,
    TopicPurged,
}

impl EventKind {
    pub fn as_str(self) -> &'static str {
        match self {
            EventKind::SessionStarted => "session_started",
            EventKind::UserTurn => "user_turn",
            EventKind::TurnReady => "turn_ready",
            EventKind::TurnPretool => "turn_pretool",
            EventKind::TurnDraft => "turn_draft",
            EventKind::MaxTurnsPause => "max_turns_pause",
            EventKind::SessionFinished => "session_finished",
            EventKind::TopicPurged => "topic_purged",
        }
    }

    pub fn parse(raw: &str) -> Result<Self, ContractError> {
        Ok(match raw {
            "session_started" => EventKind::SessionStarted,
            "user_turn" => EventKind::UserTurn,
            "turn_ready" => EventKind::TurnReady,
            "turn_pretool" => EventKind::TurnPretool,
            "turn_draft" => EventKind::TurnDraft,
            "max_turns_pause" => EventKind::MaxTurnsPause,
            "session_finished" => EventKind::SessionFinished,
            "topic_purged" => EventKind::TopicPurged,
            other => {
                return Err(ContractError::Ambiguous(format!("unknown event kind '{other}'")))
            }
        })
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CommandKind {
    SendPrompt,
    KillSession,
    LetGoSession,
    ReopenTopic,
    ToggleStar,
    ShowOptions,
    ShowLog,
    ShowTools,
    MaxturnsContinue,
    AbortAutoclose,
    ListSessions,
}

impl CommandKind {
    pub fn as_str(self) -> &'static str {
        match self {
            CommandKind::SendPrompt => "send_prompt",
            CommandKind::KillSession => "kill_session",
            CommandKind::LetGoSession => "let_go_session",
            CommandKind::ReopenTopic => "reopen_topic",
            CommandKind::ToggleStar => "toggle_star",
            CommandKind::ShowOptions => "show_options",
            CommandKind::ShowLog => "show_log",
            CommandKind::ShowTools => "show_tools",
            CommandKind::MaxturnsContinue => "maxturns_continue",
            CommandKind::AbortAutoclose => "abort_autoclose",
            CommandKind::ListSessions => "list_sessions",
        }
    }

    pub fn parse(raw: &str) -> Result<Self, ContractError> {
        Ok(match raw {
            "send_prompt" => CommandKind::SendPrompt,
            "kill_session" => CommandKind::KillSession,
            "let_go_session" => CommandKind::LetGoSession,
            "reopen_topic" => CommandKind::ReopenTopic,
            "toggle_star" => CommandKind::ToggleStar,
            "show_options" => CommandKind::ShowOptions,
            "show_log" => CommandKind::ShowLog,
            "show_tools" => CommandKind::ShowTools,
            "maxturns_continue" => CommandKind::MaxturnsContinue,
            "abort_autoclose" => CommandKind::AbortAutoclose,
            "list_sessions" => CommandKind::ListSessions,
            other => {
                return Err(ContractError::Contract(format!("unknown command kind '{other}'")))
            }
        })
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct FleetEvent {
    pub kind: EventKind,
    pub session: String,
    pub sha: String,
    pub text: String,
    pub exit_code: Option<i64>,
    pub origin: String,
    pub telemetry: Map<String, Value>,
    pub extra: Map<String, Value>,
}

impl FleetEvent {
    pub fn new(kind: EventKind, session: impl Into<String>) -> Self {
        Self {
            kind,
            session: session.into(),
            sha: String::new(),
            text: String::new(),
            exit_code: None,
            origin: String::new(),
            telemetry: Map::new(),
            extra: Map::new(),
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct FleetCommand {
    pub kind: CommandKind,
    pub session: String,
    pub sha: String,
    pub text: String,
    pub source: String,
    pub message_id: Option<i64>,
    pub thread_id: Option<i64>,
    pub extra: Map<String, Value>,
}

impl FleetCommand {
    pub fn new(kind: CommandKind) -> Self {
        Self {
            kind,
            session: String::new(),
            sha: String::new(),
            text: String::new(),
            source: "telegram".to_string(),
            message_id: None,
            thread_id: None,
            extra: Map::new(),
        }
    }
}
