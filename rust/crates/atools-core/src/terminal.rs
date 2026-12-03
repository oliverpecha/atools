//! Terminal ANSI, display width, text wrapping, and stream filter utilities
//! mirroring `src/core/terminal.py`.

use std::collections::VecDeque;
use std::sync::OnceLock;

use regex::Regex;
use textwrap::{Options, WordSplitter, WrapAlgorithm};
use unicode_width::UnicodeWidthChar;

pub fn use_color() -> bool {
    std::env::var_os("NO_COLOR").is_none() && !std::env::args_os().any(|a| a == "--no-color")
}

pub struct Palette {
    pub reset: &'static str,
    pub bold: &'static str,
    pub dim: &'static str,
    pub italic: &'static str,
    pub red: &'static str,
    pub bold_red: &'static str,
    pub green: &'static str,
    pub bold_green: &'static str,
    pub yellow: &'static str,
    pub bold_yellow: &'static str,
    pub blue: &'static str,
    pub bold_blue: &'static str,
    pub magenta: &'static str,
    pub cyan: &'static str,
    pub bold_cyan: &'static str,
    pub gray: &'static str,
    pub bold_gray: &'static str,
}

pub const COLOR_PALETTE: Palette = Palette {
    reset: "\x1b[0m",
    bold: "\x1b[1m",
    dim: "\x1b[2m",
    italic: "\x1b[3m",
    red: "\x1b[31m",
    bold_red: "\x1b[1;31m",
    green: "\x1b[32m",
    bold_green: "\x1b[1;32m",
    yellow: "\x1b[33m",
    bold_yellow: "\x1b[1;33m",
    blue: "\x1b[34m",
    bold_blue: "\x1b[1;34m",
    magenta: "\x1b[35m",
    cyan: "\x1b[36m",
    bold_cyan: "\x1b[1;36m",
    gray: "\x1b[90m",
    bold_gray: "\x1b[1;90m",
};

pub const PLAIN_PALETTE: Palette = Palette {
    reset: "",
    bold: "",
    dim: "",
    italic: "",
    red: "",
    bold_red: "",
    green: "",
    bold_green: "",
    yellow: "",
    bold_yellow: "",
    blue: "",
    bold_blue: "",
    magenta: "",
    cyan: "",
    bold_cyan: "",
    gray: "",
    bold_gray: "",
};

pub fn palette() -> &'static Palette {
    if use_color() {
        &COLOR_PALETTE
    } else {
        &PLAIN_PALETTE
    }
}

pub fn get_wrap_width(margin: usize) -> usize {
    let cols = std::env::var("COLUMNS")
        .ok()
        .and_then(|v| v.parse::<usize>().ok())
        .filter(|&c| c > 0)
        .unwrap_or(80);
    cols.saturating_sub(margin).max(40)
}

pub fn wrap_indent(text: &str, prefix: &str, first_prefix: Option<&str>) -> String {
    let first = first_prefix.unwrap_or(prefix);
    let width = get_wrap_width(2);
    let mut out: Vec<String> = Vec::new();
    for line in text.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            out.push(prefix.trim_end().to_string());
            continue;
        }
        let init = if out.is_empty() { first } else { prefix };
        let opts = Options::new(width)
            .initial_indent(init)
            .subsequent_indent(prefix)
            .wrap_algorithm(WrapAlgorithm::FirstFit)
            .word_splitter(WordSplitter::NoHyphenation)
            .break_words(true);
        out.push(textwrap::fill(trimmed, opts));
    }
    out.join("\n")
}

fn ansi_all_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9:;<=>?]*[@-~]|\x1b[@-Z\\\]\^_]",
        )
        .expect("valid ANSI regex")
    })
}

fn ansi_prefix_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"^(?:\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9:;<=>?]*[@-~]|\x1b[@-Z\\\]\^_])",
        )
        .expect("valid ANSI prefix regex")
    })
}

fn csi_complete_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"^\x1b\[[0-9:;<=>?]*[@-~]").expect("valid CSI complete regex")
    })
}

fn chrome_working_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)\b(?:Working|Thinking|Running)\s+\d").expect("valid chrome working regex")
    })
}

fn chrome_tip_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^\s*Tip:\s+").expect("valid chrome tip regex"))
}

