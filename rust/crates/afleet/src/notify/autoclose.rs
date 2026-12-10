//! Kill and let-go countdown, then topic deletion.

use std::sync::{Arc, Mutex, OnceLock};

use serde_json::{Map, Value};

use crate::cards::{self, format_turn_message_first};
use crate::debrief::session_user_and_ready_excerpts;
use crate::jsonutil::{json_f64, py_float, py_int};
use crate::transports::telegram::{
    build_kill_autoclose_keyboard, build_let_go_autoclose_keyboard, build_purged_topic_keyboard,
};

use super::api::{self, outcome_id};
use super::config::display_session_label;
use super::fields::{self, AUTOCLOSE_PENDING_STATES};

type Bumper = Arc<dyn Fn() + Send + Sync>;

fn bumper() -> &'static Mutex<Option<Bumper>> {
    static BUMP: OnceLock<Mutex<Option<Bumper>>> = OnceLock::new();
    BUMP.get_or_init(|| Mutex::new(None))
}

pub fn set_guide_bumper(f: Bumper) {
    *bumper().lock().unwrap_or_else(|e| e.into_inner()) = Some(f);
}

fn bump_safe() {
    if let Some(f) = bumper().lock().unwrap_or_else(|e| e.into_inner()).clone() {
        f();
    }
}

fn lock() -> &'static Mutex<()> {
    static LOCK: Mutex<()> = Mutex::new(());
    &LOCK
}

fn pending(state: &str, kind: &str) -> bool {
    AUTOCLOSE_PENDING_STATES.contains(&state) || kind == "kill" || kind == "letgo"
}

fn topics() -> Map<String, Value> {
    fields::load_topics_registry().get("topics").and_then(|v| v.as_object()).cloned().unwrap_or_default()
}

pub fn has_any_autoclose_record() -> bool {
    for rec in topics().values() {
        let Some(rec) = rec.as_object() else { continue };
        let state = rec.get("state").and_then(|v| v.as_str()).unwrap_or("");
        let kind = rec.get("close_kind").and_then(|v| v.as_str()).unwrap_or("");
        if !pending(state, kind) {
            continue;
        }
        if py_float(rec.get("kill_close_at").unwrap_or(&Value::Null)).unwrap_or(0.0) > 0.0 {
            return true;
        }
    }
    false
}

pub fn has_pending_autoclose(now: Option<f64>) -> bool {
    let ts = now.unwrap_or_else(fields::now);
    for rec in topics().values() {
        let Some(rec) = rec.as_object() else { continue };
        let state = rec.get("state").and_then(|v| v.as_str()).unwrap_or("");
        let kind = rec.get("close_kind").and_then(|v| v.as_str()).unwrap_or("");
        if !pending(state, kind) {
            continue;
        }
        let close_at = py_float(rec.get("kill_close_at").unwrap_or(&Value::Null)).unwrap_or(0.0);
        if close_at > ts {
            return true;
        }
    }
    false
}

fn sha_from_tel(session: &str, sha: &str) -> String {
    let sha_s = sha.trim();
    if !sha_s.is_empty() && sha_s != "-" {
        return sha_s.to_string();
    }
    hooks_sha(session).unwrap_or_else(|| "-".into())
}

fn hooks_sha(session: &str) -> Option<String> {
    let tel = crate::hooks::get_session_turn_telemetry(session)?;
    let sha = tel.get("sha").map(crate::jsonutil::py_str).unwrap_or_default();
    if sha.is_empty() { None } else { Some(sha) }
}

