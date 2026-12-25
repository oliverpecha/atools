//! Goose SQLite session listing and arouter label matching.

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use atools_core::duration::format_compact_duration;
use regex::Regex;
use rusqlite::types::Value as SqlValue;
use rusqlite::Connection;
use serde_json::{Map, Value};

use super::text::format_pretty_utc;
use crate::storage::primitives::parse_utc_to_epoch;
use crate::storage::transcripts::{open_sqlite_readonly, sql_value_to_json};

#[derive(Clone, Debug, Default)]
pub struct DialoguePair {
    pub role: String,
    pub text: String,
}

#[derive(Clone, Debug, Default)]
pub struct GooseSession {
    pub id: String,
    pub vpath: String,
    pub name: String,
    pub cwd: String,
    pub created_ms: Option<i64>,
    pub updated_ms: Option<i64>,
    pub created_utc: String,
    pub updated_utc: String,
    pub duration: String,
    pub model: String,
    pub provider: String,
    pub first_query: String,
    pub user_turns: i64,
    pub agent_turns: i64,
    pub last_role: String,
    pub last_msg: Option<String>,
    pub last_user_msg: Option<String>,
    pub is_error: bool,
    pub turn_bubbles: Vec<String>,
    pub turn_thoughts: Vec<String>,
    pub prev_turn_thoughts: Vec<String>,
    pub recent_tools: Vec<String>,
    pub batch_tool_calls: i64,
    pub total_tool_calls: i64,
    pub dialogue_pairs: Vec<DialoguePair>,
    pub input_tokens: i64,
    pub output_tokens: i64,
    pub cache_read_tokens: i64,
    pub total_tokens: i64,
    pub cost: f64,
    pub db_path: Option<String>,
}

#[derive(Clone, Debug)]
pub(crate) struct RawSession {
    pub(crate) map: Map<String, Value>,
}

#[derive(Clone, Debug)]
pub(crate) struct RawMsg {
    pub(crate) _session_id: String,
    pub(crate) role: String,
    pub(crate) content_json: String,
    pub(crate) metadata_json: String,
}

pub(crate) fn pod_label_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"-L([2-9]|[1-9][0-9]+)$").expect("valid pod label regex"))
}

pub fn goose_db_path() -> PathBuf {
    if let Ok(custom) = std::env::var("GOOSE_SESSIONS_DB") {
        if !custom.trim().is_empty() {
            return PathBuf::from(custom);
        }
    }
    if let Ok(dir) = std::env::var("ATOOLS_SESSION_DIR") {
        if dir.contains("/tmp/") {
            return PathBuf::from(dir).join("goose_sessions.db");
        }
    }
    if let Ok(xdg) = std::env::var("XDG_DATA_HOME").map(|v| v.trim().to_string()) {
        if !xdg.is_empty() {
            return PathBuf::from(xdg).join("goose/sessions/sessions.db");
        }
    }
    let home = std::env::var("HOME").unwrap_or_else(|_| "/root".to_string());
    PathBuf::from(home).join(".local/share/goose/sessions/sessions.db")
}

pub fn parse_sqlite_utc_ms(ts: &str) -> Option<i64> {
    let s = ts.trim();
    if s.is_empty() {
        return None;
    }
    if let Ok(n) = s.parse::<f64>() {
        if !n.is_finite() {
            return None;
        }
        return if n.abs() < 1e11 {
            Some((n * 1000.0) as i64)
        } else {
            Some(n as i64)
        };
    }
    let secs = parse_utc_to_epoch(Some(&Value::String(s.to_string())))?;
    Some((secs * 1000.0).round() as i64)
}

fn sql_at(row: &rusqlite::Row<'_>, idx: usize) -> SqlValue {
    row.get::<_, SqlValue>(idx).unwrap_or(SqlValue::Null)
}

