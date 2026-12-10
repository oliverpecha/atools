//! One-way Bark push notifier.

use std::collections::HashMap;

use serde_json::{Map, Value};

use crate::formatting::excerpt;
use crate::jsonutil::py_falsy;

use super::dump::python_json_dumps;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum NotifierError {
    Contract(String),
    Ambiguous(String),
}

pub fn bark_url(bark: &Value) -> String {
    if let Some(s) = bark.as_str() {
        return s.trim().to_string();
    }
    let Some(obj) = bark.as_object() else {
        return String::new();
    };
    let mut url = obj.get("url").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
    if url.is_empty() {
        return String::new();
    }
    let device_key = obj
        .get("device_key")
        .or_else(|| obj.get("key"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string();
    if !device_key.is_empty() {
        let trimmed = url.trim_end_matches('/');
        let tail = trimmed.rsplit('/').next().unwrap_or("");
        if tail != device_key {
            url = format!("{trimmed}/{device_key}");
        }
    }
    url
}

pub fn send_bark<L, P>(
    title: &str,
    message: &str,
    extra: Option<&Map<String, Value>>,
    cfg_loader: L,
    post_fn: P,
) -> bool
where
    L: FnOnce() -> Value,
    P: FnOnce(&str, &[u8], &HashMap<String, String>) -> Result<(), NotifierError>,
{
    send_bark_with(title, message, extra, cfg_loader, post_fn, excerpt)
}

pub fn send_bark_with<L, P, E>(
    title: &str,
    message: &str,
    extra: Option<&Map<String, Value>>,
    cfg_loader: L,
    post_fn: P,
    excerpt_fn: E,
) -> bool
where
    L: FnOnce() -> Value,
    P: FnOnce(&str, &[u8], &HashMap<String, String>) -> Result<(), NotifierError>,
    E: Fn(&str, usize) -> String,
{
    if std::env::var("ATOOLS_NOTIFY_DISABLE").ok().as_deref() == Some("1") {
        return false;
    }
    let cfg = cfg_loader();
    let bark = cfg.get("bark").cloned().unwrap_or(Value::Null);
    let url = bark_url(&bark);
    if url.is_empty() {
        return false;
    }
    let extra_map = extra.cloned().unwrap_or_default();
    let mut payload = Map::new();
    payload.insert("title".into(), Value::String(title.to_string()));
    payload.insert("body".into(), Value::String(excerpt_fn(message, 600)));
    payload.insert(
        "group".into(),
        extra_map.get("group").cloned().unwrap_or_else(|| Value::String("arouter".into())),
    );
    payload.insert(
        "isArchive".into(),
        extra_map.get("isArchive").cloned().unwrap_or_else(|| Value::from(1)),
    );
    if let Some(copy) = extra_map.get("copy") {
        if !py_falsy(copy) {
            payload.insert("copy".into(), Value::String(crate::jsonutil::py_str(copy)));
        }
    }
    if let Some(subtitle) = extra_map.get("subtitle") {
        if !py_falsy(subtitle) {
            payload.insert("subtitle".into(), Value::String(crate::jsonutil::py_str(subtitle)));
        }
    }
    if let Some(obj) = bark.as_object() {
        for key in ["sound", "icon", "level", "volume", "badge", "category", "call"] {
            if obj.contains_key(key) && !payload.contains_key(key) {
                payload.insert(key.to_string(), obj.get(key).cloned().unwrap_or(Value::Null));
            }
        }
    }
    let body = python_json_dumps(&Value::Object(payload));
    let mut headers = HashMap::new();
    headers.insert("Content-Type".to_string(), "application/json; charset=utf-8".to_string());
    post_fn(&url, body.as_bytes(), &headers).is_ok()
}
