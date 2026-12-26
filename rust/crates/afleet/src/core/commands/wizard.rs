//! General-topic launch wizard and readme card.

use std::sync::{Mutex, OnceLock};

use regex::Regex;
use serde_json::{Map, Value};

use crate::cards::format_general_readme_card;

use crate::core::proc::{arouter_bin, run_cmd};
use crate::core::watch_state::{self, ensure_sess};
use crate::core::FLEET_SESSION_NAME;
use crate::hooks;
use crate::jsonutil::now_epoch;
use crate::notify::{self, display_session_label};
use crate::state::session_meta_dir;
use crate::timeouts::{load_fleet_timeouts, DEFAULT_TIMEOUTS};
use atools_tmux::live_preview::live_preview_text;
use atools_tmux::tmux_io::capture_pane;

use super::followups::send_telegram_cmd;
use super::sessions::{send_open_topic_banner, sessions_topic_meta, topic_deeplink};

fn cid_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"canonical ID:\s*([A-Za-z0-9_-]+)").expect("cid"))
}

fn pending() -> &'static Mutex<Map<String, Value>> {
    static PENDING: OnceLock<Mutex<Map<String, Value>>> = OnceLock::new();
    PENDING.get_or_init(|| Mutex::new(Map::new()))
}

fn batches() -> &'static Mutex<Map<String, Value>> {
    static BATCH: OnceLock<Mutex<Map<String, Value>>> = OnceLock::new();
    BATCH.get_or_init(|| Mutex::new(Map::new()))
}

pub fn live_timer() -> f64 {
    timeout_s("empty_sweep_ttl_s")
}

pub fn timeout_s(name: &str) -> f64 {
    let t = load_fleet_timeouts(None, false).unwrap_or(DEFAULT_TIMEOUTS);
    match name {
        "fleet_options_ttl_s" => t.fleet_options_ttl_s,
        "readme_card_ttl_s" => t.readme_card_ttl_s,
        "spawn_error_ttl_s" => t.spawn_error_ttl_s,
        "pending_launch_ttl_s" => t.pending_launch_ttl_s,
        "empty_sweep_ttl_s" => t.empty_sweep_ttl_s,
        _ => t.empty_sweep_ttl_s,
    }
}

pub fn load_guide_msg_id() -> i64 {
    std::fs::read_to_string(guide_path()).ok().and_then(|text| text.trim().parse::<i64>().ok()).filter(|n| *n > 0).unwrap_or(0)
}

pub fn set_pending_msg_id(id: i64) {
    pending().lock().unwrap_or_else(|e| e.into_inner()).insert("msg_id".into(), Value::from(id));
}

pub fn removed_batch_entries(batch_id: &str) -> Vec<Value> {
    batches()
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .get(batch_id)
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default()
}

pub fn store_removed_batch(entries: &[Value]) -> String {
    let id = format!("{}", (now_epoch() * 1000.0) as i64);
    let id = id.chars().rev().take(8).collect::<String>().chars().rev().collect::<String>();
    let mut guard = batches().lock().unwrap_or_else(|e| e.into_inner());
    guard.insert(id.clone(), Value::Array(entries.to_vec()));
    id
}

fn guide_path() -> std::path::PathBuf {
    session_meta_dir().join("arouter-fleet.guide_msg_id")
}

pub fn post_general_readme_card(pin: bool) -> i64 {
    if let Ok(text) = std::fs::read_to_string(guide_path()) {
        if let Ok(old) = text.trim().parse::<i64>() {
            if old > 0 {
                let _ = notify::delete_telegram_message(old, None);
            }
        }
    }
    let text = format_general_readme_card();
    let kb = crate::transports::telegram::build_general_readme_keyboard();
    let mut extra = Map::new();
    extra.insert("mode".into(), Value::String("system".into()));
    extra.insert("category".into(), Value::String("lifecycle_controls".into()));
    extra.insert(
        "keyboard".into(),
        Value::Array(kb.into_iter().map(|row| Value::Array(row.into_iter().map(Value::Object).collect())).collect()),
    );
    let mid = send_telegram_cmd(FLEET_SESSION_NAME, "-", &text, Some(&extra));
    let id = notify::outcome_id(&mid).unwrap_or(0);
    if id > 0 {
        if let Some(parent) = guide_path().parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        let _ = crate::atomic_file::atomic_write_text(&guide_path(), &format!("{id}\n"));
        if pin {
            let _ = notify::pin_telegram_message(id, None);
        }
    }
    id
}

