//! Timestamp, model, and transcript text cleanup helpers.

use std::fs::File;
use std::io::{BufReader, Read};
use std::path::Path;
use std::sync::OnceLock;

use regex::Regex;
use serde_json::Value;

use crate::storage::primitives::parse_utc_to_epoch;

const WEEKDAYS: [&str; 7] = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS: [&str; 12] = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
];

fn utc_paren_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)\(UTC\)").expect("valid utc paren regex"))
}

fn timestamp_tag_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?s)<timestamp>.*?</timestamp>").expect("valid timestamp regex"))
}

fn user_query_tag_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"</?user_query>").expect("valid user_query regex"))
}

fn tool_use_payload_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r#"(?i)['"]type['"]\s*:\s*['"]tool_use['"]"#).expect("valid tool_use regex")
    })
}

fn civil_from_days(days: i64) -> (i64, i64, i64) {
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = y + if m <= 2 { 1 } else { 0 };
    (year, m, d)
}

struct UtcParts {
    year: i64,
    month: i64,
    day: i64,
    hour: i64,
    minute: i64,
    second: i64,
    weekday: usize,
}

fn parts_from_ms(ms: i64) -> UtcParts {
    let secs = ms.div_euclid(1000);
    let days = secs.div_euclid(86_400);
    let rem = secs.rem_euclid(86_400);
    let (year, month, day) = civil_from_days(days);
    UtcParts {
        year,
        month,
        day,
        hour: rem / 3_600,
        minute: (rem % 3_600) / 60,
        second: rem % 60,
        weekday: (days + 4).rem_euclid(7) as usize,
    }
}

pub fn parse_embedded_timestamp(raw_str: &str) -> Option<i64> {
    if raw_str.trim().is_empty() {
        return None;
    }
    let cleaned = utc_paren_re().replace_all(raw_str, " ");
    let cleaned = cleaned.trim();
    for candidate in [cleaned.to_string(), cleaned.replace('Z', "+00:00")] {
        if let Some(secs) = parse_utc_to_epoch(Some(&Value::String(candidate))) {
            return Some((secs * 1000.0).round() as i64);
        }
    }
    None
}

/// Scan a transcript for `<timestamp>` tags without retaining message bodies.
pub fn stream_embedded_timestamps(path: &Path) -> Vec<i64> {
    const OPEN: &[u8] = b"<timestamp>";
    const CLOSE: &[u8] = b"</timestamp>";
    let Ok(file) = File::open(path) else {
        return Vec::new();
    };
    let mut reader = BufReader::new(file);
    let mut window = Vec::new();
    let mut out = Vec::new();
    let mut buf = [0u8; 8192];
    loop {
        let n = match reader.read(&mut buf) {
            Ok(0) => break,
            Ok(n) => n,
            Err(_) => break,
        };
        window.extend_from_slice(&buf[..n]);
        drain_timestamp_window(&mut window, &mut out, OPEN, CLOSE);
    }
    drain_timestamp_window(&mut window, &mut out, OPEN, CLOSE);
    out
}

fn drain_timestamp_window(window: &mut Vec<u8>, out: &mut Vec<i64>, open: &[u8], close: &[u8]) {
    loop {
        let Some(start) = find_bytes(window, open) else {
            let keep = suffix_prefix(window, open);
            if window.len() > keep {
                window.drain(..window.len() - keep);
            }
            return;
        };
        let after = start + open.len();
        if let Some(rel) = find_bytes(&window[after..], close) {
            if let Ok(text) = std::str::from_utf8(&window[after..after + rel]) {
                if let Some(ms) = parse_embedded_timestamp(text.trim()) {
                    out.push(ms);
                }
            }
            let consumed = after + rel + close.len();
            window.drain(..consumed);
            continue;
        }
        if window.len().saturating_sub(after) > 512 {
            window.drain(..=start);
            continue;
        }
        if start > 0 {
            window.drain(..start);
        }
        return;
    }
}

fn find_bytes(hay: &[u8], needle: &[u8]) -> Option<usize> {
    if needle.is_empty() || hay.len() < needle.len() {
        return None;
    }
    hay.windows(needle.len()).position(|win| win == needle)
}

fn suffix_prefix(hay: &[u8], needle: &[u8]) -> usize {
    let max = needle.len().saturating_sub(1).min(hay.len());
    for len in (1..=max).rev() {
        if hay.ends_with(&needle[..len]) {
            return len;
        }
    }
    0
}

pub fn format_minute_utc(ms: Option<i64>) -> String {
    let Some(ms) = ms.filter(|v| *v != 0) else {
        return "N/A".to_string();
    };
    let p = parts_from_ms(ms);
    let mon = MONTHS.get((p.month - 1) as usize).copied().unwrap_or("???");
    let wd = WEEKDAYS.get(p.weekday).copied().unwrap_or("???");
    format!("{wd}, {mon} {:02}, {} · {:02}:{:02} UTC", p.day, p.year, p.hour, p.minute)
}

pub fn format_pretty_utc(ms: Option<i64>) -> String {
    let Some(ms) = ms.filter(|v| *v != 0) else {
        return "N/A".to_string();
    };
    let p = parts_from_ms(ms);
    let mon = MONTHS.get((p.month - 1) as usize).copied().unwrap_or("???");
    let wd = WEEKDAYS.get(p.weekday).copied().unwrap_or("???");
    if p.second > 0 {
        format!(
            "{wd}, {mon} {:02}, {} · {:02}:{:02}:{:02} UTC",
            p.day, p.year, p.hour, p.minute, p.second
        )
    } else {
        format!(
            "{wd}, {mon} {:02}, {} · {:02}:{:02} UTC",
            p.day, p.year, p.hour, p.minute
        )
    }
}

