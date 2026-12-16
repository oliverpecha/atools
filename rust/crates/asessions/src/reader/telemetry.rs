//! Turn telemetry derived from a resolved transcript or Goose session.

use std::fs;
use std::path::Path;

use serde_json::Value;

use super::blocks::{
    collect_tool_names, content_dicts, extract_assistant_prose, extract_assistant_thoughts,
    is_tool_result_block, is_tool_use_block, normalize_turn_role, permission_kind, tool_call_id,
};
use super::goose_match::match_goose_session_for_arouter;
use super::locate::resolve_session_path;
use super::meta::get_session_meta;
use super::text::{clean_text, looks_like_tool_payload};
use super::ReaderError;

#[derive(Clone, Debug)]
pub struct TurnTelemetry {
    pub engine: String,
    pub sha: Option<String>,
    pub full_id: Option<String>,
    pub model: String,
    pub duration: String,
    pub cwd: String,
    pub last_role: String,
    pub assistant_turns: i64,
    pub user_turns: i64,
    pub turn_id: String,
    pub last_user_msg: Option<String>,
    pub last_msg: Option<String>,
    pub is_error: bool,
    pub turn_bubbles: Vec<String>,
    pub turn_thoughts: Vec<String>,
    pub prev_turn_thoughts: Vec<String>,
    pub dialogue: Vec<(String, String)>,
    pub recent_tools: Vec<String>,
    pub approval_events: Vec<(String, String, String)>,
    pub latest_pending_tool_id: Option<String>,
    pub question_events: Vec<Value>,
    pub mtime: f64,
}

impl Default for TurnTelemetry {
    fn default() -> Self {
        Self {
            engine: String::new(),
            sha: None,
            full_id: None,
            model: String::new(),
            duration: String::new(),
            cwd: String::new(),
            last_role: String::new(),
            assistant_turns: 0,
            user_turns: 0,
            turn_id: "u0".into(),
            last_user_msg: None,
            last_msg: None,
            is_error: false,
            turn_bubbles: Vec::new(),
            turn_thoughts: Vec::new(),
            prev_turn_thoughts: Vec::new(),
            dialogue: Vec::new(),
            recent_tools: Vec::new(),
            approval_events: Vec::new(),
            latest_pending_tool_id: None,
            question_events: Vec::new(),
            mtime: 0.0,
        }
    }
}

pub fn resolve_session_transcript(session_name: &str) -> Result<Option<(String, String)>, ReaderError> {
    resolve_session_path(session_name, false)
}

pub fn get_session_completion_and_sha(session_name: &str) -> Result<(Option<String>, Option<String>), ReaderError> {
    let resolved = resolve_session_transcript(session_name)?;
    let (target_file, full_id) = resolved.unwrap_or_default();
    let resolved_sha = if full_id.is_empty() {
        None
    } else {
        Some(full_id.chars().take(8).collect())
    };
    let mut last_assistant = String::new();
    if !target_file.is_empty() && !target_file.starts_with("goose:") && Path::new(&target_file).is_file() {
        if let Ok(raw) = fs::read_to_string(&target_file) {
            let mut turn_parts: Vec<String> = Vec::new();
            for line in raw.lines() {
                let Ok(Value::Object(entry)) = serde_json::from_str::<Value>(line) else {
                    continue;
                };
                let role = entry.get("role").and_then(|v| v.as_str()).unwrap_or("").to_lowercase();
                if role == "user" || role == "human" {
                    let q = clean_text(entry.get("message").or_else(|| entry.get("content")).unwrap_or(&Value::Null));
                    if !q.is_empty() {
                        turn_parts.clear();
                    }
                } else if role == "assistant" || role == "model" || role == "agent" {
                    let txt = extract_assistant_prose(&entry);
                    if !txt.is_empty() && !looks_like_tool_payload(&txt) {
                        turn_parts.push(txt);
                        last_assistant = turn_parts.last().cloned().unwrap_or_default();
                    }
                }
            }
        }
    }
    if last_assistant.trim().is_empty() {
        if let Ok(Some(g)) = match_goose_session_for_arouter(session_name, true, None, None, None, false) {
            if let Some(msg) = g.last_msg {
                let trimmed = msg.trim().to_string();
                if !trimmed.is_empty() {
                    return Ok((Some(g.id), Some(trimmed)));
                }
            }
        }
    }
    let msg = {
        let t = last_assistant.trim();
        if t.is_empty() { None } else { Some(t.to_string()) }
    };
    Ok((resolved_sha, msg))
}

