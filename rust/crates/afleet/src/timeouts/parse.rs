//! Comment stripping and timer JSON validation.

use std::collections::HashMap;
use std::path::Path;

use serde_json::Value;

use super::error::TimersConfigError;
use super::model::{field_kind, FieldKind, TimeoutVal};

fn known_group(name: &str) -> bool {
    matches!(name, "ui" | "daemon" | "transport")
}

pub fn strip_json_comments(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let n = chars.len();
    let mut out = String::new();
    let mut i = 0usize;
    let mut in_str = false;
    let mut esc = false;
    while i < n {
        let ch = chars[i];
        if in_str {
            out.push(ch);
            if esc {
                esc = false;
            } else if ch == '\\' {
                esc = true;
            } else if ch == '"' {
                in_str = false;
            }
            i += 1;
            continue;
        }
        if ch == '"' {
            in_str = true;
            out.push(ch);
            i += 1;
            continue;
        }
        if ch == '/' && i + 1 < n && chars[i + 1] == '/' {
            i += 2;
            while i < n && chars[i] != '\n' {
                i += 1;
            }
            continue;
        }
        if ch == '/' && i + 1 < n && chars[i + 1] == '*' {
            i += 2;
            while i + 1 < n && !(chars[i] == '*' && chars[i + 1] == '/') {
                if chars[i] == '\n' {
                    out.push('\n');
                }
                i += 1;
            }
            i += 2;
            continue;
        }
        out.push(ch);
        i += 1;
    }
    out
}

fn repr_val(val: &Value) -> String {
    match val {
        Value::String(s) => format!("'{s}'"),
        Value::Bool(true) => "True".to_string(),
        Value::Bool(false) => "False".to_string(),
        Value::Null => "None".to_string(),
        other => other.to_string(),
    }
}

fn cast_value(key: &str, val: &Value, path: &Path) -> Result<TimeoutVal, TimersConfigError> {
    if val.is_boolean() || val.is_null() {
        return Err(TimersConfigError::Contract(format!(
            "{}: invalid value for '{key}': {}",
            path.display(),
            repr_val(val)
        )));
    }
    let kind = field_kind(key).ok_or_else(|| {
        TimersConfigError::Contract(format!("{}: unknown timer key '{key}'", path.display()))
    })?;
    match kind {
        FieldKind::Int => parse_int(key, val, path).map(TimeoutVal::Int),
        FieldKind::Float => parse_float(key, val, path).map(TimeoutVal::Float),
    }
}

fn bad(path: &Path, key: &str, val: &Value) -> TimersConfigError {
    TimersConfigError::Contract(format!(
        "{}: invalid value for '{key}': {}",
        path.display(),
        repr_val(val)
    ))
}

const FLOAT_MAX_S: f64 = 31_536_000.0;
const TTL_HOURS_MIN: f64 = -1.0e9;
const TTL_HOURS_MAX: f64 = 876_000.0;
const INT_MAX_S: i64 = 3_600;

fn int_in_range(n: i64) -> bool {
    (0..=INT_MAX_S).contains(&n)
}

fn float_in_range(key: &str, f: f64) -> bool {
    if !f.is_finite() {
        return false;
    }
    if key == "topic_ttl_hours" {
        (TTL_HOURS_MIN..=TTL_HOURS_MAX).contains(&f)
    } else {
        (0.0..=FLOAT_MAX_S).contains(&f)
    }
}

fn integral_f64(f: f64) -> Option<i64> {
    if !f.is_finite() || f < 0.0 || f > INT_MAX_S as f64 {
        return None;
    }
    if f.fract().abs() > 1e-9 {
        return None;
    }
    Some(f as i64)
}

