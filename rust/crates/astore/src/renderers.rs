//! Inline markdown and terminal transcript rendering.

use std::sync::OnceLock;

use atools_core::terminal::{palette, wrap_indent};
use regex::Regex;

fn code_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"`([^`]+)`").expect("valid code regex"))
}

fn bold_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\*\*(.+?)\*\*").expect("valid bold regex"))
}

fn italic_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\*([^*\n]+)\*").expect("valid italic regex"))
}

pub fn format_inline_md(input: &str) -> String {
    let c = palette();
    let mut code_blocks: Vec<String> = Vec::new();
    let protected = code_re().replace_all(input, |caps: &regex::Captures| {
        let body = caps.get(1).map(|m| m.as_str()).unwrap_or("");
        code_blocks.push(format!("{}{body}{}", c.cyan, c.reset));
        format!("\u{0}CODE_{}\u{0}", code_blocks.len() - 1)
    });
    let bolded = bold_re().replace_all(&protected, |caps: &regex::Captures| {
        let body = caps.get(1).map(|m| m.as_str()).unwrap_or("");
        format!("{}{body}{}", c.bold, c.reset)
    });
    let mut styled = italic_re()
        .replace_all(&bolded, |caps: &regex::Captures| {
            let body = caps.get(1).map(|m| m.as_str()).unwrap_or("");
            format!("{}{body}{}", c.italic, c.reset)
        })
        .into_owned();
    for (i, repl) in code_blocks.iter().enumerate() {
        styled = styled.replace(&format!("\u{0}CODE_{i}\u{0}"), repl);
    }
    styled
}

pub fn render_tool(text: &str) -> String {
    let mut out = Vec::new();
    for line in text.split('\n') {
        if line.trim().is_empty() {
            out.push(String::new());
        } else {
            out.push(format!("  {line}"));
        }
    }
    out.join("\n")
}

pub fn render_markdown(text: &str, base_pad: &str) -> String {
    let c = palette();
    let mut out = Vec::new();
    let mut in_code = false;
    for line in text.split('\n') {
        let stripped = line.trim();
        if stripped.starts_with("```") {
            in_code = !in_code;
            continue;
        }
        if in_code {
            out.push(format!("{base_pad}    {}│{} {line}", c.gray, c.reset));
            continue;
        }
        if let Some(rest) = line.strip_prefix("# ") {
            out.push(format!(
                "\n{base_pad}{}{}{}{}",
                c.bold,
                c.magenta,
                rest.trim().to_uppercase(),
                c.reset
            ));
        } else if let Some(rest) = line.strip_prefix("## ") {
            out.push(format!(
                "\n{base_pad}{}{}■ {}{}",
                c.bold,
                c.blue,
                rest.trim(),
                c.reset
            ));
        } else if let Some(rest) = line.strip_prefix("### ") {
            out.push(format!(
                "\n{base_pad}  {}{}▸ {}{}",
                c.bold,
                c.cyan,
                rest.trim(),
                c.reset
            ));
        } else {
            out.push(wrap_indent(
                &format_inline_md(line),
                base_pad,
                Some(base_pad),
            ));
        }
    }
    out.join("\n")
}
