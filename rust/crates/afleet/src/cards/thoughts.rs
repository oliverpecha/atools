use crate::formatting::excerpt;
use crate::jsonutil::{char_count, take_chars};

use super::regexes::{thought_heading_re, ws_collapse_re};
use super::sanitize::md_quote_block;

pub fn split_thought_heading_and_body(text: &str) -> (String, String) {
    let raw = text.trim();
    if raw.is_empty() {
        return (String::new(), String::new());
    }
    let lines: Vec<String> = raw.split('\n').map(|ln| ln.trim_end().to_string()).collect();
    let first = lines.first().map(|s| s.trim()).unwrap_or("");
    if let Some(caps) = thought_heading_re().captures(first) {
        let title = caps.get(1).map(|m| m.as_str().trim()).unwrap_or("").to_string();
        let rest_first = caps.get(2).map(|m| m.as_str().trim()).unwrap_or("");
        let mut body_lines: Vec<String> = Vec::new();
        if !rest_first.is_empty() {
            body_lines.push(rest_first.to_string());
        }
        body_lines.extend(lines.iter().skip(1).cloned());
        return (title, body_lines.join("\n").trim().to_string());
    }
    let ends_stop = first.ends_with('.') || first.ends_with('!') || first.ends_with('?') || first.ends_with(':');
    if lines.len() > 1 && char_count(first) <= 72 && !ends_stop {
        return (first.to_string(), lines[1..].join("\n").trim().to_string());
    }
    (String::new(), raw.to_string())
}

pub fn format_thinking_card_body(thought_text: &str, limit: usize) -> String {
    let raw = thought_text.trim();
    if raw.is_empty() {
        return String::new();
    }
    let (title, body) = split_thought_heading_and_body(raw);
    if !title.is_empty() && !body.is_empty() {
        let room = limit.saturating_sub(char_count(&title)).saturating_sub(16).max(120);
        let clipped = excerpt(&body, room);
        return format!("**{title}**\n{}", md_quote_block(&clipped));
    }
    let clipped = excerpt(if body.is_empty() { &title } else { &body }, limit);
    md_quote_block(&clipped)
}

pub fn compact_thought_step(text: &str, body_limit: usize) -> String {
    let (title, body) = split_thought_heading_and_body(text);
    let mut flat_body = ws_collapse_re().replace_all(body.trim(), " ").into_owned();
    if char_count(&flat_body) > body_limit {
        flat_body = format!("{}…", take_chars(&flat_body, body_limit.saturating_sub(1)).trim_end());
    }
    if !title.is_empty() && !flat_body.is_empty() {
        return format!("**{title}** — {flat_body}");
    }
    if !title.is_empty() {
        return format!("**{title}**");
    }
    let mut flat = ws_collapse_re().replace_all(text.trim(), " ").into_owned();
    if char_count(&flat) > body_limit {
        flat = format!("{}…", take_chars(&flat, body_limit.saturating_sub(1)).trim_end());
    }
    flat
}

pub fn format_approval_reasoning_section(
    turn_thoughts: Option<&[String]>,
    prev_turn_thoughts: Option<&[String]>,
    already_emitted_count: i64,
    thoughts_enabled: bool,
) -> String {
    let clean = |items: Option<&[String]>| -> Vec<String> {
        items
            .unwrap_or(&[])
            .iter()
            .map(|t| t.trim().to_string())
            .filter(|t| !t.is_empty())
            .collect()
    };
    let cur = clean(turn_thoughts);
    let prev = clean(prev_turn_thoughts);
    if thoughts_enabled {
        let skip = already_emitted_count.max(0) as usize;
        let unemitted: Vec<&String> = cur.iter().skip(skip).collect();
        if unemitted.is_empty() {
            return String::new();
        }
        let latest = compact_thought_step(unemitted[unemitted.len() - 1], 220);
        return format!("──────\n💭 **Latest thought**\n{}", md_quote_block(&latest));
    }
    let mut quote_lines: Vec<String> = Vec::new();
    let mut used_prev = false;
    if cur.len() < 2 && !prev.is_empty() {
        used_prev = true;
        let start = prev.len().saturating_sub(2);
        quote_lines.push("↩️ _Prior turn context:_".to_string());
        for p_item in &prev[start..] {
            quote_lines.push(format!("• {}", compact_thought_step(p_item, 140)));
        }
        if !cur.is_empty() {
            quote_lines.push(String::new());
        }
    }
    if !cur.is_empty() {
        let total = cur.len();
        if total <= 4 {
            for (idx, item) in cur.iter().enumerate() {
                quote_lines.push(format!("{}. {}", idx + 1, compact_thought_step(item, 165)));
            }
        } else {
            let skipped = total - 4;
            quote_lines.push(format!("1. {}", compact_thought_step(&cur[0], 165)));
            let plural = if skipped == 1 { "" } else { "s" };
            quote_lines.push(format!("… _({skipped} earlier step{plural} omitted)_ …"));
            let tail_start = total - 3;
            for (offset, item) in cur[tail_start..].iter().enumerate() {
                quote_lines.push(format!("{}. {}", total - 2 + offset, compact_thought_step(item, 165)));
            }
        }
    }
    if quote_lines.is_empty() {
        return String::new();
    }
    let step_n = cur.len();
    let meta = if step_n > 0 && used_prev {
        let plural = if step_n == 1 { "" } else { "s" };
        format!("{step_n} step{plural} + prior turn")
    } else if step_n > 0 {
        let plural = if step_n == 1 { "" } else { "s" };
        format!("{step_n} step{plural}")
    } else {
        "prior turn".to_string()
    };
    let body = quote_lines.join("\n");
    let hint = if char_count(&body) > 280 { " · tap to expand" } else { "" };
    format!("──────\n💭 **Agent Reasoning** _({meta}{hint})_\n{}", md_quote_block(&body))
}
