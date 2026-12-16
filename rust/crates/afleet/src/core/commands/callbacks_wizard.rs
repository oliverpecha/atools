//! Launch wizard, readme cards, and fleet-option callback handlers.

use std::sync::Mutex;

use serde_json::{Map, Value};

use crate::cards::{
    format_ephemeral_card_with_bar, format_general_engines_card, format_general_expert_card, format_general_modes_card,
    format_general_options_card, format_general_sessions_guide_card, format_general_tiers_card, format_general_wiki_card,
};
use crate::jsonutil::json_f64;
use crate::notify::{self, global_forward_thinking_enabled, set_global_forward_thinking};
use crate::transports::telegram::{
    build_general_options_keyboard, build_general_readme_keyboard, build_general_readme_submenu_keyboard, build_readme_card_keyboard,
};

use super::callbacks_pickers::{
    build_engine_picker, build_label_wait_card, build_mode_picker, build_modes_readme_card, build_tier_picker, format_removed_resume_picker,
};
use super::callbacks_util::{btn, edit_ephemeral, edit_or_send, kb_value, post_ephemeral, system_extra};
use super::wizard::{
    begin_mode, clear_pending, has_pending_general_launch, load_guide_msg_id, modes_from_hooks, set_pending_msg_id, spawn_pending_general_session,
    timeout_s,
};

fn active_readme() -> &'static Mutex<i64> {
    static ACTIVE: Mutex<i64> = Mutex::new(0);
    &ACTIVE
}

pub const DESTRUCTIVE_CONFIRM_TTL_S: f64 = 15.0;

pub fn destructive_confirm_card(
    title: &str,
    detail: &str,
    confirm_label: &str,
    confirm_callback: &str,
    cancel_callback: &str,
) -> (String, Vec<Vec<Map<String, Value>>>) {
    let cancel = if cancel_callback.trim().is_empty() { "fleetopt:close" } else { cancel_callback.trim() };
    let confirm_cb: String = confirm_callback.chars().take(64).collect();
    let cancel_cb: String = cancel.chars().take(64).collect();
    let kb = vec![vec![
        btn(&format!("\u{26a0}\u{fe0f} {confirm_label}"), &confirm_cb),
        btn("\u{2716}\u{fe0f} cancel", &cancel_cb),
    ]];
    let body = format!("\u{26a0}\u{fe0f} **{title}**\n{detail}\nAuto-confirms in 15s unless you tap cancel.");
    let rendered = format_ephemeral_card_with_bar(&body, DESTRUCTIVE_CONFIRM_TTL_S, DESTRUCTIVE_CONFIRM_TTL_S, 8);
    (rendered, kb)
}

pub fn present_destructive_confirm(
    title: &str,
    detail: &str,
    confirm_label: &str,
    confirm_callback: &str,
    cancel_callback: &str,
    edit_message_id: Option<i64>,
    target_session: &str,
) -> Option<i64> {
    let (rendered, kb) = destructive_confirm_card(title, detail, confirm_label, confirm_callback, cancel_callback);
    let body = format!("\u{26a0}\u{fe0f} **{title}**\n{detail}\nAuto-confirms in 15s unless you tap cancel.");
    let confirm_cb: String = confirm_callback.chars().take(64).collect();
    let kb_val = kb_value(&kb);
    let mid = if let Some(id) = edit_message_id.filter(|n| *n > 0) {
        let _ = notify::edit_telegram_message(id, &rendered, Some(&kb));
        Some(id)
    } else {
        let dest = if target_session.is_empty() { crate::core::FLEET_SESSION_NAME } else { target_session };
        let mut extra = system_extra();
        extra.insert("mode".into(), Value::String("destructive_confirm".into()));
        extra.insert("category".into(), Value::String("destructive_confirm".into()));
        extra.insert("ttl_s".into(), json_f64(DESTRUCTIVE_CONFIRM_TTL_S));
        extra.insert("keyboard".into(), kb_val.clone());
        notify::outcome_id(&super::followups::send_telegram_cmd(dest, "-", &rendered, Some(&extra)))
    };
    let mid = mid.filter(|n| *n > 0)?;
    notify::register_ephemeral_timeout(mid, &body, DESTRUCTIVE_CONFIRM_TTL_S, Some(&kb_val), "countdown", None, "", &confirm_cb);
    Some(mid)
}