fn chrome_fill_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"^[\s\u{2800}-\u{28FF}\u{2580}-\u{259F}━─│┌┐└┘╮╯╰╭▀▄]+$")
            .expect("valid chrome fill regex")
    })
}

fn chrome_hud_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)Auto-review|ctrl\+c to stop|^\s*~/").expect("valid chrome hud regex")
    })
}

fn char_display_width(ch: char) -> usize {
    let o = ch as u32;
    if matches!(o, 0x200B | 0x200C | 0x200D | 0xFEFF) || (0xFE00..=0xFE0F).contains(&o) {
        return 0;
    }
    let w = UnicodeWidthChar::width(ch);
    if w == Some(0) {
        return 0;
    }
    if w == Some(2) || o >= 0x1F300 {
        return 2;
    }
    1
}

pub fn visible_width(text: &str) -> usize {
    let plain = ansi_all_re().replace_all(text, "");
    plain.chars().map(char_display_width).sum()
}

/// Keep ANSI codes; truncate to `max_width` display columns.
pub fn clip_visible(text: &str, max_width: usize, reset: bool) -> String {
    if max_width == 0 {
        return String::new();
    }
    if visible_width(text) <= max_width {
        return text.to_string();
    }
    let mut out = String::new();
    let mut width = 0usize;
    let mut i = 0usize;
    let bytes_len = text.len();
    while i < bytes_len {
        let rest = &text[i..];
        if let Some(m) = ansi_prefix_re().find(rest) {
            out.push_str(m.as_str());
            i += m.end();
            continue;
        }
        let Some(ch) = rest.chars().next() else {
            break;
        };
        let cw = char_display_width(ch);
        if width + cw > max_width {
            break;
        }
        out.push(ch);
        width += cw;
        i += ch.len_utf8();
    }
    let reset_code = palette().reset;
    if reset && !reset_code.is_empty() {
        let tail_start = out
            .char_indices()
            .rev()
            .nth(7)
            .map(|(idx, _)| idx)
            .unwrap_or(0);
        if !out[tail_start..].contains(reset_code) {
            out.push_str(reset_code);
        }
    }
    out
}

/// Right-pad (or clip) to `width` display columns, keeping ANSI codes.
pub fn pad_visible(text: &str, width: usize) -> String {
    let w = visible_width(text);
    if w > width {
        return clip_visible(text, width, false);
    }
    if w < width {
        let mut out = String::with_capacity(text.len() + (width - w));
        out.push_str(text);
        for _ in 0..(width - w) {
            out.push(' ');
        }
        return out;
    }
    text.to_string()
}

/// Terminal rows occupied by `lines`, including wrap. Empty line still uses 1 row.
pub fn physical_rows(lines: &[&str], cols: usize) -> usize {
    let width = cols.saturating_sub(1).max(1);
    let mut total = 0usize;
    for line in lines {
        let w = visible_width(line);
        if w == 0 {
            total += 1;
        } else {
            total += w.div_ceil(width).max(1);
        }
    }
    total
}

/// True for iSH and other clients that cannot replay Cursor Agent's TUI.
pub fn is_simple_tty() -> bool {
    if let Ok(flag) = std::env::var("ATOOLS_SIMPLE_TTY") {
        let f = flag.trim().to_ascii_lowercase();
        if matches!(f.as_str(), "1" | "true" | "yes" | "on") {
            return true;
        }
        if matches!(f.as_str(), "0" | "false" | "no" | "off") {
            return false;
        }
    }
    if std::env::var("ISH").map(|v| !v.is_empty()).unwrap_or(false) {
        return true;
    }
    let term = std::env::var("TERM").unwrap_or_default();
    let has_colorterm = std::env::var("COLORTERM").map(|v| !v.is_empty()).unwrap_or(false);
    let has_term_prog = std::env::var("TERM_PROGRAM")
        .map(|v| !v.is_empty())
        .unwrap_or(false);
    if matches!(term.as_str(), "" | "dumb" | "unknown") && !has_colorterm && !has_term_prog {
        return true;
    }
    let cols = std::env::var("COLUMNS")
        .ok()
        .and_then(|v| v.parse::<usize>().ok())
        .unwrap_or(80);
    cols > 0 && cols < 50
}

