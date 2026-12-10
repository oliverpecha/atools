//! Sessions picker card for the General topic.

use std::sync::Mutex;

use serde_json::{json, Map, Value};

use crate::cards::strip_wrapping_quotes;
use crate::core::proc::get_running_sessions;
use crate::core::FLEET_SESSION_NAME;
use crate::jsonutil::{json_f64, now_epoch, py_int, py_str};
use crate::notify::{self, configured_chat_id, display_session_label};

use super::followups::send_telegram_cmd;

const PICK_CAP: usize = 10;
const BTN_ROW: usize = 5;
const LABEL_W: usize = 22;
const QUERY_W: usize = 42;

fn picks() -> &'static Mutex<Vec<Value>> {
    static PICKS: Mutex<Vec<Value>> = Mutex::new(Vec::new());
    &PICKS
}

pub fn topic_deeplink(thread_id: i64) -> String {
    let Some(cid) = configured_chat_id().filter(|s| !s.trim().is_empty()) else { return String::new() };
    if thread_id <= 0 {
        return String::new();
    }
    let internal = if let Some(rest) = cid.strip_prefix("-100") { rest.to_string() } else { cid.trim_start_matches('-').to_string() };
    if internal.is_empty() {
        String::new()
    } else {
        format!("https://t.me/c/{internal}/{thread_id}")
    }
}

pub fn sessions_topic_meta(session: &str, sha: &str) -> Map<String, Value> {
    let rec = notify::get_topic_record(session).unwrap_or_default();
    let tid = rec.get("thread_id").and_then(py_int).filter(|n| *n > 0).or_else(|| notify::dedicated_topic_id(session)).unwrap_or(0);
    let state = rec.get("state").and_then(|v| v.as_str()).unwrap_or("");
    let mut out = Map::new();
    out.insert("session".into(), Value::String(session.into()));
    out.insert("thread_id".into(), Value::from(tid));
    out.insert("state".into(), Value::String(state.into()));
    out.insert("open".into(), Value::Bool(tid > 0 && matches!(state, "working" | "ready")));
    let sha_s = rec.get("sha").and_then(|v| v.as_str()).unwrap_or(if sha.is_empty() { "-" } else { sha });
    out.insert("sha".into(), Value::String(sha_s.chars().take(8).collect()));
    out
}

fn clip(text: &str, width: usize) -> String {
    let raw = text.split_whitespace().collect::<Vec<_>>().join(" ");
    if raw.chars().count() <= width {
        return raw;
    }
    let keep = width.saturating_sub(1);
    format!("{}…", raw.chars().take(keep).collect::<String>().trim_end())
}

pub fn sessions_catalog() -> Map<String, Value> {
    let mut main = Vec::new();
    for entry in get_running_sessions() {
        let Some(entry) = entry.as_object() else { continue };
        let name = entry.get("session").or_else(|| entry.get("name")).map(py_str).unwrap_or_default();
        if name.is_empty() || name == FLEET_SESSION_NAME {
            continue;
        }
        let sha = entry.get("sha").or_else(|| entry.get("chat_id")).map(py_str).unwrap_or_default();
        let meta = sessions_topic_meta(&name, &sha);
        let query = entry.get("followup").or_else(|| entry.get("prompt")).map(py_str).unwrap_or_default();
        main.push(json!({
            "session": name,
            "sha": meta.get("sha").cloned().unwrap_or(Value::String("-".into())),
            "query": clip(&strip_wrapping_quotes(&query), QUERY_W),
            "tier": entry.get("tier").map(py_str).unwrap_or_else(|| "-".into()),
            "when": entry.get("elapsed").map(py_str).unwrap_or_default(),
            "thread_id": meta.get("thread_id").cloned().unwrap_or(Value::from(0)),
            "open": meta.get("open").cloned().unwrap_or(Value::Bool(false)),
            "section": "main",
            "live": true
        }));
    }
    let mut catalog = Map::new();
    catalog.insert("main".into(), Value::Array(main));
    catalog.insert("sub".into(), Value::Array(Vec::new()));
    catalog.insert("history".into(), Value::Array(Vec::new()));
    catalog
}

