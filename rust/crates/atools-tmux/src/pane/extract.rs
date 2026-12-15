//! Answer, error, chrome, and rate-limit extraction.

use super::engine::PaneEngine;
use super::hud::{line_is_user_prompt, pane_since_prompt};
use super::regexes::res;

const RATE_LIMIT_BACKOFF_SCHEDULE: [f64; 5] = [15.0, 30.0, 60.0, 120.0, 180.0];

pub fn rate_limit_backoff_schedule() -> &'static [f64] {
    &RATE_LIMIT_BACKOFF_SCHEDULE
}

pub fn is_retryable_rate_limit_error(text: &str) -> bool {
    if res().hard_spend_cap.is_match(text) {
        return false;
    }
    res().rate_limit_retryable.is_match(text)
}

fn chars_in(s: &str, alphabet: &str) -> bool {
    s.chars().all(|c| alphabet.contains(c))
}

fn base_footer(stripped: &str) -> bool {
    let low = stripped.to_lowercase();
    low.contains("add a follow-up")
        || low.contains("ctrl+c to stop")
        || low.contains("enter to send")
        || stripped.starts_with('→')
        || stripped.starts_with('❯')
        || stripped.starts_with('>')
        || stripped.starts_with("( O)>")
        || stripped.starts_with('⏱')
        || low.starts_with("cost:")
        || res().goose_progress.is_match(stripped)
}

fn grok_status_line(stripped: &str) -> bool {
    let low = stripped.to_lowercase();
    if stripped.contains('│')
        && (low.contains("% ctx") || low.contains("grok") || low.contains("shift+tab:mode") || stripped.contains('❯'))
    {
        return true;
    }
    low.contains("grok 4.")
        || low.contains("grok build")
        || low.contains("shift+tab:mode")
        || low.contains("ctrl+x:shortcuts")
        || low.contains("auto-review")
        || low.contains("run /doctor")
        || low.contains("worked for ")
        || low == "[unified]"
        || low.contains("[dashboard]")
        || low.starts_with("tip:")
        || stripped.starts_with('╭')
        || stripped.starts_with('╰')
        || chars_in(stripped, "─━╌═-┌┐└┘│╭╮╰╯ ")
}

fn is_bottom_footer(engine: PaneEngine, stripped: &str) -> bool {
    if base_footer(stripped) {
        return true;
    }
    if engine == PaneEngine::Cursor {
        return res().cursor_bottom.is_match(stripped) || chars_in(stripped, "─━╌═-┌┐└┘│");
    }
    if engine == PaneEngine::Grok {
        return grok_status_line(stripped);
    }
    false
}

fn drop_chrome_line(engine: PaneEngine, stripped: &str) -> bool {
    if res().chrome_drop.is_match(stripped)
        || res().activity_summary.is_match(stripped)
        || res().tool_trace.is_match(stripped)
    {
        return true;
    }
    match engine {
        PaneEngine::Cursor => res().cursor_bottom.is_match(stripped),
        PaneEngine::Goose => res().goose_chrome.is_match(stripped),
        PaneEngine::Grok => grok_chrome_line(stripped),
        PaneEngine::Generic => false,
    }
}

fn grok_chrome_line(stripped: &str) -> bool {
    let low = stripped.to_lowercase();
    if stripped.contains('│') && (low.contains("% ctx") || low.contains("shift+tab:mode")) {
        return true;
    }
    low.starts_with("◆ thought for ")
        || low.starts_with("worked for ")
        || low.starts_with("run /doctor")
        || low.starts_with("clipboard may be unreachable")
        || low.starts_with("tip:")
        || low.contains("[dashboard]")
        || low == "[unified]"
        || stripped.starts_with('╭')
        || stripped.starts_with('╰')
        || low.contains("auto-review")
        || low.contains("grok build")
}

fn is_separator_rule(s: &str) -> bool {
    chars_in(s, "─═-")
}

fn strip_grok_clocks(pane_text: &str) -> String {
    pane_text
        .lines()
        .map(|ln| res().grok_clock.replace(ln, "").into_owned())
        .collect::<Vec<_>>()
        .join("\n")
}