pub(crate) fn query_maps(conn: &Connection, sql: &str, params: &[&dyn rusqlite::ToSql]) -> Vec<Map<String, Value>> {
    let mut stmt = match conn.prepare(sql) {
        Ok(s) => s,
        Err(_) => return Vec::new(),
    };
    let names: Vec<String> = stmt.column_names().iter().map(|s| (*s).to_string()).collect();
    let mut rows = match stmt.query(params) {
        Ok(r) => r,
        Err(_) => return Vec::new(),
    };
    let mut out = Vec::new();
    loop {
        let row = match rows.next() {
            Ok(Some(r)) => r,
            _ => break,
        };
        let mut map = Map::new();
        for (i, name) in names.iter().enumerate() {
            map.insert(name.clone(), sql_value_to_json(sql_at(row, i)));
        }
        out.push(map);
    }
    out
}

pub(crate) fn map_str(map: &Map<String, Value>, key: &str) -> String {
    match map.get(key) {
        Some(Value::String(s)) => s.clone(),
        Some(Value::Number(n)) => n.to_string(),
        Some(Value::Bool(b)) => b.to_string(),
        _ => String::new(),
    }
}

fn map_i64_chain(map: &Map<String, Value>, keys: &[&str]) -> i64 {
    for key in keys {
        match map.get(*key) {
            Some(Value::Number(n)) => {
                let v = n.as_i64().unwrap_or_else(|| n.as_f64().unwrap_or(0.0) as i64);
                if v != 0 {
                    return v;
                }
            }
            Some(Value::String(s)) => {
                if let Ok(v) = s.parse::<i64>() {
                    if v != 0 {
                        return v;
                    }
                }
            }
            _ => {}
        }
    }
    0
}

fn map_f64_chain(map: &Map<String, Value>, keys: &[&str]) -> f64 {
    for key in keys {
        match map.get(*key) {
            Some(Value::Number(n)) => {
                let v = n.as_f64().unwrap_or(0.0);
                if v != 0.0 {
                    return v;
                }
            }
            Some(Value::String(s)) => {
                if let Ok(v) = s.parse::<f64>() {
                    if v != 0.0 {
                        return v;
                    }
                }
            }
            _ => {}
        }
    }
    0.0
}

fn json_truthy(v: Option<&Value>) -> bool {
    match v {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64().unwrap_or(0.0) != 0.0,
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
    }
}

fn skip_meta(meta_json: &str) -> bool {
    if meta_json.trim().is_empty() {
        return false;
    }
    let Ok(meta) = serde_json::from_str::<Value>(meta_json) else {
        return false;
    };
    json_truthy(meta.get("turnContext")) || meta.get("userVisible") == Some(&Value::Bool(false))
}

fn texts_from_blocks(content_json: &str) -> (Vec<String>, Vec<String>, bool, bool, Vec<String>, i64) {
    let mut texts = Vec::new();
    let mut thoughts = Vec::new();
    let mut tools = Vec::new();
    let mut row_has_error = false;
    let mut row_has_text = false;
    let mut tool_calls = 0_i64;
    let Ok(Value::Array(blocks)) = serde_json::from_str::<Value>(content_json) else {
        return (texts, thoughts, row_has_error, row_has_text, tools, tool_calls);
    };
    for b in blocks {
        let Some(obj) = b.as_object() else {
            continue;
        };
        let btype = obj.get("type").and_then(|v| v.as_str()).unwrap_or("");
        if btype == "text" {
            if let Some(t) = obj.get("text").and_then(|v| v.as_str()) {
                let t = t.trim();
                if !t.is_empty() {
                    texts.push(t.to_string());
                    row_has_text = true;
                }
            }
        } else if matches!(btype, "thinking" | "reasoning" | "thought") {
            let raw = obj
                .get("thinking")
                .or_else(|| obj.get("text"))
                .or_else(|| obj.get("content"))
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim();
            if !raw.is_empty() {
                thoughts.push(raw.to_string());
            }
        } else if btype == "error" {
            let err = obj
                .get("message")
                .or_else(|| obj.get("text"))
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim();
            if !err.is_empty() {
                texts.push(format!("⚠️ **Engine / API Error**\n\n{err}"));
                row_has_error = true;
            }
        } else if matches!(btype, "toolRequest" | "tool_use" | "tool_call") {
            tool_calls += 1;
            tools.push(tool_summary(obj));
        }
    }
    (texts, thoughts, row_has_error, row_has_text, tools, tool_calls)
}