pub fn bump_general_guide() -> i64 {
    post_general_readme_card(false)
}

pub fn has_pending_general_launch(now: Option<f64>) -> bool {
    let mut guard = pending().lock().unwrap_or_else(|e| e.into_inner());
    if guard.is_empty() {
        return false;
    }
    let ts = now.unwrap_or_else(now_epoch);
    let created = guard.get("ts").and_then(crate::jsonutil::py_float).unwrap_or(0.0);
    let ttl = load_fleet_timeouts(None, false).map(|t| t.pending_launch_ttl_s).unwrap_or(DEFAULT_TIMEOUTS.pending_launch_ttl_s);
    if created <= 0.0 || ts - created > ttl {
        guard.clear();
        return false;
    }
    let engine = guard.get("engine").and_then(|v| v.as_str()).unwrap_or("");
    let tier = guard.get("tier").and_then(|v| v.as_str()).unwrap_or("");
    let model = guard.get("model").and_then(|v| v.as_str()).unwrap_or("");
    !engine.is_empty() && (!tier.is_empty() || !model.is_empty())
}

pub fn handle_pending_general_prompt(text: &str, message_id: Option<i64>) -> String {
    if !has_pending_general_launch(None) || text.trim().is_empty() {
        return "unhandled".into();
    }
    spawn_pending_general_session(text.trim(), message_id)
}

pub fn spawn_pending_general_session(label: &str, message_id: Option<i64>) -> String {
    let snapshot = std::mem::take(&mut *pending().lock().unwrap_or_else(|e| e.into_inner()));
    let engine = snapshot.get("engine").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
    let tier = snapshot.get("tier").and_then(|v| v.as_str()).unwrap_or("cheap").trim().to_string();
    let model = snapshot.get("model").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
    let mode = snapshot.get("mode").and_then(|v| v.as_str()).map(str::trim).filter(|s| !s.is_empty()).unwrap_or(tier.as_str()).to_string();
    let picker_mid = snapshot.get("msg_id").and_then(crate::jsonutil::py_int).filter(|n| *n > 0);
    let cleaned = sanitize_label(label);
    let name = if cleaned.is_empty() { format!("tg-{mode}-{}", now_epoch() as i64) } else { cleaned };
    let mut argv = vec![arouter_bin(), "--detach".into(), "--label".into(), name.clone()];
    if !engine.is_empty() {
        argv.extend(["--engine".into(), engine.clone()]);
    }
    if !model.is_empty() {
        argv.extend(["--model".into(), model.clone()]);
    } else if !tier.is_empty() {
        argv.push(tier.clone());
    }
    let timeouts = load_fleet_timeouts(None, false).unwrap_or(DEFAULT_TIMEOUTS);
    let budget = crate::timeouts::safe_duration_f64(timeouts.spawn_cmd_timeout_s).max(std::time::Duration::from_secs(1));
    let result = match run_cmd(&argv, budget, None) {
        Ok((0, stdout, _)) => {
            let mut state = watch_state::lock_watch();
            let _ = ensure_sess(&mut state, &name);
            drop(state);
            let sha = cid_re()
                .captures(&stdout)
                .and_then(|c| c.get(1))
                .map(|m| m.as_str().chars().take(8).collect::<String>())
                .unwrap_or_else(|| "-".into());
            let meta = sessions_topic_meta(&name, &sha);
            let tid = meta.get("thread_id").and_then(crate::jsonutil::py_int).unwrap_or(0);
            if tid > 0 && !topic_deeplink(tid).is_empty() {
                let _ = send_open_topic_banner(&name, &sha, &format!("\u{26a1} Started `{}`", display_session_label(&name)), tid);
            }
            format!("spawned {engine}/{tier}:{name}")
        }
        Ok((code, stdout, stderr)) => {
            let hint = stderr.lines().chain(stdout.lines()).last().unwrap_or("").to_string();
            let hint = if hint.is_empty() { format!("exit {code}") } else { hint };
            let mut extra = Map::new();
            extra.insert("mode".into(), Value::String("system".into()));
            extra.insert("ttl_s".into(), crate::jsonutil::json_f64(timeout_s("spawn_error_ttl_s")));
            let _ = send_telegram_cmd(FLEET_SESSION_NAME, "-", &format!("\u{26a0}\u{fe0f} Failed to spawn `{name}` ({engine}/{tier}): {hint}"), Some(&extra));
            format!("spawn failed {engine}/{tier}:{name}: {hint}")
        }
        Err(err) => format!("spawn failed {engine}/{tier}:{name}: {err}"),
    };
    for id in [picker_mid, message_id.filter(|n| *n > 0)].into_iter().flatten() {
        let _ = notify::delete_telegram_message(id, None);
    }
    result
}