/// Hold a trailing incomplete CSI/OSC so chunked reads do not leak ESC garbage.
pub fn split_incomplete_ansi(buf: &str) -> (String, String) {
    let Some(esc) = buf.rfind('\x1b') else {
        return (buf.to_string(), String::new());
    };
    let head = &buf[..esc];
    let tail = &buf[esc..];
    if tail == "\x1b" {
        return (head.to_string(), tail.to_string());
    }
    if tail.starts_with("\x1b]") {
        if tail.contains('\x07') || tail.contains("\x1b\\") {
            return (buf.to_string(), String::new());
        }
        return (head.to_string(), tail.to_string());
    }
    if tail.starts_with("\x1b[") {
        if csi_complete_re().is_match(tail) {
            return (buf.to_string(), String::new());
        }
        return (head.to_string(), tail.to_string());
    }
    if tail.chars().take(2).count() >= 2 {
        return (buf.to_string(), String::new());
    }
    (head.to_string(), tail.to_string())
}

pub fn is_chrome_line(line: &str) -> bool {
    let s = line.trim();
    if s.is_empty() {
        return false;
    }
    if chrome_working_re().is_match(s)
        || chrome_tip_re().is_match(s)
        || chrome_hud_re().is_match(s)
    {
        return true;
    }
    chrome_fill_re().is_match(s)
}

/// Turn Cursor Agent TUI frames into a linear log for limited terminals.
pub struct SimpleStreamFilter {
    raw_hold: String,
    line_hold: String,
    last_out: Option<String>,
    blank_run: usize,
    recent: VecDeque<String>,
    recent_max: usize,
}

impl Default for SimpleStreamFilter {
    fn default() -> Self {
        Self::new(80)
    }
}

impl SimpleStreamFilter {
    pub fn new(recent: usize) -> Self {
        let cap = recent.max(8);
        Self {
            raw_hold: String::new(),
            line_hold: String::new(),
            last_out: None,
            blank_run: 0,
            recent: VecDeque::with_capacity(cap),
            recent_max: cap,
        }
    }

    pub fn feed(&mut self, chunk: &str) -> String {
        if chunk.is_empty() {
            return String::new();
        }
        self.raw_hold.push_str(chunk);
        let (ready, hold) = split_incomplete_ansi(&self.raw_hold);
        self.raw_hold = hold;
        let ready = ansi_all_re().replace_all(&ready, "");
        let ready = ready.replace("\r\n", "\n").replace('\r', "\n");
        self.line_hold.push_str(&ready);
        if !self.line_hold.contains('\n') {
            return String::new();
        }
        let mut parts: Vec<String> = self.line_hold.split('\n').map(str::to_string).collect();
        self.line_hold = parts.pop().unwrap_or_default();
        let refs: Vec<&str> = parts.iter().map(String::as_str).collect();
        self.emit_lines(&refs, true)
    }

    pub fn flush_partial(&mut self) -> String {
        if self.line_hold.is_empty() || is_chrome_line(&self.line_hold) {
            return String::new();
        }
        if self.line_hold.trim().chars().count() < 3 {
            return String::new();
        }
        let s = std::mem::take(&mut self.line_hold);
        self.emit_lines(&[s.as_str()], false)
    }

    fn emit_lines(&mut self, lines: &[&str], add_nl: bool) -> String {
        let mut out = String::new();
        for &line in lines {
            if is_chrome_line(line) {
                continue;
            }
            let stripped = line.trim_end();
            if stripped.trim().is_empty() {
                if self.blank_run >= 1 {
                    continue;
                }
                self.blank_run += 1;
                if add_nl {
                    out.push('\n');
                }
                self.last_out = Some(String::new());
                continue;
            }
            self.blank_run = 0;
            if self.last_out.as_deref() == Some(stripped)
                || self.recent.iter().any(|r| r == stripped)
            {
                continue;
            }
            self.last_out = Some(stripped.to_string());
            if self.recent.len() >= self.recent_max {
                self.recent.pop_front();
            }
            self.recent.push_back(stripped.to_string());
            out.push_str(stripped);
            if add_nl {
                out.push('\n');
            }
        }
        out
    }
}