pub fn handle_wizard_callback(raw: &str, message_id: Option<i64>) -> Option<String> {
    if raw == "new:start" {
        clear_pending();
        let (text, kb) = build_mode_picker();
        let mut extra = system_extra();
        extra.insert("keyboard".into(), kb_value(&kb));
        let _ = super::callbacks_util::send_fleet(&text, &extra);
        return Some("new:start".into());
    }
    if raw == "new:back" {
        clear_pending();
        let (text, kb) = build_mode_picker();
        let _ = edit_or_send(message_id, &text, &kb);
        return Some("new:back".into());
    }
    if raw == "new:modes_readme" {
        clear_pending();
        let (text, kb) = build_modes_readme_card();
        let _ = edit_or_send(message_id, &text, &kb);
        return Some("new:modes_readme".into());
    }
    if let Some(mode_key) = raw.strip_prefix("new:mode:") {
        let mode_key = mode_key.trim().to_ascii_lowercase();
        return Some(mode_chosen(&mode_key, message_id));
    }
    if let Some(engine) = raw.strip_prefix("new:eng:") {
        let engine = engine.trim();
        if !engine.is_empty() {
            clear_pending();
            let (text, kb) = build_tier_picker(engine);
            let _ = edit_or_send(message_id, &text, &kb);
        }
        return Some(format!("new:eng:{engine}"));
    }
    if let Some(rest) = raw.strip_prefix("new:tier:") {
        let mut parts = rest.splitn(2, ':');
        let engine = parts.next().unwrap_or("").trim();
        let tier = parts.next().map(str::trim).filter(|s| !s.is_empty())?;
        clear_pending();
        begin_mode(engine, tier, "", "expert", message_id);
        let (text, kb) = build_label_wait_card(4, 4, &format!("new:eng:{engine}"));
        remember_sent(message_id, &text, &kb);
        return Some(format!("new:tier:{engine}:{tier}"));
    }
    if raw == "new:skip" {
        if !has_pending_general_launch(None) {
            return Some("new:skip:expired".into());
        }
        return Some(spawn_pending_general_session("", None));
    }
    if raw == "new:cancel" {
        clear_pending();
        if let Some(id) = message_id.filter(|n| *n > 0) {
            let _ = notify::delete_telegram_message(id, None);
        }
        return Some("new:cancel".into());
    }
    if let Some(batch_id) = raw.strip_prefix("remopts:") {
        let batch_id = batch_id.trim();
        let (text, kb) = format_removed_resume_picker(batch_id);
        let _ = post_ephemeral(&text, &text, &kb, "fleet_options_ttl_s", "");
        return Some(format!("remopts:{batch_id}"));
    }
    if let Some(rest) = raw.strip_prefix("remgo:") {
        return Some(remgo(rest, message_id));
    }
    if raw == "readme:guide" || raw == "readme:wiki" {
        if let Some(id) = message_id.filter(|n| *n > 0) {
            let kb = build_general_readme_submenu_keyboard();
            let _ = notify::edit_telegram_reply_markup(id, Some(&kb));
        }
        return Some(raw.to_string());
    }
    if raw == "readme:back" {
        if let Some(id) = message_id.filter(|n| *n > 0) {
            let kb = build_general_readme_keyboard();
            let _ = notify::edit_telegram_reply_markup(id, Some(&kb));
        }
        return Some("readme:back".into());
    }
    if let Some(topic) = raw.strip_prefix("readme:card:") {
        readme_card(topic.trim().to_ascii_lowercase().as_str(), message_id);
        return Some(raw.to_string());
    }
    if raw == "readme:options" {
        let base = format_general_options_card();
        let kb = build_general_options_keyboard(Some(global_forward_thinking_enabled(None)));
        let _ = post_ephemeral(&base, &base, &kb, "fleet_options_ttl_s", "");
        return Some("readme:options".into());
    }
    if let Some(action) = raw.strip_prefix("fleetopt:") {
        return fleet_opt(action.trim(), message_id);
    }
    None
}

