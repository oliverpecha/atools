//! Launch-card and notify-config facade over the Telegram transport.

use serde_json::Value;

use std::collections::HashMap;

use crate::cards;
use crate::state::prompts_match;
use crate::transports::telegram::{self as tg, ApiError};

pub use tg::{configured, display_session_label, load_notify_cfg, telegram_creds, telegram_transmit_allowed};

pub fn notify_fail(msg: &str) {
    let env = std::env::var("ATOOLS_LOG_DIR").unwrap_or_default();
    let path = if !env.trim().is_empty() {
        std::path::PathBuf::from(env.trim()).join("arouter-fleet.log")
    } else if let Some(home) = std::env::var_os("HOME") {
        std::path::PathBuf::from(home).join(".atools/logs/arouter-fleet.log")
    } else {
        std::path::PathBuf::from(".atools/logs/arouter-fleet.log")
    };
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let line = format!("{} {msg}\n", utc_stamp_now());
    if let Ok(mut fp) = std::fs::OpenOptions::new().create(true).append(true).open(path) {
        let _ = std::io::Write::write_all(&mut fp, line.as_bytes());
    }
}

pub fn post(url: &str, body: &[u8], headers: &HashMap<String, String>, timeout: f64) -> Result<Vec<u8>, ApiError> {
    tg::post(url, body, headers, timeout)
}

pub fn forum_topic_icon_ids(cfg: Option<&Value>) -> HashMap<String, String> {
    tg::fetch_forum_topic_icon_ids(cfg, &post)
}

pub fn forum_icon_custom_emoji_id(status_icon: &str, cfg: Option<&Value>) -> Option<String> {
    tg::forum_icon_custom_emoji_id(status_icon, cfg, &post)
}

pub fn launch_forum_icon_and_suffix(origin: &str) -> (String, String) {
    tg::launch_forum_icon_and_suffix(origin, &post)
}

pub fn format_launch_header(session_name: &str, source: &str) -> String {
    cards::format_launch_header(session_name, source, &display_session_label)
}

pub fn format_launch_prompt_body(prompt: &str) -> String {
    cards::format_launch_prompt_body(prompt)
}

pub fn format_launch_card(session_name: &str, prompt: &str, source: &str) -> String {
    cards::format_launch_card(session_name, prompt, source, &display_session_label)
}

pub fn format_vps_followup_card(prompt: &str) -> String {
    cards::format_vps_followup_card(prompt)
}

pub fn format_hijacked_card(session_name: &str, elapsed_s: f64) -> String {
    cards::format_hijacked_card(session_name, elapsed_s, &display_session_label)
}

pub fn forum_topic_title(session_name: &str, icon: &str, suffix: &str) -> String {
    let _ = icon;
    tg::forum_topic_title(session_name, icon, suffix)
}

pub fn initial_vps_prompt_to_mirror(
    origin: &str,
    resumed_from: &str,
    launch_prompt: &str,
    last_user_msg: &str,
    user_turns: i64,
) -> String {
    if origin.trim().eq_ignore_ascii_case("telegram") {
        return String::new();
    }
    if !resumed_from.trim().is_empty() {
        return String::new();
    }
    if user_turns > 1 {
        return String::new();
    }
    let launch = launch_prompt.trim();
    let last = last_user_msg.trim();
    if launch.is_empty() && last.is_empty() {
        return String::new();
    }
    if !last.is_empty() && !launch.is_empty() && !prompts_match(last, launch) {
        return String::new();
    }
    if last.is_empty() { launch } else { last }.to_string()
}

fn utc_stamp_now() -> String {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let days = secs.div_euclid(86_400);
    let tod = secs.rem_euclid(86_400) as u32;
    let hour = tod / 3600;
    let min = (tod % 3600) / 60;
    let sec = tod % 60;
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = (z - era * 146_097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146_096) / 365;
    let y = yoe as i64 + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let month = (if mp < 10 { mp + 3 } else { mp - 9 }) as u32;
    let year = (y + if month <= 2 { 1 } else { 0 }) as i32;
    format!("{year:04}-{month:02}-{day:02}T{hour:02}:{min:02}:{sec:02}Z")
}

pub fn configured_or_load(cfg: Option<&Value>) -> bool {
    match cfg {
        Some(v) => configured(v),
        None => configured(&load_notify_cfg()),
    }
}
