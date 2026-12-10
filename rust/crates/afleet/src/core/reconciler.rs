//! Forum topic lifecycle reconciliation and inbound ledger self-healing.

use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;

use regex::Regex;
use serde_json::{Map, Value};

use crate::jsonutil::{as_map, json_f64, now_epoch, py_falsy, py_int, py_str, py_str_or_empty};

use super::port::{current_port, ReconcilePort};
use super::FLEET_SESSION_NAME;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ReconcilerError {
    Contract(String),
    Ambiguous(String),
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ReconcileReport {
    pub adopted: Vec<String>,
    pub reopened: Vec<String>,
    pub closed: Vec<String>,
    pub purged: Vec<String>,
}

fn title_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^[^A-Za-z0-9_.-]+").expect("title strip"))
}

pub fn session_name_from_topic_title(title: &str) -> Option<String> {
    let mut t = title.trim().to_string();
    if t.is_empty() {
        return None;
    }
    t = title_re().replace(&t, "").trim().to_string();
    if let Some((head, _)) = t.split_once(" · ") {
        t = head.trim().to_string();
    } else if let Some((head, _)) = t.split_once('·') {
        t = head.trim().to_string();
    }
    if t.is_empty() || t.contains(' ') {
        return None;
    }
    Some(t)
}

fn as_i64_thread(v: &Value) -> Option<i64> {
    match v {
        Value::Number(n) if n.as_i64().is_some() || n.as_u64().is_some() => py_int(v).filter(|n| *n > 0),
        _ => None,
    }
}

pub fn reconcile_inbound_topic(message: &Value, chat_id: &Value) -> Option<String> {
    reconcile_inbound_topic_with(message, chat_id, current_port().as_ref())
}

pub fn reconcile_inbound_topic_with(
    message: &Value,
    chat_id: &Value,
    port: &dyn ReconcilePort,
) -> Option<String> {
    let message = message.as_object()?;
    let thread_id = message.get("message_thread_id").and_then(as_i64_thread)?;
    if let Some(existing) = port.resolve_session_by_topic(thread_id) {
        if !existing.is_empty() {
            return Some(existing);
        }
    }
    let ftc = message.get("forum_topic_created").filter(|v| v.is_object());
    let fte = message.get("forum_topic_edited").filter(|v| v.is_object());
    let rtm = message.get("reply_to_message").and_then(|v| v.as_object());
    let r_ftc = rtm.and_then(|m| m.get("forum_topic_created")).filter(|v| v.is_object());
    let mut title = String::new();
    if let Some(name) = ftc.and_then(|v| v.get("name")).filter(|v| !py_falsy(v)) {
        title = py_str(name);
    } else if let Some(name) = fte.and_then(|v| v.get("name")).filter(|v| !py_falsy(v)) {
        title = py_str(name);
    } else if let Some(name) = r_ftc.and_then(|v| v.get("name")).filter(|v| !py_falsy(v)) {
        title = py_str(name);
    }
    let mut sess = if title.is_empty() {
        None
    } else {
        session_name_from_topic_title(&title)
    };
    if sess.is_none() && thread_id > 1 {
        let reg = port.load_topics_registry();
        if let Some(topics) = reg.get("topics").and_then(|v| v.as_object()) {
            for (rname, rrec) in topics {
                let Some(obj) = rrec.as_object() else { continue };
                let tid = obj.get("thread_id").and_then(py_int).unwrap_or(0);
                if tid == thread_id {
                    let from_rec = py_str_or_empty(obj.get("session"));
                    sess = Some(if from_rec.is_empty() { rname.clone() } else { from_rec });
                    if title.is_empty() {
                        title = py_str_or_empty(obj.get("title"));
                    }
                    break;
                }
            }
        }
    }
    let sess = sess?;
    port.append_topic_ledger("created", &py_str(chat_id), thread_id, &sess, &title);
    let revived = if ftc.is_some() || fte.is_some() { "working" } else { "closed" };
    let mut fields = Map::new();
    fields.insert("thread_id".into(), Value::from(thread_id));
    fields.insert("state".into(), Value::String(revived.into()));
    fields.insert("title".into(), Value::String(title));
    port.upsert_topic_record(&sess, &fields);
    Some(sess)
}

