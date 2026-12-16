//! Bounded text extraction for `--list` metadata rows.
//!
//! Full message JSON and transcript bodies are not retained. Callers pass a
//! short prefix (or a capped line) and receive at most [`LIST_QUERY_CAP`] chars.

use std::fs::File;
use std::io::{BufRead, BufReader};
use std::path::Path;

use rusqlite::Connection;
use serde_json::Value;

use super::text::clean_text;

const LIGHT_SESSION_COLS: &[&str] = &[
    "id",
    "name",
    "working_dir",
    "created_at",
    "updated_at",
    "provider_name",
    "accumulated_input_tokens",
    "input_tokens",
    "accumulated_output_tokens",
    "output_tokens",
    "accumulated_cache_read_tokens",
    "cache_read_tokens",
    "accumulated_total_tokens",
    "total_tokens",
    "accumulated_cost",
];

fn quote_ident(name: &str) -> String {
    format!("\"{}\"", name.replace('"', "\"\""))
}

fn table_columns(conn: &Connection, table: &str) -> Option<Vec<String>> {
    let sql = format!("PRAGMA table_info({})", quote_ident(table));
    let mut stmt = conn.prepare(&sql).ok()?;
    let rows = stmt.query_map([], |row| row.get::<_, String>(1)).ok()?;
    let mut out = Vec::new();
    for name in rows {
        out.push(name.ok()?);
    }
    Some(out)
}

/// Listing needs header fields only. Large session blobs stay in SQLite.
pub(crate) fn light_session_sql(conn: &Connection) -> Option<String> {
    let cols = table_columns(conn, "sessions")?;
    if cols.is_empty() {
        return None;
    }
    let has = |name: &str| cols.iter().any(|col| col == name);
    let mut parts: Vec<String> = LIGHT_SESSION_COLS
        .iter()
        .copied()
        .filter(|name| has(name))
        .map(quote_ident)
        .collect();
    if has("model_config_json") {
        let quoted = quote_ident("model_config_json");
        parts.push(format!("substr({quoted}, 1, 8192) AS {quoted}"));
    }
    if parts.is_empty() {
        return None;
    }
    Some(format!(
        "SELECT {} FROM sessions WHERE session_type = 'user' ORDER BY updated_at DESC, created_at DESC",
        parts.join(", ")
    ))
}

pub(crate) const LIST_QUERY_CAP: usize = 240;

pub(crate) fn cap_list_query(text: &str) -> String {
    text.chars().take(LIST_QUERY_CAP).collect()
}

pub(crate) fn cap_flat_query(text: &str) -> String {
    let flat = text.replace('\n', " ");
    cap_list_query(flat.trim())
}

/// Recover a text field when a SQL `substr` cut the JSON before it closed.
pub(crate) fn salvage_text_query(content: &str) -> String {
    if serde_json::from_str::<Value>(content).is_ok() {
        return String::new();
    }
    json_key_string(content, "text")
        .map(|raw| cap_flat_query(&raw))
        .filter(|query| !query.is_empty())
        .unwrap_or_default()
}

pub(crate) fn list_first_user_query(path: &Path) -> String {
    let Ok(file) = File::open(path) else {
        return String::new();
    };
    let mut reader = BufReader::new(file);
    while let Some((line, complete)) = read_line_prefix(&mut reader, 16 * 1024) {
        if line.is_empty() {
            continue;
        }
        if let Some(query) = user_query_from_line(&line, complete) {
            return query;
        }
    }
    String::new()
}

fn user_query_from_line(line: &str, complete: bool) -> Option<String> {
    if complete {
        let Value::Object(entry) = serde_json::from_str::<Value>(line).ok()? else {
            return None;
        };
        let role = entry.get("role").and_then(|v| v.as_str()).unwrap_or("").to_lowercase();
        if role != "user" && role != "human" {
            return None;
        }
        let query = clean_text(entry.get("message").or_else(|| entry.get("content")).unwrap_or(&Value::Null));
        if query.is_empty() {
            return None;
        }
        return Some(cap_list_query(&query));
    }
    if !prefix_role_is_user(line) {
        return None;
    }
    let raw = json_key_string(line, "text")
        .or_else(|| json_key_string(line, "content"))
        .or_else(|| json_key_string(line, "message"))?;
    let query = clean_text(&Value::String(raw));
    if query.is_empty() {
        None
    } else {
        Some(cap_list_query(&query))
    }
}

