//! Transcript block classification for turns, tools, and approvals.

use std::sync::OnceLock;

use regex::Regex;
use serde_json::{Map, Value};

use super::text::{clean_text, looks_like_tool_payload};

pub fn normalize_turn_role(role: &str) -> String {
    let raw = role.trim();
    if raw.is_empty() {
        return String::new();
    }
    let low = raw.to_lowercase();
    if low == "user" || low == "human" {
        return "user".to_string();
    }
    if low == "assistant" || low == "model" || low == "agent" {
        return "assistant".to_string();
    }
    raw.to_string()
}

fn entry_blocks(entry: &Map<String, Value>) -> Value {
    let msg = entry
        .get("message")
        .or_else(|| entry.get("content"))
        .cloned()
        .unwrap_or(Value::Null);
    if let Some(obj) = msg.as_object() {
        obj.get("content").cloned().unwrap_or(msg)
    } else {
        msg
    }
}

pub fn extract_assistant_prose(entry: &Map<String, Value>) -> String {
    let blocks = entry_blocks(entry);
    match blocks {
        Value::String(s) => {
            let txt = clean_text_str_owned(&s);
            if looks_like_tool_payload(&txt) {
                String::new()
            } else {
                txt
            }
        }
        Value::Array(items) => {
            let mut parts = Vec::new();
            for b in items {
                if let Some(obj) = b.as_object() {
                    let btype = obj.get("type").and_then(|v| v.as_str()).unwrap_or("");
                    if btype == "tool_use" || btype == "tool_call" || obj.contains_key("name") {
                        continue;
                    }
                    if matches!(btype, "thinking" | "reasoning" | "thought") {
                        continue;
                    }
                    let txt = clean_text(
                        obj.get("text")
                            .or_else(|| obj.get("content"))
                            .unwrap_or(&Value::Null),
                    );
                    if !txt.is_empty() {
                        parts.push(txt);
                    }
                } else if let Some(s) = b.as_str() {
                    let cleaned = clean_text(&Value::String(s.to_string()));
                    if !cleaned.is_empty() {
                        parts.push(cleaned);
                    }
                }
            }
            parts.join("\n\n").trim().to_string()
        }
        other => {
            let txt = clean_text(&other);
            if looks_like_tool_payload(&txt) {
                String::new()
            } else {
                txt
            }
        }
    }
}

fn clean_text_str_owned(s: &str) -> String {
    clean_text(&Value::String(s.to_string()))
}

pub fn extract_assistant_thoughts(entry: &Map<String, Value>) -> Vec<String> {
    let blocks = entry_blocks(entry);
    let Value::Array(items) = blocks else {
        return Vec::new();
    };
    let mut thoughts = Vec::new();
    for b in items {
        let Some(obj) = b.as_object() else {
            continue;
        };
        let btype = obj.get("type").and_then(|v| v.as_str()).unwrap_or("");
        if !matches!(btype, "thinking" | "reasoning" | "thought") {
            continue;
        }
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
    }
    thoughts
}

pub fn collect_tool_names(entry: &Map<String, Value>) -> Vec<String> {
    let mut names = Vec::new();
    let role = entry.get("role").and_then(|v| v.as_str()).unwrap_or("");
    if role.to_lowercase().contains("tool") {
        if let Some(name) = entry.get("name").and_then(|v| v.as_str()) {
            if !name.is_empty() {
                names.push(name.to_string());
            }
        }
    }
    let payload = entry
        .get("message")
        .or_else(|| entry.get("content"))
        .cloned()
        .unwrap_or(Value::Null);
    let mut blocks: Vec<Value> = Vec::new();
    match payload {
        Value::Array(items) => blocks = items,
        Value::Object(obj) => {
            if let Some(Value::Array(items)) = obj.get("content") {
                blocks = items.clone();
            } else {
                let btype = obj.get("type").and_then(|v| v.as_str()).unwrap_or("");
                if btype == "tool_use" || btype == "tool_call" || obj.contains_key("name") {
                    blocks.push(Value::Object(obj));
                }
            }
        }
        _ => {}
    }
    for block in blocks {
        let Some(obj) = block.as_object() else {
            continue;
        };
        let btype = obj.get("type").and_then(|v| v.as_str()).unwrap_or("");
        let Some(name) = obj.get("name").and_then(|v| v.as_str()) else {
            continue;
        };
        if name.is_empty() {
            continue;
        }
        if btype == "tool_use" || btype == "tool_call" || obj.contains_key("name") {
            names.push(name.to_string());
        }
    }
    names
}

fn permission_reject_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)user rejected|rejected by user|permission denied|permission rejected|denied by user|rejected this (?:command|tool)|not allowed|approval denied|request denied",
        )
        .expect("valid permission reject regex")
    })
}

fn permission_wait_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)waiting for approval|needs (?:your )?approval|approval required|blocked until you approve|requesting approval",
        )
        .expect("valid permission wait regex")
    })
}

