//! Idle HUD, follow-up composer, and approval-overlay detection.

use super::regexes::res;

const SPINNER_CHARS: &[char] = &[
    '⠋', '⠙', '⠹', '⠸', '⠼', '⠴', '⠦', '⠧', '⠇', '⠏', '◐', '◓', '◑', '◒',
];

const IDLE_HINTS: &[&str] = &[
    "add a follow-up",
    "add a follow up",
    "auto-review",
    "enter to send",
];

pub(crate) fn nonempty_lines(text: &str) -> Vec<String> {
    text.lines()
        .map(str::trim_end)
        .filter(|ln| !ln.trim().is_empty())
        .map(str::to_string)
        .collect()
}

pub(crate) fn nonempty_tail(text: &str, n: usize) -> Vec<String> {
    let lines = nonempty_lines(text);
    let start = lines.len().saturating_sub(n);
    lines[start..].to_vec()
}

pub(crate) fn line_has_active_status_word(text: &str) -> bool {
    res().active_status.is_match(&text.to_lowercase())
}

pub fn hud_looks_busy(text: &str) -> bool {
    if text.trim().is_empty() {
        return false;
    }
    if res().followups.is_match(text) || res().running_hud.is_match(text) {
        return true;
    }
    let low = text.to_lowercase();
    if low.contains("ctrl+c to interrupt") || low.contains("esc to interrupt") {
        return true;
    }
    if text.chars().any(|ch| SPINNER_CHARS.contains(&ch)) {
        return true;
    }
    res().braille.is_match(text)
}

pub fn followups_panel_open(pane_text: &str) -> bool {
    res().followups.is_match(pane_text)
}

pub(crate) fn is_followup_or_prompt_line(ln: &str) -> bool {
    let stripped = ln.trim();
    if stripped.is_empty() {
        return false;
    }
    let low = stripped.to_lowercase();
    if stripped.contains("┌─") && low.contains("follow-up") {
        return false;
    }
    if low.contains("enter steer") {
        return false;
    }
    if low.contains("add a follow-up") || low.contains("add a follow up") {
        return true;
    }
    if res().approval_action.is_match(stripped) || res().approval_wait.is_match(stripped) {
        return false;
    }
    stripped.starts_with('→')
        || stripped.starts_with('❯')
        || stripped.starts_with('›')
        || stripped.starts_with('»')
        || stripped.starts_with("( O)>")
        || stripped.starts_with("(O)>")
        || stripped == ">"
        || stripped.starts_with("> ")
        || res().only_gt.is_match(stripped)
}

pub fn followup_composer_visible(pane_text: &str) -> bool {
    for ln in nonempty_tail(pane_text, 12) {
        let low = ln.trim().to_lowercase();
        if low.contains("add a follow-up") || low.contains("add a follow up") {
            return true;
        }
        if is_followup_or_prompt_line(&ln)
            && !res().approval_action.is_match(&ln)
            && !res().approval_wait.is_match(&ln)
        {
            return true;
        }
    }
    false
}

fn approval_tail(pane_text: &str, n: usize) -> Vec<String> {
    nonempty_tail(pane_text, n)
        .into_iter()
        .map(|ln| ln.trim().to_string())
        .filter(|ln| !ln.is_empty() && !res().approval_codeish.is_match(ln))
        .collect()
}

fn composer_below(lines: &[String]) -> bool {
    lines.iter().any(|ln| is_followup_or_prompt_line(ln))
}

pub fn approval_overlay_live(pane_text: &str) -> bool {
    if pane_text.is_empty()
        || pane_text
            .to_lowercase()
            .contains("tell the agent what to do instead")
    {
        return false;
    }
    let tail = approval_tail(pane_text, 24);
    if tail.is_empty() || res().approval_reject.is_match(&tail.join("\n")) {
        return false;
    }
    let Some(wait_idx) = tail.iter().rposition(|ln| res().approval_wait.is_match(ln)) else {
        return false;
    };
    if composer_below(&tail[wait_idx + 1..]) {
        return false;
    }
    let has_action = tail.iter().any(|ln| res().approval_action.is_match(ln));
    let has_context = tail
        .iter()
        .any(|ln| ln.to_lowercase().contains("auto-review") || ln.starts_with("$ "));
    has_action || has_context
}

