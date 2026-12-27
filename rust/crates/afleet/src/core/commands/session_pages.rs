//! `/sessions` catalog: live main/sub split, history pages, and a short TTL cache.

use std::collections::HashSet;
use std::sync::{Mutex, OnceLock};
use std::time::Instant;

use asessions::history::{get_all_history_records, HistoryRecord};
use atools_core::labels::label_depth_level;
use serde_json::{json, Map, Value};

use crate::cards::strip_wrapping_quotes;
use crate::core::proc::get_running_sessions;
use crate::core::FLEET_SESSION_NAME;
use crate::jsonutil::py_str;
use crate::notify::display_session_label;

use super::sessions::{sessions_topic_meta, store_session_picks};

const HISTORY_PAGE: usize = 10;
const BTN_ROW: usize = 5;
const LABEL_W: usize = 22;
const QUERY_W: usize = 42;
const CATALOG_TTL_S: f64 = 8.0;

struct CatalogCache {
    at: f64,
    sig: String,
    data: Map<String, Value>,
}

struct ViewState {
    view: String,
    page: i64,
    refresh: bool,
}

fn mono() -> f64 {
    static START: OnceLock<Instant> = OnceLock::new();
    START.get_or_init(Instant::now).elapsed().as_secs_f64()
}

fn cache() -> &'static Mutex<Option<CatalogCache>> {
    static CACHE: Mutex<Option<CatalogCache>> = Mutex::new(None);
    &CACHE
}

fn view_state() -> &'static Mutex<ViewState> {
    static VIEW: Mutex<ViewState> = Mutex::new(ViewState { view: String::new(), page: 0, refresh: false });
    &VIEW
}

pub fn invalidate_sessions_cache() {
    *cache().lock().unwrap_or_else(|e| e.into_inner()) = None;
}

pub fn set_sessions_view(view: &str, page: i64, refresh: bool) {
    let mut state = view_state().lock().unwrap_or_else(|e| e.into_inner());
    state.view = view.to_string();
    state.page = page.max(0);
    state.refresh = refresh;
    if refresh {
        *cache().lock().unwrap_or_else(|e| e.into_inner()) = None;
    }
}

pub fn current_sessions_page() -> i64 {
    view_state().lock().unwrap_or_else(|e| e.into_inner()).page
}

pub fn bump_sessions_page(delta: i64) {
    let mut state = view_state().lock().unwrap_or_else(|e| e.into_inner());
    state.view = "inactive".into();
    state.page = (state.page + delta).max(0);
    state.refresh = false;
}

fn cache_sig() -> String {
    format!(
        "{}|{}|{}|{}",
        std::env::var("ATOOLS_SESSIONS_ROOT").unwrap_or_default(),
        std::env::var("ATOOLS_SESSION_DIR").unwrap_or_default(),
        std::env::var("ATOOLS_CURSOR_HOME").unwrap_or_default(),
        std::env::var("GOOSE_SESSIONS_DB").unwrap_or_default()
    )
}

fn clip(text: &str, width: usize) -> String {
    let raw = text.split_whitespace().collect::<Vec<_>>().join(" ");
    if raw.chars().count() <= width {
        return raw;
    }
    format!("{}…", raw.chars().take(width.saturating_sub(1)).collect::<String>().trim_end())
}

fn live_row(entry: &Map<String, Value>, section: &str) -> Value {
    let name = entry.get("session").or_else(|| entry.get("name")).map(py_str).unwrap_or_default();
    let sha = entry.get("sha").or_else(|| entry.get("chat_id")).map(py_str).unwrap_or_default();
    let meta = sessions_topic_meta(&name, &sha);
    let query = entry.get("followup").or_else(|| entry.get("prompt")).map(py_str).unwrap_or_default();
    json!({
        "session": name,
        "sha": meta.get("sha").cloned().unwrap_or(Value::String("-".into())),
        "query": clip(&strip_wrapping_quotes(&query), QUERY_W),
        "tier": entry.get("tier").map(py_str).unwrap_or_else(|| "-".into()),
        "role": entry.get("role").map(py_str).unwrap_or_default(),
        "when": entry.get("elapsed").map(py_str).unwrap_or_default(),
        "thread_id": meta.get("thread_id").cloned().unwrap_or(Value::from(0)),
        "open": meta.get("open").cloned().unwrap_or(Value::Bool(false)),
        "section": section,
        "live": true,
    })
}