fn tool_summary(block: &Map<String, Value>) -> String {
    let mut tc = block.get("toolCall").cloned().unwrap_or_else(|| Value::Object(block.clone()));
    if let Some(obj) = tc.as_object() {
        if let Some(v) = obj.get("value") {
            tc = v.clone();
        }
    }
    let Some(tc) = tc.as_object() else {
        return "tool".to_string();
    };
    let t_name = tc.get("name").and_then(|v| v.as_str()).unwrap_or("tool");
    let args = tc.get("arguments").or_else(|| tc.get("input"));
    if let Some(args) = args.and_then(|v| v.as_object()) {
        if let Some(cmd) = args.get("command").and_then(|v| v.as_str()) {
            let first = cmd.trim().lines().next().unwrap_or("");
            let clipped: String = first.chars().take(72).collect();
            if clipped.is_empty() {
                return "shell".to_string();
            }
            return format!("shell: {clipped}");
        }
        if let Some(path) = args.get("path").and_then(|v| v.as_str()) {
            return format!("{t_name}: {path}");
        }
    }
    t_name.to_string()
}

pub(crate) fn build_session(raw: &RawSession, msgs: &[RawMsg], light: bool, first_override: &str) -> GooseSession {
    let id = map_str(&raw.map, "id");
    let c_ms = parse_sqlite_utc_ms(&map_str(&raw.map, "created_at"));
    let u_ms = parse_sqlite_utc_ms(&map_str(&raw.map, "updated_at")).or(c_ms);
    let mut model_name = "gemini-3.8-flash".to_string();
    let mc = map_str(&raw.map, "model_config_json");
    if !mc.is_empty() {
        if let Ok(v) = serde_json::from_str::<Value>(&mc) {
            if let Some(name) = v.get("model_name").and_then(|x| x.as_str()) {
                if !name.is_empty() {
                    model_name = name.to_string();
                }
            }
        }
    }
    let mut first_query = String::new();
    let mut user_turns = 0_i64;
    let mut agent_turns = 0_i64;
    let mut last_role = String::new();
    let mut last_msg: Option<String> = None;
    let mut last_user_msg: Option<String> = None;
    let mut last_turn_is_error = false;
    let mut turn_bubbles: Vec<String> = Vec::new();
    let mut turn_thoughts: Vec<String> = Vec::new();
    let mut prev_turn_thoughts: Vec<String> = Vec::new();
    let mut recent_tools: Vec<String> = Vec::new();
    let mut batch_tool_calls = 0_i64;
    let mut total_tool_calls = 0_i64;
    let mut dialogue_pairs = Vec::new();

    if !light {
        for mr in msgs {
            if skip_meta(&mr.metadata_json) {
                continue;
            }
            let role = mr.role.to_lowercase();
            let (texts, row_thoughts, row_has_error, row_has_text, tools, calls) = texts_from_blocks(&mr.content_json);
            total_tool_calls += calls;
            batch_tool_calls += calls;
            if role == "assistant" || role == "agent" || role == "model" {
                turn_thoughts.extend(row_thoughts);
            }
            recent_tools.extend(tools);
            let body = texts.join("\n").trim().to_string();
            if body.is_empty() {
                continue;
            }
            if role == "user" || role == "human" {
                user_turns += 1;
                last_role = "user".to_string();
                last_user_msg = Some(body.clone());
                last_msg = None;
                last_turn_is_error = false;
                turn_bubbles.clear();
                if !turn_thoughts.is_empty() {
                    prev_turn_thoughts = turn_thoughts.clone();
                }
                turn_thoughts.clear();
                recent_tools.clear();
                batch_tool_calls = 0;
                if first_query.is_empty() {
                    first_query = body.replace('\n', " ").trim().to_string();
                }
                dialogue_pairs.push(DialoguePair { role: "user".into(), text: body });
            } else if role == "assistant" || role == "agent" || role == "model" {
                if row_has_text || !row_has_error {
                    agent_turns += 1;
                    last_turn_is_error = false;
                } else {
                    last_turn_is_error = true;
                }
                last_role = "assistant".into();
                last_msg = Some(body.clone());
                turn_bubbles.push(body.clone());
                dialogue_pairs.push(DialoguePair { role: "assistant".into(), text: body });
            }
        }
    } else {
        first_query = first_override.to_string();
    }

    let mut dur = "0s".to_string();
    if let (Some(c), Some(u)) = (c_ms, u_ms) {
        let delta = (u as i128) - (c as i128);
        if delta >= 0 {
            dur = format_compact_duration((delta as f64) / 1000.0);
        }
    }
    let name = {
        let n = map_str(&raw.map, "name");
        if n.is_empty() { id.clone() } else { n }
    };
    let cwd = {
        let c = map_str(&raw.map, "working_dir");
        if c.is_empty() { "unknown".into() } else { c }
    };
    let provider = {
        let p = map_str(&raw.map, "provider_name");
        if p.is_empty() { "google".into() } else { p }
    };
    let recent_tools = recent_tools.into_iter().rev().take(6).collect::<Vec<_>>().into_iter().rev().collect();
    GooseSession {
        vpath: format!("goose:{id}"),
        id,
        name,
        cwd,
        created_ms: c_ms,
        updated_ms: u_ms,
        created_utc: format_pretty_utc(c_ms),
        updated_utc: format_pretty_utc(u_ms),
        duration: dur,
        model: model_name,
        provider,
        first_query: if first_query.is_empty() { "N/A".into() } else { first_query },
        user_turns,
        agent_turns,
        last_role,
        last_msg,
        last_user_msg,
        is_error: last_turn_is_error,
        turn_bubbles,
        turn_thoughts,
        prev_turn_thoughts,
        recent_tools,
        batch_tool_calls,
        total_tool_calls,
        dialogue_pairs,
        input_tokens: map_i64_chain(&raw.map, &["accumulated_input_tokens", "input_tokens"]),
        output_tokens: map_i64_chain(&raw.map, &["accumulated_output_tokens", "output_tokens"]),
        cache_read_tokens: map_i64_chain(&raw.map, &["accumulated_cache_read_tokens", "cache_read_tokens"]),
        total_tokens: map_i64_chain(&raw.map, &["accumulated_total_tokens", "total_tokens"]),
        cost: map_f64_chain(&raw.map, &["accumulated_cost"]),
        db_path: None,
    }
}