pub fn begin_telegram_kill(session: &str, sha: &str) -> bool {
    let ac_s = cards::effective_kill_autoclose_s();
    if session.is_empty() {
        return false;
    }
    fields::mark_session_killed(session);
    let sha_s = sha_from_tel(session, sha);
    let now = fields::now();
    fields::upsert_pairs(
        session,
        &[
            ("state", Value::String("killed".into())),
            ("close_kind", Value::String("kill".into())),
            ("kill_close_at", json_f64(now + ac_s + 30.0)),
            ("closed_at", json_f64(now)),
            ("last_active_at", json_f64(now)),
        ],
    );
    let _ = api::update_forum_topic_status(session, "\u{203c}\u{fe0f}", "Killed", None);
    fields::upsert_pairs(
        session,
        &[
            ("state", Value::String("killed".into())),
            ("close_kind", Value::String("kill".into())),
            ("kill_close_at", json_f64(fields::now() + ac_s)),
        ],
    );
    let shown = display_session_label(session);
    let mut extra = Map::new();
    extra.insert("mode".into(), Value::String("status".into()));
    extra.insert("category".into(), Value::String("lifecycle_controls".into()));
    extra.insert("footer".into(), Value::String(format!("Killed \u{203c}\u{fe0f} · {shown}")));
    extra.insert(
        "keyboard".into(),
        serde_json::json!([[{"text": "\u{270b} abort", "callback_data": format!("abort:{session}")}]]),
    );
    let mid = api::send_telegram(session, &sha_s, &cards::format_kill_autoclose_card(Some(ac_s), Some(ac_s)), Some(&extra));
    if let Some(id) = outcome_id(&mid) {
        fields::upsert_pairs(
            session,
            &[
                ("kill_close_at", json_f64(fields::now() + ac_s)),
                ("autoclose_msg_id", Value::from(id)),
                ("autoclose_total_s", json_f64(ac_s)),
                ("autoclose_last_sec", Value::from(ac_s.ceil() as i64)),
            ],
        );
    } else {
        fields::upsert_pairs(session, &[("kill_close_at", json_f64(fields::now() + ac_s))]);
    }
    ensure_ticker();
    mid.is_truthy()
}

pub fn cancel_kill_autoclose(session: &str) {
    let rec = fields::get_topic_record(session).unwrap_or_default();
    let ac_mid = rec.get("autoclose_msg_id").and_then(py_int).unwrap_or(0);
    fields::clear_session_killed(session);
    fields::upsert_pairs(
        session,
        &[
            ("state", Value::String("working".into())),
            ("close_kind", Value::Null),
            ("kill_close_at", Value::Null),
            ("autoclose_msg_id", Value::Null),
            ("autoclose_last_sec", Value::Null),
            ("closed_at", Value::Null),
            ("last_active_at", json_f64(fields::now())),
        ],
    );
    if ac_mid > 0 {
        let _ = api::delete_telegram_message(ac_mid, None);
    }
}

pub fn cancel_let_go_autoclose(session: &str) {
    let rec = fields::get_topic_record(session).unwrap_or_default();
    let ac_mid = rec.get("autoclose_msg_id").and_then(py_int).unwrap_or(0);
    let mut prev = rec.get("resume_state").and_then(|v| v.as_str()).unwrap_or("closed").to_string();
    if AUTOCLOSE_PENDING_STATES.contains(&prev.as_str()) {
        prev = "closed".into();
    }
    fields::upsert_pairs(
        session,
        &[
            ("state", Value::String(prev)),
            ("close_kind", Value::Null),
            ("kill_close_at", Value::Null),
            ("autoclose_msg_id", Value::Null),
            ("autoclose_last_sec", Value::Null),
            ("last_active_at", json_f64(fields::now())),
        ],
    );
    if ac_mid > 0 {
        let _ = api::delete_telegram_message(ac_mid, None);
    }
}

