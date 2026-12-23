//! Ephemeral Telegram deletes, reactions, and countdown bars.

use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use serde_json::{Map, Value};

use super::common::json_f64;
use super::jsonfmt::dumps_indent;
use super::timefmt::now_epoch;
use crate::cards::format_ephemeral_card_with_bar;
use crate::jsonutil::{py_float, py_int, py_round};
use crate::timeouts::{load_fleet_timeouts, DEFAULT_TIMEOUTS};

type TimeoutHook = Arc<dyn Fn(&str, i64) + Send + Sync>;

fn timeout_hook() -> &'static Mutex<Option<TimeoutHook>> {
    static HOOK: Mutex<Option<TimeoutHook>> = Mutex::new(None);
    &HOOK
}

pub fn set_ephemeral_timeout_hook(hook: Option<TimeoutHook>) {
    *timeout_hook().lock().unwrap_or_else(|e| e.into_inner()) = hook;
}

fn delay_slot() -> &'static Mutex<(f64, f64, f64)> {
    static SLOT: Mutex<(f64, f64, f64)> = Mutex::new((
        DEFAULT_TIMEOUTS.reaction_delay_s,
        DEFAULT_TIMEOUTS.session_panel_ttl_s,
        DEFAULT_TIMEOUTS.session_panel_safety_s,
    ));
    &SLOT
}

pub fn reaction_delay_s() -> f64 {
    delay_slot().lock().unwrap_or_else(|e| e.into_inner()).0
}

pub fn set_reaction_delay_s(value: f64) {
    delay_slot().lock().unwrap_or_else(|e| e.into_inner()).0 = value;
}

pub fn session_panel_ttl_s() -> f64 {
    delay_slot().lock().unwrap_or_else(|e| e.into_inner()).1
}

pub fn set_session_panel_ttl_s(value: f64) {
    delay_slot().lock().unwrap_or_else(|e| e.into_inner()).1 = value;
}

pub fn session_panel_safety_s() -> f64 {
    delay_slot().lock().unwrap_or_else(|e| e.into_inner()).2
}

pub fn set_session_panel_safety_s(value: f64) {
    delay_slot().lock().unwrap_or_else(|e| e.into_inner()).2 = value;
}

fn effective_reaction_delay() -> f64 {
    let stored = reaction_delay_s();
    if stored != DEFAULT_TIMEOUTS.reaction_delay_s {
        stored
    } else {
        load_fleet_timeouts(None, false)
            .map(|t| t.reaction_delay_s)
            .unwrap_or(DEFAULT_TIMEOUTS.reaction_delay_s)
    }
}

fn effective_panel_ttl() -> f64 {
    let stored = session_panel_ttl_s();
    if stored != DEFAULT_TIMEOUTS.session_panel_ttl_s {
        stored
    } else {
        load_fleet_timeouts(None, false)
            .map(|t| t.session_panel_ttl_s)
            .unwrap_or(DEFAULT_TIMEOUTS.session_panel_ttl_s)
    }
}

pub fn ephemeral_messages_path(meta: &Path) -> PathBuf {
    meta.join("tg_ephemeral.json")
}

pub fn load_ephemeral_messages(meta: &Path) -> Vec<Map<String, Value>> {
    let Ok(text) = std::fs::read_to_string(ephemeral_messages_path(meta)) else {
        return Vec::new();
    };
    let Ok(data) = serde_json::from_str::<Value>(&text) else {
        return Vec::new();
    };
    let rows = data.get("messages").and_then(|v| v.as_array()).cloned().or_else(|| data.as_array().cloned());
    let Some(rows) = rows else { return Vec::new() };
    let mut out = Vec::new();
    for row in rows {
        let Some(row) = row.as_object() else { continue };
        let Some(mid) = row.get("id").and_then(py_int) else { continue };
        let Some(delete_at) = row.get("delete_at").and_then(py_float).or(Some(0.0)) else { continue };
        if mid <= 0 {
            continue;
        }
        let mut item = Map::new();
        item.insert("id".into(), Value::from(mid));
        item.insert("delete_at".into(), json_f64(delete_at));
        let kind = row.get("kind").and_then(|v| v.as_str()).unwrap_or("panel");
        item.insert("kind".into(), Value::String(kind.to_string()));
        if let Some(emoji) = row.get("emoji").and_then(|v| v.as_str()).filter(|s| !s.is_empty()) {
            item.insert("emoji".into(), Value::String(emoji.to_string()));
        }
        let attempts = row.get("attempts").and_then(py_int).unwrap_or(0);
        if attempts > 0 {
            item.insert("attempts".into(), Value::from(attempts));
        }
        if let Some(bar_text) = row.get("bar_text").and_then(|v| v.as_str()).filter(|s| !s.is_empty()) {
            item.insert("bar_text".into(), Value::String(bar_text.to_string()));
            let total = row.get("bar_total_s").and_then(py_float).map(|v| v.max(1.0)).unwrap_or(30.0);
            item.insert("bar_total_s".into(), json_f64(total));
            if let Some(kb) = row.get("bar_keyboard").filter(|v| v.is_array()) {
                item.insert("bar_keyboard".into(), kb.clone());
            }
            if let Some(live) = row.get("bar_live_session").and_then(|v| v.as_str()).map(str::trim).filter(|s| !s.is_empty())
            {
                item.insert("bar_live_session".into(), Value::String(live.to_string()));
            }
            if let Some(cb) = row.get("on_timeout_callback").and_then(|v| v.as_str()).map(str::trim).filter(|s| !s.is_empty()) {
                item.insert("on_timeout_callback".into(), Value::String(cb.to_string()));
            }
            let filled = row.get("bar_last_filled").and_then(py_int).unwrap_or(8);
            item.insert("bar_last_filled".into(), Value::from(filled));
            let nea = row.get("bar_next_edit_at").and_then(py_float).unwrap_or(0.0);
            if nea > 0.0 {
                item.insert("bar_next_edit_at".into(), json_f64(nea));
            }
        }
        out.push(item);
    }
    out
}

