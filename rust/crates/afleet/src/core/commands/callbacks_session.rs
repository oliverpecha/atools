//! Session control, streaming, and topic-lifecycle callback handlers.

use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};

use serde_json::{json, Map, Value};

use crate::cards::{balance_md_code, format_ephemeral_card_with_bar, md_quote_block, ready_summary_lines, strip_wrapping_quotes};
use crate::core::proc;
use crate::core::watcher::get_telemetry;
use crate::core::FLEET_SESSION_NAME;
use crate::debrief::session_user_and_ready_excerpts;
use crate::jsonutil::{json_f64, now_epoch, py_str};
use crate::notify::{self, display_session_label};
use crate::transports::telegram::{build_options_keyboard, build_purged_topic_keyboard};

use super::callbacks_excerpts::{git_diff_excerpt, safe_session_name, session_log_excerpt, session_params_text, telemetry_or_sha};
use super::callbacks_util::btn;
use super::followups::{handle_swipe_reply, send_telegram_cmd};
use super::sessions::{handle_sessions_pick, send_sessions_card};
use super::wizard::{bump_general_guide, format_live_screen_body};

const LIVE_SCREEN_TTL_S: f64 = 30.0;

fn keyed(session: &str) -> bool {
    crate::state::is_valid_session_key(session)
}

fn ensure_log_dir(dir: &Path) -> std::io::Result<()> {
    std::fs::create_dir_all(dir)?;
    let mut perms = std::fs::metadata(dir)?.permissions();
    perms.set_mode(0o700);
    std::fs::set_permissions(dir, perms)
}

fn pair(rest: &str) -> (&str, &str) {
    match rest.split_once(':') {
        Some((a, b)) => (a.trim(), if b.is_empty() { "-" } else { b }),
        None => (rest.trim(), "-"),
    }
}

fn turn_extra(footer: &str) -> Map<String, Value> {
    let mut extra = Map::new();
    extra.insert("mode".into(), Value::String("turn".into()));
    if !footer.is_empty() {
        extra.insert("footer".into(), Value::String(footer.into()));
    }
    extra
}

fn system_msg(text: &str) {
    let mut extra = Map::new();
    extra.insert("mode".into(), Value::String("system".into()));
    let _ = send_telegram_cmd(FLEET_SESSION_NAME, "-", text, Some(&extra));
}