pub fn begin_telegram_let_go(session: &str, sha: &str) -> bool {
    let ac_s = cards::effective_kill_autoclose_s();
    if session.is_empty() {
        return false;
    }
    let rec = fields::get_topic_record(session).unwrap_or_default();
    let mut prev = rec.get("state").and_then(|v| v.as_str()).unwrap_or("closed").to_string();
    if AUTOCLOSE_PENDING_STATES.contains(&prev.as_str()) {
        prev = rec.get("resume_state").and_then(|v| v.as_str()).unwrap_or("closed").to_string();
        if AUTOCLOSE_PENDING_STATES.contains(&prev.as_str()) {
            prev = "closed".into();
        }
    }
    let sha_s = {
        let raw = if sha.trim().is_empty() { rec.get("sha").map(crate::jsonutil::py_str).unwrap_or_default() } else { sha.to_string() };
        sha_from_tel(session, &raw)
    };
    let sha_store = if sha_s == "-" { rec.get("sha").cloned().unwrap_or(Value::String(String::new())) } else { Value::String(sha_s.clone()) };
    fields::upsert_pairs(
        session,
        &[
            ("state", Value::String("letting_go".into())),
            ("close_kind", Value::String("letgo".into())),
            ("resume_state", Value::String(prev)),
            ("kill_close_at", json_f64(fields::now() + ac_s + 30.0)),
            ("last_active_at", json_f64(fields::now())),
            ("sha", sha_store),
        ],
    );
    let shown = display_session_label(session);
    let mut extra = Map::new();
    extra.insert("mode".into(), Value::String("status".into()));
    extra.insert("category".into(), Value::String("lifecycle_controls".into()));
    extra.insert("footer".into(), Value::String(format!("Letting go \u{1f4a8} · {shown}")));
    extra.insert("keyboard".into(), Value::Array(kb_value(&build_let_go_autoclose_keyboard(session))));
    let mid = api::send_telegram(session, &sha_s, &cards::format_let_go_autoclose_card(Some(ac_s), Some(ac_s)), Some(&extra));
    if let Some(id) = outcome_id(&mid) {
        fields::upsert_pairs(
            session,
            &[
                ("kill_close_at", json_f64(fields::now() + ac_s)),
                ("autoclose_msg_id", Value::from(id)),
                ("autoclose_total_s", json_f64(ac_s)),
                ("autoclose_last_sec", Value::from(ac_s.ceil() as i64)),
            ],
        );
    } else {
        fields::upsert_pairs(session, &[("kill_close_at", json_f64(fields::now() + ac_s))]);
    }
    ensure_ticker();
    mid.is_truthy()
}

fn kb_value(kb: &[Vec<Map<String, Value>>]) -> Vec<Value> {
    kb.iter().map(|row| Value::Array(row.iter().cloned().map(Value::Object).collect())).collect()
}

pub fn notify_topic_closed_from_kill(session: &str, sha: &str) -> bool {
    let (user, ready) = session_user_and_ready_excerpts(session);
    let sha_s = if sha.is_empty() { "-" } else { sha };
    let mut extra = Map::new();
    extra.insert("mode".into(), Value::String("system".into()));
    extra.insert("category".into(), Value::String("lifecycle_controls".into()));
    extra.insert("keyboard".into(), Value::Array(kb_value(&build_purged_topic_keyboard(session, sha_s))));
    let ok = api::send_telegram(
        "arouter-fleet",
        sha_s,
        &cards::format_killed_topic_closed_card(session, &user, &ready, &display_session_label),
        Some(&extra),
    )
    .is_truthy();
    if ok {
        bump_safe();
    }
    ok
}

pub fn notify_topic_closed_from_let_go(session: &str, sha: &str) -> bool {
    let (user, ready) = session_user_and_ready_excerpts(session);
    let sha_s = if sha.is_empty() { "-" } else { sha };
    let mut extra = Map::new();
    extra.insert("mode".into(), Value::String("system".into()));
    extra.insert("category".into(), Value::String("lifecycle_controls".into()));
    extra.insert("keyboard".into(), Value::Array(kb_value(&build_purged_topic_keyboard(session, sha_s))));
    let ok = api::send_telegram(
        "arouter-fleet",
        sha_s,
        &cards::format_let_go_topic_closed_card(session, &user, &ready, &display_session_label),
        Some(&extra),
    )
    .is_truthy();
    if ok {
        bump_safe();
    }
    ok
}

pub fn notify_topic_purged(session: &str, sha: &str, inactive_seconds: f64) -> bool {
    let (user, ready) = session_user_and_ready_excerpts(session);
    let sha_s = if sha.is_empty() { "-" } else { sha };
    let text = cards::format_inactive_topic_purged_card(session, &user, &ready, inactive_seconds, &display_session_label);
    let mut extra = Map::new();
    extra.insert("mode".into(), Value::String("system".into()));
    extra.insert("category".into(), Value::String("lifecycle_controls".into()));
    extra.insert("keyboard".into(), Value::Array(kb_value(&build_purged_topic_keyboard(session, sha_s))));
    let ok = api::send_telegram("arouter-fleet", sha_s, &text, Some(&extra)).is_truthy();
    if ok {
        bump_safe();
    }
    ok
}

pub fn finalize_killed_topics(now: Option<f64>) -> Vec<String> {
    let _guard = lock().lock().unwrap_or_else(|e| e.into_inner());
    finalize_unlocked(now)
}