fn history_row(rec: &HistoryRecord) -> Value {
    let name = if !rec.label.trim().is_empty() { rec.label.trim() } else { rec.name.trim() };
    let name = if name.is_empty() { rec.full_id.as_str() } else { name };
    let meta = sessions_topic_meta(name, &rec.uuid);
    json!({
        "session": name,
        "sha": meta.get("sha").cloned().unwrap_or(Value::String(if rec.uuid.is_empty() { "-".into() } else { rec.uuid.clone() })),
        "query": clip(&strip_wrapping_quotes(&rec.query), QUERY_W),
        "tier": if rec.tier.is_empty() { "—".to_string() } else { rec.tier.clone() },
        "role": rec.role.clone(),
        "when": if rec.elapsed.is_empty() { rec.finished.clone() } else { rec.elapsed.clone() },
        "thread_id": meta.get("thread_id").cloned().unwrap_or(Value::from(0)),
        "open": meta.get("open").cloned().unwrap_or(Value::Bool(false)),
        "section": "history",
        "live": false,
        "full_id": rec.full_id,
        "engine": rec.engine,
    })
}

fn is_sub_label(name: &str) -> bool {
    label_depth_level(name).is_some_and(|level| level >= 2)
}

fn is_sub_session(name: &str, role: &str, execution_class: &str) -> bool {
    is_sub_label(name)
        || role.trim().eq_ignore_ascii_case("subworker")
        || execution_class.trim().eq_ignore_ascii_case("L2")
}

fn role_suffix(item: &Value) -> String {
    let role = item.get("role").and_then(|v| v.as_str()).unwrap_or("").trim();
    if role.is_empty() {
        String::new()
    } else {
        format!(" · role:{role}")
    }
}

pub fn build_sessions_catalog(refresh: bool) -> Map<String, Value> {
    let sig = cache_sig();
    if !refresh {
        if let Some(hit) = cache().lock().unwrap_or_else(|e| e.into_inner()).as_ref() {
            if hit.sig == sig && mono() - hit.at < CATALOG_TTL_S {
                return hit.data.clone();
            }
        }
    }
    let mut main = Vec::new();
    let mut sub = Vec::new();
    let mut active_keys = HashSet::new();
    for entry in get_running_sessions() {
        let Some(entry) = entry.as_object() else { continue };
        let name = entry.get("session").or_else(|| entry.get("name")).map(py_str).unwrap_or_default();
        if name.is_empty() || name == FLEET_SESSION_NAME {
            continue;
        }
        active_keys.insert(name.to_ascii_lowercase());
        let sha = entry.get("sha").or_else(|| entry.get("chat_id")).map(py_str).unwrap_or_default();
        if !sha.is_empty() && sha != "-" {
            active_keys.insert(sha.chars().take(8).collect::<String>().to_ascii_lowercase());
        }
        let role = entry.get("role").map(py_str).unwrap_or_default();
        let exec = entry.get("execution_class").map(py_str).unwrap_or_default();
        if is_sub_session(&name, &role, &exec) {
            sub.push(live_row(entry, "sub"));
        } else {
            main.push(live_row(entry, "main"));
        }
    }
    let mut history = Vec::new();
    let mut seen = HashSet::new();
    if let Ok(records) = get_all_history_records(None, false) {
        for rec in records {
            let label = rec.label.trim().to_ascii_lowercase();
            let uid8 = rec.full_id.chars().take(8).collect::<String>().to_ascii_lowercase();
            if (!label.is_empty() && active_keys.contains(&label)) || (!uid8.is_empty() && active_keys.contains(&uid8)) {
                continue;
            }
            let dedup = if !rec.canonical_id.is_empty() { rec.canonical_id.to_ascii_lowercase() } else { rec.full_id.to_ascii_lowercase() };
            if dedup.is_empty() || !seen.insert(dedup) {
                continue;
            }
            let name = if rec.label.trim().is_empty() { rec.name.trim() } else { rec.label.trim() };
            if name.is_empty() || name == "—" || name == "-" || name == "N/A" {
                continue;
            }
            history.push(history_row(&rec));
        }
    }
    let mut catalog = Map::new();
    catalog.insert("main".into(), Value::Array(main));
    catalog.insert("sub".into(), Value::Array(sub));
    catalog.insert("history".into(), Value::Array(history));
    *cache().lock().unwrap_or_else(|e| e.into_inner()) = Some(CatalogCache { at: mono(), sig, data: catalog.clone() });
    catalog
}

fn button(text: &str, data: &str) -> Map<String, Value> {
    let mut btn = Map::new();
    btn.insert("text".into(), Value::String(text.into()));
    btn.insert("callback_data".into(), Value::String(data.into()));
    btn
}

