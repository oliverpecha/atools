//! Cursor AskQuestion overlays, dumps, and Telegram keyboards.

mod tool;

use serde::Serialize;

pub use tool::{askquestion_payload_from_tool_block, parse_askquestion_tool_input};

use super::hud::{followup_composer_visible, trunc_chars};
use super::regexes::res;

#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct QuestionOption {
    pub selected: bool,
    pub label: String,
    #[serde(default)]
    pub focused: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct CursorQuestion {
    pub title: String,
    pub prompt: String,
    pub options: Vec<QuestionOption>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub live_form: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub question_index: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub question_count: Option<i64>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct KeyboardButton {
    pub text: String,
    pub callback_data: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct TelegramQuestionCard {
    pub header: String,
    pub body: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct QuestionInjectTarget {
    pub idx: usize,
    pub free: String,
}

fn plain_line(raw: &str) -> String {
    res().ansi.replace_all(raw, "").into_owned()
}

fn strip_box_edge(s: &str) -> String {
    let s = s.trim();
    let mut chars = s.chars();
    let body = match chars.next() {
        Some('│' | '|') => chars.as_str().to_string(),
        Some(ch) => {
            let mut owned = String::new();
            owned.push(ch);
            owned.push_str(chars.as_str());
            owned
        }
        None => String::new(),
    };
    let mut body = body;
    if body.ends_with('│') || body.ends_with('|') {
        body.pop();
    }
    body.trim().to_string()
}

fn box_inner(raw: &str) -> String {
    strip_box_edge(plain_line(raw).trim_end())
}

fn selected_mark(mark: &str) -> bool {
    mark.trim().eq_ignore_ascii_case("x")
}

fn is_other_question_option(label: &str) -> bool {
    res().other_option.is_match(label.trim())
}

fn or_one(v: Option<i64>) -> i64 {
    match v {
        Some(n) if n != 0 => n,
        _ => 1,
    }
}

struct BoxedOne {
    question: CursorQuestion,
    focused: bool,
}

fn parse_one_boxed(inners: &[String], q_idx: usize, title: &str, stop_at: Option<usize>) -> Option<BoxedOne> {
    let header = res().box_question_index.captures(inners.get(q_idx)?)?;
    let mut prompt_lines = Vec::new();
    let mut options = Vec::new();
    let mut saw_nav = false;
    let mut focused = false;
    let end = stop_at.unwrap_or(inners.len());
    for inner in inners.iter().take(end).skip(q_idx + 1) {
        if inner.is_empty() {
            continue;
        }
        if res().box_question_index.is_match(inner) {
            break;
        }
        if res().box_bottom.is_match(inner) || res().box_nav_hint.is_match(inner) {
            saw_nav = res().box_nav_hint.is_match(inner) || saw_nav;
            break;
        }
        let row_focus =
            res().row_focus_start.is_match(inner) || res().row_focus_bracket.is_match(inner);
        if row_focus {
            focused = true;
        }
        if let Some(opt) = res()
            .box_option
            .captures(inner)
            .or_else(|| res().question_option.captures(inner))
        {
            options.push(QuestionOption {
                selected: selected_mark(opt.get(1).map(|m| m.as_str()).unwrap_or("")),
                label: opt.get(2).map(|m| m.as_str().trim()).unwrap_or("").to_string(),
                focused: row_focus,
            });
            continue;
        }
        if let Some(last) = options.last_mut() {
            last.label = format!("{} {}", last.label, inner).trim().to_string();
            continue;
        }
        prompt_lines.push(inner.as_str());
    }
    if options.is_empty() || (!saw_nav && stop_at.is_none()) {
        return None;
    }
    let q_title = if title.is_empty() {
        "Question".to_string()
    } else {
        title.to_string()
    };
    Some(BoxedOne {
        focused,
        question: CursorQuestion {
            title: q_title,
            prompt: prompt_lines.join(" ").trim().to_string(),
            options,
            live_form: Some(true),
            question_index: header.get(1).and_then(|m| m.as_str().parse().ok()),
            question_count: header.get(2).and_then(|m| m.as_str().parse().ok()),
        },
    })
}

fn parse_boxed_cursor_question(pane_text: &str) -> Option<CursorQuestion> {
    let mut raw: Vec<&str> = pane_text.lines().collect();
    if raw.len() > 40 {
        raw = raw[raw.len() - 40..].to_vec();
    }
    let inners: Vec<String> = raw.into_iter().map(box_inner).collect();
    let q_indices: Vec<usize> = inners
        .iter()
        .enumerate()
        .filter(|(_, inner)| res().box_question_index.is_match(inner))
        .map(|(i, _)| i)
        .collect();
    let first = *q_indices.first()?;
    let mut title = String::new();
    for inner in inners[..first].iter().rev() {
        if inner.is_empty() || res().box_top.is_match(inner) {
            continue;
        }
        title = inner.clone();
        break;
    }
    let mut parsed = Vec::new();
    for (i, q_idx) in q_indices.iter().copied().enumerate() {
        let stop_at = q_indices.get(i + 1).copied();
        if let Some(one) = parse_one_boxed(&inners, q_idx, &title, stop_at) {
            parsed.push(one);
        }
    }
    if parsed.is_empty() {
        return None;
    }
    if let Some(hit) = parsed.iter().find(|one| one.focused) {
        return Some(hit.question.clone());
    }
    parsed.last().map(|one| one.question.clone())
}

fn parse_askquestion_dump(pane_text: &str) -> Option<CursorQuestion> {
    let lines: Vec<String> = pane_text.lines().map(plain_line).collect();
    let mut start = None;
    let mut title = String::new();
    for (idx, ln) in lines.iter().enumerate() {
        if let Some(caps) = res().askquestion_header.captures(ln.trim_end()) {
            start = Some(idx);
            title = caps.get(1).map(|m| m.as_str().trim()).unwrap_or("").to_string();
        }
    }
    let start = start?;
    let mut prompt_lines = Vec::new();
    let mut options = Vec::new();
    for ln in lines.iter().skip(start + 1) {
        let s = ln.trim_end();
        if s.trim().is_empty() {
            if !options.is_empty() {
                break;
            }
            continue;
        }
        if let Some(opt) = res()
            .question_option
            .captures(s)
            .or_else(|| res().box_option.captures(s.trim()))
        {
            options.push(QuestionOption {
                selected: selected_mark(opt.get(1).map(|m| m.as_str()).unwrap_or("")),
                label: opt.get(2).map(|m| m.as_str().trim()).unwrap_or("").to_string(),
                focused: false,
            });
            continue;
        }
        if !options.is_empty() {
            if s.starts_with(' ') {
                if let Some(last) = options.last_mut() {
                    last.label = format!("{} {}", last.label, s.trim()).trim().to_string();
                }
            } else {
                break;
            }
            continue;
        }
        let low = s.trim().to_lowercase();
        if low.contains("add a follow-up")
            || low.contains("ctrl+c to stop")
            || res().cursor_bottom.is_match(s.trim())
        {
            break;
        }
        prompt_lines.push(s.trim().to_string());
    }
    if options.is_empty() {
        return None;
    }
    Some(CursorQuestion {
        title,
        prompt: prompt_lines.join(" ").trim().to_string(),
        options,
        live_form: Some(false),
        question_index: None,
        question_count: None,
    })
}

pub fn parse_cursor_question(pane_text: &str) -> Option<CursorQuestion> {
    parse_grok_question(pane_text)
}

pub fn parse_grok_question(pane_text: &str) -> Option<CursorQuestion> {
    parse_boxed_cursor_question(pane_text).or_else(|| parse_askquestion_dump(pane_text))
}

fn bottom_lines(pane_text: &str, n: usize) -> String {
    let lines: Vec<&str> = pane_text.lines().collect();
    let start = lines.len().saturating_sub(n);
    lines[start..].join("\n")
}

fn line_is_option(line: &str) -> bool {
    res().question_option.is_match(line) || res().box_option.is_match(line.trim())
}

/// Historical AskQuestion dumps are not live once prose or a footer follows the options.
fn askquestion_dump_dismissed(pane_text: &str) -> bool {
    let lines: Vec<&str> = pane_text.lines().collect();
    let Some(start) = lines
        .iter()
        .rposition(|ln| res().askquestion_header.is_match(ln.trim_end()))
    else {
        return false;
    };
    let mut saw_option = false;
    for ln in lines.iter().skip(start + 1) {
        let s = ln.trim_end();
        if s.trim().is_empty() {
            continue;
        }
        if line_is_option(s) {
            saw_option = true;
            continue;
        }
        if !saw_option {
            continue;
        }
        if s.starts_with(' ') {
            continue;
        }
        return true;
    }
    false
}

pub fn question_overlay_live(pane_text: &str) -> bool {
    let Some(parsed) = parse_grok_question(&bottom_lines(pane_text, 30)) else {
        return false;
    };
    if parsed.live_form == Some(true) {
        return !followup_composer_visible(pane_text);
    }
    if followup_composer_visible(pane_text) || askquestion_dump_dismissed(pane_text) {
        return false;
    }
    if parsed.options.iter().any(|opt| opt.selected) {
        return false;
    }
    true
}

fn question_prompt_text(parsed: &CursorQuestion) -> String {
    res()
        .question_num
        .replace(parsed.prompt.trim(), "")
        .trim()
        .to_string()
}

fn choice_options(parsed: &CursorQuestion) -> Vec<&QuestionOption> {
    parsed
        .options
        .iter()
        .filter(|opt| !is_other_question_option(&opt.label))
        .collect()
}

pub fn question_stable_key(parsed: &CursorQuestion) -> String {
    let idx = match parsed.question_index {
        Some(n) if n != 0 => n.to_string(),
        _ => String::new(),
    };
    let mut parts = vec![
        parsed.title.trim().to_string(),
        idx,
        question_prompt_text(parsed),
    ];
    parts.extend(choice_options(parsed).into_iter().map(|o| o.label.trim().to_string()));
    parts.join("\n")
}

pub fn format_question_telegram(parsed: &CursorQuestion) -> TelegramQuestionCard {
    let title = {
        let t = parsed.title.trim();
        if t.is_empty() {
            "Question".to_string()
        } else {
            t.to_string()
        }
    };
    let prompt = question_prompt_text(parsed);
    let count = or_one(parsed.question_count);
    let index = or_one(parsed.question_index);
    let header = if count <= 1 {
        format!("❓ {title}")
    } else {
        format!("❓ {title} ({index}/{count})")
    };
    let mut lines = Vec::new();
    if !prompt.is_empty() {
        lines.push(prompt);
    }
    for (idx, opt) in choice_options(parsed).into_iter().enumerate() {
        lines.push(format!("{}. {}", idx + 1, opt.label.trim()));
    }
    TelegramQuestionCard {
        header,
        body: lines.join("\n").trim().to_string(),
    }
}

pub fn question_snippet(pane_text: &str) -> String {
    let Some(parsed) = parse_grok_question(pane_text) else {
        return String::new();
    };
    let card = format_question_telegram(&parsed);
    if card.body.is_empty() {
        card.header
    } else {
        format!("{}\n{}", card.header, card.body)
    }
}

fn casefold(s: &str) -> String {
    s.to_lowercase()
}

pub fn resolve_question_inject_target(parsed: &CursorQuestion, payload: &str) -> QuestionInjectTarget {
    let raw = payload
        .lines()
        .map(str::trim)
        .filter(|ln| !ln.is_empty())
        .collect::<Vec<_>>()
        .join(" ");
    let labels: Vec<String> = parsed
        .options
        .iter()
        .map(|opt| opt.label.trim().to_string())
        .collect();
    let other_idx = labels.iter().position(|lab| is_other_question_option(lab));
    let choices: Vec<(usize, &str)> = labels
        .iter()
        .enumerate()
        .filter(|(_, lab)| !is_other_question_option(lab))
        .map(|(i, lab)| (i, lab.as_str()))
        .collect();
    let want = casefold(&raw);
    for (i, lab) in &choices {
        if casefold(lab) == want {
            return QuestionInjectTarget {
                idx: *i,
                free: String::new(),
            };
        }
    }
    if !raw.is_empty() && raw.chars().all(|c| c.is_ascii_digit()) {
        if let Ok(n) = raw.parse::<usize>() {
            if (1..=choices.len()).contains(&n) {
                return QuestionInjectTarget {
                    idx: choices[n - 1].0,
                    free: String::new(),
                };
            }
        }
    }
    match other_idx {
        Some(idx) => QuestionInjectTarget { idx, free: raw },
        None => QuestionInjectTarget { idx: 0, free: raw },
    }
}

pub fn build_question_keyboard(
    session_name: &str,
    options: &[QuestionOption],
) -> Vec<Vec<KeyboardButton>> {
    let mut rows = Vec::new();
    for (idx, opt) in options
        .iter()
        .filter(|opt| !is_other_question_option(&opt.label))
        .enumerate()
    {
        if idx >= 8 {
            break;
        }
        let mut label = opt.label.trim().to_string();
        if label.is_empty() {
            label = format!("Option {}", idx + 1);
        }
        if label.chars().count() > 48 {
            label = format!("{}...", trunc_chars(&label, 45));
        }
        rows.push(vec![KeyboardButton {
            text: format!("{}. {label}", idx + 1),
            callback_data: trunc_chars(&format!("qst:{idx}:{session_name}"), 64),
        }]);
    }
    rows
}

pub fn build_approval_keyboard(session_name: &str, sha: &str) -> Vec<Vec<KeyboardButton>> {
    let sha_s = if sha.is_empty() { "-" } else { sha };
    let btn = |text: &str, data: String| KeyboardButton {
        text: text.to_string(),
        callback_data: trunc_chars(&data, 64),
    };
    vec![
        vec![
            btn("allow (y)", format!("appr:y:{session_name}")),
            btn("always (tab)", format!("appr:tab:{session_name}")),
            btn("reject (n)", format!("appr:n:{session_name}")),
        ],
        vec![
            btn("📜 log", format!("log:{session_name}:{sha_s}")),
            btn("📺 live", format!("screen:{session_name}:{sha_s}")),
        ],
    ]
}