fn finalize_unlocked(now: Option<f64>) -> Vec<String> {
    let ts = now.unwrap_or_else(fields::now);
    let mut deleted = Vec::new();
    let data = topics();
    for (name, rec) in data {
        let Some(rec) = rec.as_object() else { continue };
        let session = rec.get("session").and_then(|v| v.as_str()).unwrap_or(&name).to_string();
        let state = rec.get("state").and_then(|v| v.as_str()).unwrap_or("");
        let kind = rec.get("close_kind").and_then(|v| v.as_str()).unwrap_or("");
        if !pending(state, kind) {
            continue;
        }
        let close_at = py_float(rec.get("kill_close_at").unwrap_or(&Value::Null)).unwrap_or(0.0);
        if close_at <= 0.0 {
            continue;
        }
        if ts < close_at {
            tick_bar(&session, rec, ts, close_at, state, kind);
            continue;
        }
        let sha = rec.get("sha").map(crate::jsonutil::py_str).unwrap_or_else(|| "-".into());
        if api::delete_forum_topic(&session, None) {
            if state == "letting_go" || kind == "letgo" {
                let _ = notify_topic_closed_from_let_go(&session, &sha);
            } else {
                let _ = notify_topic_closed_from_kill(&session, &sha);
            }
            deleted.push(session);
        }
    }
    deleted
}

fn tick_bar(session: &str, rec: &Map<String, Value>, ts: f64, close_at: f64, state: &str, kind: &str) {
    let ac_mid = rec.get("autoclose_msg_id").and_then(py_int).unwrap_or(0);
    if ac_mid <= 0 {
        return;
    }
    let next_edit_at = py_float(rec.get("autoclose_next_edit_at").unwrap_or(&Value::Null)).unwrap_or(0.0);
    if next_edit_at > ts {
        return;
    }
    let rem_sec = ((close_at - ts).ceil() as i64).max(1);
    let last_sec = rec.get("autoclose_last_sec").and_then(py_int);
    let tot_f = py_float(rec.get("autoclose_total_s").unwrap_or(&Value::Null)).unwrap_or(cards::kill_autoclose_s());
    let step_s = if tot_f > 4.0 { 2 } else { 1 };
    let should_edit = last_sec.map(|last| last - rem_sec >= step_s).unwrap_or(true);
    if !should_edit {
        return;
    }
    let sha_s = rec.get("sha").map(crate::jsonutil::py_str).unwrap_or_else(|| "-".into());
    let shown = display_session_label(session);
    let tot = rec.get("autoclose_total_s").and_then(py_float);
    let (body, kb) = if state == "letting_go" || kind == "letgo" {
        (
            format_turn_message_first(
                &cards::format_let_go_autoclose_card(Some(rem_sec as f64), tot),
                &format!("Letting go \u{1f4a8} · {shown}"),
                "",
            ),
            build_let_go_autoclose_keyboard(session),
        )
    } else {
        (
            format_turn_message_first(
                &cards::format_kill_autoclose_card(Some(rem_sec as f64), tot),
                &format!("Killed \u{203c}\u{fe0f} · {shown}"),
                "",
            ),
            build_kill_autoclose_keyboard(session, &sha_s),
        )
    };
    if api::edit_telegram_message(ac_mid, &body, Some(&kb)) {
        fields::upsert_pairs(session, &[("autoclose_last_sec", Value::from(rem_sec)), ("autoclose_next_edit_at", Value::Null)]);
    } else {
        fields::upsert_pairs(session, &[("autoclose_next_edit_at", json_f64(ts + 2.0))]);
    }
}

fn ensure_ticker() {
    if api::is_pytest_running() {
        return;
    }
    static STARTED: Mutex<bool> = Mutex::new(false);
    let mut guard = STARTED.lock().unwrap_or_else(|e| e.into_inner());
    if *guard {
        return;
    }
    *guard = true;
    drop(guard);
    std::thread::Builder::new()
        .name("arouter-autoclose-ticker".into())
        .spawn(|| {
            while has_any_autoclose_record() {
                let _ = finalize_killed_topics(None);
                if !has_any_autoclose_record() {
                    break;
                }
                std::thread::sleep(std::time::Duration::from_millis(350));
            }
            *STARTED.lock().unwrap_or_else(|e| e.into_inner()) = false;
        })
        .ok();
}
