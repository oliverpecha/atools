//! Cursor model list discovery and vendor grouping.

use std::process::Command;

pub const VENDOR_ORDER: &[(&str, &[&str])] = &[
    ("ANTHROPIC", &["claude", "sonnet", "opus", "haiku", "fable"]),
    ("OPENAI", &["gpt", "o1", "o3", "o4"]),
    ("GOOGLE", &["gemini", "flash"]),
    ("CURSOR & XAI", &["grok", "composer", "astra", "auto"]),
    ("OTHER", &[]),
];

const FALLBACK: &[&str] = &[
    "auto",
    "claude-opus-5-thinking-high",
    "claude-fable-5-thinking-high",
    "claude-sonnet-5-thinking-high",
    "claude-3.7-sonnet",
    "claude-3.5-sonnet",
    "gpt-4o",
    "o3-mini",
    "gemini-2.5-flash",
    "gemini-2.5-pro",
    "grok-4.7",
    "composer-2.5",
];

pub fn parse_model_listing(raw_output: &str) -> Vec<String> {
    let mut discovered = Vec::new();
    for line in raw_output.lines() {
        let line = line.trim();
        if line.is_empty()
            || line.starts_with('#')
            || line.to_ascii_lowercase().contains("available")
            || line.to_ascii_lowercase().contains("filter")
        {
            continue;
        }
        let candidate = line
            .split_whitespace()
            .next()
            .unwrap_or("")
            .trim_start_matches(['-', '*', '•', ' ']);
        if !candidate.is_empty() {
            discovered.push(candidate.to_string());
        }
    }
    let mut uniq = Vec::new();
    for item in discovered {
        if !uniq.contains(&item) {
            uniq.push(item);
        }
    }
    if uniq.is_empty() {
        FALLBACK.iter().map(|s| (*s).to_string()).collect()
    } else {
        uniq
    }
}

pub fn fetch_available_models() -> Vec<String> {
    for cmd in [["agent", "models"], ["agent", "--list-models"]] {
        let Ok(res) = Command::new(cmd[0]).arg(cmd[1]).output() else {
            continue;
        };
        if res.status.success() {
            let stdout = String::from_utf8_lossy(&res.stdout);
            if !stdout.trim().is_empty() {
                return parse_model_listing(&stdout);
            }
        }
    }
    parse_model_listing("")
}

pub fn categorize_model(name: &str) -> &'static str {
    let low = name.to_ascii_lowercase();
    for (vendor, keys) in VENDOR_ORDER.iter().take(VENDOR_ORDER.len().saturating_sub(1)) {
        if keys.iter().any(|k| low.contains(k)) {
            return vendor;
        }
    }
    "OTHER"
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_and_dedups_and_falls_back() {
        let models = parse_model_listing("# header\navailable models\n-gpt-4o desc\n*gpt-4o\ngrok-4.7\n");
        assert_eq!(models, vec!["gpt-4o".to_string(), "grok-4.7".to_string()]);
        assert!(parse_model_listing("").contains(&"auto".to_string()));
        assert_eq!(categorize_model("claude-opus-5"), "ANTHROPIC");
        assert_eq!(categorize_model("o3-mini"), "OPENAI");
        assert_eq!(categorize_model("gemini-2.5-flash"), "GOOGLE");
        assert_eq!(categorize_model("composer-2.5"), "CURSOR & XAI");
        assert_eq!(categorize_model("mistral-large"), "OTHER");
    }
}