pub fn handle_session_callback(raw: &str, message_id: Option<i64>, thread_id: Option<i64>) -> Option<String> {
    if raw == "sessions:open" {
        return Some(send_sessions_card(None));
    }
    if raw == "sessions:all" || raw.starts_with("sessions:") || raw.starts_with("go:") {
        if let Some(id) = message_id.filter(|n| *n > 0) {
            if notify::is_sessions_panel_message(id) {
                let _ = notify::delete_telegram_message(id, None);
            }
        }
        notify::retire_sessions_panels(Some(0.0), None);
        let _ = notify::finalize_ephemeral_messages(None);
    }
    if raw == "sessions:active" {
        super::session_pages::set_sessions_view("active", 0, false);
        return Some(send_sessions_card(None));
    }
    if raw == "sessions:inactive" {
        super::session_pages::set_sessions_view("inactive", 0, false);
        return Some(send_sessions_card(None));
    }
    if raw == "sessions:refresh:inactive" {
        super::session_pages::set_sessions_view("inactive", super::session_pages::current_sessions_page(), true);
        return Some(send_sessions_card(None));
    }
    if raw == "sessions:next" || raw == "sessions:page:next" {
        super::session_pages::bump_sessions_page(1);
        return Some(send_sessions_card(None));
    }
    if raw == "sessions:prev" || raw == "sessions:page:prev" {
        super::session_pages::bump_sessions_page(-1);
        return Some(send_sessions_card(None));
    }
    if raw == "sessions:all" || raw.starts_with("sessions:") || raw == "sessions" || raw == "ps:refresh" {
        let refresh = raw == "sessions:all" || raw == "ps:refresh";
        super::session_pages::set_sessions_view("active", 0, refresh);
        return Some(send_sessions_card(None));
    }
    if let Some(rest) = raw.strip_prefix("go:") {
        let idx = rest.trim().parse::<i64>().unwrap_or(0);
        return Some(handle_sessions_pick(idx));
    }
    if let Some(rest) = raw.strip_prefix("maxturns:") {
        let mut parts = rest.splitn(2, ':');
        let act = parts.next().unwrap_or("");
        let sess = parts.next().unwrap_or("");
        if act == "yes" && keyed(sess) {
            let tel = get_telemetry(sess, "");
            let sha = tel.get("sha").map(py_str).unwrap_or_else(|| "-".into());
            let res = handle_swipe_reply(sess, &sha, "Yes", message_id);
            if let Some(id) = message_id.filter(|n| *n > 0) {
                let _ = notify::edit_telegram_reply_markup(id, Some(&Vec::new()));
            }
            return Some(format!("maxturns:{res}"));
        }
    }
    if let Some(rest) = raw.strip_prefix("appr:") {
        let mut parts = rest.splitn(2, ':');
        let act = parts.next().unwrap_or("");
        if let Some(sess) = parts.next() {
            if !keyed(sess) {
                return Some("appr".into());
            }
            return Some(super::callbacks::handle_approval_callback(sess, act, message_id));
        }
    }
    if let Some(rest) = raw.strip_prefix("qst:") {
        let mut parts = rest.splitn(2, ':');
        let act = parts.next().unwrap_or("");
        if let Some(sess) = parts.next() {
            if !keyed(sess) {
                return Some("qst".into());
            }
            return Some(super::callbacks::handle_question_callback(sess, act, message_id));
        }
    }
    if let Some(rest) = raw.strip_prefix("reopen:") {
        return Some(reopen(rest));
    }
    if let Some(rest) = raw.strip_prefix("log:") {
        let (session, sha) = pair(rest);
        if keyed(session) {
            deliver_log(session, sha, thread_id);
        }
        return Some("log".into());
    }
    if let Some(rest) = raw.strip_prefix("screen_refresh:").or_else(|| raw.strip_prefix("screen:")) {
        return Some(screen(raw.starts_with("screen_refresh:"), rest, message_id));
    }
    if let Some(rest) = raw.strip_prefix("diff:") {
        let (session, sha) = pair(rest);
        if !keyed(session) {
            return Some("diff".into());
        }
        let sha = if sha == "-" { "" } else { sha };
        let body = git_diff_excerpt(session, sha, 3500);
        let extra = turn_extra(&format!("\u{1f4ca} Git Status & Diff · {session}"));
        let _ = send_telegram_cmd(if session.is_empty() { "fleet" } else { session }, if sha.is_empty() { "-" } else { sha }, &body, Some(&extra));
        return Some("diff".into());
    }
    if let Some(rest) = raw.strip_prefix("tools:") {
        let (session, sha) = pair(rest);
        if !keyed(session) {
            return Some("tools".into());
        }
        let sha = if sha == "-" { "" } else { sha };
        let tel = telemetry_or_sha(session, sha);
        let tools_s = tel.get("recent_tools").and_then(|v| v.as_array()).filter(|a| !a.is_empty()).map(|a| a.iter().map(py_str).collect::<Vec<_>>().join(", ")).unwrap_or_else(|| "(no tool calls recorded)".into());
        let mut extra = turn_extra("");
        extra.insert("telemetry".into(), Value::Object(tel));
        let _ = send_telegram_cmd(if session.is_empty() { "fleet" } else { session }, if sha.is_empty() { "-" } else { sha }, &format!("\u{1f6e0} Tools executed in this session:\n{tools_s}"), Some(&extra));
        return Some("tools".into());
    }
    if let Some(rest) = raw.strip_prefix("kill_confirm:") {
        let session = rest.trim();
        if keyed(session) {
            let _ = proc::kill_session(session);
            let _ = notify::begin_telegram_kill(session, "-");
        }
        return Some("kill".into());
    }
    if let Some(rest) = raw.strip_prefix("kill:") {
        let session = rest.trim();
        if keyed(session) {
            let shown = display_session_label(session);
            let _ = super::callbacks_wizard::present_destructive_confirm(
                &format!("Kill `{shown}`?"),
                "This terminates the live session and removes its forum topic.",
                "confirm kill",
                &format!("kill_confirm:{session}"),
                "fleetopt:close",
                message_id,
                session,
            );
        }
        return Some("kill".into());
    }
    if let Some(rest) = raw.strip_prefix("keep:") {
        let session = rest.trim();
        if keyed(session) {
            let _ = notify::set_topic_keep(session, None, None);
            let kept = notify::get_topic_record(session).and_then(|r| r.get("keep").and_then(|v| v.as_bool())).unwrap_or(false);
            let flag = if kept { "\u{1f4cc} saved" } else { "unpinned" };
            system_msg(&format!("{flag}: `{session}`"));
        }
        return Some("keep".into());
    }
    if let Some(rest) = raw.strip_prefix("deltopic:") {
        let session = rest.trim();
        if keyed(session) {
            let _ = notify::delete_forum_topic(session, None);
            system_msg(&format!("\u{1f5d1} Removed topic `{session}`."));
        }
        return Some("deltopic".into());
    }
    if raw.starts_with("think:") {
        return Some(think(raw, message_id));
    }
    if let Some(rest) = raw.strip_prefix("opts:") {
        let (session, sha) = pair(rest);
        if keyed(session) {
            show_options(session, sha, message_id);
        }
        return Some("opts".into());
    }
    if let Some(rest) = raw.strip_prefix("params:") {
        let (session, sha) = pair(rest);
        if keyed(session) {
            let body = session_params_text(session, sha);
            let extra = turn_extra(&format!("\u{2699}\u{fe0f} Params · {session}"));
            let _ = send_telegram_cmd(session, sha, &body, Some(&extra));
        }
        return Some("params".into());
    }
    if let Some(rest) = raw.strip_prefix("star:") {
        let session = rest.trim();
        if keyed(session) {
            let _ = notify::set_topic_keep(session, None, None);
            let kept = notify::get_topic_record(session).and_then(|r| r.get("keep").and_then(|v| v.as_bool())).unwrap_or(false);
            let shown = display_session_label(session);
            let (msg, toggle) = if kept {
                (format!("\u{2b50} `{shown}` won't be removed"), "unstar \u{2606}")
            } else {
                (format!("\u{2606} `{shown}` is subject to timed removal"), "star \u{2b50}\u{fe0f}")
            };
            let kb = vec![vec![btn(toggle, &format!("star:{session}"))] ];
            let mut extra = Map::new();
            extra.insert("mode".into(), Value::String("status".into()));
            extra.insert("category".into(), Value::String("lifecycle_controls".into()));
            extra.insert("keyboard".into(), super::callbacks_util::kb_value(&kb));
            let _ = send_telegram_cmd(session, "-", &msg, Some(&extra));
        }
        return Some("star".into());
    }
    if let Some(rest) = raw.strip_prefix("letgo_confirm:") {
        let session = rest.trim();
        if keyed(session) {
            let _ = notify::begin_telegram_let_go(session, "-");
        }
        return Some("letgo".into());
    }
    if let Some(rest) = raw.strip_prefix("letgo:") {
        let session = rest.trim();
        if keyed(session) {
            let shown = display_session_label(session);
            let _ = super::callbacks_wizard::present_destructive_confirm(
                &format!("Remove topic `{shown}`?"),
                "This removes the finished forum topic and posts a recap in `#General`.",
                "confirm let go",
                &format!("letgo_confirm:{session}"),
                "fleetopt:close",
                message_id,
                session,
            );
        }
        return Some("letgo".into());
    }
    if let Some(rest) = raw.strip_prefix("abort:") {
        let session = rest.trim();
        if keyed(session) {
            let rec = notify::get_topic_record(session).unwrap_or_default();
            let kind = rec.get("close_kind").and_then(|v| v.as_str()).unwrap_or("");
            let state = rec.get("state").and_then(|v| v.as_str()).unwrap_or("");
            let msg = if kind == "kill" || state == "killed" {
                notify::cancel_kill_autoclose(session);
                format!("\u{270b} Aborted topic removal for `{session}`.")
            } else {
                notify::cancel_let_go_autoclose(session);
                format!("\u{270b} Aborted let-go for `{session}`.")
            };
            let extra = turn_extra("\u{270b} Aborted");
            let _ = send_telegram_cmd(session, "-", &msg, Some(&extra));
        }
        return Some("abort".into());
    }
    None
}

