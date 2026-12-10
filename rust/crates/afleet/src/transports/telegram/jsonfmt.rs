//! Pretty JSON that follows `json.dumps(..., indent=2, sort_keys=True)`.

use serde_json::Value;

use crate::notifiers::python_json_dumps;

pub fn dumps_indent(value: &Value, indent: usize, sort_keys: bool) -> String {
    let mut out = String::new();
    write_val(value, indent, sort_keys, 0, &mut out);
    out
}

fn pad(out: &mut String, n: usize) {
    for _ in 0..n {
        out.push(' ');
    }
}

fn write_val(value: &Value, indent: usize, sort_keys: bool, depth: usize, out: &mut String) {
    match value {
        Value::Object(map) if map.is_empty() => out.push_str("{}"),
        Value::Array(items) if items.is_empty() => out.push_str("[]"),
        Value::Object(map) => {
            let mut keys: Vec<&String> = map.keys().collect();
            if sort_keys {
                keys.sort();
            }
            out.push_str("{\n");
            for (i, key) in keys.iter().enumerate() {
                if i > 0 {
                    out.push_str(",\n");
                }
                pad(out, (depth + 1) * indent);
                out.push_str(&python_json_dumps(&Value::String((*key).clone())));
                out.push_str(": ");
                write_val(&map[*key], indent, sort_keys, depth + 1, out);
            }
            out.push('\n');
            pad(out, depth * indent);
            out.push('}');
        }
        Value::Array(items) => {
            out.push_str("[\n");
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.push_str(",\n");
                }
                pad(out, (depth + 1) * indent);
                write_val(item, indent, sort_keys, depth + 1, out);
            }
            out.push('\n');
            pad(out, depth * indent);
            out.push(']');
        }
        other => out.push_str(&python_json_dumps(other)),
    }
}