fn try_query_maps(conn: &Connection, sql: &str, params: &[&dyn rusqlite::ToSql]) -> Option<Vec<Map<String, Value>>> {
    conn.prepare(sql).ok()?;
    Some(query_maps(conn, sql, params))
}

fn first_queries(conn: &Connection) -> HashMap<String, String> {
    let mut stmt = match conn.prepare(
        "SELECT session_id, substr(IFNULL(metadata_json, ''), 1, 1024), substr(IFNULL(content_json, ''), 1, 8192) \
         FROM messages WHERE lower(role) IN ('user', 'human') ORDER BY id ASC",
    ) {
        Ok(stmt) => stmt,
        Err(_) => return HashMap::new(),
    };
    let mut rows = match stmt.query([]) {
        Ok(rows) => rows,
        Err(_) => return HashMap::new(),
    };
    let mut out = HashMap::new();
    loop {
        let row = match rows.next() {
            Ok(Some(row)) => row,
            _ => break,
        };
        let sid: String = row.get(0).unwrap_or_default();
        if sid.is_empty() || out.contains_key(&sid) {
            continue;
        }
        let meta: String = row.get(1).unwrap_or_default();
        if skip_meta(&meta) {
            drop(meta);
            continue;
        }
        drop(meta);
        let content: String = row.get(2).unwrap_or_default();
        let (texts, _, _, _, _, _) = texts_from_blocks(&content);
        let mut query = crate::reader::list_meta::cap_flat_query(&texts.join("\n"));
        if query.is_empty() {
            query = crate::reader::list_meta::salvage_text_query(&content);
        }
        drop(content);
        if !query.is_empty() {
            out.insert(sid, query);
        }
    }
    out
}

