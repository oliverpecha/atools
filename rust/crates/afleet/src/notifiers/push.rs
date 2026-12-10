//! One-way generic webhook / ntfy push notifier.

use std::collections::HashMap;

use serde_json::{Map, Value};

use crate::jsonutil::{py_str, take_chars};

use super::dump::python_json_dumps;
use super::bark::NotifierError;

pub fn send_push<L, P>(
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
    if std::env::var("ATOOLS_NOTIFY_DISABLE").ok().as_deref() == Some("1") {
        return false;
    }
    let cfg = cfg_loader();
    let Some(obj) = cfg.as_object() else {
        return false;
    };
    let url = obj.get("url").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
    if url.is_empty() {
        return false;
    }
    let token = obj.get("token").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
    let mut kind = obj.get("kind").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
    if kind.is_empty() {
        kind = std::env::var("ATOOLS_NOTIFY_KIND").unwrap_or_default();
    }
    let kind = kind.trim().to_lowercase();
    let extra = extra.cloned().unwrap_or_default();
    let json_mode = kind == "json" || url.trim_end_matches('/').ends_with("/json");
    if json_mode {
        let mut payload = Map::new();
        payload.insert("title".into(), Value::String(title.to_string()));
        payload.insert("message".into(), Value::String(message.to_string()));
        for (k, v) in &extra {
            payload.insert(k.clone(), v.clone());
        }
        let mut headers = HashMap::new();
        headers.insert("Content-Type".into(), "application/json".into());
        if !token.is_empty() {
            headers.insert("Authorization".into(), format!("Bearer {token}"));
        }
        let body = python_json_dumps(&Value::Object(payload));
        return post_fn(&url, body.as_bytes(), &headers).is_ok();
    }
    let mut headers = HashMap::new();
    headers.insert("Title".into(), take_chars(title, 120).to_string());
    headers.insert(
        "Tags".into(),
        extra.get("tags").map(py_str).unwrap_or_else(|| "robot_face".into()),
    );
    headers.insert(
        "Priority".into(),
        extra.get("priority").map(py_str).unwrap_or_else(|| "default".into()),
    );
    if !token.is_empty() {
        headers.insert("Authorization".into(), format!("Bearer {token}"));
    }
    post_fn(&url, message.as_bytes(), &headers).is_ok()
}
