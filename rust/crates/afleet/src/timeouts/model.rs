//! Fleet timer schema. Integer fields match Python dataclass `int` annotations.

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct FleetTimeouts {
    pub kill_autoclose_s: f64,
    pub session_panel_ttl_s: f64,
    pub session_panel_safety_s: f64,
    pub fleet_options_ttl_s: f64,
    pub readme_card_ttl_s: f64,
    pub empty_sweep_ttl_s: f64,
    pub spawn_error_ttl_s: f64,
    pub pending_launch_ttl_s: f64,
    pub reaction_delay_s: f64,
    pub topic_ttl_hours: f64,
    pub daemon_loop_sleep_s: f64,
    pub daemon_poll_timeout_s: i64,
    pub daemon_autoclose_poll_timeout_s: i64,
    pub daemon_reconcile_interval_s: f64,
    pub daemon_watch_interval_during_autoclose_s: f64,
    pub http_default_timeout_s: f64,
    pub http_fast_timeout_s: f64,
    pub http_typing_timeout_s: f64,
    pub http_topic_create_timeout_s: f64,
    pub http_attachment_upload_timeout_s: f64,
    pub http_file_lookup_timeout_s: f64,
    pub spawn_cmd_timeout_s: f64,
    pub slash_cmd_timeout_s: f64,
    pub tmux_cmd_timeout_s: f64,
    pub debrief_cmd_timeout_s: f64,
}

pub const DEFAULT_TIMEOUTS: FleetTimeouts = FleetTimeouts {
    kill_autoclose_s: 10.0,
    session_panel_ttl_s: 40.0,
    session_panel_safety_s: 2.0,
    fleet_options_ttl_s: 15.0,
    readme_card_ttl_s: 40.0,
    empty_sweep_ttl_s: 10.0,
    spawn_error_ttl_s: 16.0,
    pending_launch_ttl_s: 300.0,
    reaction_delay_s: 1.0,
    topic_ttl_hours: 3.0,
    daemon_loop_sleep_s: 2.0,
    daemon_poll_timeout_s: 2,
    daemon_autoclose_poll_timeout_s: 1,
    daemon_reconcile_interval_s: 15.0,
    daemon_watch_interval_during_autoclose_s: 2.0,
    http_default_timeout_s: 8.0,
    http_fast_timeout_s: 5.0,
    http_typing_timeout_s: 2.0,
    http_topic_create_timeout_s: 25.0,
    http_attachment_upload_timeout_s: 60.0,
    http_file_lookup_timeout_s: 12.0,
    spawn_cmd_timeout_s: 60.0,
    slash_cmd_timeout_s: 30.0,
    tmux_cmd_timeout_s: 10.0,
    debrief_cmd_timeout_s: 3.0,
};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum FieldKind {
    Float,
    Int,
}

pub(crate) fn field_kind(name: &str) -> Option<FieldKind> {
    match name {
        "daemon_poll_timeout_s" | "daemon_autoclose_poll_timeout_s" => Some(FieldKind::Int),
        "kill_autoclose_s"
        | "session_panel_ttl_s"
        | "session_panel_safety_s"
        | "fleet_options_ttl_s"
        | "readme_card_ttl_s"
        | "empty_sweep_ttl_s"
        | "spawn_error_ttl_s"
        | "pending_launch_ttl_s"
        | "reaction_delay_s"
        | "topic_ttl_hours"
        | "daemon_loop_sleep_s"
        | "daemon_reconcile_interval_s"
        | "daemon_watch_interval_during_autoclose_s"
        | "http_default_timeout_s"
        | "http_fast_timeout_s"
        | "http_typing_timeout_s"
        | "http_topic_create_timeout_s"
        | "http_attachment_upload_timeout_s"
        | "http_file_lookup_timeout_s"
        | "spawn_cmd_timeout_s"
        | "slash_cmd_timeout_s"
        | "tmux_cmd_timeout_s"
        | "debrief_cmd_timeout_s" => Some(FieldKind::Float),
        _ => None,
    }
}

pub(crate) const UI_KEYS: &[&str] = &[
    "kill_autoclose_s",
    "session_panel_ttl_s",
    "session_panel_safety_s",
    "fleet_options_ttl_s",
    "readme_card_ttl_s",
    "empty_sweep_ttl_s",
    "spawn_error_ttl_s",
    "pending_launch_ttl_s",
    "reaction_delay_s",
    "topic_ttl_hours",
];

pub(crate) const DAEMON_KEYS: &[&str] = &[
    "daemon_loop_sleep_s",
    "daemon_poll_timeout_s",
    "daemon_autoclose_poll_timeout_s",
    "daemon_reconcile_interval_s",
    "daemon_watch_interval_during_autoclose_s",
];

pub(crate) const TRANSPORT_KEYS: &[&str] = &[
    "http_default_timeout_s",
    "http_fast_timeout_s",
    "http_typing_timeout_s",
    "http_topic_create_timeout_s",
    "http_attachment_upload_timeout_s",
    "http_file_lookup_timeout_s",
    "spawn_cmd_timeout_s",
    "slash_cmd_timeout_s",
    "tmux_cmd_timeout_s",
    "debrief_cmd_timeout_s",
];