pub fn format_sessions_card(catalog: Option<&Map<String, Value>>, needle: Option<&str>) -> (String, Vec<Vec<Map<String, Value>>>) {
    let owned = sessions_catalog();
    let catalog = catalog.unwrap_or(&owned);
    let q = needle.unwrap_or("").trim().to_ascii_lowercase();
    let mut rows = Vec::new();
    for key in ["main", "sub", "history"] {
        if let Some(items) = catalog.get(key).and_then(|v| v.as_array()) {
            for item in items {
                let blob = ["session", "sha", "query", "tier"].iter().filter_map(|k| item.get(*k).and_then(|v| v.as_str())).collect::<Vec<_>>().join(" ").to_ascii_lowercase();
                if q.is_empty() || blob.contains(&q) {
                    let mut copy = item.clone();
                    if let Some(obj) = copy.as_object_mut() {
                        obj.insert("section".into(), Value::String(key.into()));
                    }
                    rows.push(copy);
                }
            }
        }
    }
    rows.truncate(PICK_CAP);
    *picks().lock().unwrap_or_else(|e| e.into_inner()) = rows.clone();
    let mut lines = vec!["\u{1f4cb} **Sessions**".to_string()];
    if !q.is_empty() {
        lines.push(format!("_filter:_ `{}`", clip(needle.unwrap_or(""), 24)));
    }
    if rows.is_empty() {
        lines.push(String::new());
        lines.push("_No sessions yet. Use_ `/cheap` _to start._".into());
    }
    for (idx, item) in rows.iter().enumerate() {
        let n = idx + 1;
        let label = clip(&display_session_label(item.get("session").and_then(|v| v.as_str()).unwrap_or("")), LABEL_W);
        let tier = item.get("tier").and_then(|v| v.as_str()).unwrap_or("");
        let when = item.get("when").and_then(|v| v.as_str()).unwrap_or("");
        let extra = [tier, when].into_iter().filter(|s| !s.is_empty() && *s != "-" && *s != "—").collect::<Vec<_>>().join(" · ");
        let mut bit = format!("{n} **{label}**");
        if !extra.is_empty() {
            bit = format!("{bit} · {extra}");
        }
        lines.push(String::new());
        lines.push(bit);
        if let Some(query) = item.get("query").and_then(|v| v.as_str()).filter(|s| !s.is_empty()) {
            lines.push(query.to_string());
        }
    }
    lines.push(String::new());
    lines.push("Tap a number — or `/sessions label`".into());
    let mut keyboard = Vec::new();
    let mut row = Vec::new();
    for n in 1..=rows.len() {
        let mut btn = Map::new();
        btn.insert("text".into(), Value::String(n.to_string()));
        btn.insert("callback_data".into(), Value::String(format!("go:{n}")));
        row.push(btn);
        if row.len() >= BTN_ROW {
            keyboard.push(std::mem::take(&mut row));
        }
    }
    if !row.is_empty() {
        keyboard.push(row);
    }
    let mut nav = Map::new();
    nav.insert("text".into(), Value::String("\u{1f504} refresh".into()));
    nav.insert("callback_data".into(), Value::String("sessions:all".into()));
    keyboard.push(vec![nav]);
    (lines.join("\n").trim().to_string(), keyboard)
}

pub fn send_sessions_card(needle: Option<&str>) -> String {
    let (text, kb) = format_sessions_card(None, needle);
    let mut extra = Map::new();
    extra.insert("mode".into(), Value::String("system".into()));
    extra.insert("keyboard".into(), Value::Array(kb.into_iter().map(|row| Value::Array(row.into_iter().map(Value::Object).collect())).collect()));
    let _ = send_telegram_cmd(FLEET_SESSION_NAME, "-", &text, Some(&extra));
    "sessions".into()
}

