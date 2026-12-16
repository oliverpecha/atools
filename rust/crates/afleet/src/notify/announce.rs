//! Session-start announcement and the awaiting-prompt marker.

use std::sync::OnceLock;

use regex::Regex;
use serde_json::{Map, Value};

use crate::cards::format_params_card;
use crate::hooks;
use crate::jsonutil::{py_str, read_json_map};

use super::api::{get_or_create_forum_topic, send_telegram};
use super::config::{format_launch_card, launch_forum_icon_and_suffix, telegram_transmit_allowed};
use super::fields::{
    claim_user_prompt, ensure_topic_registry, get_session_origin, release_user_prompt, session_meta, set_session_origin,
    sync_tg_topic_file,
};

fn safe_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[^A-Za-z0-9._-]+").expect("awaiting name"))
}

pub fn awaiting_prompt_marker_path(session: &str) -> std::path::PathBuf {
    let safe = safe_re().replace_all(session.trim(), "_");
    let safe = if safe.is_empty() { std::borrow::Cow::Borrowed("session") } else { safe };
    session_meta().join(format!("{safe}.awaiting_prompt"))
}

pub fn is_awaiting_initial_prompt(session: &str) -> bool {
    !session.is_empty() && awaiting_prompt_marker_path(session).is_file()
}

pub fn record_awaiting_prompt_card(session: &str, message_id: i64) {
    if session.is_empty() {
        return;
    }
    let path = awaiting_prompt_marker_path(session);
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let _ = crate::atomic_file::atomic_write_text(&path, &format!("{message_id}\n"));
}

pub fn clear_awaiting_prompt_card(session: &str) -> bool {
    if session.is_empty() {
        return false;
    }
    let path = awaiting_prompt_marker_path(session);
    if !path.is_file() {
        return false;
    }
    std::fs::remove_file(path).is_ok()
}

fn load_params_meta(session: &str, sha: &str) -> Map<String, Value> {
    if let Some(Value::Object(meta)) = hooks::load_session_metadata(session) {
        return meta;
    }
    let base = session_meta();
    let mut metas = Vec::new();
    if let Ok(rd) = std::fs::read_dir(&base) {
        for ent in rd.flatten() {
            let path = ent.path().join("meta.json");
            if path.is_file() {
                metas.push(path);
            }
        }
    }
    metas.sort_by(|a, b| {
        let ma = a.metadata().and_then(|m| m.modified()).ok();
        let mb = b.metadata().and_then(|m| m.modified()).ok();
        mb.cmp(&ma)
    });
    for path in metas.into_iter().take(50) {
        let Some(data) = read_json_map(&path) else { continue };
        let label = data.get("label").map(py_str).unwrap_or_default();
        let sess = data.get("session").map(py_str).unwrap_or_default();
        let name = data.get("name").map(py_str).unwrap_or_default();
        let id = data.get("id").map(py_str).unwrap_or_default();
        if label == session || sess == session || name == session || (!sha.is_empty() && sha != "-" && id.starts_with(sha)) {
            return data;
        }
    }
    Map::new()
}

pub fn announce_session_started(session: &str, prompt: &str, origin: &str, resumed_from: &str) -> bool {
    if std::env::var("ATOOLS_NOTIFY_DISABLE").ok().as_deref() == Some("1") {
        return false;
    }
    if session.is_empty() || matches!(session, "arouter-fleet" | "notify-test" | "fleet") {
        return false;
    }
    if !telegram_transmit_allowed(session) {
        return false;
    }
    let resumed = resumed_from.trim();
    if !resumed.is_empty() {
        let _ = super::api::bind_resumed_topic(session, resumed, None);
    }
    let mut origin_s = origin.trim().to_ascii_lowercase();
    if origin_s.is_empty() {
        origin_s = get_session_origin(session);
    }
    if !origin_s.is_empty() {
        set_session_origin(session, &origin_s);
    }
    let clean = prompt.trim();
    let tg_origin = origin_s == "telegram";
    let (icon, suffix, source) = if !resumed.is_empty() {
        ("\u{1f504}".to_string(), "Reopened".to_string(), "vps")
    } else if !clean.is_empty() {
        let pair = launch_forum_icon_and_suffix(&origin_s);
        (pair.0, pair.1, if tg_origin { "phone" } else { "vps" })
    } else {
        ("\u{26a1}\u{fe0f}".to_string(), "Started".to_string(), "vps")
    };
    let Some(tid) = get_or_create_forum_topic(session, &icon, &suffix) else {
        super::config::notify_fail(&format!("announce_session_started no forum thread session={session}"));
        return false;
    };
    sync_tg_topic_file(session, tid);
    let mut extra = Map::new();
    extra.insert("state".into(), Value::String("working".into()));
    ensure_topic_registry(session, tid, &extra);
    let params = load_params_meta(session, "-");
    let params_sha = params.get("id").map(py_str).unwrap_or_else(|| "-".into());
    let params_sha = if params_sha.chars().count() > 8 { params_sha.chars().take(8).collect() } else { params_sha };
    let card = format_params_card(session, Some(&params), &params_sha);
    let mut spawn_extra = Map::new();
    spawn_extra.insert("mode".into(), Value::String("spawn".into()));
    let _ = send_telegram(session, &params_sha, &card, Some(&spawn_extra));
    if !resumed.is_empty() {
        return true;
    }
    if clean.is_empty() {
        let mut wait_extra = Map::new();
        wait_extra.insert("mode".into(), Value::String("system".into()));
        wait_extra.insert("message_thread_id".into(), Value::from(tid));
        let mid = send_telegram(
            session,
            &params_sha,
            "\u{1f4ac} **Ready for your prompt**\nSend a message in this topic to get started.",
            Some(&wait_extra),
        );
        if let Some(id) = super::api::outcome_id(&mid) {
            record_awaiting_prompt_card(session, id);
        }
        return true;
    }
    if !claim_user_prompt(session, clean) {
        return true;
    }
    let body = format_launch_card(session, clean, source);
    let mut turn_extra = Map::new();
    turn_extra.insert("mode".into(), Value::String("user_turn".into()));
    let ok = send_telegram(session, "-", &body, Some(&turn_extra));
    if !ok.is_truthy() {
        release_user_prompt(session, clean);
        return false;
    }
    true
}
