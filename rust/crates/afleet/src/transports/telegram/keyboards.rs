//! Pure Telegram inline-keyboard builders.

use serde_json::{Map, Value};

use super::common::{button, button64, sha_or_dash};

pub type TgKeyboard = Vec<Vec<Map<String, Value>>>;

const README_TOPICS: &[(&str, &str)] = &[
    ("topics", "\u{1f5c2}\u{fe0f} topics readme"),
    ("modes", "\u{1f3a8} modes readme"),
    ("expert", "\u{1f393} expert readme"),
    ("engines", "\u{1f6e0}\u{fe0f} engines readme"),
    ("tiers", "\u{1f916} tiers readme"),
    ("sessions", "\u{1f4cb} sessions readme"),
];

pub fn build_purged_topic_keyboard(session_name: &str, sha: &str) -> TgKeyboard {
    let sha_s = sha_or_dash(sha);
    vec![vec![
        button64("\u{25b6}\u{fe0f} resume", &format!("reopen:{session_name}:{sha_s}")),
        button64("\u{1f4dc} log", &format!("log:{session_name}:{sha_s}")),
    ]]
}

pub fn build_kill_autoclose_keyboard(session_name: &str, sha: &str) -> TgKeyboard {
    let sha_s = sha_or_dash(sha);
    vec![vec![button64(
        "\u{25b6}\u{fe0f} resume",
        &format!("reopen:{session_name}:{sha_s}"),
    )]]
}

pub fn build_let_go_autoclose_keyboard(session_name: &str) -> TgKeyboard {
    vec![vec![button64("\u{270b} abort", &format!("abort:{session_name}"))]]
}

pub fn build_max_turns_keyboard(session_name: &str, sha: &str) -> TgKeyboard {
    let sha_s = sha_or_dash(sha);
    vec![
        vec![
            button64("\u{25b6}\u{fe0f} Continue (Yes)", &format!("maxturns:yes:{session_name}")),
            button64("\u{1f6e0} Debrief", &format!("tools:{session_name}:{sha_s}")),
            button64("\u{1f6d1} Kill", &format!("kill:{session_name}")),
        ],
        vec![
            button64("\u{1f4dc} log", &format!("log:{session_name}:{sha_s}")),
            button64("\u{1f4fa} live", &format!("screen:{session_name}:{sha_s}")),
        ],
    ]
}

pub fn build_ready_options_menu(
    session_name: &str,
    sha: &str,
    starred: bool,
    thoughts_enabled: Option<bool>,
) -> TgKeyboard {
    let sha_s = sha_or_dash(sha);
    let star = if starred {
        button("unstar \u{2606}", &format!("star:{session_name}"))
    } else {
        button("star \u{2b50}\u{fe0f}", &format!("star:{session_name}"))
    };
    let mut rows = vec![
        vec![
            button64("live", &format!("screen:{session_name}:{sha_s}")),
            button64("log", &format!("log:{session_name}:{sha_s}")),
            button64("tools", &format!("tools:{session_name}:{sha_s}")),
        ],
        vec![button("\u{1f6d1} kill", &format!("kill:{session_name}")), star],
    ];
    if let Some(enabled) = thoughts_enabled {
        let label = if enabled {
            "\u{1f515} mute thoughts"
        } else {
            "\u{1f514} unmute thoughts"
        };
        rows.push(vec![button64(label, &format!("think:toggle:{session_name}:{sha_s}"))]);
    }
    rows
}

pub fn build_context_keyboard(
    session_name: &str,
    sha: &str,
    mode: &str,
    _telemetry: Option<&Map<String, Value>>,
) -> TgKeyboard {
    if matches!(mode, "system" | "none" | "status" | "user_turn") || session_name == "arouter-fleet" {
        if mode == "ps" {
            return vec![vec![button("\u{1f504} refresh", "sessions:all")]];
        }
        return Vec::new();
    }
    let sha_s = sha_or_dash(sha);
    if mode == "spawn" {
        return vec![vec![button64("options", &format!("opts:{session_name}:{sha_s}"))]];
    }
    if mode == "finished" {
        return vec![vec![
            button("star \u{2b50}\u{fe0f}", &format!("star:{session_name}")),
            button64("options", &format!("opts:{session_name}:{sha_s}")),
            button("let go \u{1f4a8}", &format!("letgo:{session_name}")),
        ]];
    }
    vec![vec![button64("options", &format!("opts:{session_name}:{sha_s}"))]]
}

pub fn build_options_keyboard(
    session_name: &str,
    sha: &str,
    starred: bool,
    thoughts_enabled: Option<bool>,
) -> TgKeyboard {
    build_ready_options_menu(session_name, sha, starred, thoughts_enabled)
}

pub fn build_general_readme_keyboard() -> TgKeyboard {
    vec![
        vec![button("\u{1f4da} readme", "readme:guide")],
        vec![button("\u{2699}\u{fe0f} options", "readme:options")],
        vec![button("\u{1f4cb} sessions", "sessions:open")],
        vec![button("\u{26a1} start", "new:start")],
    ]
}

pub fn build_general_options_keyboard(forward_thinking: Option<bool>) -> TgKeyboard {
    let mut rows = vec![
        vec![button("\u{1f9fd} clear General", "fleetopt:clear_confirm")],
        vec![button(
            "\u{1f9f9} remove inactive topics",
            "fleetopt:remove_inactive_confirm",
        )],
        vec![button("\u{1f5d1} remove all topics", "fleetopt:remove_all_confirm")],
    ];
    if let Some(on) = forward_thinking {
        let label = if on {
            "\u{1f515} mute thoughts (global)"
        } else {
            "\u{1f514} unmute thoughts (global)"
        };
        rows.push(vec![button(label, "fleetopt:toggle_thoughts")]);
    }
    rows.push(vec![button("\u{2716}\u{fe0f} close", "fleetopt:close")]);
    rows
}

pub fn build_general_readme_submenu_keyboard() -> TgKeyboard {
    let mut rows: TgKeyboard = README_TOPICS
        .iter()
        .map(|(key, label)| vec![button(label, &format!("readme:card:{key}"))])
        .collect();
    rows.push(vec![button("\u{25c0}\u{fe0f} back", "readme:back")]);
    rows
}

pub fn build_readme_card_keyboard(active_topic: &str) -> TgKeyboard {
    let active = active_topic.trim().to_lowercase();
    let mut rows: TgKeyboard = README_TOPICS
        .iter()
        .filter(|(key, _)| *key != active)
        .map(|(key, label)| vec![button(label, &format!("readme:card:{key}"))])
        .collect();
    rows.push(vec![button("\u{25c0}\u{fe0f} back", "fleetopt:close")]);
    rows
}