pub(crate) fn group_header(group: &str) -> &'static str {
    match group {
        "ui" => "Lifecycle & Ephemeral UI TTLs (seconds, except topic_ttl_hours)",
        "daemon" => "Fleet Daemon Loop & Telegram Polling Cadence (seconds)",
        "transport" => "Telegram HTTP & Subprocess Command Timeouts (seconds)",
        _ => group_header_fallback(),
    }
}

fn group_header_fallback() -> &'static str {
    ""
}

pub(crate) fn timer_comment(key: &str) -> &'static str {
    match key {
        "kill_autoclose_s" => "Countdown before a killed/let-go topic is deleted (bar + abort window)",
        "session_panel_ttl_s" => "Auto-delete lifetime for /sessions picker cards in #General",
        "session_panel_safety_s" => "Grace buffer when retiring/deleting session panels",
        "fleet_options_ttl_s" => "Auto-delete lifetime for #General Options menu & removed-session picker",
        "readme_card_ttl_s" => "Auto-delete lifetime for transient readme cards (Topics/Engines/Tiers/Sessions)",
        "empty_sweep_ttl_s" => "Auto-delete lifetime for 'No inactive topics to remove.' notice",
        "spawn_error_ttl_s" => "Auto-delete lifetime for #General picker spawn failure notices",
        "pending_launch_ttl_s" => "How long Step 3 of the interactive picker waits for your prompt (5m)",
        "reaction_delay_s" => "Delay before posting acknowledgment emoji reaction on received/pinned msgs",
        "topic_ttl_hours" => "Hours of inactivity before an exited, unstarred topic is auto-removed (<=0 disables)",
        "daemon_loop_sleep_s" => "Idle pause between main run_fleet() loop ticks when no countdown is active",
        "daemon_poll_timeout_s" => "Telegram getUpdates long-poll timeout during normal operation",
        "daemon_autoclose_poll_timeout_s" => "Shorter getUpdates poll timeout during active kill/let-go countdown",
        "daemon_reconcile_interval_s" => "Interval between reconcile_forum_topics() sweeps",
        "daemon_watch_interval_during_autoclose_s" => "Throttled watch_turns_once() interval while in 1s countdown mode",
        "http_default_timeout_s" => "Standard HTTP timeout for Telegram Bot API calls (sendMessage, etc.)",
        "http_fast_timeout_s" => "Shorter HTTP timeout for quick API mutations (edit/delete/pin)",
        "http_typing_timeout_s" => "Fast timeout for sendChatAction ('typing' indicator)",
        "http_topic_create_timeout_s" => "Longer HTTP timeout for createForumTopic calls",
        "http_attachment_upload_timeout_s" => "HTTP timeout for uploading files/attachments to Telegram",
        "http_file_lookup_timeout_s" => "HTTP timeout for Telegram getFile lookups on incoming attachments",
        "spawn_cmd_timeout_s" => "Subprocess timeout for 'arouter --detach' from the #General picker",
        "slash_cmd_timeout_s" => "Subprocess timeout for slash-command launches (/cheap, /balanced, /smart)",
        "tmux_cmd_timeout_s" => "Subprocess timeout for tmux and supervisor control commands",
        "debrief_cmd_timeout_s" => "Short subprocess timeout for session debrief lookups",
        _ => "",
    }
}

#[derive(Clone, Copy, Debug)]
pub(crate) enum TimeoutVal {
    Int(i64),
    Float(f64),
}

impl TimeoutVal {
    pub(crate) fn as_f64(self) -> f64 {
        match self {
            TimeoutVal::Int(i) => i as f64,
            TimeoutVal::Float(f) => f,
        }
    }

    pub(crate) fn as_i64(self) -> i64 {
        match self {
            TimeoutVal::Int(i) => i,
            TimeoutVal::Float(f) => f as i64,
        }
    }

    pub(crate) fn json_literal(self) -> String {
        match self {
            TimeoutVal::Int(i) => i.to_string(),
            TimeoutVal::Float(f) => serde_json::to_string(&f).unwrap_or_else(|_| f.to_string()),
        }
    }
}