pub fn handle_sessions_query(arg: &str) -> String {
    send_sessions_card(if arg.trim().is_empty() { None } else { Some(arg) })
}

pub fn handle_sessions_pick(index: i64) -> String {
    let rows = picks().lock().unwrap_or_else(|e| e.into_inner()).clone();
    if index < 1 || index as usize > rows.len() {
        return send_sessions_card(None);
    }
    let item = &rows[index as usize - 1];
    let session = item.get("session").and_then(|v| v.as_str()).unwrap_or("");
    let sha = item.get("sha").and_then(|v| v.as_str()).unwrap_or("-");
    let tid = item.get("thread_id").and_then(py_int).unwrap_or(0);
    let open = item.get("open").and_then(|v| v.as_bool()).unwrap_or(false);
    if open && tid > 0 {
        let _ = send_open_topic_banner(session, sha, &format!("\u{2197}\u{fe0f} `{}` is already open.", display_session_label(session)), tid);
        return "go-open".into();
    }
    if session.is_empty() {
        return "go".into();
    }
    notify::cancel_kill_autoclose(session);
    let now_ts = now_epoch();
    let prev = notify::get_topic_record(session).unwrap_or_default();
    let prev_tid = prev.get("thread_id").and_then(py_int).unwrap_or(0);
    let prev_state = prev.get("state").and_then(|v| v.as_str()).unwrap_or("");
    let is_purged = prev_state == "purged" || prev_tid <= 0;
    let reopened_live = if is_purged {
        false
    } else {
        notify::reopen_forum_topic(session, "\u{1f504}", "Reopened", None)
    };
    let tid_new = if reopened_live {
        prev_tid
    } else {
        let created = notify::get_or_create_forum_topic(session, "\u{1f504}", "Reopened").unwrap_or(0);
        let _ = notify::update_forum_topic_status(session, "\u{1f504}", "Reopened", None);
        created
    };
    let mut fields = Map::new();
    fields.insert("state".into(), Value::String("working".into()));
    fields.insert("manual_attach".into(), Value::Bool(true));
    fields.insert("closed_at".into(), Value::Null);
    fields.insert("last_active_at".into(), json_f64(now_ts));
    fields.insert("reopened_at".into(), json_f64(now_ts));
    if tid_new > 0 {
        fields.insert("thread_id".into(), Value::from(tid_new));
    }
    let _ = notify::upsert_topic_record(session, &fields);
    let rec = sessions_topic_meta(session, sha);
    let banner_tid = if tid_new > 0 { tid_new } else { rec.get("thread_id").and_then(py_int).unwrap_or(0) };
    let _ = send_open_topic_banner(
        session,
        sha,
        &format!("\u{25b6}\u{fe0f} Resumed `{}`", display_session_label(session)),
        banner_tid,
    );
    "go-reopen".into()
}

pub fn send_open_topic_banner(session: &str, sha: &str, title: &str, thread_id: i64) -> Option<i64> {
    let url = topic_deeplink(thread_id);
    let rendered = crate::cards::format_ephemeral_card_with_bar(title, 8.0, 8.0, 8);
    let mut extra = Map::new();
    extra.insert("mode".into(), Value::String("system".into()));
    extra.insert("ttl_s".into(), crate::jsonutil::json_f64(8.0));
    if !url.is_empty() {
        extra.insert("keyboard".into(), json!([[{"text": format!("↗️ open {}", display_session_label(session)), "url": url}]]));
    }
    let mid = send_telegram_cmd(FLEET_SESSION_NAME, sha, &rendered, Some(&extra));
    let id = notify::outcome_id(&mid)?;
    notify::register_ephemeral_bar(id, title, 8.0, extra.get("keyboard"), "countdown", None, "");
    Some(id)
}