fn reopen(rest: &str) -> String {
    let (session, sha) = pair(rest);
    if !keyed(session) {
        return "reopen".into();
    }
    notify::cancel_kill_autoclose(session);
    let mut fields = Map::new();
    fields.insert("state".into(), Value::String("working".into()));
    fields.insert("manual_attach".into(), Value::Bool(true));
    fields.insert("closed_at".into(), Value::Null);
    fields.insert("last_active_at".into(), json_f64(now_epoch()));
    fields.insert("thread_id".into(), Value::from(0));
    let _ = notify::upsert_topic_record(session, &fields);
    let _ = notify::get_or_create_forum_topic(session, "\u{1f504}", "Reopened");
    let _ = notify::update_forum_topic_status(session, "\u{1f504}", "Reopened", None);
    let (user_ex, ready_ex) = session_user_and_ready_excerpts(session);
    let user_bit = if user_ex.is_empty() { String::new() } else { balance_md_code(&strip_wrapping_quotes(&user_ex.chars().take(800).collect::<String>())) };
    let mut recap = vec!["\u{1f464} last request".to_string(), md_quote_block(if user_bit.is_empty() { "—" } else { &user_bit }), String::new()];
    recap.extend(ready_summary_lines(&ready_ex));
    let mut extra = turn_extra(&format!("\u{25b6}\u{fe0f} Resumed · {}", display_session_label(session)));
    extra.insert("mode".into(), Value::String("turn".into()));
    let _ = send_telegram_cmd(session, sha, recap.join("\n").trim(), Some(&extra));
    let meta = super::sessions::sessions_topic_meta(session, sha);
    let url = super::sessions::topic_deeplink(meta.get("thread_id").and_then(crate::jsonutil::py_int).unwrap_or(0));
    let mut gen = Map::new();
    gen.insert("mode".into(), Value::String("system".into()));
    if !url.is_empty() {
        gen.insert("keyboard".into(), json!([[{"text": format!("↗️ open {}", display_session_label(session)), "url": url}]]));
    }
    let _ = send_telegram_cmd(FLEET_SESSION_NAME, sha, &format!("\u{25b6}\u{fe0f} Resumed `{}`", display_session_label(session)), Some(&gen));
    let _ = bump_general_guide();
    "reopen".into()
}