pub(crate) fn get_val(t: &FleetTimeouts, name: &str) -> Option<TimeoutVal> {
    Some(match name {
        "kill_autoclose_s" => TimeoutVal::Float(t.kill_autoclose_s),
        "session_panel_ttl_s" => TimeoutVal::Float(t.session_panel_ttl_s),
        "session_panel_safety_s" => TimeoutVal::Float(t.session_panel_safety_s),
        "fleet_options_ttl_s" => TimeoutVal::Float(t.fleet_options_ttl_s),
        "readme_card_ttl_s" => TimeoutVal::Float(t.readme_card_ttl_s),
        "empty_sweep_ttl_s" => TimeoutVal::Float(t.empty_sweep_ttl_s),
        "spawn_error_ttl_s" => TimeoutVal::Float(t.spawn_error_ttl_s),
        "pending_launch_ttl_s" => TimeoutVal::Float(t.pending_launch_ttl_s),
        "reaction_delay_s" => TimeoutVal::Float(t.reaction_delay_s),
        "topic_ttl_hours" => TimeoutVal::Float(t.topic_ttl_hours),
        "daemon_loop_sleep_s" => TimeoutVal::Float(t.daemon_loop_sleep_s),
        "daemon_poll_timeout_s" => TimeoutVal::Int(t.daemon_poll_timeout_s),
        "daemon_autoclose_poll_timeout_s" => TimeoutVal::Int(t.daemon_autoclose_poll_timeout_s),
        "daemon_reconcile_interval_s" => TimeoutVal::Float(t.daemon_reconcile_interval_s),
        "daemon_watch_interval_during_autoclose_s" => {
            TimeoutVal::Float(t.daemon_watch_interval_during_autoclose_s)
        }
        "http_default_timeout_s" => TimeoutVal::Float(t.http_default_timeout_s),
        "http_fast_timeout_s" => TimeoutVal::Float(t.http_fast_timeout_s),
        "http_typing_timeout_s" => TimeoutVal::Float(t.http_typing_timeout_s),
        "http_topic_create_timeout_s" => TimeoutVal::Float(t.http_topic_create_timeout_s),
        "http_attachment_upload_timeout_s" => TimeoutVal::Float(t.http_attachment_upload_timeout_s),
        "http_file_lookup_timeout_s" => TimeoutVal::Float(t.http_file_lookup_timeout_s),
        "spawn_cmd_timeout_s" => TimeoutVal::Float(t.spawn_cmd_timeout_s),
        "slash_cmd_timeout_s" => TimeoutVal::Float(t.slash_cmd_timeout_s),
        "tmux_cmd_timeout_s" => TimeoutVal::Float(t.tmux_cmd_timeout_s),
        "debrief_cmd_timeout_s" => TimeoutVal::Float(t.debrief_cmd_timeout_s),
        _ => return None,
    })
}

pub(crate) fn set_val(t: &mut FleetTimeouts, name: &str, val: TimeoutVal) -> bool {
    match name {
        "kill_autoclose_s" => t.kill_autoclose_s = val.as_f64(),
        "session_panel_ttl_s" => t.session_panel_ttl_s = val.as_f64(),
        "session_panel_safety_s" => t.session_panel_safety_s = val.as_f64(),
        "fleet_options_ttl_s" => t.fleet_options_ttl_s = val.as_f64(),
        "readme_card_ttl_s" => t.readme_card_ttl_s = val.as_f64(),
        "empty_sweep_ttl_s" => t.empty_sweep_ttl_s = val.as_f64(),
        "spawn_error_ttl_s" => t.spawn_error_ttl_s = val.as_f64(),
        "pending_launch_ttl_s" => t.pending_launch_ttl_s = val.as_f64(),
        "reaction_delay_s" => t.reaction_delay_s = val.as_f64(),
        "topic_ttl_hours" => t.topic_ttl_hours = val.as_f64(),
        "daemon_loop_sleep_s" => t.daemon_loop_sleep_s = val.as_f64(),
        "daemon_poll_timeout_s" => t.daemon_poll_timeout_s = val.as_i64(),
        "daemon_autoclose_poll_timeout_s" => t.daemon_autoclose_poll_timeout_s = val.as_i64(),
        "daemon_reconcile_interval_s" => t.daemon_reconcile_interval_s = val.as_f64(),
        "daemon_watch_interval_during_autoclose_s" => {
            t.daemon_watch_interval_during_autoclose_s = val.as_f64()
        }
        "http_default_timeout_s" => t.http_default_timeout_s = val.as_f64(),
        "http_fast_timeout_s" => t.http_fast_timeout_s = val.as_f64(),
        "http_typing_timeout_s" => t.http_typing_timeout_s = val.as_f64(),
        "http_topic_create_timeout_s" => t.http_topic_create_timeout_s = val.as_f64(),
        "http_attachment_upload_timeout_s" => t.http_attachment_upload_timeout_s = val.as_f64(),
        "http_file_lookup_timeout_s" => t.http_file_lookup_timeout_s = val.as_f64(),
        "spawn_cmd_timeout_s" => t.spawn_cmd_timeout_s = val.as_f64(),
        "slash_cmd_timeout_s" => t.slash_cmd_timeout_s = val.as_f64(),
        "tmux_cmd_timeout_s" => t.tmux_cmd_timeout_s = val.as_f64(),
        "debrief_cmd_timeout_s" => t.debrief_cmd_timeout_s = val.as_f64(),
        _ => return false,
    }
    true
}

pub(crate) fn timeout_as_f64(t: &FleetTimeouts, name: &str) -> Option<f64> {
    get_val(t, name).map(TimeoutVal::as_f64)
}
