//! Stateless text excerpting, UTF-16 chunking, and Telegram HTML helpers.

use std::sync::OnceLock;

use regex::Regex;

use crate::jsonutil::{char_count, tail_chars, take_chars};

pub fn excerpt(text: &str, limit: usize) -> String {
    let raw = text.trim();
    if raw.is_empty() {
        return String::new();
    }
    if char_count(raw) <= limit {
        return raw.to_string();
    }
    if limit >= 1000 {
        let head_len = 450usize;
        let tail_len = limit.saturating_sub(head_len).saturating_sub(40);
        let head = take_chars(raw, head_len).trim_end();
        let tail = tail_chars(raw, tail_len).trim_start();
        return format!("{head}\n\n… [middle truncated] …\n\n{tail}");
    }
    let n = limit.saturating_sub(1);
    format!("…{}", tail_chars(raw, n).trim_start())
}

pub fn utf16_len(text: &str) -> usize {
    text.chars()
        .map(|ch| if (ch as u32) <= 0xFFFF { 1 } else { 2 })
        .sum()
}

pub fn split_utf16(text: &str, max_chars: usize) -> Vec<String> {
    let mut parts: Vec<String> = Vec::new();
    let mut buf = String::new();
    let mut n = 0usize;
    for ch in text.chars() {
        let cl = if (ch as u32) <= 0xFFFF { 1 } else { 2 };
        if n + cl > max_chars && !buf.is_empty() {
            parts.push(std::mem::take(&mut buf));
            buf.push(ch);
            n = cl;
        } else {
            buf.push(ch);
            n += cl;
        }
    }
    if !buf.is_empty() {
        parts.push(buf);
    }
    if parts.is_empty() {
        parts.push(String::new());
    }
    parts
}

fn py_splitlines(raw: &str) -> Vec<&str> {
    if raw.is_empty() {
        return Vec::new();
    }
    let b = raw.as_bytes();
    let mut out = Vec::new();
    let mut start = 0usize;
    let mut i = 0usize;
    while i < b.len() {
        if b[i] == b'\n' || b[i] == b'\r' {
            out.push(&raw[start..i]);
            if b[i] == b'\r' && i + 1 < b.len() && b[i + 1] == b'\n' {
                i += 2;
            } else {
                i += 1;
            }
            start = i;
        } else {
            i += 1;
        }
    }
    if start < b.len() {
        out.push(&raw[start..]);
    }
    out
}

fn flush_fenced(chunks: &mut Vec<String>, current: &mut Vec<String>, cur_len: &mut usize, open_fence: &str) {
    if current.is_empty() {
        return;
    }
    if !open_fence.is_empty() {
        current.push("```".to_string());
    }
    chunks.push(current.join("\n"));
    *current = if open_fence.is_empty() { Vec::new() } else { vec![open_fence.to_string()] };
    *cur_len = if open_fence.is_empty() { 0 } else { utf16_len(open_fence) };
}

pub fn chunk_text(text: &str, max_chars: usize) -> Vec<String> {
    let raw = text.trim();
    if raw.is_empty() {
        return vec![String::new()];
    }
    if utf16_len(raw) <= max_chars {
        return vec![raw.to_string()];
    }
    let mut chunks: Vec<String> = Vec::new();
    let mut current: Vec<String> = Vec::new();
    let mut cur_len = 0usize;
    let mut open_fence = String::new();
    for line in py_splitlines(raw) {
        let stripped = line.trim_start();
        let is_fence = stripped.starts_with("```");
        let line_len = utf16_len(line);
        let reserve = if open_fence.is_empty() { 0 } else { 4 };
        let budget = max_chars.saturating_sub(reserve);
        if line_len > budget {
            let lone = current.len() == 1 && !open_fence.is_empty() && current[0] == open_fence;
            if !current.is_empty() && !lone {
                flush_fenced(&mut chunks, &mut current, &mut cur_len, &open_fence);
            }
            for part in split_utf16(line, budget) {
                if open_fence.is_empty() {
                    chunks.push(part);
                } else {
                    chunks.push(format!("{open_fence}\n{part}\n```"));
                }
            }
            continue;
        }
        if !current.is_empty() && cur_len + 1 + line_len + reserve > max_chars {
            flush_fenced(&mut chunks, &mut current, &mut cur_len, &open_fence);
        }
        if current.is_empty() {
            cur_len = line_len;
        } else {
            cur_len += 1 + line_len;
        }
        current.push(line.to_string());
        if is_fence {
            if open_fence.is_empty() {
                open_fence = stripped.to_string();
            } else {
                open_fence.clear();
            }
        }
    }
    let lone = current.len() == 1 && !open_fence.is_empty() && current[0] == open_fence;
    if !current.is_empty() && !lone {
        if !open_fence.is_empty() {
            current.push("```".to_string());
        }
        chunks.push(current.join("\n"));
    }
    if chunks.len() > 8 {
        let n = chunks.len();
        return vec![
            chunks[0].clone(),
            chunks[1].clone(),
            "… [middle chunks omitted] …".to_string(),
            chunks[n - 2].clone(),
            chunks[n - 1].clone(),
        ];
    }
    if chunks.is_empty() {
        vec![String::new()]
    } else {
        chunks
    }
}