pub fn pane_needs_approval(pane_text: &str) -> bool {
    approval_overlay_live(pane_text)
}

pub fn approval_snippet(pane_text: &str) -> String {
    let tail = approval_tail(pane_text, 24);
    if tail.is_empty() {
        return String::new();
    }
    if let Some(title_idx) = tail.iter().position(|ln| res().approval_wait.is_match(ln)) {
        let start = title_idx.saturating_sub(3);
        let end = (title_idx + 6).min(tail.len());
        let window: Vec<String> = tail[start..end]
            .iter()
            .filter(|ln| !res().running_hud.is_match(ln))
            .map(|ln| trunc_chars(ln, 200))
            .take(7)
            .collect();
        return window.join("\n");
    }
    let mut bits = Vec::new();
    let start = tail.len().saturating_sub(12);
    for ln in &tail[start..] {
        let low = ln.to_lowercase();
        if ln.starts_with("$ ")
            || low.contains("auto-review:")
            || res().approval_wait.is_match(ln)
            || res().approval_action.is_match(ln)
        {
            bits.push(trunc_chars(ln, 200));
        }
    }
    bits.into_iter().take(6).collect::<Vec<_>>().join("\n")
}

pub fn pane_approval_rejected(pane_text: &str) -> bool {
    let tail = approval_tail(pane_text, 20);
    res().approval_reject.is_match(&tail.join("\n"))
}

pub fn auto_approve_overlays_enabled() -> bool {
    match std::env::var("ATOOLS_AUTO_APPROVE_OVERLAY") {
        Ok(raw) => matches!(raw.trim().to_lowercase().as_str(), "1" | "true" | "yes"),
        Err(_) => false,
    }
}

pub(crate) fn trunc_chars(s: &str, n: usize) -> String {
    s.chars().take(n).collect()
}

pub(crate) fn line_is_user_prompt(line: &str, prompt_norm: &str) -> bool {
    if res().approval_action.is_match(line) || res().approval_wait.is_match(line) {
        return false;
    }
    let sl_raw = line.trim().to_lowercase();
    let sl = res()
        .prompt_lead
        .replace(&sl_raw, "")
        .trim()
        .to_string();
    let pn = prompt_norm.trim().to_lowercase();
    if sl.is_empty() || pn.is_empty() {
        return false;
    }
    if sl == pn {
        return true;
    }
    let pn_lines: Vec<&str> = pn.lines().collect();
    let first = pn_lines.first().copied().unwrap_or("").trim();
    if !first.is_empty() && sl == first {
        return true;
    }
    let last = pn_lines.last().copied().unwrap_or("").trim();
    if !last.is_empty() && sl == last {
        return true;
    }
    sl.chars().count() >= 24 && (pn.starts_with(&sl) || (sl.contains(' ') && pn.contains(&sl)))
}

pub(crate) fn pane_since_prompt(pane_txt: &str, prompt: &str) -> String {
    let pn = prompt.trim().to_lowercase();
    let lines: Vec<&str> = pane_txt.lines().collect();
    let mut last: Option<usize> = None;
    for (i, ln) in lines.iter().enumerate() {
        let stripped = ln.trim();
        if stripped.is_empty() {
            continue;
        }
        let low = stripped.to_lowercase();
        if low.contains("add a follow-up") || low.contains("ctrl+c to stop") {
            continue;
        }
        let arrow = stripped.starts_with('→') || stripped.starts_with('❯');
        let approval =
            res().approval_action.is_match(stripped) || res().approval_wait.is_match(stripped);
        if arrow && !approval {
            last = Some(i);
            continue;
        }
        if !pn.is_empty() && line_is_user_prompt(ln, &pn) {
            last = Some(i);
        }
    }
    match last {
        None => pane_txt.to_string(),
        Some(i) => lines[i + 1..].join("\n"),
    }
}

pub(crate) fn prompt_glyph(last_lstrip: &str, last_stripped: &str) -> bool {
    last_lstrip.starts_with('❯')
        || last_lstrip.starts_with('›')
        || last_lstrip.starts_with('»')
        || last_lstrip.starts_with('→')
        || last_lstrip == ">"
        || last_lstrip.starts_with("> ")
        || res().only_gt.is_match(last_stripped)
}

pub(crate) fn idle_hints() -> &'static [&'static str] {
    IDLE_HINTS
}
