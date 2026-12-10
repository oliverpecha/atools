//! Cached card sanitizer patterns. Lookahead in the Python tool-trace regex is applied in code.

use std::sync::OnceLock;

use regex::Regex;

fn compile(pat: &str) -> Regex {
    Regex::new(pat).expect("card regex")
}

pub(crate) fn wrap_quotes_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        compile(r#"(?s)^[\s]*["“”«»„‟](.+?)["“”«»„‟][\s]*$"#)
    })
}

pub(crate) fn max_turns_prompt_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        compile(r"(?i)I've reached the maximum number of actions I can do without user input\.?\s*Would you like me to continue\?")
    })
}

pub(crate) fn legacy_turn_prefix_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| compile(r"(?i)^(?:🟢\s*)?Turn complete[^\n]*swipe-reply[^\n]*\n+"))
}

pub(crate) fn legacy_bracket_header_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| compile(r"^\[\s*[^|\]]+(?:\s*\|\s*[^\]]+)?\s*\]\s*\n+"))
}

pub(crate) fn noise_only_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| compile(r"^[\s▎▍▌▋▊▉█│┃┤├┌┐└┘─━═•·.]+$"))
}

pub(crate) fn tool_header_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| compile(r"(?i)^(?:Edited|Read|Grepped|Globbed|Searched|Listed|Monitored)\s+\S+"))
}

pub(crate) fn tool_trace_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        compile(
            r"(?i)^(?:(?:WebSearch|WebFetch|Read|Grep|Glob|Shell|CallDynamicTool|GetDynamicTools|Wrote|StrReplace)\b.*|Found\s+\d+\s+references?)$",
        )
    })
}

pub(crate) fn ran_tool_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| compile(r"(?i)^Ran\b"))
}

pub(crate) fn ran_into_error_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| compile(r"(?i)^Ran\s+into\s+this\s+error\b"))
}

pub(crate) fn is_tool_trace_line(s: &str) -> bool {
    if tool_trace_re().is_match(s) {
        return true;
    }
    ran_tool_re().is_match(s) && !ran_into_error_re().is_match(s)
}

pub(crate) fn activity_summary_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        compile(
            r"(?i)^(?:(?:Read|Edited|Grepped|Globbed|Searched|Listed|Monitored)(?:,\s*(?:read|edited|grepped|globbed|searched|listed|monitored))+\b.*|…?\s*\d+\s+earlier items hidden.*)$",
        )
    })
}

pub(crate) fn hud_line_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        compile(
            r"(?i)^(?:.*\bAuto-review\b.*|.*\d+(?:\.\d+)?%\s*·.*|.*\d+\s+files?\s+edited.*|~\s*|Grok\s+[\d.]+\s+\w+.*|>\s*Enter to send\s*·\s*Ctrl\+J newline.*|Enter to send\s*·\s*Ctrl\+J newline.*|[━╌─]+\s+\d+%\s+\d+(?:\.\d+)?[kKmM]?/\d+(?:\.\d+)?[kKmM]?.*|⏱\s*\d+[ms].*)$",
        )
    })
}

pub(crate) fn tool_payload_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| compile(r#"(?i)['"]type['"]\s*:\s*['"]tool_use['"]"#))
}

pub(crate) fn ready_footer_line_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| compile(r"(?i)^(?:🟢|✅)\s*Ready\b.*·"))
}

pub(crate) fn thought_heading_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| compile(r"^\*\*(.+?)\*\*\s*(.*)$"))
}

pub(crate) fn ws_collapse_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| compile(r"\s+"))
}

pub(crate) fn l2_name_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| compile(r"-L[2-9]\b"))
}