pub fn save_ephemeral_messages(rows: &[Map<String, Value>], meta: &Path) {
    let path = ephemeral_messages_path(meta);
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let body = serde_json::json!({"messages": rows});
    let text = format!("{}\n", dumps_indent(&body, 2, false));
    let _ = crate::atomic_file::atomic_write_text(&path, &text);
}

pub fn schedule_telegram_message_delete(message_id: i64, delay_s: f64, kind: &str, now: Option<f64>, meta: &Path) {
    if message_id <= 0 {
        return;
    }
    let ts = now.unwrap_or_else(now_epoch);
    let delete_at = ts + delay_s.max(0.0);
    let mut rows = load_ephemeral_messages(meta);
    let want = if kind.is_empty() { "panel" } else { kind };
    let mut found = false;
    for row in &mut rows {
        if row.get("id").and_then(py_int) != Some(message_id) {
            continue;
        }
        let row_kind = row.get("kind").and_then(|v| v.as_str()).unwrap_or("panel");
        if row_kind != want {
            continue;
        }
        found = true;
        let prev = row.get("delete_at").and_then(py_float).unwrap_or(0.0);
        let next = if prev <= 0.0 { delete_at } else { prev.min(delete_at) };
        row.insert("delete_at".into(), json_f64(next));
        row.insert("kind".into(), Value::String(want.to_string()));
    }
    if !found {
        let mut item = Map::new();
        item.insert("id".into(), Value::from(message_id));
        item.insert("delete_at".into(), json_f64(delete_at));
        item.insert("kind".into(), Value::String(want.to_string()));
        rows.push(item);
    }
    save_ephemeral_messages(&rows, meta);
}

pub fn schedule_telegram_reaction(message_id: i64, emoji: &str, delay_s: Option<f64>, now: Option<f64>, meta: &Path) {
    if message_id <= 0 {
        return;
    }
    let ts = now.unwrap_or_else(now_epoch);
    let delay = delay_s.unwrap_or_else(effective_reaction_delay);
    let fire_at = ts + delay.max(0.0);
    let mut want = super::common::strip_vs16(if emoji.is_empty() { "\u{26a1}" } else { emoji });
    if want.is_empty() {
        want = "\u{26a1}".to_string();
    }
    let mut rows = load_ephemeral_messages(meta);
    let mut found = false;
    for row in &mut rows {
        if row.get("id").and_then(py_int) != Some(message_id) {
            continue;
        }
        if row.get("kind").and_then(|v| v.as_str()).unwrap_or("") != "react" {
            continue;
        }
        found = true;
        row.insert("emoji".into(), Value::String(want.clone()));
        let prev = row.get("delete_at").and_then(py_float).unwrap_or(0.0);
        if prev <= 0.0 {
            row.insert("delete_at".into(), json_f64(fire_at));
        }
    }
    if !found {
        let mut item = Map::new();
        item.insert("id".into(), Value::from(message_id));
        item.insert("delete_at".into(), json_f64(fire_at));
        item.insert("kind".into(), Value::String("react".into()));
        item.insert("emoji".into(), Value::String(want));
        rows.push(item);
    }
    save_ephemeral_messages(&rows, meta);
}

