//! Banner, sanitize, and tmux-option helpers split out of `stream_live`.

use std::sync::OnceLock;

use regex::Regex;

use atools_core::terminal::palette;
use atools_tmux::pane::pane_looks_idle_at_followup;

fn ansi_sanitize_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"\x1b\[3J|\x1b\](?:10|11|12);\?[^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[\?1004[hl]").expect("ansi sanitize")
    })
}

pub fn sanitize_stream_chunk(chunk: &str) -> String {
    ansi_sanitize_re().replace_all(chunk, "").into_owned()
}

pub fn stream_rule_width(simple: bool, columns: Option<usize>) -> usize {
    if !simple {
        return 77;
    }
    match columns {
        Some(cols) => cols.saturating_sub(1).clamp(10, 77),
        None => 40,
    }
}

pub fn stream_header(session: &str, tier: &str, model: &str, watchdog: &str, rule_w: usize) -> String {
    format!("\n🚀 [{session}] tier: {tier} | model: {model} | watchdog: {watchdog} (Ctrl+C to manage)\n{}\n", "─".repeat(rule_w))
}

pub fn format_finished_banner(session_name: &str, sha: Option<&str>, final_msg: Option<&str>) -> String {
    let c = palette();
    let sha = sha.unwrap_or("");
    let mut out = String::new();
    out.push('\n');
    out.push_str(&"=".repeat(77));
    out.push('\n');
    if !session_name.is_empty() && !sha.is_empty() && session_name != sha {
        out.push_str(&format!("✅ [arouter] Session {session_name} / {sha} finished.\n"));
    } else if !sha.is_empty() {
        out.push_str(&format!("✅ [arouter] Session {sha} finished.\n"));
    } else {
        out.push_str(&format!("✅ [arouter] Session {session_name} finished.\n"));
    }
    out.push_str(&"─".repeat(77));
    out.push('\n');
    if let Some(msg) = final_msg.map(str::trim).filter(|m| !m.is_empty()) {
        out.push_str(&format!("{bold}{cyan}🤖 [FINAL RESULT]{reset}\n", bold = c.bold, cyan = c.bold_cyan, reset = c.reset));
        for line in msg.lines() {
            out.push_str(&format!("  {line}\n"));
        }
        out.push_str(&"─".repeat(77));
        out.push('\n');
    }
    out
}

pub fn tmux_hex_args(keys: &[u8]) -> Vec<String> {
    keys.iter().map(|b| format!("{:02x}", if *b == b'\n' { b'\r' } else { *b })).collect()
}

pub fn live_tmux_commands(session_name: &str) -> Vec<Vec<String>> {
    [
        vec!["set-option", "-t", session_name, "mouse", "on"],
        vec!["set-option", "-t", session_name, "history-limit", "50000"],
        vec!["set-option", "-t", session_name, "mode-keys", "vi"],
        vec!["set-window-option", "-t", session_name, "alternate-screen", "off"],
    ]
    .into_iter()
    .map(|args| args.into_iter().map(str::to_string).collect())
    .collect()
}

pub fn followup_prompt_ready(pane: &str, engine: &str) -> bool {
    pane_looks_idle_at_followup(pane, engine)
}

pub fn wants_tmux_attach(force_tmux: Option<bool>, simple_tty: bool) -> bool {
    force_tmux.unwrap_or(!simple_tty)
}