fn parse_int(key: &str, val: &Value, path: &Path) -> Result<i64, TimersConfigError> {
    let n = match val {
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                i
            } else if let Some(u) = n.as_u64() {
                i64::try_from(u).map_err(|_| bad(path, key, val))?
            } else if let Some(f) = n.as_f64() {
                integral_f64(f).ok_or_else(|| bad(path, key, val))?
            } else {
                return Err(bad(path, key, val));
            }
        }
        Value::String(s) => s.trim().parse::<i64>().map_err(|_| bad(path, key, val))?,
        _ => return Err(bad(path, key, val)),
    };
    if int_in_range(n) {
        Ok(n)
    } else {
        Err(bad(path, key, val))
    }
}

fn parse_float(key: &str, val: &Value, path: &Path) -> Result<f64, TimersConfigError> {
    let f = match val {
        Value::Number(n) => n.as_f64().ok_or_else(|| bad(path, key, val))?,
        Value::String(s) => s.trim().parse::<f64>().map_err(|_| bad(path, key, val))?,
        _ => return Err(bad(path, key, val)),
    };
    if float_in_range(key, f) {
        Ok(f)
    } else {
        Err(bad(path, key, val))
    }
}

/// Finite, non-negative sleep capped at one year. Non-finite inputs become a zero duration
/// so `Duration::from_secs_f64` cannot abort the daemon.
pub fn safe_duration_f64(secs: f64) -> std::time::Duration {
    if !secs.is_finite() || secs <= 0.0 {
        return std::time::Duration::from_secs(0);
    }
    std::time::Duration::from_secs_f64(secs.min(FLOAT_MAX_S))
}

pub(crate) fn flatten_and_validate(
    raw: &Value,
    path: &Path,
) -> Result<HashMap<String, TimeoutVal>, TimersConfigError> {
    let obj = raw.as_object().ok_or_else(|| {
        TimersConfigError::Contract(format!("{}: root JSON value must be an object", path.display()))
    })?;
    let mut out = HashMap::new();
    for (k, v) in obj {
        if let Some(sub) = v.as_object() {
            if !known_group(k) {
                return Err(TimersConfigError::Contract(format!(
                    "{}: unknown timer group '{k}'",
                    path.display()
                )));
            }
            for (sub_k, sub_v) in sub {
                if field_kind(sub_k).is_none() {
                    return Err(TimersConfigError::Contract(format!(
                        "{}: unknown timer key {k}.'{sub_k}'",
                        path.display()
                    )));
                }
                out.insert(sub_k.clone(), cast_value(sub_k, sub_v, path)?);
            }
        } else if field_kind(k).is_some() {
            out.insert(k.clone(), cast_value(k, v, path)?);
        } else {
            return Err(TimersConfigError::Contract(format!(
                "{}: unknown timer key '{k}'",
                path.display()
            )));
        }
    }
    Ok(out)
}

pub(crate) fn parse_env_value(key: &str, raw: &str) -> Result<TimeoutVal, TimersConfigError> {
    let kind = field_kind(key).ok_or_else(|| {
        TimersConfigError::Ambiguous(format!("Unknown fleet timeout: '{key}'"))
    })?;
    let trimmed = raw.trim();
    match kind {
        FieldKind::Int => {
            let n = trimmed.parse::<i64>().map_err(|_| {
                TimersConfigError::Contract(format!("Invalid env var ATOOLS_FLEET_{}={raw:?}", key.to_uppercase()))
            })?;
            if int_in_range(n) {
                Ok(TimeoutVal::Int(n))
            } else {
                Err(TimersConfigError::Contract(format!(
                    "Invalid env var ATOOLS_FLEET_{}={raw:?}",
                    key.to_uppercase()
                )))
            }
        }
        FieldKind::Float => {
            let f = trimmed.parse::<f64>().map_err(|_| {
                TimersConfigError::Contract(format!("Invalid env var ATOOLS_FLEET_{}={raw:?}", key.to_uppercase()))
            })?;
            if float_in_range(key, f) {
                Ok(TimeoutVal::Float(f))
            } else {
                Err(TimersConfigError::Contract(format!(
                    "Invalid env var ATOOLS_FLEET_{}={raw:?}",
                    key.to_uppercase()
                )))
            }
        }
    }
}