pub fn format_table_clock(ms: Option<i64>) -> String {
    let Some(ms) = ms.filter(|v| *v != 0) else {
        return "N/A".to_string();
    };
    let p = parts_from_ms(ms);
    format!("{:02}:{:02}", p.hour, p.minute)
}

pub fn format_table_utc(ms: Option<i64>) -> String {
    let Some(ms) = ms.filter(|v| *v != 0) else {
        return "N/A".to_string();
    };
    let p = parts_from_ms(ms);
    let mon = MONTHS.get((p.month - 1) as usize).copied().unwrap_or("???");
    format!("{mon} {:02}", p.day)
}

pub fn display_model(model: &str) -> String {
    let raw = model.trim();
    let raw = if raw.is_empty() { "-" } else { raw };
    if raw.eq_ignore_ascii_case("default") {
        "auto".to_string()
    } else {
        raw.to_string()
    }
}

pub fn is_tool_block(block: &Value) -> bool {
    let Some(map) = block.as_object() else {
        return false;
    };
    let btype = map.get("type").and_then(|v| v.as_str()).unwrap_or("");
    if matches!(btype, "tool_use" | "tool_call" | "tool_result") {
        return true;
    }
    map.contains_key("input") && map.get("name").and_then(|v| v.as_str()).is_some()
}

pub fn looks_like_tool_payload(text: &str) -> bool {
    let head: String = text.trim_start().chars().take(240).collect();
    if head.is_empty() {
        return false;
    }
    if tool_use_payload_re().is_match(&head) {
        return true;
    }
    head.starts_with('{') && head.contains("tool_use")
}

pub fn clean_text(raw: &Value) -> String {
    let mut cur = raw.clone();
    for _ in 0..24 {
        match cur {
            Value::Object(map) => {
                if is_tool_block(&Value::Object(map.clone())) {
                    cur = Value::String(String::new());
                    break;
                }
                cur = map
                    .get("content")
                    .or_else(|| map.get("text"))
                    .or_else(|| map.get("message"))
                    .cloned()
                    .unwrap_or_else(|| Value::String(String::new()));
            }
            Value::Array(items) => {
                let mut bits = Vec::new();
                for b in items {
                    if is_tool_block(&b) {
                        continue;
                    }
                    match b {
                        Value::Object(m) => {
                            if let Some(piece) = m
                                .get("text")
                                .or_else(|| m.get("content"))
                                .and_then(|v| v.as_str())
                            {
                                if !piece.trim().is_empty() {
                                    bits.push(piece.to_string());
                                }
                            }
                        }
                        Value::String(s) if !s.trim().is_empty() => bits.push(s),
                        _ => {}
                    }
                }
                cur = Value::String(bits.join("\n"));
                break;
            }
            other => {
                cur = other;
                break;
            }
        }
    }
    let mut text = match cur {
        Value::String(s) => s,
        Value::Null => String::new(),
        other => other.to_string(),
    };
    text = timestamp_tag_re().replace_all(&text, "").into_owned();
    text = user_query_tag_re().replace_all(&text, "").into_owned();
    if let Some(idx) = text.find("Context / Input:") {
        text.truncate(idx);
    }
    text.trim().to_string()
}

pub fn clean_text_str(raw: &str) -> String {
    clean_text(&Value::String(raw.to_string()))
}

#[cfg(test)]
mod tests {
    use super::{clean_text, display_model, format_table_clock, looks_like_tool_payload, parse_embedded_timestamp};
    use serde_json::json;

    #[test]
    fn parses_transcript_text_and_skips_tool_blocks() {
        let user = json!({
            "message": {
                "content": [
                    {
                        "type": "text",
                        "text": "<timestamp>Wed</timestamp><user_query>\nfix the gate\n</user_query>\nContext / Input: hidden"
                    },
                    {"type": "tool_use", "name": "shell", "input": {"command": "true"}}
                ]
            }
        });
        assert_eq!(clean_text(&user), "fix the gate");
        let stamped = parse_embedded_timestamp("2026-12-09T18:00:00Z").expect("iso timestamp");
        assert_eq!(format_table_clock(Some(stamped)), "18:00");
        assert_eq!(display_model("default"), "auto");
        assert_eq!(display_model("  Default  "), "auto");
        assert_eq!(display_model(""), "-");
        assert_eq!(display_model("opus"), "opus");
        assert_eq!(
            clean_text(&json!({"content": {"text": "<user_query>nested query</user_query>"}})),
            "nested query"
        );
        let skipped = json!([
            {"type": "tool_result", "content": "hidden tool output"},
            {"type": "text", "text": "visible turn"}
        ]);
        assert_eq!(clean_text(&skipped), "visible turn");
        assert!(looks_like_tool_payload(
            r#"{"type": "tool_use", "name": "shell"}"#
        ));
        assert!(!looks_like_tool_payload("plain operator note"));

        let assistant = json!({
            "role": "assistant",
            "message": {
                "content": [
                    {"type": "thinking", "thinking": "plan quietly"},
                    {"type": "text", "text": "Done with the gate."},
                    {"type": "tool_use", "name": "Shell", "input": {"command": "echo"}}
                ]
            }
        });
        let entry = assistant.as_object().cloned().expect("object entry");
        assert_eq!(super::super::blocks::extract_assistant_prose(&entry), "Done with the gate.");
        assert_eq!(
            super::super::blocks::extract_assistant_thoughts(&entry),
            vec!["plan quietly".to_string()]
        );
    }
}
