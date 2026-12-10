//! Session engine detection, turn fingerprints, and topic-phase updates.

use std::sync::OnceLock;

use regex::Regex;
use serde_json::{Map, Value};

use crate::cards::is_usable_turn_text as usable;
use crate::hooks;
use crate::jsonutil::{py_float, py_int, py_str, py_str_or_empty};
use crate::notify::{self, dedicated_topic_id, send_chat_action, update_forum_topic_status};
use crate::sha256::sha256_hex;
use crate::state::prompts_match;

pub fn session_engine(session: &str) -> String {
    if let Some(Value::Object(meta)) = hooks::load_session_metadata(session) {
        let eng = py_str_or_empty(meta.get("engine")).trim().to_ascii_lowercase();
        if !eng.is_empty() {
            return eng;
        }
    }
    let path = crate::state::session_meta_dir().join(format!("{session}.json"));
    if let Some(data) = crate::jsonutil::read_json_map(&path) {
        return py_str_or_empty(data.get("engine")).trim().to_ascii_lowercase();
    }
    String::new()
}

pub fn is_goose_session(session: &str, pane_text: &str) -> bool {
    let eng = session_engine(session);
    if !eng.is_empty() {
        return eng == "goose";
    }
    pane_text.contains("G O O S E") || pane_text.contains("( O)> ")
}

fn milestone_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)^\s*(?:(?:[^\w\s*`#]+\s*)*\*\*(?:[^\w\s*`#]+\s*)*(?:plan|finding|pivot|milestone|blocked):?\*\*|(?:[^\w\s*`#]+\s*)*(?:plan|finding|pivot|milestone|blocked):)",
        )
        .expect("milestone")
    })
}

pub fn is_prompt_echo(body: &str, prompt: &str) -> bool {
    let b = body.trim();
    let p = prompt.trim();
    if b.is_empty() || p.is_empty() {
        return false;
    }
    if b == p {
        return true;
    }
    let last = p.lines().last().unwrap_or("").trim();
    if !last.is_empty() && b == last {
        return true;
    }
    if milestone_re().is_match(b) {
        return false;
    }
    prompts_match(b, p)
}

pub fn is_usable_turn_text(text: &str) -> bool {
    usable(text)
}

pub fn fingerprint_turn(telemetry: &Map<String, Value>) -> String {
    let last_msg = telemetry.get("last_msg").map(py_str).unwrap_or_default();
    let msg_hash = if last_msg.is_empty() { String::new() } else { sha256_hex(last_msg.as_bytes()).chars().take(16).collect() };
    let user_turns = telemetry.get("user_turns").and_then(py_int).unwrap_or(0);
    let sha = telemetry.get("sha").map(py_str).unwrap_or_default();
    if user_turns > 0 {
        format!("{sha}|u{user_turns}|{msg_hash}")
    } else {
        format!("{sha}|{msg_hash}")
    }
}

pub fn get_telemetry(session: &str, engine: &str) -> Map<String, Value> {
    let mut tel = hooks::get_session_turn_telemetry(session).and_then(|v| v.as_object().cloned()).unwrap_or_default();
    if !engine.is_empty() && py_str_or_empty(tel.get("engine")).is_empty() {
        tel.insert("engine".into(), Value::String(engine.into()));
    }
    tel
}

pub fn notify_turn(session: &str, telemetry: &Map<String, Value>) -> bool {
    crate::transports::broadcast_turn_ready(session, telemetry)
}

pub fn mirror_user_prompt(session: &str, user_text: &str, sha: &str, skip_text: Option<&str>, launch: Option<bool>) -> bool {
    let is_launch = launch.unwrap_or_else(|| !notify::launch_prompt_already_mirrored(session));
    notify::mirror_user_turn_if_needed(session, user_text, sha, skip_text, true, "vps", is_launch)
}

pub fn transcript_still_writing(telemetry: &Map<String, Value>, ts: f64, window: f64) -> bool {
    let mtime = telemetry.get("mtime").and_then(py_float).unwrap_or(0.0);
    mtime > 0.0 && (ts - mtime) < window
}

pub fn set_topic_phase(session: &str, sess: &mut Map<String, Value>, icon: &str, suffix: &str) -> bool {
    let key = format!("{icon}|{suffix}");
    if sess.get("topic_phase").and_then(|v| v.as_str()) == Some(key.as_str()) {
        return false;
    }
    if dedicated_topic_id(session).is_none() {
        return false;
    }
    let _ = update_forum_topic_status(session, icon, suffix, None);
    sess.insert("topic_phase".into(), Value::String(key));
    true
}

pub fn emit_typing(session: &str, sess: &mut Map<String, Value>, ts: f64) {
    if dedicated_topic_id(session).is_none() {
        return;
    }
    if sess.get("typed_for_phase") == sess.get("topic_phase") {
        return;
    }
    let _ = send_chat_action(session, "typing", None);
    if let Some(phase) = sess.get("topic_phase").cloned() {
        sess.insert("typed_for_phase".into(), phase);
    }
    sess.insert("last_typing_ts".into(), crate::jsonutil::json_f64(ts));
}

fn norm_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[*_`#>\[\]()]+").expect("norm"))
}

fn ws_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\s+").expect("ws"))
}

pub fn same_turn_answer(transcript: &str, scraped: &str) -> bool {
    let norm = |value: &str| ws_re().replace_all(&norm_re().replace_all(value, ""), " ").trim().to_lowercase();
    let left = norm(transcript);
    let right = norm(scraped);
    if left.is_empty() || right.is_empty() {
        return false;
    }
    let tail = |s: &str| {
        let n = s.chars().count();
        if n <= 160 { s.to_string() } else { s.chars().skip(n - 160).collect() }
    };
    left.contains(&tail(&right)) || right.contains(&tail(&left))
}

pub fn auto_approve_overlays_enabled() -> bool {
    matches!(
        std::env::var("ATOOLS_AUTO_APPROVE_OVERLAYS").unwrap_or_default().trim().to_ascii_lowercase().as_str(),
        "1" | "true" | "yes" | "on"
    )
}

pub fn emitted_thought_count(session: &str, user_turns: i64) -> i64 {
    let Some(state) = super::super::watch_state::lock_watch_try() else { return 0 };
    let Some(sess) = state.get(session) else { return 0 };
    if sess.get("emitted_thought_turn").and_then(py_int).unwrap_or(-1) != user_turns {
        return 0;
    }
    sess.get("emitted_thought_count").and_then(py_int).unwrap_or(0)
}