pub fn content_dicts(entry: &Map<String, Value>) -> Vec<Map<String, Value>> {
    let mut found = Vec::new();
    let payload = entry
        .get("message")
        .or_else(|| entry.get("content"))
        .cloned()
        .unwrap_or_else(|| Value::Object(entry.clone()));
    match &payload {
        Value::Object(obj) => {
            let inner = obj.get("content").cloned().unwrap_or(payload.clone());
            match inner {
                Value::Array(items) => {
                    for b in items {
                        if let Some(m) = b.as_object() {
                            found.push(m.clone());
                        }
                    }
                }
                Value::Object(m) => found.push(m),
                _ => found.push(obj.clone()),
            }
        }
        Value::Array(items) => {
            for b in items {
                if let Some(m) = b.as_object() {
                    found.push(m.clone());
                }
            }
        }
        _ => {}
    }
    let etype = entry.get("type").and_then(|v| v.as_str()).unwrap_or("");
    if matches!(etype, "tool_use" | "tool_call" | "tool_result" | "error")
        || entry.get("is_error").and_then(|v| v.as_bool()).unwrap_or(false)
    {
        found.push(entry.clone());
    }
    found
}

pub fn block_text(block: &Value) -> String {
    match block {
        Value::String(s) => s.clone(),
        Value::Object(map) => {
            let mut bits = Vec::new();
            for key in ["content", "text", "message", "error", "result"] {
                match map.get(key) {
                    Some(Value::String(s)) if !s.trim().is_empty() => bits.push(s.clone()),
                    Some(Value::Array(items)) => {
                        for item in items {
                            if let Some(s) = item.as_str() {
                                if !s.trim().is_empty() {
                                    bits.push(s.to_string());
                                }
                            } else if let Some(obj) = item.as_object() {
                                if let Some(piece) = obj
                                    .get("text")
                                    .or_else(|| obj.get("content"))
                                    .and_then(|v| v.as_str())
                                {
                                    if !piece.trim().is_empty() {
                                        bits.push(piece.to_string());
                                    }
                                }
                            }
                        }
                    }
                    _ => {}
                }
            }
            bits.join("\n")
        }
        Value::Null => String::new(),
        other => other.to_string(),
    }
}

pub fn tool_call_id(block: &Map<String, Value>) -> String {
    for key in ["tool_use_id", "id", "call_id", "toolCallId", "tool_call_id"] {
        if let Some(val) = block.get(key) {
            if !val.is_null() {
                let s = match val {
                    Value::String(s) => s.trim().to_string(),
                    other => other.to_string(),
                };
                if !s.trim().is_empty() && s != "null" {
                    return s.trim().to_string();
                }
            }
        }
    }
    String::new()
}

pub fn permission_kind(block: &Map<String, Value>, entry: &Map<String, Value>) -> Option<String> {
    let text = [
        block_text(&Value::Object(block.clone())),
        block_text(&Value::Object(entry.clone())),
        block.get("type").and_then(|v| v.as_str()).unwrap_or("").to_string(),
        entry.get("type").and_then(|v| v.as_str()).unwrap_or("").to_string(),
    ]
    .into_iter()
    .filter(|p| !p.is_empty())
    .collect::<Vec<_>>()
    .join(" ");
    let is_error = block.get("is_error").and_then(|v| v.as_bool()).unwrap_or(false)
        || entry.get("is_error").and_then(|v| v.as_bool()).unwrap_or(false)
        || block
            .get("type")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .eq_ignore_ascii_case("error");
    let hay = if text.chars().count() <= 500 {
        text
    } else if is_error {
        text.chars().take(400).collect()
    } else {
        String::new()
    };
    if hay.is_empty() {
        return None;
    }
    if permission_reject_re().is_match(&hay) {
        return Some("rejected".to_string());
    }
    let low = hay.to_lowercase();
    if is_error && (low.contains("reject") || low.contains("denied")) {
        return Some("rejected".to_string());
    }
    if permission_wait_re().is_match(&hay) {
        return Some("waiting".to_string());
    }
    None
}

pub fn is_tool_use_block(block: &Map<String, Value>) -> bool {
    let btype = block.get("type").and_then(|v| v.as_str()).unwrap_or("");
    if btype == "tool_use" || btype == "tool_call" {
        return true;
    }
    block.contains_key("input") && block.get("name").and_then(|v| v.as_str()).is_some()
}

pub fn is_tool_result_block(block: &Map<String, Value>, entry: &Map<String, Value>) -> bool {
    let btype = block
        .get("type")
        .or_else(|| entry.get("type"))
        .and_then(|v| v.as_str())
        .unwrap_or("");
    if btype == "tool_result" || btype == "error" {
        return true;
    }
    if block.get("is_error").and_then(|v| v.as_bool()).unwrap_or(false)
        || entry.get("is_error").and_then(|v| v.as_bool()).unwrap_or(false)
    {
        return true;
    }
    if !tool_call_id(block).is_empty() && !is_tool_use_block(block) {
        let role = entry.get("role").and_then(|v| v.as_str()).unwrap_or("").to_lowercase();
        if role.contains("tool") || !btype.is_empty() {
            return true;
        }
    }
    let role = entry.get("role").and_then(|v| v.as_str()).unwrap_or("").to_lowercase();
    role.contains("tool") && !is_tool_use_block(block)
}
