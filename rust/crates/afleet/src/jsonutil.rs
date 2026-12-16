//! Small JSON/text helpers that mirror Python `str` / truthiness / slicing.

use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{Map, Number, Value};

pub(crate) fn now_epoch() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

pub(crate) fn char_count(s: &str) -> usize {
    s.chars().count()
}

pub(crate) fn take_chars(s: &str, n: usize) -> &str {
    if n == 0 {
        return "";
    }
    match s.char_indices().nth(n) {
        Some((i, _)) => &s[..i],
        None => s,
    }
}

pub(crate) fn skip_chars(s: &str, n: usize) -> &str {
    match s.char_indices().nth(n) {
        Some((i, _)) => &s[i..],
        None => "",
    }
}

pub(crate) fn tail_chars(s: &str, n: usize) -> &str {
    let c = char_count(s);
    if n >= c {
        s
    } else {
        skip_chars(s, c - n)
    }
}

pub(crate) fn py_falsy(v: &Value) -> bool {
    match v {
        Value::Null => true,
        Value::Bool(b) => !b,
        Value::Number(n) => n.as_f64().map(|f| f == 0.0).unwrap_or(false),
        Value::String(s) => s.is_empty(),
        Value::Array(a) => a.is_empty(),
        Value::Object(o) => o.is_empty(),
    }
}

pub(crate) fn py_str(v: &Value) -> String {
    match v {
        Value::Null => "None".to_string(),
        Value::Bool(true) => "True".to_string(),
        Value::Bool(false) => "False".to_string(),
        Value::Number(n) => py_number_str(n),
        Value::String(s) => s.clone(),
        other => other.to_string(),
    }
}

fn py_number_str(n: &Number) -> String {
    if let Some(i) = n.as_i64() {
        return i.to_string();
    }
    if let Some(u) = n.as_u64() {
        return u.to_string();
    }
    if let Some(f) = n.as_f64() {
        return serde_json::to_string(&f).unwrap_or_else(|_| f.to_string());
    }
    n.to_string()
}

/// Python `str(value or "")` for JSON values.
pub(crate) fn py_str_or_empty(v: Option<&Value>) -> String {
    match v {
        Some(val) if !py_falsy(val) => py_str(val),
        _ => String::new(),
    }
}

pub(crate) fn py_int(v: &Value) -> Option<i64> {
    match v {
        Value::Bool(b) => Some(if *b { 1 } else { 0 }),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                Some(i)
            } else if let Some(u) = n.as_u64() {
                i64::try_from(u).ok()
            } else {
                n.as_f64().and_then(|f| {
                    if f.is_finite() {
                        Some(f as i64)
                    } else {
                        None
                    }
                })
            }
        }
        Value::String(s) => s.trim().parse::<i64>().ok(),
        _ => None,
    }
}

pub(crate) fn py_float(v: &Value) -> Option<f64> {
    match v {
        Value::Bool(b) => Some(if *b { 1.0 } else { 0.0 }),
        Value::Number(n) => n.as_f64(),
        Value::String(s) => s.trim().parse::<f64>().ok(),
        _ => None,
    }
}

pub(crate) fn f64_or(v: Option<&Value>, default: f64) -> f64 {
    v.and_then(py_float).unwrap_or(default)
}

pub(crate) fn as_map(v: Value) -> Map<String, Value> {
    match v {
        Value::Object(m) => m,
        _ => Map::new(),
    }
}

pub(crate) fn json_f64(n: f64) -> Value {
    Number::from_f64(n).map(Value::Number).unwrap_or(Value::Null)
}

pub(crate) fn fmt_commas_i64(n: i64) -> String {
    let neg = n < 0;
    let digits = n.unsigned_abs().to_string();
    let mut out = String::new();
    if neg {
        out.push('-');
    }
    let bytes = digits.as_bytes();
    for (i, b) in bytes.iter().enumerate() {
        if i > 0 && (bytes.len() - i).is_multiple_of(3) {
            out.push(',');
        }
        out.push(*b as char);
    }
    out
}

/// Python 3 round-half-to-even for finite values (autoclose bars).
/// Negative halfway cases move toward zero (`-0.5` -> `0`), matching Python banker's rounding.
pub fn py_round(x: f64) -> i64 {
    if !x.is_finite() {
        return 0;
    }
    let floor = x.floor();
    let diff = x - floor;
    if !(floor >= i64::MIN as f64 && floor <= i64::MAX as f64) {
        return 0;
    }
    let base = floor as i64;
    if (diff - 0.5).abs() < 1e-10 {
        if base % 2 == 0 {
            base
        } else {
            base.saturating_add(1)
        }
    } else {
        let rounded = x.round();
        if rounded >= i64::MIN as f64 && rounded <= i64::MAX as f64 {
            rounded as i64
        } else {
            0
        }
    }
}

pub(crate) fn read_json_value(path: &std::path::Path) -> Option<Value> {
    let text = std::fs::read_to_string(path).ok()?;
    serde_json::from_str(&text).ok()
}

pub(crate) fn read_json_map(path: &std::path::Path) -> Option<Map<String, Value>> {
    match read_json_value(path)? {
        Value::Object(m) => Some(m),
        _ => None,
    }
}