pub fn html_esc(text: &str) -> String {
    text.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;")
}

fn fence_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?s)```[^\n`]*\n(.*?)```").expect("fence regex"))
}

fn code_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"`([^`\n]+)`").expect("code regex"))
}

fn link_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\[([^\]]+)\]\((https?://[^)\s]+)\)").expect("link regex"))
}

fn heading_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?m)^(#{1,6})\s+(.+)$").expect("heading regex"))
}

fn bullet_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?m)^(\s*)[*+-]\s+").expect("bullet regex"))
}

fn bold_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\*\*(.+?)\*\*|__(.+?)__").expect("bold regex"))
}

fn strike_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"~~(.+?)~~").expect("strike regex"))
}

fn quote_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?m)(?:^>\s?.*(?:\n|$))+").expect("quote regex"))
}

fn quote_prefix_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^>\s?").expect("quote prefix"))
}

struct Stash {
    saved: Vec<String>,
}

impl Stash {
    fn new() -> Self {
        Self { saved: Vec::new() }
    }

    fn put(&mut self, fragment: String) -> String {
        let i = self.saved.len();
        self.saved.push(fragment);
        format!("\u{0}PH{i}\u{0}")
    }
}

fn is_ws(ch: char) -> bool {
    ch.is_whitespace()
}