pub fn get_session_turn_telemetry(session_name: &str, engine: &str) -> Result<TurnTelemetry, ReaderError> {
    let resolved = resolve_session_transcript(session_name)?;
    let (target_file, full_id) = resolved.unwrap_or_default();
    let target_empty = target_file.is_empty()
        || target_file.starts_with("goose:")
        || !Path::new(&target_file).is_file()
        || fs::metadata(&target_file).map(|m| m.len() == 0).unwrap_or(true);
    let mut resolved_engine = engine.trim().to_lowercase();
    if resolved_engine.is_empty() && !full_id.is_empty() {
        if let Ok(root) = crate::storage::primitives::get_sessions_root() {
            let mf = root.join(&full_id).join("meta.json");
            if let Ok(raw) = fs::read_to_string(mf) {
                if let Ok(v) = serde_json::from_str::<Value>(&raw) {
                    resolved_engine = v.get("engine").and_then(|x| x.as_str()).unwrap_or("").trim().to_lowercase();
                }
            }
        }
    }
    if target_file.is_empty() || full_id.is_empty() || target_empty || resolved_engine == "goose" || target_file.starts_with("goose:") {
        match match_goose_session_for_arouter(session_name, true, None, None, None, false) {
            Ok(Some(g)) if target_file.is_empty() || full_id.is_empty() || target_empty || g.user_turns > 0 || g.agent_turns > 0 => {
                let eff_id = if full_id.is_empty() { g.id.clone() } else { full_id.clone() };
                let sha = if eff_id.len() >= 8 {
                    eff_id.chars().take(8).collect()
                } else {
                    g.id.clone()
                };
                return Ok(TurnTelemetry {
                    engine: "goose".into(),
                    sha: Some(sha),
                    full_id: Some(eff_id),
                    model: if g.model.is_empty() { "gemini-3.8-flash".into() } else { g.model },
                    duration: g.duration,
                    cwd: g.cwd,
                    last_role: g.last_role,
                    assistant_turns: g.agent_turns,
                    user_turns: g.user_turns,
                    turn_id: format!("u{}", g.user_turns),
                    last_user_msg: g.last_user_msg,
                    last_msg: g.last_msg,
                    is_error: g.is_error,
                    turn_bubbles: g.turn_bubbles,
                    turn_thoughts: g.turn_thoughts,
                    prev_turn_thoughts: g.prev_turn_thoughts,
                    dialogue: g.dialogue_pairs.into_iter().map(|p| (p.role, p.text)).collect(),
                    recent_tools: g.recent_tools,
                    approval_events: Vec::new(),
                    latest_pending_tool_id: None,
                    question_events: Vec::new(),
                    mtime: g.updated_ms.unwrap_or(0) as f64 / 1000.0,
                });
            }
            Err(ReaderError::Ambiguous(msg)) => return Err(ReaderError::Ambiguous(msg)),
            _ => {
                if target_file.is_empty() || full_id.is_empty() || target_file.starts_with("goose:") {
                    return Ok(TurnTelemetry::default());
                }
            }
        }
    }
    scan_jsonl(&target_file, &full_id)
}