fn mode_chosen(mode_key: &str, message_id: Option<i64>) -> String {
    if mode_key == "expert" {
        clear_pending();
        let (text, kb) = build_engine_picker();
        let _ = edit_or_send(message_id, &text, &kb);
        return "new:mode:expert".into();
    }
    let modes = modes_from_hooks();
    if let Some(spec) = modes.get(mode_key).and_then(|v| v.as_object()) {
        let engine = spec.get("engine").and_then(|v| v.as_str()).unwrap_or("").trim();
        let tier = spec.get("tier").and_then(|v| v.as_str()).unwrap_or("cheap").trim();
        let model = spec.get("model").and_then(|v| v.as_str()).unwrap_or("").trim();
        clear_pending();
        begin_mode(engine, tier, model, mode_key, message_id);
        let (text, kb) = build_label_wait_card(2, 2, "new:back");
        remember_sent(message_id, &text, &kb);
    }
    format!("new:mode:{mode_key}")
}

fn remember_sent(message_id: Option<i64>, text: &str, kb: &[Vec<Map<String, Value>>]) {
    if message_id.filter(|n| *n > 0).is_some() {
        let _ = edit_or_send(message_id, text, kb);
        return;
    }
    if let Some(id) = edit_or_send(None, text, kb) {
        set_pending_msg_id(id);
    }
}

fn remgo(rest: &str, message_id: Option<i64>) -> String {
    let mut parts = rest.splitn(2, ':');
    let batch_id = parts.next().unwrap_or("");
    let idx = parts.next().unwrap_or("0").parse::<usize>().unwrap_or(0);
    let items = super::wizard::removed_batch_entries(batch_id);
    if (1..=items.len()).contains(&idx) {
        let picked = &items[idx - 1];
        let session = picked.get("session").and_then(|v| v.as_str()).unwrap_or("").trim();
        let sha = picked.get("sha").and_then(|v| v.as_str()).unwrap_or("-");
        let sha = if sha.is_empty() { "-" } else { sha };
        if !session.is_empty() {
            if let Some(id) = message_id.filter(|n| *n > 0) {
                let _ = notify::delete_telegram_message(id, None);
            }
            return super::callbacks::handle_callback(&format!("reopen:{session}:{sha}"), None, None);
        }
    }
    "remgo:missing".into()
}

fn readme_card(topic: &str, message_id: Option<i64>) {
    let Some(base) = card_body(topic) else { return };
    let kb = build_readme_card_keyboard(topic);
    let ttl = timeout_s("readme_card_ttl_s");
    let rendered = format_ephemeral_card_with_bar(&base, ttl, ttl, 8);
    let guide = load_guide_msg_id();
    let kb_val = kb_value(&kb);
    if let Some(id) = message_id.filter(|n| *n > 0 && guide > 0 && *n != guide) {
        let _ = notify::edit_telegram_message(id, &rendered, Some(&kb));
        *active_readme().lock().unwrap_or_else(|e| e.into_inner()) = id;
        notify::register_ephemeral_bar(id, &base, ttl, Some(&kb_val), "countdown", None, "");
        return;
    }
    let mut active = active_readme().lock().unwrap_or_else(|e| e.into_inner());
    if *active > 0 {
        let _ = notify::delete_telegram_message(*active, None);
        *active = 0;
    }
    drop(active);
    let mut extra = system_extra();
    extra.insert("ttl_s".into(), json_f64(ttl));
    extra.insert("keyboard".into(), kb_val.clone());
    let mid = super::callbacks_util::send_fleet(&rendered, &extra);
    if let Some(id) = notify::outcome_id(&mid).filter(|n| *n > 0) {
        *active_readme().lock().unwrap_or_else(|e| e.into_inner()) = id;
        notify::register_ephemeral_bar(id, &base, ttl, Some(&kb_val), "countdown", None, "");
    }
    if let Some(id) = message_id.filter(|n| *n > 0 && guide > 0 && *n == guide) {
        let kb = build_general_readme_keyboard();
        let _ = notify::edit_telegram_reply_markup(id, Some(&kb));
    }
}

