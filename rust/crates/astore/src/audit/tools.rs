//! Tool-call rendering for session audits.

use atools_core::terminal::palette;
use serde_json::Value;

pub(crate) fn py_repr(v: &Value) -> String {
    match v {
        Value::String(s) => format!("'{s}'"),
        Value::Bool(true) => "True".into(),
        Value::Bool(false) => "False".into(),
        Value::Null => "None".into(),
        other => other.to_string(),
    }
}

pub fn truthy_line(v: &Value) -> Option<String> {
    match v {
        Value::Null => None,
        Value::Bool(false) => None,
        Value::Bool(true) => Some("True".into()),
        Value::Number(n) => {
            let zero = n.as_i64() == Some(0) || n.as_u64() == Some(0) || n.as_f64() == Some(0.0);
            if zero { None } else { Some(n.to_string()) }
        }
        Value::String(s) => {
            let t = s.trim();
            if t.is_empty() || t == "0" || t.eq_ignore_ascii_case("false") {
                None
            } else {
                Some(t.to_string())
            }
        }
        other => {
            let text = other.to_string();
            if text == "false" || text == "null" || text == "0" { None } else { Some(text) }
        }
    }
}

pub fn format_tool(name: &str, args: &Value) -> String {
    let c = palette();
    let Some(map) = args.as_object() else {
        let text = args.to_string();
        let clipped: String = text.chars().take(70).collect();
        return format!("{}⚙️ {name}{}: {clipped}", c.cyan, c.reset);
    };
    if name == "Shell" || map.contains_key("command") {
        let cmd = map.get("command").and_then(|v| v.as_str()).unwrap_or("");
        let lines: Vec<&str> = if cmd.is_empty() { Vec::new() } else { super::lines::py_splitlines(cmd) };
        let first = lines.first().copied().unwrap_or("");
        let extra = if lines.len() > 1 {
            format!(" {}(+{} lines){}", c.gray, lines.len() - 1, c.reset)
        } else {
            String::new()
        };
        let desc = map.get("description").and_then(|v| v.as_str()).unwrap_or("");
        let desc_tag = if desc.is_empty() { String::new() } else { format!(" {}[{desc}]{}", c.gray, c.reset) };
        let header = format!("{}${}{desc_tag} {}{first}{}{extra}", c.yellow, c.reset, c.bold, c.reset);
        if lines.len() > 1 {
            let preview = lines[1..].iter().map(|l| format!("    {}│{} {l}", c.gray, c.reset)).collect::<Vec<_>>().join("\n");
            return format!("{header}\n{preview}");
        }
        return header;
    }
    if name == "Read" || (map.contains_key("path") && name != "Write" && name != "StrReplace") {
        let path = map.get("path").and_then(|v| v.as_str()).unwrap_or("");
        let lines_spec = if map.contains_key("start_line") || map.contains_key("end_line") {
            let s = map.get("start_line").and_then(truthy_line).unwrap_or_else(|| "1".into());
            if let Some(e) = map.get("end_line").and_then(truthy_line) {
                format!(" {}lines {s}-{e}{}", c.gray, c.reset)
            } else {
                format!(" {}line {s}+{}", c.gray, c.reset)
            }
        } else {
            String::new()
        };
        return format!("{}📖 Read{} {path}{lines_spec}", c.cyan, c.reset);
    }
    if name == "Write" {
        let path = map.get("path").and_then(|v| v.as_str()).unwrap_or("");
        let content = map.get("contents").or_else(|| map.get("content")).and_then(|v| v.as_str()).unwrap_or("");
        let n = super::lines::py_line_count(content);
        let count = if n > 0 { format!(" {}+{n}{}", c.green, c.reset) } else { String::new() };
        return format!("{}📝 Edited{} {path}{count}", c.blue, c.reset);
    }
    if name == "StrReplace" {
        let path = map.get("path").and_then(|v| v.as_str()).unwrap_or("");
        let old_n = super::lines::py_line_count(
            map.get("old_string").or_else(|| map.get("old_str")).and_then(|v| v.as_str()).unwrap_or(""),
        );
        let new_n = super::lines::py_line_count(
            map.get("new_string").or_else(|| map.get("new_str")).and_then(|v| v.as_str()).unwrap_or(""),
        );
        return format!(
            "{}📝 Edited{} {path} {}+{new_n}{} {}-{old_n}{}",
            c.blue, c.reset, c.green, c.reset, c.red, c.reset
        );
    }
    if name == "Glob" {
        let pat = map.get("glob_pattern").or_else(|| map.get("pattern")).and_then(|v| v.as_str()).unwrap_or("");
        return format!("{}📁 Globbed{} \"{pat}\"", c.magenta, c.reset);
    }
    if name == "Grep" {
        let pat = map.get("pattern").and_then(|v| v.as_str()).unwrap_or("");
        return format!("{}🔍 Grepped{} \"{pat}\"", c.magenta, c.reset);
    }
    let items: Vec<String> = map
        .iter()
        .filter(|(k, _)| !matches!(k.as_str(), "contents" | "new_string" | "old_string" | "content"))
        .map(|(k, v)| {
            let r = py_repr(v);
            let clipped: String = r.chars().take(30).collect();
            format!("{k}={clipped}")
        })
        .collect();
    format!("{}⚙️ {name}{}: {}", c.cyan, c.reset, items.join(", "))
}

#[cfg(test)]
mod tests {
    use super::format_tool;
    use serde_json::json;

    #[test]
    fn tool_line_counts_follow_splitlines() {
        let write = format_tool("Write", &json!({"path": "a.rs", "contents": "one\ntwo\n"}));
        assert!(write.contains("+2"), "{write}");
        assert!(!write.contains("+3"), "{write}");

        let crlf = format_tool("Write", &json!({"path": "a.rs", "contents": "one\r\ntwo\r\n"}));
        assert!(crlf.contains("+2"), "{crlf}");

        let edit = format_tool(
            "StrReplace",
            &json!({"path": "a.rs", "old_string": "", "new_string": "one\n"}),
        );
        assert!(edit.contains("+1"), "{edit}");
        assert!(edit.contains("-0"), "{edit}");

        let shell = format_tool("Shell", &json!({"command": "echo ok\n"}));
        assert!(!shell.contains("(+"), "{shell}");
        assert!(shell.contains("echo ok"), "{shell}");
    }
}