fn scan_jsonl(target_file: &str, full_id: &str) -> Result<TurnTelemetry, ReaderError> {
    let sha: String = full_id.chars().take(8).collect();
    let meta = get_session_meta(&sha);
    let mut last_role = String::new();
    let mut assistant_turns = 0_i64;
    let mut user_turns = 0_i64;
    let mut last_user_msg = None;
    let mut turn_bubbles: Vec<String> = Vec::new();
    let mut turn_thoughts: Vec<String> = Vec::new();
    let mut prev_turn_thoughts: Vec<String> = Vec::new();
    let mut dialogue: Vec<(String, String)> = Vec::new();
    let mut tool_names = Vec::new();
    let mut approval_events = Vec::new();
    let mut question_events: Vec<Value> = Vec::new();
    let mut pending: Vec<(String, String)> = Vec::new();
    let mut tool_names_by_id: std::collections::HashMap<String, String> = std::collections::HashMap::new();
    let mut tool_idx = 0_i64;
    if let Ok(raw) = fs::read_to_string(target_file) {
        for line in raw.lines() {
            let Ok(Value::Object(entry)) = serde_json::from_str::<Value>(line) else {
                continue;
            };
            let role = entry.get("role").and_then(|v| v.as_str()).unwrap_or("");
            let norm = normalize_turn_role(role);
            if norm == "user" || norm == "assistant" {
                last_role = norm;
            }
            let role_l = role.to_lowercase();
            if role_l == "user" || role_l == "human" {
                let u_txt = clean_text(entry.get("message").or_else(|| entry.get("content")).unwrap_or(&Value::Null));
                if !u_txt.is_empty() {
                    user_turns += 1;
                    last_user_msg = Some(u_txt.clone());
                    turn_bubbles.clear();
                    if !turn_thoughts.is_empty() {
                        prev_turn_thoughts = turn_thoughts.clone();
                    }
                    turn_thoughts.clear();
                    pending.clear();
                    approval_events.clear();
                    question_events.clear();
                    tool_names_by_id.clear();
                    tool_idx = 0;
                    dialogue.push(("user".into(), u_txt));
                }
            } else if role_l == "assistant" || role_l == "model" || role_l == "agent" {
                assistant_turns += 1;
                turn_thoughts.extend(extract_assistant_thoughts(&entry));
                let txt = extract_assistant_prose(&entry);
                if !txt.is_empty() && !looks_like_tool_payload(&txt) {
                    turn_bubbles.push(txt.clone());
                    if dialogue.last().is_some_and(|d| d.0 == "assistant") {
                        if let Some(last) = dialogue.last_mut() {
                            last.1 = txt;
                        }
                    } else {
                        dialogue.push(("assistant".into(), txt));
                    }
                }
            }
            for block in content_dicts(&entry) {
                if is_tool_use_block(&block) {
                    tool_idx += 1;
                    let name = block
                        .get("name")
                        .or_else(|| entry.get("name"))
                        .and_then(|v| v.as_str())
                        .unwrap_or("tool")
                        .to_string();
                    let mut tid = tool_call_id(&block);
                    if tid.is_empty() {
                        tid = format!("u{user_turns}:t{tool_idx}:{name}");
                    }
                    tool_names_by_id.insert(tid.clone(), name.clone());
                    if name == "AskQuestion" || name == "CallDynamicTool" {
                        question_events.push(serde_json::json!({"id": tid, "tool": name}));
                    }
                    pending.push((tid, name));
                } else if is_tool_result_block(&block, &entry) {
                    let mut name = block
                        .get("name")
                        .or_else(|| entry.get("name"))
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string();
                    let mut tid = tool_call_id(&block);
                    if tid.is_empty() {
                        if let Some((id, tool)) = pending.last() {
                            tid = id.clone();
                            if name.is_empty() {
                                name = tool.clone();
                            }
                        }
                    }
                    if tid.is_empty() {
                        tool_idx += 1;
                        if name.is_empty() {
                            name = "tool".into();
                        }
                        tid = format!("u{user_turns}:t{tool_idx}:{name}");
                    }
                    if name.is_empty() {
                        name = tool_names_by_id.get(&tid).cloned().unwrap_or_else(|| "tool".into());
                    }
                    let kind = permission_kind(&block, &entry);
                    pending.retain(|(id, _)| id != &tid);
                    question_events.retain(|q| q.get("id").and_then(|v| v.as_str()) != Some(tid.as_str()));
                    if let Some(kind) = kind {
                        approval_events.push((tid, name, kind));
                    }
                }
            }
            tool_names.extend(collect_tool_names(&entry));
        }
    }
    let last_msg = turn_bubbles.last().cloned();
    let latest_pending = pending.last().map(|(id, _)| id.clone());
    let mtime = fs::metadata(target_file)
        .and_then(|m| m.modified())
        .ok()
        .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0);
    let recent = {
        let start = tool_names.len().saturating_sub(8);
        tool_names[start..].to_vec()
    };
    Ok(TurnTelemetry {
        engine: String::new(),
        sha: Some(sha),
        full_id: Some(full_id.to_string()),
        model: meta.get("model").and_then(|v| v.as_str()).unwrap_or("").to_string(),
        duration: meta.get("duration").and_then(|v| v.as_str()).unwrap_or("").to_string(),
        cwd: meta.get("cwd").and_then(|v| v.as_str()).unwrap_or("").to_string(),
        last_role,
        assistant_turns,
        user_turns,
        turn_id: format!("u{user_turns}"),
        last_user_msg,
        last_msg,
        is_error: false,
        turn_bubbles,
        turn_thoughts,
        prev_turn_thoughts,
        dialogue,
        recent_tools: recent,
        approval_events,
        latest_pending_tool_id: latest_pending,
        question_events,
        mtime,
    })
}
