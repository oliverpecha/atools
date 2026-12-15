//! Engine adapters for idle detection.

use super::engine::PaneEngine;
use super::hud::{
    hud_looks_busy, idle_hints, is_followup_or_prompt_line, line_has_active_status_word,
    nonempty_lines, prompt_glyph,
};
use super::question::question_overlay_live;
use super::regexes::res;
use super::hud::approval_overlay_live;

fn blocked(pane_text: &str) -> bool {
    approval_overlay_live(pane_text) || question_overlay_live(pane_text)
}

pub fn base_is_idle(pane_text: &str) -> bool {
    if pane_text.is_empty() || blocked(pane_text) {
        return false;
    }
    let nonempty = nonempty_lines(pane_text);
    if nonempty.is_empty() {
        return false;
    }
    let recent_start = nonempty.len().saturating_sub(14);
    if hud_looks_busy(&nonempty[recent_start..].join("\n")) {
        return false;
    }
    let tail_start = nonempty.len().saturating_sub(10);
    let tail = &nonempty[tail_start..];
    let mut prompt_idx = None;
    for (idx, ln) in tail.iter().enumerate() {
        if is_followup_or_prompt_line(ln) {
            prompt_idx = Some(idx);
        }
    }
    if let Some(prompt_idx) = prompt_idx {
        let hud_below = tail[prompt_idx + 1..].join("\n");
        return !line_has_active_status_word(&hud_below) && !hud_looks_busy(&hud_below);
    }
    let last3_start = nonempty.len().saturating_sub(3);
    if line_has_active_status_word(&nonempty[last3_start..].join("\n")) {
        return false;
    }
    let last_stripped = nonempty.last().map(|s| s.trim()).unwrap_or("");
    if prompt_glyph(last_stripped.trim_start(), last_stripped) {
        return true;
    }
    let tail_lower = tail.join("\n").to_lowercase();
    if idle_hints().iter().any(|hint| tail_lower.contains(hint)) {
        return true;
    }
    tail.iter().rev().any(|ln| {
        let s = ln.trim();
        s == ">" || s == "❯" || s.starts_with('❯') || res().only_gt.is_match(s)
    })
}

fn is_goose_footer(ln: &str) -> bool {
    ln.to_lowercase().starts_with("cost:") || ln.starts_with('⏱') || res().goose_progress.is_match(ln)
}

fn goose_is_idle(pane_text: &str) -> bool {
    if pane_text.is_empty() || blocked(pane_text) {
        return false;
    }
    let nonempty = nonempty_lines(pane_text);
    if nonempty.is_empty() {
        return false;
    }
    let tail_start = nonempty.len().saturating_sub(6);
    let tail: Vec<String> = nonempty[tail_start..].iter().map(|ln| ln.trim().to_string()).collect();
    let last = tail.last().map(String::as_str).unwrap_or("");
    if hud_looks_busy(last) {
        return false;
    }
    let has_cost = tail.iter().any(|ln| is_goose_footer(ln));
    let last_low = last.to_lowercase();
    let at_prompt = last == ">"
        || last == "❯"
        || last_low.contains("enter to send")
        || last_low.contains("type your")
        || res().goose_at_prompt.is_match(last);
    if at_prompt && has_cost {
        let last_cost = tail.iter().rposition(|ln| is_goose_footer(ln)).unwrap_or(0);
        let after = tail[last_cost + 1..].join("\n");
        return !hud_looks_busy(&after);
    }
    if res().goose_submitted.is_match(last) && !at_prompt {
        return false;
    }
    if has_cost && !at_prompt {
        return false;
    }
    base_is_idle(pane_text)
}

fn grok_is_idle(pane_text: &str) -> bool {
    if pane_text.is_empty() || blocked(pane_text) {
        return false;
    }
    let nonempty = nonempty_lines(pane_text);
    if nonempty.is_empty() {
        return false;
    }
    let tail_start = nonempty.len().saturating_sub(10);
    let tail = &nonempty[tail_start..];
    if hud_looks_busy(&tail.join("\n")) {
        return false;
    }
    for (idx, ln) in tail.iter().enumerate() {
        if res().grok_empty_prompt.is_match(ln.trim()) {
            let below = tail[idx + 1..].join("\n");
            if !line_has_active_status_word(&below) && !hud_looks_busy(&below) {
                return true;
            }
        }
    }
    base_is_idle(pane_text)
}

pub fn engine_is_idle(engine: PaneEngine, pane_text: &str) -> bool {
    match engine {
        PaneEngine::Goose => goose_is_idle(pane_text),
        PaneEngine::Grok => grok_is_idle(pane_text),
        PaneEngine::Cursor | PaneEngine::Generic => base_is_idle(pane_text),
    }
}

/// Grok CLI 2.0.15 / 2.0.21 pane adapter.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct GrokPaneAdapter;

impl GrokPaneAdapter {
    pub fn is_idle(self, pane_text: &str) -> bool {
        grok_is_idle(pane_text)
    }

    pub fn name(self) -> &'static str {
        "grok"
    }
}

fn heuristic_engine(pane_text: &str) -> PaneEngine {
    if pane_text.contains("goose is ready")
        || pane_text.contains("__( O)>")
        || pane_text.contains("G O O S E")
        || pane_text.contains("Enter to send · Ctrl+J newline")
        || res().goose_progress_block.is_match(pane_text)
    {
        return PaneEngine::Goose;
    }
    if pane_text.contains("Cursor Agent")
        || pane_text.contains("Auto-review")
        || pane_text.contains("Add a follow-up")
    {
        return PaneEngine::Cursor;
    }
    PaneEngine::Generic
}

impl PaneEngine {
    /// Infer an engine from pane chrome when the caller did not pass one.
    pub fn detect(pane_text: &str) -> Self {
        heuristic_engine(pane_text)
    }
}

pub fn get_pane_adapter(engine: &str, pane_text: &str) -> PaneEngine {
    match engine.trim().to_lowercase().as_str() {
        "cursor" | "cursor-agent" => PaneEngine::Cursor,
        "goose" => PaneEngine::Goose,
        "grok" | "grok-cli" => PaneEngine::Grok,
        "" => PaneEngine::detect(pane_text),
        _ => PaneEngine::Generic,
    }
}

pub fn pane_looks_idle_at_followup(pane_text: &str, engine: &str) -> bool {
    engine_is_idle(get_pane_adapter(engine, pane_text), pane_text)
}
