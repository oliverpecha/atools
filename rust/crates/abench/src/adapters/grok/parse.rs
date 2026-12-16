//! JSON and stream-json parsers for Grok CLI output.

use serde_json::{Map, Value};

use crate::util::{num_i, py_int, py_str, py_truthy};

pub fn parse_grok_json(raw: &str) -> (String, Map<String, Value>) {
    let mut extra = Map::new();
    extra.insert("output_format".into(), Value::String("json".into()));
    let Ok(Value::Object(obj)) = serde_json::from_str::<Value>(raw) else {
        return (raw.to_string(), extra);
    };
    let content = first_text(&obj, &["result", "text"]);
    for key in ["duration_ms", "duration_api_ms", "is_error"] {
        extra.insert(
            key.to_string(),
            obj.get(key).cloned().unwrap_or(Value::Null),
        );
    }
    let session = obj
        .get("session_id")
        .filter(|v| py_truthy(v))
        .or_else(|| obj.get("sessionId").filter(|v| py_truthy(v)))
        .cloned()
        .unwrap_or(Value::Null);
    extra.insert("session_id".into(), session);
    if let Some(model) = obj.get("model").filter(|v| py_truthy(v)) {
        let label = py_str(model);
        extra.insert("model".into(), Value::String(label.clone()));
        extra.insert("resolved_model_label".into(), Value::String(label));
    }
    let usage = normalize_grok_usage(obj.get("usage").unwrap_or(&Value::Null));
    if !usage.is_empty() {
        extra.insert("usage".into(), Value::Object(usage));
    }
    (content, extra)
}

pub fn parse_grok_stream_json(raw: &str) -> (String, Map<String, Value>) {
    let mut tool_calls = 0i64;
    let mut chunks = Vec::new();
    let mut final_result: Option<String> = None;
    let mut extra = Map::new();
    extra.insert(
        "output_format".into(),
        Value::String("stream-json".into()),
    );
    for ln in raw.lines() {
        let ln = ln.trim();
        if ln.is_empty() {
            continue;
        }
        let Ok(Value::Object(ev)) = serde_json::from_str::<Value>(ln) else {
            continue;
        };
        match ev.get("type").and_then(|v| v.as_str()) {
            Some("system") if ev.get("subtype").and_then(|v| v.as_str()) == Some("init") => {
                if let Some(model) = ev.get("model").filter(|v| py_truthy(v)) {
                    let label = py_str(model);
                    extra.insert("model".into(), Value::String(label.clone()));
                    extra.insert("resolved_model_label".into(), Value::String(label));
                }
                if let Some(sid) = ev.get("session_id").filter(|v| py_truthy(v)) {
                    extra.insert("session_id".into(), sid.clone());
                }
            }
            Some("tool_call") if ev.get("subtype").and_then(|v| v.as_str()) == Some("started") => {
                tool_calls += 1;
            }
            Some("result") => {
                if let Some(v) = ev.get("result").filter(|v| py_truthy(v)) {
                    final_result = Some(py_str(v));
                }
                for key in ["duration_ms", "duration_api_ms", "session_id", "is_error"] {
                    if ev.contains_key(key) {
                        extra.insert(
                            key.to_string(),
                            ev.get(key).cloned().unwrap_or(Value::Null),
                        );
                    }
                }
                let usage = normalize_grok_usage(ev.get("usage").unwrap_or(&Value::Null));
                if !usage.is_empty() {
                    extra.insert("usage".into(), Value::Object(usage));
                }
            }
            Some("assistant") => {
                let blocks = ev
                    .get("message")
                    .and_then(|v| v.get("content"))
                    .and_then(|v| v.as_array())
                    .cloned()
                    .unwrap_or_default();
                for blk in blocks {
                    if blk.get("type").and_then(|v| v.as_str()) == Some("text") {
                        if let Some(text) = blk.get("text").filter(|v| py_truthy(v)) {
                            chunks.push(py_str(text));
                        }
                    }
                }
            }
            _ => {}
        }
    }
    extra.insert("tool_calls".into(), num_i(tool_calls));
    let content = final_result.unwrap_or_else(|| chunks.join(""));
    (content, extra)
}

fn first_text(obj: &Map<String, Value>, keys: &[&str]) -> String {
    for key in keys {
        if let Some(v) = obj.get(*key).filter(|v| py_truthy(v)) {
            return py_str(v);
        }
    }
    String::new()
}

fn normalize_grok_usage(raw: &Value) -> Map<String, Value> {
    let Some(obj) = raw.as_object() else {
        return Map::new();
    };
    let mut out = Map::new();
    if let Some(i) = usage_int(obj, &["inputTokens", "input_tokens"]) {
        out.insert("prompt_tokens".into(), num_i(i));
    }
    if let Some(i) = usage_int(obj, &["outputTokens", "output_tokens"]) {
        out.insert("completion_tokens".into(), num_i(i));
    }
    if let (Some(p), Some(c)) = (
        out.get("prompt_tokens").and_then(|v| v.as_i64()),
        out.get("completion_tokens").and_then(|v| v.as_i64()),
    ) {
        out.insert("total_tokens".into(), num_i(p.saturating_add(c)));
    }
    if let Some(i) = usage_int(obj, &["reasoningTokens", "reasoning_tokens"]) {
        let mut d = Map::new();
        d.insert("reasoning_tokens".into(), num_i(i));
        out.insert("completion_tokens_details".into(), Value::Object(d));
    }
    if let Some(i) = usage_int(obj, &["cacheReadTokens", "cache_read_tokens"]) {
        let mut d = Map::new();
        d.insert("cached_tokens".into(), num_i(i));
        out.insert("prompt_tokens_details".into(), Value::Object(d));
    }
    out
}

fn usage_int(obj: &Map<String, Value>, keys: &[&str]) -> Option<i64> {
    for key in keys {
        if let Some(v) = obj.get(*key).filter(|v| !v.is_null()) {
            if let Ok(i) = py_int(v) {
                return Some(i);
            }
        }
    }
    None
}
