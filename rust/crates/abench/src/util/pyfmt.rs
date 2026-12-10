//! Python `str` / `repr` / `json.dumps` formatting used by reports and dry-runs.

use serde_json::{Map, Number, Value};

pub(crate) fn py_truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().map(|f| f != 0.0).unwrap_or(true),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

pub(crate) fn py_str(v: &Value) -> String {
    match v {
        Value::Null => "None".into(),
        Value::Bool(true) => "True".into(),
        Value::Bool(false) => "False".into(),
        Value::Number(n) => n.to_string(),
        Value::String(s) => s.clone(),
        other => py_repr(other),
    }
}

pub(crate) fn py_repr(v: &Value) -> String {
    match v {
        Value::Null => "None".into(),
        Value::Bool(true) => "True".into(),
        Value::Bool(false) => "False".into(),
        Value::Number(n) => n.to_string(),
        Value::String(s) => py_str_repr(s),
        Value::Array(items) => {
            let parts: Vec<String> = items.iter().map(py_repr).collect();
            format!("[{}]", parts.join(", "))
        }
        Value::Object(map) => {
            let parts: Vec<String> = map
                .iter()
                .map(|(k, val)| format!("{}: {}", py_str_repr(k), py_repr(val)))
                .collect();
            format!("{{{}}}", parts.join(", "))
        }
    }
}

pub(crate) fn py_str_repr(s: &str) -> String {
    let quote = if s.contains('\'') && !s.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut out = String::with_capacity(s.len() + 2);
    out.push(quote);
    for c in s.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == quote => {
                out.push('\\');
                out.push(quote);
            }
            c if c.is_control() || c == '\u{7f}' => {
                let u = c as u32;
                if u < 0x100 {
                    out.push_str(&format!("\\x{u:02x}"));
                } else if u <= 0xFFFF {
                    out.push_str(&format!("\\u{u:04x}"));
                } else {
                    out.push_str(&format!("\\U{u:08x}"));
                }
            }
            c => out.push(c),
        }
    }
    out.push(quote);
    out
}

pub(crate) fn py_list_strings(items: &[String]) -> String {
    let parts: Vec<String> = items.iter().map(|s| py_str_repr(s)).collect();
    format!("[{}]", parts.join(", "))
}

pub(crate) fn py_tuple_strs(items: &[String]) -> String {
    if items.len() == 1 {
        format!("({},)", py_str_repr(&items[0]))
    } else {
        let parts: Vec<String> = items.iter().map(|s| py_str_repr(s)).collect();
        format!("({})", parts.join(", "))
    }
}

pub(crate) fn py_int(v: &Value) -> Result<i64, String> {
    match v {
        Value::Bool(true) => Ok(1),
        Value::Bool(false) => Ok(0),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                Ok(i)
            } else if let Some(u) = n.as_u64() {
                i64::try_from(u).map_err(|_| format!("int overflow: {u}"))
            } else if let Some(f) = n.as_f64() {
                if f.is_finite() {
                    Ok(f.trunc() as i64)
                } else {
                    Err("cannot convert non-finite float to int".into())
                }
            } else {
                Err("invalid number for int()".into())
            }
        }
        Value::String(s) => s
            .parse::<i64>()
            .map_err(|_| format!("invalid literal for int() with base 10: {s}")),
        Value::Null => Err(
            "int() argument must be a string, a bytes-like object or a real number, not 'NoneType'"
                .into(),
        ),
        other => Err(format!(
            "int() argument must be a real number, not {}",
            py_repr(other)
        )),
    }
}

pub(crate) fn py_float(v: &Value) -> Result<f64, String> {
    match v {
        Value::Bool(true) => Ok(1.0),
        Value::Bool(false) => Ok(0.0),
        Value::Number(n) => n
            .as_f64()
            .ok_or_else(|| "could not convert to float".into()),
        Value::String(s) => s
            .parse::<f64>()
            .map_err(|_| format!("could not convert string to float: '{s}'")),
        Value::Null => {
            Err("float() argument must be a string or a real number, not 'NoneType'".into())
        }
        other => Err(format!("float() argument invalid: {}", py_repr(other))),
    }
}

/// Python 3 `round(n, ndigits)` (half to even).
pub(crate) fn round_digits(n: f64, digits: i32) -> f64 {
    if !n.is_finite() {
        return n;
    }
    let factor = 10f64.powi(digits);
    let shifted = n * factor;
    let neg = shifted.is_sign_negative();
    let abs = shifted.abs();
    let floor = abs.floor();
    let frac = abs - floor;
    let mut rounded = if (frac - 0.5).abs() <= 1e-8 {
        if (floor as i64) % 2 == 0 {
            floor
        } else {
            floor + 1.0
        }
    } else if frac > 0.5 {
        floor + 1.0
    } else {
        floor
    };
    if neg {
        rounded = -rounded;
    }
    rounded / factor
}

pub(crate) fn py_splitlines(s: &str) -> Vec<&str> {
    if s.is_empty() {
        return Vec::new();
    }
    let bytes = s.as_bytes();
    let mut lines = Vec::new();
    let mut start = 0usize;
    let mut i = 0usize;
    while i < bytes.len() {
        let (is_break, width) = split_break(bytes, i);
        if is_break {
            lines.push(&s[start..i]);
            i += width;
            start = i;
        } else {
            i += 1;
        }
    }
    if start < s.len() {
        lines.push(&s[start..]);
    }
    lines
}

