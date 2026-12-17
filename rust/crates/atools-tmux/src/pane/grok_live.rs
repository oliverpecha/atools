//! Grok TUI follow-up box and on-screen thinking blocks.
//!
//! Reasoning rows store an empty text field. The words under `Thinking...`
//! exist only on the pane, so callers read them from the capture.

use regex::Regex;
use std::sync::OnceLock;

use super::hud::hud_looks_busy;
use super::question::question_overlay_live;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GrokVisibleThought {
    pub text: String,
    pub closed: bool,
    pub collapsed: bool,
}

struct Pats {
    box_composer: Regex,
    thinking_header: Regex,
    collapsed_thought: Regex,
    worked_for: Regex,
    box_only: Regex,
}

fn pats() -> Option<&'static Pats> {
    static RE: OnceLock<Option<Pats>> = OnceLock::new();
    RE.get_or_init(|| {
        Some(Pats {
            box_composer: Regex::new(r"^\s*[│┃|]\s*❯\s*(.*?)\s*[│┃|]\s*$").ok()?,
            thinking_header: Regex::new(
                r"(?i)^\s*(?:◆\s*)?(?:thinking(?:\.{3}|…)?|thought\s+for\s+\d+(?:\.\d+)?s)\s*$",
            )
            .ok()?,
            collapsed_thought: Regex::new(r"(?i)thought\s+for\s+\d").ok()?,
            worked_for: Regex::new(r"(?i)^\s*worked for\b").ok()?,
            box_only: Regex::new(r"^[\s─━╌═│┃╭╮╰╯┌┐└┘├┤┬┴┼]+$").ok()?,
        })
    })
    .as_ref()
}

/// Inner text of the last boxed `❯` composer, or None when that box is absent.
pub fn grok_composer_draft(pane_text: &str) -> Option<String> {
    let pats = pats()?;
    let mut found = None;
    for ln in pane_text.lines() {
        if let Some(caps) = pats.box_composer.captures(ln) {
            found = Some(caps.get(1).map(|m| m.as_str().trim().to_string()).unwrap_or_default());
        }
    }
    found
}

/// True when the boxed composer is on screen and empty, even if the HUD is busy.
pub fn grok_composer_accepts_followup(pane_text: &str) -> bool {
    if pane_text.is_empty() {
        return false;
    }
    if super::hud::approval_overlay_live(pane_text) || question_overlay_live(pane_text) {
        return false;
    }
    matches!(grok_composer_draft(pane_text).as_deref(), Some(""))
}

fn tool_boundary(line: &str) -> bool {
    let stripped = line.trim();
    if stripped.is_empty() {
        return false;
    }
    hud_looks_busy(stripped)
}

/// Thinking blocks still inside the visible pane.
pub fn grok_visible_thoughts(pane_text: &str) -> Vec<GrokVisibleThought> {
    let Some(pats) = pats() else {
        return Vec::new();
    };
    let lines: Vec<&str> = pane_text.lines().collect();
    let mut cut = lines.len();
    for (idx, ln) in lines.iter().enumerate() {
        if pats.box_composer.is_match(ln) {
            cut = idx;
        }
    }
    let body = &lines[..cut];
    let mut out = Vec::new();
    let mut idx = 0;
    while idx < body.len() {
        let header = body[idx].trim();
        if !pats.thinking_header.is_match(header) {
            idx += 1;
            continue;
        }
        let collapsed = pats.collapsed_thought.is_match(header);
        idx += 1;
        if collapsed {
            out.push(GrokVisibleThought {
                text: String::new(),
                closed: true,
                collapsed: true,
            });
            continue;
        }
        let mut chunk: Vec<String> = Vec::new();
        let mut closed = false;
        while idx < body.len() {
            let stripped = body[idx].trim();
            if stripped.is_empty() {
                if !chunk.is_empty() {
                    chunk.push(String::new());
                }
                idx += 1;
                continue;
            }
            if pats.thinking_header.is_match(stripped)
                || pats.worked_for.is_match(stripped)
                || stripped.starts_with('❯')
                || pats.box_only.is_match(stripped)
                || tool_boundary(stripped)
            {
                closed = true;
                break;
            }
            chunk.push(stripped.to_string());
            idx += 1;
        }
        let text = chunk.join("\n").trim().to_string();
        out.push(GrokVisibleThought {
            text,
            closed,
            collapsed: false,
        });
    }
    out
}
