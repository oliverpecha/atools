use super::regexes::{
    is_tool_trace_line, activity_summary_re, hud_line_re, legacy_bracket_header_re,
    legacy_turn_prefix_re, max_turns_prompt_re, noise_only_re, ready_footer_line_re,
    tool_header_re, tool_payload_re, wrap_quotes_re,
};

pub fn strip_wrapping_quotes(text: &str) -> String {
    let raw = text.trim();
    if raw.is_empty() {
        return String::new();
    }
    if let Some(caps) = wrap_quotes_re().captures(raw) {
        if let Some(m) = caps.get(1) {
            return m.as_str().trim().to_string();
        }
    }
    raw.to_string()
}

pub fn md_quote_block(text: &str) -> String {
    let raw = if text.is_empty() { "—" } else { text };
    let lines: Vec<&str> = if raw.is_empty() { vec!["—"] } else { raw.split('\n').collect() };
    let lines = if lines.is_empty() { vec!["—"] } else { lines };
    lines
        .into_iter()
        .map(|ln| if ln.trim().is_empty() { ">".to_string() } else { format!("> {ln}") })
        .collect::<Vec<_>>()
        .join("\n")
}

pub fn strip_tui_chrome_lines(text: &str, engine: &str) -> String {
    let eng = engine.trim().to_lowercase();
    let mut chunks: Vec<String> = Vec::new();
    let mut buf: Vec<String> = Vec::new();
    for ln in text.split('\n') {
        let s = ln.trim();
        if s.is_empty() {
            if !buf.is_empty() {
                chunks.push(buf.join("\n"));
                buf.clear();
            }
            continue;
        }
        let drop = if eng == "goose" {
            s.starts_with('─')
                || noise_only_re().is_match(s)
                || hud_line_re().is_match(s)
                || ready_footer_line_re().is_match(s)
        } else {
            s.starts_with('▎')
                || s.starts_with('─')
                || s.starts_with('→')
                || s.starts_with('❯')
                || noise_only_re().is_match(s)
                || tool_header_re().is_match(s)
                || is_tool_trace_line(s)
                || activity_summary_re().is_match(s)
                || hud_line_re().is_match(s)
                || ready_footer_line_re().is_match(s)
        };
        if drop {
            continue;
        }
        buf.push(ln.trim_end().to_string());
    }
    if !buf.is_empty() {
        chunks.push(buf.join("\n"));
    }
    let mut kept = Vec::new();
    for chunk in chunks {
        let head: String = chunk.trim_start().chars().take(240).collect();
        if tool_payload_re().is_match(&head) || (head.starts_with('{') && head.contains("tool_use")) {
            continue;
        }
        kept.push(chunk);
    }
    kept.join("\n\n").trim().to_string()
}

pub fn is_usable_turn_text(text: &str) -> bool {
    let body = strip_tui_chrome_lines(text, "");
    if body.is_empty() {
        return false;
    }
    let first = body.split('\n').next().unwrap_or("").trim();
    !ready_footer_line_re().is_match(first)
}

pub fn strip_legacy_turn_chrome(text: &str) -> String {
    let mut raw = text.trim().to_string();
    if raw.is_empty() {
        return String::new();
    }
    loop {
        let prev = raw.clone();
        raw = legacy_bracket_header_re().replace(&raw, "").into_owned();
        raw = legacy_turn_prefix_re().replace(&raw, "").into_owned();
        raw = raw.trim().to_string();
        if prev == raw {
            break;
        }
    }
    raw
}

pub fn balance_md_code(text: &str) -> String {
    if text.is_empty() {
        return text.to_string();
    }
    let mut out = text.to_string();
    if out.matches("```").count() % 2 == 1 {
        out = format!("{}\n```", out.trim_end());
    }
    let mut parts: Vec<String> = out.split("```").map(|s| s.to_string()).collect();
    let mut i = 0usize;
    while i < parts.len() {
        if parts[i].matches('`').count() % 2 == 1 {
            parts[i] = parts[i].replace('`', "'");
        }
        i += 2;
    }
    parts.join("```")
}

pub fn is_max_turns_prompt_text(text: &str) -> bool {
    max_turns_prompt_re().is_match(text)
}