fn sanitize_label(raw: &str) -> String {
    let mut out = String::new();
    for ch in raw.trim().chars() {
        if ch.is_ascii_alphanumeric() || matches!(ch, '.' | '_' | '-') {
            out.push(ch);
        } else if !out.ends_with('-') {
            out.push('-');
        }
    }
    out.trim_matches(['-', '.']).chars().take(48).collect()
}

pub fn format_live_screen_body(session: &str) -> String {
    let meta = arouter_log_hint(session);
    let preview = live_preview_text(session, meta.as_deref(), None, 30, 2400);
    let ans: String = if preview.trim().is_empty() {
        let pane = capture_pane(session);
        if pane.trim().is_empty() {
            "(session pane no longer active)".into()
        } else {
            pane
        }
    } else {
        preview
    };
    let label = if session.is_empty() { "fleet".into() } else { display_session_label(session) };
    let stamp = utc_hms();
    format!("\u{1f4fa} **Live Screen · {label}** · `{stamp} UTC`\n──────\n{ans}")
}

fn arouter_log_hint(session: &str) -> Option<std::path::PathBuf> {
    if session.is_empty() {
        return None;
    }
    if let Ok(dir) = std::env::var("ATOOLS_SESSION_DIR") {
        let cand = std::path::PathBuf::from(dir).join(format!("{session}.log"));
        if cand.is_file() {
            return Some(cand);
        }
    }
    if let Ok(home) = std::env::var("HOME") {
        let cand = std::path::PathBuf::from(home).join(".atools/arouter/sessions").join(format!("{session}.log"));
        if cand.is_file() {
            return Some(cand);
        }
    }
    None
}

fn utc_hms() -> String {
    let secs = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    let tod = secs % 86_400;
    format!("{:02}:{:02}:{:02}", tod / 3600, (tod % 3600) / 60, tod % 60)
}

pub fn clear_pending() {
    pending().lock().unwrap_or_else(|e| e.into_inner()).clear();
}

pub fn begin_mode(engine: &str, tier: &str, model: &str, mode: &str, msg_id: Option<i64>) {
    let mut guard = pending().lock().unwrap_or_else(|e| e.into_inner());
    guard.insert("engine".into(), Value::String(engine.into()));
    guard.insert("tier".into(), Value::String(tier.into()));
    guard.insert("model".into(), Value::String(model.into()));
    guard.insert("mode".into(), Value::String(mode.into()));
    guard.insert("ts".into(), crate::jsonutil::json_f64(now_epoch()));
    if let Some(id) = msg_id {
        guard.insert("msg_id".into(), Value::from(id));
    }
}

pub fn modes_from_hooks() -> Value {
    hooks::load_modes_config().unwrap_or_else(|| {
        serde_json::json!({
            "zero": {"label": "🆓 zero mode", "tier": "cheap", "engine": "goose", "model": "nvidia:mistralai/mistral-large-4-1t-a52b", "description": "Free NVIDIA Mistral on Goose"},
            "pennies": {"label": "🪙 pennies mode", "tier": "cheap", "engine": "cursor", "model": "auto", "description": "Cursor auto low-cost routing"},
            "drink": {"label": "🥤 drink mode", "tier": "balanced", "engine": "cursor", "model": "cursor-grok-4.6-medium", "description": "Cursor Grok 4.6 balanced coding"},
            "lunch": {"label": "🌮 lunch mode", "tier": "smart", "engine": "goose", "model": "gemini-3.8-flash", "description": "Goose Gemini Neon smart reasoning"},
            "expert": {"label": "🎓 expert mode", "tier": "manual", "engine": "", "model": "", "description": "Manual engine & tier selection"}
        })
    })
}