fn deliver_log(session: &str, sha: &str, thread_id: Option<i64>) {
    let md_text = format!("# Log for `{session}`\n\n```\n{}\n```\n", session_log_excerpt(session, sha, 3200));
    let dir = PathBuf::from("/tmp/atools_logs");
    let path = dir.join(format!("{}.md", safe_session_name(session)));
    if ensure_log_dir(&dir).is_ok() {
        let _ = crate::atomic_file::atomic_write_text(&path, &md_text);
    }
    let has_open = notify::dedicated_topic_id(session).is_some();
    let from_general = thread_id.is_some_and(|t| t <= 1) || !has_open;
    let target = if from_general { FLEET_SESSION_NAME } else { session };
    let mut extra = Map::new();
    extra.insert("mode".into(), Value::String(if from_general { "system" } else { "turn" }.into()));
    let sent = notify::send_telegram_document(target, &path, &format!("\u{1f4dc} {session}.md"), Some(&extra));
    let _ = std::fs::remove_file(&path);
    if !sent {
        let excerpt = session_log_excerpt(session, sha, 3200);
        let kb = build_purged_topic_keyboard(session, sha);
        let mut extra = Map::new();
        extra.insert("mode".into(), Value::String("system".into()));
        extra.insert("keyboard".into(), super::callbacks_util::kb_value(&kb));
        let _ = send_telegram_cmd(FLEET_SESSION_NAME, sha, &format!("\u{1f4dc} Log for `{session}`:\n\n{excerpt}"), Some(&extra));
    }
}