pub fn note_sessions_panel(message_id: i64, ttl_s: Option<f64>, now: Option<f64>, meta: &Path) {
    let delay = ttl_s.unwrap_or_else(effective_panel_ttl);
    schedule_telegram_message_delete(message_id, delay, "panel", now, meta);
}

pub fn retire_sessions_panels(delay_s: Option<f64>, now: Option<f64>, meta: &Path) {
    let delay = delay_s.unwrap_or_else(session_panel_safety_s);
    let ts = now.unwrap_or_else(now_epoch);
    let mut rows = load_ephemeral_messages(meta);
    if rows.is_empty() {
        return;
    }
    for row in &mut rows {
        if row.get("kind").and_then(|v| v.as_str()).unwrap_or("panel") != "panel" {
            continue;
        }
        let prev = row.get("delete_at").and_then(py_float).unwrap_or(0.0);
        let soon = ts + delay.max(0.0);
        let next = if prev <= 0.0 { soon } else { prev.min(soon) };
        row.insert("delete_at".into(), json_f64(next));
    }
    save_ephemeral_messages(&rows, meta);
}

pub fn unregister_ephemeral_message(message_id: i64, meta: &Path) -> bool {
    if message_id <= 0 {
        return false;
    }
    let rows = load_ephemeral_messages(meta);
    if rows.is_empty() {
        return false;
    }
    let kept: Vec<_> = rows
        .iter()
        .filter(|r| r.get("id").and_then(py_int).unwrap_or(0) != message_id)
        .cloned()
        .collect();
    if kept.len() == rows.len() {
        return false;
    }
    save_ephemeral_messages(&kept, meta);
    true
}

#[allow(clippy::too_many_arguments)]
pub fn register_ephemeral_bar(
    message_id: i64,
    base_text: &str,
    total_s: f64,
    keyboard: Option<&Value>,
    kind: &str,
    now: Option<f64>,
    live_session: &str,
    meta: &Path,
) {
    if message_id <= 0 || base_text.is_empty() {
        return;
    }
    let tot = total_s.max(1.0);
    let ts = now.unwrap_or_else(now_epoch);
    let delete_at = ts + tot;
    let want_kind = if kind.is_empty() { "countdown" } else { kind };
    let mut rows = load_ephemeral_messages(meta);
    let mut found = false;
    for row in &mut rows {
        if row.get("id").and_then(py_int) != Some(message_id) {
            continue;
        }
        if row.get("kind").and_then(|v| v.as_str()).unwrap_or("") == "react" {
            continue;
        }
        found = true;
        row.insert("delete_at".into(), json_f64(delete_at));
        row.insert("bar_text".into(), Value::String(base_text.to_string()));
        row.insert("bar_total_s".into(), json_f64(tot));
        row.insert("bar_last_filled".into(), Value::from(8));
        row.remove("bar_next_edit_at");
        if let Some(kb) = keyboard {
            row.insert("bar_keyboard".into(), kb.clone());
        } else {
            row.remove("bar_keyboard");
        }
        if !live_session.is_empty() {
            row.insert("bar_live_session".into(), Value::String(live_session.to_string()));
        } else {
            row.remove("bar_live_session");
        }
        break;
    }
    if !found {
        let mut item = Map::new();
        item.insert("id".into(), Value::from(message_id));
        item.insert("delete_at".into(), json_f64(delete_at));
        item.insert("kind".into(), Value::String(want_kind.to_string()));
        item.insert("bar_text".into(), Value::String(base_text.to_string()));
        item.insert("bar_total_s".into(), json_f64(tot));
        item.insert("bar_last_filled".into(), Value::from(8));
        if let Some(kb) = keyboard {
            item.insert("bar_keyboard".into(), kb.clone());
        }
        if !live_session.is_empty() {
            item.insert("bar_live_session".into(), Value::String(live_session.to_string()));
        }
        rows.push(item);
    }
    save_ephemeral_messages(&rows, meta);
}

#[allow(clippy::too_many_arguments)]
pub fn register_ephemeral_timeout(
    message_id: i64,
    base_text: &str,
    total_s: f64,
    keyboard: Option<&Value>,
    kind: &str,
    now: Option<f64>,
    live_session: &str,
    on_timeout_callback: &str,
    meta: &Path,
) {
    register_ephemeral_bar(message_id, base_text, total_s, keyboard, kind, now, live_session, meta);
    let cb = on_timeout_callback.trim();
    if message_id <= 0 || cb.is_empty() {
        return;
    }
    let mut rows = load_ephemeral_messages(meta);
    for row in &mut rows {
        if row.get("id").and_then(py_int) == Some(message_id) {
            row.insert("on_timeout_callback".into(), Value::String(cb.to_string()));
        }
    }
    save_ephemeral_messages(&rows, meta);
}