fn prefix_role_is_user(line: &str) -> bool {
    let lower = line.to_ascii_lowercase();
    let Some(idx) = lower.find("\"role\"") else {
        return false;
    };
    let rest = lower[idx + 6..].trim_start();
    let Some(rest) = rest.strip_prefix(':') else {
        return false;
    };
    let rest = rest.trim_start();
    rest.starts_with("\"user\"") || rest.starts_with("\"human\"")
}

fn json_key_string(content: &str, key: &str) -> Option<String> {
    let pattern = format!("\"{key}\"");
    let mut from = 0;
    while let Some(rel) = content[from..].find(&pattern) {
        let after = from + rel + pattern.len();
        let rest = content[after..].trim_start();
        if let Some(rest) = rest.strip_prefix(':') {
            let rest = rest.trim_start();
            if rest.starts_with('"') {
                return json_string_at(rest);
            }
        }
        from = after;
    }
    None
}

fn json_string_at(s: &str) -> Option<String> {
    let bytes = s.as_bytes();
    if bytes.first() != Some(&b'"') {
        return None;
    }
    let mut out = String::new();
    let mut i = 1;
    while i < bytes.len() {
        if out.chars().count() >= LIST_QUERY_CAP {
            return Some(out);
        }
        match bytes[i] {
            b'\\' => {
                if i + 1 >= bytes.len() {
                    break;
                }
                match bytes[i + 1] {
                    b'n' => out.push('\n'),
                    b't' => out.push('\t'),
                    b'r' => out.push('\r'),
                    b'"' => out.push('"'),
                    b'\\' => out.push('\\'),
                    b'/' => out.push('/'),
                    b'u' if i + 5 < bytes.len() => {
                        let hexb = &bytes[i + 2..i + 6];
                        if hexb.iter().all(|b| b.is_ascii_hexdigit()) {
                            if let Ok(hex) = std::str::from_utf8(hexb) {
                                if let Ok(cp) = u32::from_str_radix(hex, 16) {
                                    if let Some(ch) = char::from_u32(cp) {
                                        out.push(ch);
                                    }
                                }
                            }
                            i += 6;
                            continue;
                        }
                        out.push('u');
                        i += 2;
                        continue;
                    }
                    other => out.push(other as char),
                }
                i += 2;
            }
            b'"' => return Some(out),
            _ => {
                let ch = s[i..].chars().next()?;
                out.push(ch);
                i += ch.len_utf8();
            }
        }
    }
    if out.is_empty() { None } else { Some(out) }
}

fn read_line_prefix(reader: &mut BufReader<File>, cap: usize) -> Option<(String, bool)> {
    let mut stored = Vec::new();
    let mut truncated = false;
    let mut saw_any = false;
    loop {
        let (newline, len) = {
            let buf = reader.fill_buf().ok()?;
            if buf.is_empty() {
                if !saw_any {
                    return None;
                }
                return Some((String::from_utf8_lossy(&stored).into_owned(), !truncated));
            }
            saw_any = true;
            if let Some(nl) = buf.iter().position(|byte| *byte == b'\n') {
                let room = cap.saturating_sub(stored.len());
                if nl > room {
                    truncated = true;
                    stored.extend_from_slice(&buf[..room]);
                } else {
                    stored.extend_from_slice(&buf[..nl]);
                }
                (Some(nl), buf.len())
            } else {
                let room = cap.saturating_sub(stored.len());
                if buf.len() > room {
                    truncated = true;
                    stored.extend_from_slice(&buf[..room]);
                } else {
                    stored.extend_from_slice(buf);
                }
                (None, buf.len())
            }
        };
        if let Some(nl) = newline {
            reader.consume(nl + 1);
            return Some((String::from_utf8_lossy(&stored).into_owned(), !truncated));
        }
        reader.consume(len);
    }
}