fn screen(is_refresh: bool, rest: &str, message_id: Option<i64>) -> String {
    let (session, sha) = pair(rest);
    if !keyed(session) {
        return if is_refresh { "screen_refresh".into() } else { "screen".into() };
    }
    let base = format_live_screen_body(session);
    let kb = vec![vec![
        btn("\u{1f504} refresh", &format!("screen_refresh:{session}:{sha}")),
        btn("\u{2716}\u{fe0f} close", "fleetopt:close"),
    ]];
    let rendered = format_ephemeral_card_with_bar(&base, LIVE_SCREEN_TTL_S, LIVE_SCREEN_TTL_S, 8);
    if is_refresh {
        if let Some(id) = message_id.filter(|n| *n > 0) {
            let _ = notify::edit_telegram_message(id, &rendered, Some(&kb));
            notify::register_ephemeral_bar(id, &base, LIVE_SCREEN_TTL_S, Some(&super::callbacks_util::kb_value(&kb)), "countdown", None, session);
        }
        return "screen_refresh".into();
    }
    let mut extra = Map::new();
    extra.insert("mode".into(), Value::String("system".into()));
    extra.insert("ttl_s".into(), json_f64(LIVE_SCREEN_TTL_S));
    extra.insert("keyboard".into(), super::callbacks_util::kb_value(&kb));
    if !session.is_empty() {
        if let Some(tid) = notify::dedicated_topic_id(session) {
            extra.insert("message_thread_id".into(), Value::from(tid));
        }
    }
    let mid = send_telegram_cmd(if session.is_empty() { "fleet" } else { session }, sha, &rendered, Some(&extra));
    if let Some(id) = notify::outcome_id(&mid).filter(|n| *n > 0) {
        notify::register_ephemeral_bar(id, &base, LIVE_SCREEN_TTL_S, extra.get("keyboard"), "countdown", None, session);
    }
    "screen".into()
}

fn show_options(session: &str, sha: &str, message_id: Option<i64>) {
    let starred = notify::get_topic_record(session).and_then(|r| r.get("keep").and_then(|v| v.as_bool())).unwrap_or(false);
    let thoughts = notify::forward_thinking_enabled(session, None);
    let kb = build_options_keyboard(session, sha, starred, Some(thoughts));
    if let Some(id) = message_id.filter(|n| *n > 0) {
        let _ = notify::edit_telegram_reply_markup(id, Some(&kb));
    } else {
        let mut extra = turn_extra("");
        extra.insert("keyboard".into(), super::callbacks_util::kb_value(&kb));
        let _ = send_telegram_cmd(session, sha, &format!("\u{2699}\u{fe0f} Options · `{session}`"), Some(&extra));
    }
}

fn think(raw: &str, message_id: Option<i64>) -> String {
    let parts: Vec<&str> = raw.split(':').collect();
    let sub = parts.get(1).copied().unwrap_or("").trim().to_ascii_lowercase();
    let session = parts.get(2).copied().unwrap_or("").trim();
    let sha = parts.get(3).copied().unwrap_or("-");
    let sha = if sha.is_empty() { "-" } else { sha };
    if !keyed(session) {
        return "think".into();
    }
    let eff = match sub.as_str() {
        "off" => { let _ = notify::set_topic_forward_thinking(session, Some(false)); false }
        "on" => { let _ = notify::set_topic_forward_thinking(session, Some(true)); true }
        "default" => { let _ = notify::set_topic_forward_thinking(session, None); notify::forward_thinking_enabled(session, None) }
        _ => {
            let next = !notify::forward_thinking_enabled(session, None);
            let _ = notify::set_topic_forward_thinking(session, Some(next));
            next
        }
    };
    if sub == "toggle" {
        if let Some(id) = message_id.filter(|n| *n > 0) {
            let starred = notify::get_topic_record(session).and_then(|r| r.get("keep").and_then(|v| v.as_bool())).unwrap_or(false);
            let kb = build_options_keyboard(session, sha, starred, Some(eff));
            let _ = notify::edit_telegram_reply_markup(id, Some(&kb));
        }
    } else if matches!(sub.as_str(), "on" | "off") {
        if let Some(id) = message_id.filter(|n| *n > 0) {
            let label = if eff { "\u{1f515} mute thoughts" } else { "\u{1f514} unmute thoughts" };
            let data = if eff { format!("think:off:{session}") } else { format!("think:on:{session}") };
            let kb = vec![vec![btn(label, &data)]];
            let _ = notify::edit_telegram_reply_markup(id, Some(&kb));
            let state_txt = if eff { "ON" } else { "OFF (muted for this topic)" };
            let mut extra = Map::new();
            extra.insert("mode".into(), Value::String("status".into()));
            extra.insert("category".into(), Value::String("lifecycle_controls".into()));
            extra.insert("disable_notification".into(), Value::Bool(true));
            extra.insert("keyboard".into(), Value::Array(Vec::new()));
            let _ = send_telegram_cmd(session, sha, &format!("\u{1f4ad} Silent thinking cards: **{state_txt}**."), Some(&extra));
        }
    }
    format!("think:{}", if eff { "on" } else { "off" })
}