pub fn finalize_ephemeral_messages<R, D, E>(
    now: Option<f64>,
    meta: &Path,
    react: &R,
    delete: &D,
    edit: Option<&E>,
) -> Vec<i64>
where
    R: Fn(i64, &str) -> bool,
    D: Fn(i64) -> bool,
    E: Fn(i64, &str, Option<&Value>) -> bool,
{
    let ts = now.unwrap_or_else(now_epoch);
    let rows = load_ephemeral_messages(meta);
    let mut keep = Vec::new();
    let mut gone = Vec::new();
    for mut row in rows {
        let Some(mid) = row.get("id").and_then(py_int) else { continue };
        let delete_at = row.get("delete_at").and_then(py_float).unwrap_or(0.0);
        if mid <= 0 {
            continue;
        }
        if delete_at > 0.0 && ts >= delete_at {
            let kind = row.get("kind").and_then(|v| v.as_str()).unwrap_or("panel").to_string();
            let age = ts - delete_at;
            if kind == "react" && age > 300.0 {
                continue;
            }
            let succeeded = if kind == "react" {
                let emoji = row.get("emoji").and_then(|v| v.as_str()).unwrap_or("\u{26a1}");
                react(mid, emoji)
            } else {
                delete(mid)
            };
            if succeeded {
                gone.push(mid);
                if let Some(cb) = row.get("on_timeout_callback").and_then(|v| v.as_str()).map(str::trim) {
                    if !cb.is_empty() {
                        let hook = timeout_hook().lock().unwrap_or_else(|e| e.into_inner()).clone();
                        if let Some(hook) = hook {
                            hook(cb, mid);
                        }
                    }
                }
            } else {
                let attempts = row.get("attempts").and_then(py_int).unwrap_or(0) + 1;
                if attempts < 3 && age <= 300.0 {
                    row.insert("attempts".into(), Value::from(attempts));
                    keep.push(row);
                }
            }
        } else {
            tick_bar(&mut row, ts, delete_at, edit);
            keep.push(row);
        }
    }
    save_ephemeral_messages(&keep, meta);
    gone
}

fn tick_bar<E>(row: &mut Map<String, Value>, ts: f64, delete_at: f64, edit: Option<&E>)
where
    E: Fn(i64, &str, Option<&Value>) -> bool,
{
    let Some(edit) = edit else { return };
    let Some(bar_text) = row.get("bar_text").and_then(|v| v.as_str()).filter(|s| !s.is_empty()).map(str::to_string) else {
        return;
    };
    if delete_at <= ts {
        return;
    }
    let next_edit_at = row.get("bar_next_edit_at").and_then(py_float).unwrap_or(0.0);
    if next_edit_at > ts {
        return;
    }
    let tot_s = row.get("bar_total_s").and_then(py_float).unwrap_or(30.0).max(1.0);
    let rem_s = (delete_at - ts).max(0.0);
    let ratio = (tot_s.min(rem_s) / tot_s) * 8.0;
    let filled = py_round(ratio).clamp(1, 8);
    let last_filled = row.get("bar_last_filled").and_then(py_int).unwrap_or(8);
    if filled < last_filled && rem_s >= 1.0 {
        let mut bar_text = bar_text;
        if let Some(live) = row.get("bar_live_session").and_then(|v| v.as_str()).map(str::trim).filter(|s| !s.is_empty()) {
            if let Some(fresh) = super::bridge::format_live_screen_body(live) {
                if !fresh.is_empty() {
                    bar_text = fresh;
                    row.insert("bar_text".into(), Value::String(bar_text.clone()));
                }
            }
        }
        let rendered = format_ephemeral_card_with_bar(&bar_text, rem_s, tot_s, 8);
        let kb = row.get("bar_keyboard").cloned();
        let mid = row.get("id").and_then(py_int).unwrap_or(0);
        if edit(mid, &rendered, kb.as_ref()) {
            row.insert("bar_last_filled".into(), Value::from(filled));
            row.remove("bar_next_edit_at");
        } else {
            row.insert("bar_next_edit_at".into(), json_f64(ts + 3.0));
        }
    }
}

pub fn is_sessions_panel_message(message_id: i64, meta: &Path) -> bool {
    if message_id <= 0 {
        return false;
    }
    load_ephemeral_messages(meta).into_iter().any(|row| {
        row.get("id").and_then(py_int) == Some(message_id)
            && row.get("kind").and_then(|v| v.as_str()).unwrap_or("panel") == "panel"
    })
}
