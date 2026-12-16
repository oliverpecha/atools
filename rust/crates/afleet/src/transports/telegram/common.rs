//! Shared JSON, header, and callback helpers for the Telegram transport.

use std::collections::HashMap;

use serde_json::{Map, Number, Value};

use super::error::ApiError;
use crate::formatting::utf16_len;
use crate::jsonutil::{py_int, take_chars};
use crate::notifiers::python_json_dumps;

pub type HeaderMap = HashMap<String, String>;

pub trait Poster {
    fn post(
        &self,
        url: &str,
        body: &[u8],
        headers: &HeaderMap,
        timeout: f64,
    ) -> Result<Vec<u8>, ApiError>;
}

impl<F> Poster for F
where
    F: Fn(&str, &[u8], &HeaderMap, f64) -> Result<Vec<u8>, ApiError>,
{
    fn post(
        &self,
        url: &str,
        body: &[u8],
        headers: &HeaderMap,
        timeout: f64,
    ) -> Result<Vec<u8>, ApiError> {
        (self)(url, body, headers, timeout)
    }
}

pub trait Sleeper {
    fn sleep_secs(&self, secs: f64);
}

impl<F> Sleeper for F
where
    F: Fn(f64),
{
    fn sleep_secs(&self, secs: f64) {
        (self)(secs);
    }
}

pub fn thread_sleep(secs: f64) {
    if secs > 0.0 {
        std::thread::sleep(std::time::Duration::from_secs_f64(secs));
    }
}

pub fn json_headers() -> HeaderMap {
    let mut headers = HeaderMap::new();
    headers.insert("Content-Type".into(), "application/json; charset=utf-8".into());
    headers
}

pub fn dumps_bytes(value: &Value) -> Vec<u8> {
    python_json_dumps(value).into_bytes()
}

pub fn is_general_session(name: &str) -> bool {
    matches!(name, "arouter-fleet" | "notify-test" | "fleet")
}

pub fn as_i64(value: &Value) -> Option<i64> {
    match value {
        Value::Number(n) => n.as_i64().or_else(|| n.as_u64().and_then(|u| i64::try_from(u).ok())),
        _ => None,
    }
}

pub fn loose_i64(value: &Value) -> Option<i64> {
    py_int(value)
}

pub fn json_f64(n: f64) -> Value {
    Number::from_f64(n).map(Value::Number).unwrap_or(Value::Null)
}

pub fn trunc_chars(text: &str, n: usize) -> String {
    take_chars(text, n).to_string()
}

/// Clamp `text` to `max_units` UTF-16 code units, keeping a trailing ellipsis inside the budget.
pub fn trunc_utf16(text: &str, max_units: usize) -> String {
    if utf16_len(text) <= max_units {
        return text.to_string();
    }
    if max_units == 0 {
        return String::new();
    }
    let budget = max_units.saturating_sub(1);
    let mut out = String::new();
    let mut used = 0usize;
    for ch in text.chars() {
        let units = if (ch as u32) <= 0xFFFF { 1 } else { 2 };
        if used + units > budget {
            break;
        }
        out.push(ch);
        used += units;
    }
    out.push('…');
    out
}

pub fn py_repr(text: &str) -> String {
    let mut out = String::from("'");
    for ch in text.chars() {
        match ch {
            '\\' => out.push_str("\\\\"),
            '\'' => out.push_str("\\'"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\x{:02x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('\'');
    out
}

pub fn button(text: &str, data: &str) -> Map<String, Value> {
    let mut row = Map::new();
    row.insert("text".into(), Value::String(text.to_string()));
    row.insert("callback_data".into(), Value::String(data.to_string()));
    row
}

pub fn button64(text: &str, data: &str) -> Map<String, Value> {
    button(text, &trunc_chars(data, 64))
}

pub fn sha_or_dash(sha: &str) -> String {
    if sha.is_empty() {
        "-".to_string()
    } else {
        sha.to_string()
    }
}

pub fn strip_vs16(text: &str) -> String {
    text.replace('\u{fe0f}', "")
}