pub fn reconcile_forum_topics(
    now: Option<f64>,
    state: Option<&mut Map<String, Value>>,
    max_purges: i64,
) -> ReconcileReport {
    let port = current_port();
    reconcile_forum_topics_with(now, state, max_purges, port.as_ref())
}

pub fn reconcile_forum_topics_with(
    now: Option<f64>,
    mut state: Option<&mut Map<String, Value>>,
    max_purges: i64,
    port: &dyn ReconcilePort,
) -> ReconcileReport {
    let ts = now.unwrap_or_else(now_epoch);
    let mut result = ReconcileReport::default();
    for name in port.purge_deep_level_topics() {
        result.purged.push(name);
    }
    let sessions = port.get_running_sessions();
    let mut running_names: HashSet<String> = HashSet::new();
    let mut live_by_name: HashMap<String, Value> = HashMap::new();
    for entry in sessions {
        let Some(obj) = entry.as_object() else { continue };
        let mut session = py_str_or_empty(obj.get("session"));
        if session.is_empty() {
            session = py_str_or_empty(obj.get("name"));
        }
        if session.is_empty() || session == FLEET_SESSION_NAME {
            continue;
        }
        running_names.insert(session.clone());
        live_by_name.insert(session, entry);
    }
    for (session, entry) in &live_by_name {
        if !port.telegram_transmit_allowed(session) {
            continue;
        }
        let entry_obj = entry.as_object();
        let resumed_from = entry_obj
            .map(|m| py_str_or_empty(m.get("resumed_from")).trim().to_string())
            .unwrap_or_default();
        let mut has_file = port.topic_file_exists(session);
        if !resumed_from.is_empty() && !has_file {
            if let Some(tid) = port.bind_resumed_topic(session, &resumed_from) {
                if tid > 0 {
                    result.adopted.push(session.clone());
                    has_file = true;
                }
            }
        }
        let rec_v = port.get_topic_record(session);
        let rec = rec_v.as_ref().and_then(|v| v.as_object());
        let prev_state = rec.map(|m| py_str_or_empty(m.get("state"))).unwrap_or_default();
        let rec_active = rec.is_some() && prev_state != "purged";
        let tid_dedicated = port.dedicated_topic_id(session);
        let has_topic = has_file || tid_dedicated.is_some() || rec_active;
        if !has_topic {
            continue;
        }
        let tel = port.get_telemetry(session);
        let tel_obj = tel.as_object();
        let sha = first_nonempty(&[
            tel_obj.and_then(|m| m.get("sha")),
            entry_obj.and_then(|m| m.get("sha")),
            rec.and_then(|m| m.get("sha")),
        ]);
        let full_id = first_nonempty(&[
            tel_obj.and_then(|m| m.get("full_id")),
            entry_obj.and_then(|m| m.get("full_id")),
            rec.and_then(|m| m.get("full_id")),
        ]);
        let mut fields = Map::new();
        fields.insert("last_active_at".into(), json_f64(ts));
        fields.insert("exit_code".into(), Value::Null);
        if !sha.is_empty() {
            fields.insert("sha".into(), Value::String(sha));
        }
        if !full_id.is_empty() {
            fields.insert("full_id".into(), Value::String(full_id));
        }
        if let Some(tid) = tid_dedicated {
            fields.insert("thread_id".into(), Value::from(tid));
        }
        if prev_state == "closed" {
            fields.insert("state".into(), Value::String("working".into()));
            fields.insert("closed_at".into(), Value::Null);
            result.reopened.push(session.clone());
        } else if !matches!(prev_state.as_str(), "working" | "ready" | "error") {
            fields.insert("state".into(), Value::String("working".into()));
        }
        port.upsert_topic_record(session, &fields);
    }
    let mut live_tids: HashSet<i64> = HashSet::new();
    for name in &running_names {
        if let Some(rec) = port.get_topic_record(name) {
            if let Some(tid) = rec.get("thread_id").and_then(py_int) {
                if tid != 0 {
                    live_tids.insert(tid);
                }
            }
        }
        if let Some(tid) = port.dedicated_topic_id(name) {
            live_tids.insert(tid);
        }
    }
    live_tids.remove(&0);
    let reg = port.load_topics_registry();
    let reg_topics = reg.get("topics").and_then(|v| v.as_object()).cloned().unwrap_or_default();
    let mut candidates: HashSet<String> = HashSet::new();
    if port.meta_dir_is_dir() {
        for (cname, _) in port.topic_files() {
            let crec = reg_topics.get(&cname);
            if let Some(obj) = crec.and_then(|v| v.as_object()) {
                let st = py_str_or_empty(obj.get("state"));
                if matches!(st.as_str(), "closed" | "purged" | "killed" | "letting_go") {
                    continue;
                }
            }
            candidates.insert(cname);
        }
    }
    for (name, rec) in &reg_topics {
        if let Some(obj) = rec.as_object() {
            let st = py_str_or_empty(obj.get("state"));
            if matches!(st.as_str(), "working" | "ready") {
                let sess = py_str_or_empty(obj.get("session"));
                candidates.insert(if sess.is_empty() { name.clone() } else { sess });
            }
        }
    }
    let active_tmux: HashSet<String> = port.list_active_tmux_sessions().into_iter().collect();
    let mut sorted: Vec<String> = candidates.into_iter().collect();
    sorted.sort();
    for session in sorted {
        if session == FLEET_SESSION_NAME || running_names.contains(&session) || active_tmux.contains(&session) {
            continue;
        }
        let raw_rec = port.get_topic_record(&session).unwrap_or(Value::Null);
        let rec_v = port.clamp_stale_topic_timestamps(&session, raw_rec);
        let rec = as_map(rec_v);
        let mut alias_tid = rec.get("thread_id").and_then(py_int).unwrap_or(0);
        if alias_tid == 0 {
            alias_tid = port.dedicated_topic_id(&session).unwrap_or(0);
        }
        if alias_tid != 0 && live_tids.contains(&alias_tid) {
            continue;
        }
        let code = port.read_exit_code(&session);
        if code.is_none() {
            let mut created_ref = rec
                .get("created_at")
                .or_else(|| rec.get("last_active_at"))
                .and_then(py_int_f64)
                .unwrap_or(0.0);
            let tpath = port.topic_path(&session);
            if created_ref <= 0.0 && tpath.is_file() {
                created_ref = crate::state::file_mtime(&tpath);
            }
            if created_ref > 0.0 && (ts - created_ref) < 30.0 {
                continue;
            }
        }
        port.notify_session_finished(&session, code);
        let rec_v = port.get_topic_record(&session).unwrap_or(Value::Null);
        let rec = as_map(rec_v);
        let activity = port.session_last_activity_ts(&session, true);
        let closed_at_raw = rec.get("closed_at").cloned().unwrap_or(Value::Null);
        let closed_f = py_int_f64(&closed_at_raw).unwrap_or(0.0);
        let closed_at = if activity > 0.0 && (closed_f <= 0.0 || closed_f > activity + 60.0) {
            json_f64(activity)
        } else if py_falsy(&closed_at_raw) {
            json_f64(ts)
        } else {
            closed_at_raw
        };
        let last_active = if activity > 0.0 {
            json_f64(activity)
        } else if let Some(v) = rec.get("last_active_at") {
            if py_falsy(v) { json_f64(ts) } else { v.clone() }
        } else {
            json_f64(ts)
        };
        let mut fields = Map::new();
        fields.insert("state".into(), Value::String("closed".into()));
        fields.insert("closed_at".into(), closed_at);
        fields.insert("last_active_at".into(), last_active);
        fields.insert("exit_code".into(), code.map(Value::from).unwrap_or(Value::Null));
        port.upsert_topic_record(&session, &fields);
        result.closed.push(session);
    }
    let ttl = port.topic_ttl_seconds();
    if ttl > 0.0 {
        let mut purged_this_tick = 0i64;
        let topics = port
            .load_topics_registry()
            .get("topics")
            .and_then(|v| v.as_object())
            .cloned()
            .unwrap_or_default();
        for (session, rec0) in topics {
            if max_purges > 0 && purged_this_tick >= max_purges {
                break;
            }
            let Some(rec_obj) = rec0.as_object() else { continue };
            if rec_obj.get("keep").is_some_and(|v| !py_falsy(v)) || rec_obj.get("state").and_then(|v| v.as_str()) == Some("purged") {
                continue;
            }
            if session == FLEET_SESSION_NAME || running_names.contains(&session) {
                continue;
            }
            let mut state_name = py_str_or_empty(rec_obj.get("state"));
            if !matches!(state_name.as_str(), "closed" | "working" | "ready") {
                continue;
            }
            let mut rec = rec0;
            if state_name != "closed" {
                rec = port.clamp_stale_topic_timestamps(&session, rec);
                state_name = rec.as_object().map(|m| py_str_or_empty(m.get("state"))).unwrap_or(state_name);
            }
            let tid = rec.as_object().and_then(|m| m.get("thread_id")).and_then(py_int).unwrap_or(0);
            if tid != 0 && live_tids.contains(&tid) && !matches!(state_name.as_str(), "working" | "ready") {
                continue;
            }
            let include_transcript = state_name != "closed";
            let activity = port.session_last_activity_ts(&session, include_transcript);
            let closed_ref = rec
                .as_object()
                .and_then(|m| m.get("closed_at").or_else(|| m.get("last_active_at")).or_else(|| m.get("created_at")))
                .and_then(py_int_f64)
                .unwrap_or(0.0);
            let mut refs = Vec::new();
            if activity > 0.0 { refs.push(activity); }
            if closed_ref > 0.0 { refs.push(closed_ref); }
            let mut ref_ts = refs.into_iter().reduce(f64::min).unwrap_or(0.0);
            let reopened_at = rec
                .as_object()
                .and_then(|m| m.get("reopened_at"))
                .and_then(py_int_f64)
                .unwrap_or(0.0);
            if reopened_at > ref_ts {
                ref_ts = reopened_at;
            }
            if !(ref_ts > 0.0 && (ts - ref_ts) >= ttl) {
                continue;
            }
            if tid <= 0 && !port.topic_file_exists(&session) {
                let mut fields = Map::new();
                fields.insert("state".into(), Value::String("purged".into()));
                fields.insert("kill_close_at".into(), Value::Null);
                fields.insert("close_kind".into(), Value::Null);
                port.upsert_topic_record(&session, &fields);
                result.purged.push(session);
                purged_this_tick += 1;
                continue;
            }
            let deleted = port.delete_forum_topic(&session);
            let sha = rec.as_object().map(|m| py_str_or_empty(m.get("sha"))).unwrap_or_default();
            result.purged.push(session.clone());
            purged_this_tick += 1;
            if deleted {
                port.notify_topic_purged(&session, &sha, ts - ref_ts);
            }
        }
    }
    if let Some(state) = state.as_mut() {
        let stale: Vec<String> = state
            .keys()
            .filter(|k| !running_names.contains(*k))
            .cloned()
            .collect();
        for key in stale {
            state.remove(&key);
        }
    }
    result
}

fn first_nonempty(vals: &[Option<&Value>]) -> String {
    for val in vals.iter().flatten() {
        let s = py_str_or_empty(Some(val));
        if !s.is_empty() {
            return s;
        }
    }
    String::new()
}

fn py_int_f64(v: &Value) -> Option<f64> {
    crate::jsonutil::py_float(v)
}