fn load_from_db(dbp: &Path, light: bool) -> Vec<GooseSession> {
    if !dbp.is_file() {
        return Vec::new();
    }
    let Ok(conn) = open_sqlite_readonly(dbp) else {
        return Vec::new();
    };
    let full_sql = "SELECT * FROM sessions WHERE session_type = 'user' ORDER BY updated_at DESC, created_at DESC";
    let session_rows = if light {
        crate::reader::list_meta::light_session_sql(&conn)
            .and_then(|sql| try_query_maps(&conn, &sql, &[]))
            .unwrap_or_else(|| query_maps(&conn, full_sql, &[]))
    } else {
        query_maps(&conn, full_sql, &[])
    };
    if session_rows.is_empty() {
        return Vec::new();
    }
    let first = if light { first_queries(&conn) } else { HashMap::new() };
    let mut msgs_by: HashMap<String, Vec<RawMsg>> = HashMap::new();
    if !light {
        let rows = query_maps(
            &conn,
            "SELECT session_id, role, content_json, metadata_json, created_timestamp FROM messages ORDER BY id ASC",
            &[],
        );
        for row in rows {
            let sid = map_str(&row, "session_id");
            msgs_by.entry(sid.clone()).or_default().push(RawMsg {
                _session_id: sid,
                role: map_str(&row, "role"),
                content_json: map_str(&row, "content_json"),
                metadata_json: map_str(&row, "metadata_json"),
            });
        }
    }
    let mut out = Vec::new();
    for row in session_rows {
        let sid = map_str(&row, "id");
        let override_q = first.get(&sid).cloned().unwrap_or_default();
        let empty = Vec::new();
        let msgs = if light { &empty } else { msgs_by.get(&sid).unwrap_or(&empty) };
        out.push(build_session(&RawSession { map: row }, msgs, light, &override_q));
    }
    out
}

pub fn get_goose_sessions(light: bool) -> Vec<GooseSession> {
    let mut out = load_from_db(&goose_db_path(), light);
    if crate::multi_uid::multi_uid_enabled() {
        let mut seen: std::collections::HashSet<String> = out.iter().map(|g| g.id.clone()).collect();
        for (dbp, _) in crate::multi_uid::goose_db_paths() {
            for g in get_goose_sessions_from_db(&dbp, light) {
                if seen.insert(g.id.clone()) {
                    out.push(g);
                }
            }
        }
    }
    out
}

pub fn get_goose_sessions_from_db(dbp: &Path, light: bool) -> Vec<GooseSession> {
    if !dbp.is_file() {
        return Vec::new();
    }
    load_from_db(dbp, light)
}

pub fn goose_message_maps(dbp: &Path, sid: &str) -> Vec<Map<String, Value>> {
    let Ok(conn) = open_sqlite_readonly(dbp) else {
        return Vec::new();
    };
    query_maps(
        &conn,
        "SELECT role, content_json, metadata_json FROM messages WHERE session_id = ? ORDER BY id ASC",
        &[&sid],
    )
}