pub fn extract_answer(engine: PaneEngine, pane_text: &str, prompt: &str, extra_stops: &[&str]) -> String {
    if pane_text.is_empty() {
        return String::new();
    }
    let grok_owned;
    let pane_text = if engine == PaneEngine::Grok {
        grok_owned = strip_grok_clocks(pane_text);
        grok_owned.as_str()
    } else {
        pane_text
    };
    let raw_lines: Vec<String> = pane_text.lines().map(|ln| ln.trim_end().to_string()).collect();
    let mut cut_idx = raw_lines.len();
    for idx in (0..raw_lines.len()).rev() {
        let stripped = raw_lines[idx].trim();
        if stripped.is_empty() {
            continue;
        }
        if is_bottom_footer(engine, stripped) {
            cut_idx = idx;
            continue;
        }
        break;
    }
    let mut stops = Vec::new();
    for p in std::iter::once(prompt).chain(extra_stops.iter().copied()) {
        let n = p.trim().to_lowercase();
        if !n.is_empty() && !stops.iter().any(|s: &String| s == &n) {
            stops.push(n);
        }
    }
    let mut collected_rev: Vec<String> = Vec::new();
    let mut seen_prose = false;
    for ln in raw_lines[..cut_idx].iter().rev() {
        let s = ln.trim();
        if s.is_empty() {
            if collected_rev.last().is_some_and(|last| !last.is_empty()) {
                collected_rev.push(String::new());
            }
            continue;
        }
        if s.starts_with("🚀 [")
            || s.starts_with("\u{2139}\u{fe0f}  [arouter]")
            || is_separator_rule(s)
        {
            if seen_prose {
                break;
            }
            continue;
        }
        if !stops.is_empty() && stops.iter().any(|p| line_is_user_prompt(s, p)) {
            break;
        }
        if res().activity_summary.is_match(s)
            || res().tool_boundary.is_match(s)
            || res().tool_trace.is_match(s)
        {
            if seen_prose {
                break;
            }
            continue;
        }
        if drop_chrome_line(engine, s) {
            continue;
        }
        seen_prose = true;
        collected_rev.push(ln.clone());
    }
    let mut cleaned: Vec<String> = collected_rev.into_iter().rev().collect();
    while cleaned.first().is_some_and(|ln| ln.is_empty()) {
        cleaned.remove(0);
    }
    while cleaned.last().is_some_and(|ln| ln.is_empty()) {
        cleaned.pop();
    }
    if engine == PaneEngine::Grok {
        cleaned.retain(|ln| !ln.trim_start().starts_with("❯ "));
    }
    cleaned.join("\n").trim().to_string()
}

pub fn extract_error(pane_text: &str, prompt: &str) -> String {
    if pane_text.is_empty() {
        return String::new();
    }
    let scoped = if prompt.is_empty() {
        pane_text.to_string()
    } else {
        pane_since_prompt(pane_text, prompt)
    };
    let mut err_lines: Vec<String> = Vec::new();
    let mut capturing = false;
    for ln in scoped.lines() {
        let s = ln.trim();
        let low = s.to_lowercase();
        if s.is_empty() {
            if capturing && err_lines.last().is_some_and(|last| !last.is_empty()) {
                err_lines.push(String::new());
            }
            continue;
        }
        if s.starts_with('>')
            || s.starts_with('❯')
            || s.starts_with('→')
            || s.starts_with('⏱')
            || low.starts_with("cost:")
            || res().goose_progress.is_match(s)
            || low.contains("(ctrl+c to interrupt)")
            || res().cursor_bottom.is_match(s)
        {
            if capturing {
                break;
            }
            continue;
        }
        if res().pane_error.is_match(s) {
            capturing = true;
            err_lines.push(s.to_string());
            continue;
        }
        if capturing {
            err_lines.push(s.to_string());
            if s.starts_with("Please retry if you think") {
                break;
            }
        }
    }
    while err_lines.last().is_some_and(|ln| ln.is_empty()) {
        err_lines.pop();
    }
    if err_lines.is_empty() {
        return String::new();
    }
    let body = err_lines.join("\n").trim().to_string();
    format!("⚠️ **Engine / API Error**\n\n{body}")
}

pub fn pane_progress_line(pane_text: &str) -> String {
    for ln in pane_text.lines().rev() {
        let s = ln.trim();
        if s.is_empty() {
            continue;
        }
        if res().activity_summary.is_match(s) {
            return s.to_string();
        }
        if res().files_edited.is_match(s) || (res().percent.is_match(s) && s.contains('·')) {
            return res().auto_review_tail.replace(s, "").trim().to_string();
        }
    }
    String::new()
}

pub fn pane_chrome_excerpt(pane_text: &str, limit: usize) -> String {
    let mut taken: Vec<String> = Vec::new();
    let mut in_trace = false;
    for ln in pane_text.lines() {
        let raw = ln.trim_end();
        let s = raw.trim();
        if s.is_empty() {
            if in_trace {
                taken.push(String::new());
            }
            continue;
        }
        if res().tool_trace.is_match(s) || res().activity_summary.is_match(s) {
            taken.push(raw.to_string());
            in_trace = true;
            continue;
        }
        if in_trace && res().deep_indent.is_match(ln) {
            taken.push(raw.to_string());
            continue;
        }
        in_trace = false;
    }
    while taken.last().is_some_and(|ln| ln.is_empty()) {
        taken.pop();
    }
    let mut out = taken.join("\n").trim().to_string();
    if out.is_empty() {
        return String::new();
    }
    let count = out.chars().count();
    if count > limit {
        let skip = count - limit;
        out = out.chars().skip(skip).collect::<String>().trim_start().to_string();
    }
    out
}