fn replace_star_italic(s: &str, stash: &mut Stash) -> String {
    let chars: Vec<char> = s.chars().collect();
    let mut out = String::new();
    let mut i = 0usize;
    while i < chars.len() {
        let can_open = chars[i] == '*'
            && (i == 0 || chars[i - 1] != '*')
            && i + 1 < chars.len()
            && !is_ws(chars[i + 1])
            && chars[i + 1] != '*';
        if can_open {
            if let Some(j) = find_close_star(&chars, i + 1) {
                let inner: String = chars[i + 1..j].iter().collect();
                out.push_str(&stash.put(format!("<i>{}</i>", html_esc(&inner))));
                i = j + 1;
                continue;
            }
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

fn find_close_star(chars: &[char], start: usize) -> Option<usize> {
    let mut j = start;
    while j < chars.len() {
        if chars[j] == '*' && j > start && !is_ws(chars[j - 1]) && (j + 1 >= chars.len() || chars[j + 1] != '*')
        {
            return Some(j);
        }
        j += 1;
    }
    None
}

fn is_ascii_word(ch: char) -> bool {
    ch.is_ascii_alphanumeric() || ch == '_'
}

fn replace_us_italic(s: &str, stash: &mut Stash) -> String {
    let chars: Vec<char> = s.chars().collect();
    let mut out = String::new();
    let mut i = 0usize;
    while i < chars.len() {
        let can_open = chars[i] == '_'
            && (i == 0 || !is_ascii_word(chars[i - 1]))
            && i + 1 < chars.len()
            && chars[i + 1] != '_';
        if can_open {
            if let Some(j) = find_close_us(&chars, i + 1) {
                let inner: String = chars[i + 1..j].iter().collect();
                out.push_str(&stash.put(format!("<i>{}</i>", html_esc(&inner))));
                i = j + 1;
                continue;
            }
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

fn find_close_us(chars: &[char], start: usize) -> Option<usize> {
    let mut j = start;
    while j < chars.len() {
        if chars[j] == '_'
            && j > start
            && chars[j - 1] != '_'
            && (j + 1 >= chars.len() || !is_ascii_word(chars[j + 1]))
        {
            return Some(j);
        }
        j += 1;
    }
    None
}

pub fn markdown_to_telegram_html(text: &str) -> String {
    if text.is_empty() {
        return String::new();
    }
    let mut stash = Stash::new();
    let mut s = fence_re()
        .replace_all(text, |c: &regex::Captures| {
            let body = c.get(1).map(|m| m.as_str()).unwrap_or("");
            let body = body.trim_end_matches('\n');
            stash.put(format!("<pre><code>{}</code></pre>", html_esc(body)))
        })
        .into_owned();
    s = code_re()
        .replace_all(&s, |c: &regex::Captures| {
            let body = c.get(1).map(|m| m.as_str()).unwrap_or("");
            stash.put(format!("<code>{}</code>", html_esc(body)))
        })
        .into_owned();
    s = link_re()
        .replace_all(&s, |c: &regex::Captures| {
            let label = c.get(1).map(|m| m.as_str()).unwrap_or("");
            let href = c.get(2).map(|m| m.as_str()).unwrap_or("").replace('"', "%22");
            stash.put(format!(
                "<a href=\"{}\">{}</a>",
                html_esc(&href),
                html_esc(label)
            ))
        })
        .into_owned();
    s = heading_re()
        .replace_all(&s, |c: &regex::Captures| {
            let title = c.get(2).map(|m| m.as_str().trim()).unwrap_or("");
            stash.put(format!("<b>{}</b>", html_esc(title)))
        })
        .into_owned();
    s = bullet_re().replace_all(&s, "${1}• ").into_owned();
    s = bold_re()
        .replace_all(&s, |c: &regex::Captures| {
            let inner = c
                .get(1)
                .or_else(|| c.get(2))
                .map(|m| m.as_str())
                .unwrap_or("");
            stash.put(format!("<b>{}</b>", html_esc(inner)))
        })
        .into_owned();
    s = strike_re()
        .replace_all(&s, |c: &regex::Captures| {
            let inner = c.get(1).map(|m| m.as_str()).unwrap_or("");
            stash.put(format!("<s>{}</s>", html_esc(inner)))
        })
        .into_owned();
    s = replace_star_italic(&s, &mut stash);
    s = replace_us_italic(&s, &mut stash);
    s = quote_re()
        .replace_all(&s, |c: &regex::Captures| {
            let raw_q = c.get(0).map(|m| m.as_str()).unwrap_or("");
            let trimmed = raw_q.trim_end_matches('\n');
            let inner_lines: Vec<String> = trimmed
                .split('\n')
                .map(|ln| quote_prefix_re().replace(ln, "").into_owned())
                .collect();
            let raw_inner = inner_lines.join("\n");
            let tag = if char_count(&raw_inner) > 280 {
                "blockquote expandable"
            } else {
                "blockquote"
            };
            let close = tag.split_whitespace().next().unwrap_or("blockquote");
            stash.put(format!("<{tag}>{}</{close}>", html_esc(&raw_inner)))
        })
        .into_owned();
    s = html_esc(&s);
    let saved = stash.saved;
    for i in (0..saved.len()).rev() {
        let mut frag = saved[i].clone();
        for j in (0..i).rev() {
            let token = format!("\u{0}PH{j}\u{0}");
            if frag.contains(&token) {
                frag = frag.replace(&token, &saved[j]);
            }
        }
        let token = format!("\u{0}PH{i}\u{0}");
        s = s.replace(&token, &frag);
    }
    s
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn excerpt_and_utf16() {
        assert_eq!(excerpt("  hi  ", 10), "hi");
        assert_eq!(excerpt("", 10), "");
        let long = "x".repeat(20);
        assert!(excerpt(&long, 10).starts_with('…'));
        assert_eq!(utf16_len("a😀"), 3);
        assert_eq!(split_utf16("ab", 1), vec!["a".to_string(), "b".to_string()]);
    }

    #[test]
    fn markdown_basic() {
        assert_eq!(markdown_to_telegram_html("**bold**"), "<b>bold</b>");
        assert_eq!(markdown_to_telegram_html("a & b"), "a &amp; b");
        assert_eq!(markdown_to_telegram_html("`x<y`"), "<code>x&lt;y</code>");
        assert_eq!(markdown_to_telegram_html("*em*"), "<i>em</i>");
        assert!(markdown_to_telegram_html("* item").starts_with("• "));
    }
}