fn number_rows(n: usize) -> Vec<Vec<Map<String, Value>>> {
    let mut keyboard = Vec::new();
    let mut row = Vec::new();
    for idx in 1..=n {
        row.push(button(&idx.to_string(), &format!("go:{idx}")));
        if row.len() >= BTN_ROW {
            keyboard.push(std::mem::take(&mut row));
        }
    }
    if !row.is_empty() {
        keyboard.push(row);
    }
    keyboard
}

pub fn format_live_sessions_card(needle: Option<&str>) -> (String, Vec<Vec<Map<String, Value>>>) {
    let refresh = {
        let mut state = view_state().lock().unwrap_or_else(|e| e.into_inner());
        let refresh = state.refresh;
        state.refresh = false;
        refresh
    };
    let catalog = build_sessions_catalog(refresh);
    let view = view_state().lock().unwrap_or_else(|e| e.into_inner()).view.clone();
    let inactive = view == "inactive";
    let q = needle.unwrap_or("").trim().to_ascii_lowercase();
    let keep = |item: &Value| {
        if q.is_empty() {
            return true;
        }
        let blob = ["session", "sha", "query", "tier"]
            .iter()
            .filter_map(|k| item.get(*k).and_then(|v| v.as_str()))
            .collect::<Vec<_>>()
            .join(" ")
            .to_ascii_lowercase();
        blob.contains(&q)
    };
    if !inactive {
        let mut rows = Vec::new();
        for key in ["main", "sub"] {
            if let Some(items) = catalog.get(key).and_then(|v| v.as_array()) {
                rows.extend(items.iter().filter(|item| keep(item)).cloned());
            }
        }
        store_session_picks(rows.clone());
        let hist_n = catalog.get("history").and_then(|v| v.as_array()).map(|a| a.len()).unwrap_or(0);
        let mut lines = vec!["🟢 **Active sessions** ·".to_string(), "main work currently being done or waiting for follow-up".into()];
        if catalog.get("sub").and_then(|v| v.as_array()).is_some_and(|a| a.iter().any(keep)) {
            lines.push("🧩 **Subsessions** ·".into());
        }
        if rows.is_empty() {
            lines.push("_No sessions yet. Use_ `/cheap` _to start._".into());
        }
        for (idx, item) in rows.iter().enumerate() {
            let label = clip(&display_session_label(item.get("session").and_then(|v| v.as_str()).unwrap_or("")), LABEL_W);
            lines.push(format!("{} **{label}**{}", idx + 1, role_suffix(item)));
        }
        let mut keyboard = number_rows(rows.len());
        let mut nav = Vec::new();
        if hist_n > 0 {
            nav.push(button("📜 Inactive", "sessions:inactive"));
        }
        nav.push(button("🔄 refresh", "sessions:all"));
        keyboard.push(nav);
        return (lines.join("\n"), keyboard);
    }
    let history: Vec<Value> = catalog
        .get("history")
        .and_then(|v| v.as_array())
        .map(|items| items.iter().filter(|item| keep(item)).cloned().collect())
        .unwrap_or_default();
    let total = history.len();
    let mut page = view_state().lock().unwrap_or_else(|e| e.into_inner()).page.max(0) as usize;
    let pages = total.div_ceil(HISTORY_PAGE).max(1);
    if page >= pages {
        page = pages - 1;
        view_state().lock().unwrap_or_else(|e| e.into_inner()).page = page as i64;
    }
    let start = page * HISTORY_PAGE;
    let slice = if start < total { &history[start..(start + HISTORY_PAGE).min(total)] } else { &[] };
    store_session_picks(slice.to_vec());
    let from = if slice.is_empty() { 0 } else { start + 1 };
    let to = start + slice.len();
    let mut lines = vec!["📜 **Inactive sessions** ·".to_string()];
    if total == 0 {
        lines.push("_No history yet. Use_ `/cheap` _to start._".into());
    } else {
        lines.push(format!("showing {from}-{to} of {total} history records. Tap a number — or `/sessions label`"));
    }
    for (idx, item) in slice.iter().enumerate() {
        let label = clip(&display_session_label(item.get("session").and_then(|v| v.as_str()).unwrap_or("")), LABEL_W);
        lines.push(format!("{} **{label}**{}", idx + 1, role_suffix(item)));
    }
    let mut keyboard = number_rows(slice.len());
    let mut nav = vec![button("🟢 Active", "sessions:active")];
    if page > 0 {
        nav.push(button("◀️ prev", "sessions:prev"));
    }
    nav.push(button("🔄 refresh", "sessions:refresh:inactive"));
    if to < total {
        nav.push(button("next ➡️", "sessions:next"));
    }
    keyboard.push(nav);
    (lines.join("\n"), keyboard)
}