fn card_body(topic: &str) -> Option<String> {
    Some(match topic {
        "topics" => format_general_wiki_card(),
        "modes" => format_general_modes_card(),
        "expert" => format_general_expert_card(),
        "engines" => format_general_engines_card(),
        "tiers" => format_general_tiers_card(),
        "sessions" => format_general_sessions_guide_card(),
        _ => return None,
    })
}

fn fleet_opt(action: &str, message_id: Option<i64>) -> Option<String> {
    match action {
        "toggle_thoughts" => {
            let new_val = set_global_forward_thinking(!global_forward_thinking_enabled(None));
            let base = format_general_options_card();
            let kb = build_general_options_keyboard(Some(new_val));
            if let Some(id) = message_id.filter(|n| *n > 0) {
                edit_ephemeral(id, &base, &kb, "fleet_options_ttl_s", "");
            }
            Some(format!("fleetopt:toggle_thoughts:{}", if new_val { "on" } else { "off" }))
        }
        "close" => {
            if let Some(id) = message_id.filter(|n| *n > 0) {
                let _ = notify::delete_telegram_message(id, None);
            }
            Some("fleetopt:close".into())
        }
        "clear_confirm" => {
            confirm(message_id, "\u{26a0}\u{fe0f} **Clear #General?**\nThis clears tracked messages in `#General` and reposts the Guide.", "\u{26a0}\u{fe0f} confirm clear General", "fleetopt:clear");
            Some("fleetopt:clear_confirm".into())
        }
        "remove_inactive_confirm" => {
            confirm(message_id, "\u{26a0}\u{fe0f} **Remove inactive topics?**\nThis removes all exited, unstarred forum topics.\nTap confirm before timeout (auto-cancels if ignored).", "\u{26a0}\u{fe0f} confirm remove inactive", "fleetopt:remove_inactive");
            Some("fleetopt:remove_inactive_confirm".into())
        }
        "remove_all_confirm" => {
            confirm(message_id, "\u{26a0}\u{fe0f} **Remove all forum topics?**\nThis removes every session topic.\nTap confirm before timeout (auto-cancels if ignored).", "\u{26a0}\u{fe0f} confirm remove all", "fleetopt:remove_all");
            Some("fleetopt:remove_all_confirm".into())
        }
        "remove_inactive" => {
            drop_msg(message_id);
            Some(super::slash::handle_slash("remove_inactive_topics", "", None, None))
        }
        "gc" => {
            drop_msg(message_id);
            Some(super::slash::handle_slash("gc", "", None, None))
        }
        "clear" => Some(super::slash::handle_slash("clear", "", message_id, Some(1))),
        "remove_all" => {
            drop_msg(message_id);
            Some(super::slash::handle_slash("remove_all_topics", "", None, None))
        }
        _ => None,
    }
}

fn confirm(message_id: Option<i64>, body: &str, yes: &str, yes_cb: &str) {
    let kb = vec![vec![btn(yes, yes_cb), btn("\u{2716}\u{fe0f} cancel", "fleetopt:close")]];
    if let Some(id) = message_id.filter(|n| *n > 0) {
        edit_ephemeral(id, body, &kb, "fleet_options_ttl_s", "");
    }
}

fn drop_msg(message_id: Option<i64>) {
    if let Some(id) = message_id.filter(|n| *n > 0) {
        let _ = notify::delete_telegram_message(id, None);
    }
}