fn split_break(bytes: &[u8], i: usize) -> (bool, usize) {
    let c = bytes[i];
    if c == b'\n' || c == 0x0b || c == 0x0c || (0x1c..=0x1e).contains(&c) {
        return (true, 1);
    }
    if c == b'\r' {
        if i + 1 < bytes.len() && bytes[i + 1] == b'\n' {
            return (true, 2);
        }
        return (true, 1);
    }
    if c == 0xC2 && i + 1 < bytes.len() && bytes[i + 1] == 0x85 {
        return (true, 2);
    }
    if c == 0xE2
        && i + 2 < bytes.len()
        && bytes[i + 1] == 0x80
        && (bytes[i + 2] == 0xA8 || bytes[i + 2] == 0xA9)
    {
        return (true, 3);
    }
    (false, 1)
}

pub(crate) fn py_json_dumps(v: &Value) -> String {
    let mut out = String::new();
    write_json(&mut out, v);
    out
}

pub(crate) fn py_json_dumps_pretty(v: &Value) -> String {
    let mut out = String::new();
    write_json_pretty(&mut out, v, 0);
    out
}

fn write_json(out: &mut String, v: &Value) {
    match v {
        Value::Null => out.push_str("null"),
        Value::Bool(true) => out.push_str("true"),
        Value::Bool(false) => out.push_str("false"),
        Value::Number(n) => push_number(out, n),
        Value::String(s) => push_json_string(out, s),
        Value::Array(items) => {
            out.push('[');
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.push_str(", ");
                }
                write_json(out, item);
            }
            out.push(']');
        }
        Value::Object(map) => {
            out.push('{');
            for (i, (k, val)) in map.iter().enumerate() {
                if i > 0 {
                    out.push_str(", ");
                }
                push_json_string(out, k);
                out.push_str(": ");
                write_json(out, val);
            }
            out.push('}');
        }
    }
}

fn write_json_pretty(out: &mut String, v: &Value, indent: usize) {
    match v {
        Value::Array(items) if items.is_empty() => out.push_str("[]"),
        Value::Array(items) => {
            out.push_str("[\n");
            for (i, item) in items.iter().enumerate() {
                pad(out, indent + 1);
                write_json_pretty(out, item, indent + 1);
                if i + 1 != items.len() {
                    out.push(',');
                }
                out.push('\n');
            }
            pad(out, indent);
            out.push(']');
        }
        Value::Object(map) if map.is_empty() => out.push_str("{}"),
        Value::Object(map) => {
            out.push_str("{\n");
            let len = map.len();
            for (i, (k, val)) in map.iter().enumerate() {
                pad(out, indent + 1);
                push_json_string(out, k);
                out.push_str(": ");
                write_json_pretty(out, val, indent + 1);
                if i + 1 != len {
                    out.push(',');
                }
                out.push('\n');
            }
            pad(out, indent);
            out.push('}');
        }
        other => write_json(out, other),
    }
}

fn pad(out: &mut String, n: usize) {
    for _ in 0..n {
        out.push_str("  ");
    }
}

fn push_number(out: &mut String, n: &Number) {
    if let Some(i) = n.as_i64() {
        out.push_str(&i.to_string());
    } else if let Some(u) = n.as_u64() {
        out.push_str(&u.to_string());
    } else if let Some(f) = n.as_f64() {
        out.push_str(&json_float(f));
    }
}

pub(crate) fn json_float(f: f64) -> String {
    if f.is_nan() {
        return "NaN".into();
    }
    if f.is_infinite() {
        return if f.is_sign_negative() {
            "-Infinity".into()
        } else {
            "Infinity".into()
        };
    }
    let mut s = format!("{f:?}");
    if !s.contains('.') && !s.contains('e') && !s.contains('E') {
        s.push_str(".0");
    }
    if let Some(pos) = s.find(['e', 'E']) {
        let mant = &s[..pos];
        let exp: i32 = s[pos + 1..].parse().unwrap_or(0);
        let mut mant = mant.to_string();
        if !mant.contains('.') {
            mant.push_str(".0");
        }
        s = format!("{mant}e{exp:+}");
    }
    s
}

fn push_json_string(out: &mut String, s: &str) {
    out.push('"');
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\u{0008}' => out.push_str("\\b"),
            '\u{000c}' => out.push_str("\\f"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c if (c as u32) > 0x7F => push_non_ascii(out, c as u32),
            c => out.push(c),
        }
    }
    out.push('"');
}

fn push_non_ascii(out: &mut String, u: u32) {
    if u <= 0xFFFF {
        out.push_str(&format!("\\u{u:04x}"));
        return;
    }
    let v = u - 0x10000;
    let hi = 0xD800 + (v >> 10);
    let lo = 0xDC00 + (v & 0x3FF);
    out.push_str(&format!("\\u{hi:04x}\\u{lo:04x}"));
}

pub(crate) fn obj_pairs(pairs: Vec<(&str, Value)>) -> Value {
    let mut map = Map::new();
    for (k, v) in pairs {
        map.insert(k.to_string(), v);
    }
    Value::Object(map)
}

pub(crate) fn num_i(i: i64) -> Value {
    Value::Number(i.into())
}

pub(crate) fn num_f(f: f64) -> Value {
    Number::from_f64(f)
        .map(Value::Number)
        .unwrap_or(Value::Null)
}
