//! Audit header, markdown dump, and dialogue printing.

use std::sync::OnceLock;

use atools_core::terminal::{palette, wrap_indent};
use regex::Regex;

use super::loaders::{milestone_emoji, parse_milestone_heading_and_body};
use super::{is_harness_prompt, DialogueEntry, SessionAudit};
use crate::history::resolve_for_show;
use crate::out::{out_print, out_println};
use crate::reader::load_all_session_names;
use crate::renderers::{format_inline_md, render_markdown};

fn uuidish_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$|^[0-9a-f]{8}$")
            .expect("valid uuidish regex")
    })
}

fn py_line_count(text: &str) -> usize {
    super::lines::py_line_count(text)
}

fn commas(n: i64) -> String {
    let neg = n < 0;
    let digits = n.unsigned_abs().to_string();
    let mut parts = Vec::new();
    let mut i = digits.len();
    while i > 0 {
        let start = i.saturating_sub(3);
        parts.push(&digits[start..i]);
        i = start;
    }
    parts.reverse();
    let body = parts.join(",");
    if neg { format!("-{body}") } else { body }
}

pub fn turn_accounting(user_turns: i64, agent_turns: i64, tool_calls: i64) -> String {
    format!("{user_turns} user turns | {agent_turns} agent turns | {tool_calls} tool calls")
}

pub fn print_audit_header(audit: &SessionAudit) {
    let c = palette();
    let meta = &audit.meta;
    out_println(&format!("\n{}{}{}", c.bold, "═".repeat(80), c.reset));
    out_println(&format!(
        "  {}SESSION AUDIT:{} {}{}{}",
        c.bold, c.reset, c.cyan, audit.full_id, c.reset
    ));
    out_println(&format!("{}{}{}", c.bold, "═".repeat(80), c.reset));
    out_println(&format!("  {}Metadata{}", c.bold, c.reset));
    out_println(&format!("    Session Title:     {}", meta.title));
    out_println(&format!("    Dispatched Model:  {}{}{}", c.cyan, meta.model, c.reset));
    out_println(&format!("    Start Time (UTC):  {}", meta.created_utc));
    out_println(&format!("    End Time (UTC):    {}", meta.updated_utc));
    out_println(&format!("    Active Wall-Clock: {}{}{}", c.yellow, meta.duration, c.reset));
    out_println(&format!("    Workspace Root:    {}", meta.cwd));
    out_println(&format!("  {}{}{}", c.gray, "─".repeat(76), c.reset));
    out_println(&format!(
        "  {}Heuristic Wire Reconstruction{} {}(Tool-Payload & Reasoning Simulation){}",
        c.bold, c.reset, c.gray, c.reset
    ));
    let fresh_pct = 100.0 - audit.cache_pct;
    out_println(&format!("    Cumulative Prompt Context:   ~{} tokens", commas(audit.total_in)));
    out_println(&format!(
        "      Cache Read (Repeated):     ~{} tokens ({:.1}%)",
        commas(audit.cum_cached),
        audit.cache_pct
    ));
    out_println(&format!(
        "      Fresh Input (Payloads):    ~{} tokens ({fresh_pct:.1}%)",
        commas(audit.cum_fresh)
    ));
    out_println(&format!("    Cumulative Output Tokens:    ~{} tokens", commas(audit.cum_out)));
    out_println(&format!("    Total Wire Token Volume:     ~{} tokens", commas(audit.total_tokens)));
    out_println(&format!("  {}{}{}", c.gray, "─".repeat(76), c.reset));
    out_println(&format!(
        "  {}Estimated Realized Billing{} {}({}){}",
        c.bold, c.reset, c.gray, meta.model, c.reset
    ));
    let uncached = audit.uncached_cost;
    let absorbed = if uncached == 0.0 {
        100.0
    } else {
        100.0 - (audit.realized_cost / uncached * 100.0)
    };
    out_println(&format!(
        "    Realized Cost:               {}~${:.2}{} {}(~{:.1}% of $20/mo plan){}",
        c.green, audit.realized_cost, c.reset, c.gray, audit.plan_pct, c.reset
    ));
    out_println(&format!(
        "    Uncached Benchmark:          ~${uncached:.2} {}(absorbed {absorbed:.1}% via caching){}",
        c.gray, c.reset
    ));
    out_println(&format!("    Effective Blended Rate:      ~${:.3} / 1M tokens", audit.blended));
    out_println(&format!("  {}{}{}", c.gray, "─".repeat(76), c.reset));
    out_println(&format!("  {}Operational Telemetry{}", c.bold, c.reset));
    if audit.total_db_messages > 0 {
        out_println(&format!(
            "    {}Goose Memory Assurance:{}     {}↻ {} messages ({} user turns) stored in Goose history{}",
            c.bold, c.reset, c.green, audit.total_db_messages, audit.user_turns, c.reset
        ));
    }
    out_println(&format!(
        "    Turn Accounting:             {}",
        turn_accounting(audit.user_turns, audit.agent_turns, audit.tool_calls)
    ));
    let dialogue_tokens = (audit.dialogue_chars as f64 / 3.7) as i64;
    out_println(&format!(
        "    Logged Transcript Text:      ~{} dialogue tokens ({} entries)",
        commas(dialogue_tokens),
        audit.dialogue.len()
    ));
    out_println(&format!("{}{}{}\n", c.bold, "═".repeat(80), c.reset));
}

pub fn md_fence(code: &str, lang: &str) -> String {
    let body = code.trim_end_matches('\n');
    let mut ticks = "```".to_string();
    while body.contains(&ticks) {
        ticks.push('`');
    }
    format!("{ticks}{lang}\n{body}\n{ticks}")
}

pub fn md_blockquote(text: &str) -> Vec<String> {
    let raw = text.trim_end_matches('\n');
    if raw.trim().is_empty() {
        return vec![">".to_string()];
    }
    super::lines::py_splitlines(raw)
        .into_iter()
        .map(|line| if line.is_empty() { ">".to_string() } else { format!("> {line}") })
        .collect()
}

pub fn format_tool_markdown(name: &str, args: &serde_json::Value) -> String {
    let label = if name.is_empty() { "Tool" } else { name };
    let Some(map) = args.as_object() else {
        return format!("- **{label}**\n\n{}", md_fence(&args.to_string(), ""));
    };
    if label == "Shell" || map.contains_key("command") {
        let cmd = map.get("command").and_then(|v| v.as_str()).unwrap_or("");
        let desc = map.get("description").and_then(|v| v.as_str()).unwrap_or("").trim();
        let head = if desc.is_empty() { "- **Shell**".to_string() } else { format!("- **Shell** — {desc}") };
        return if cmd.is_empty() { head } else { format!("{head}\n\n{}", md_fence(cmd, "bash")) };
    }
    if label == "Read" || (map.contains_key("path") && label != "Write" && label != "StrReplace") {
        let path = map.get("path").and_then(|v| v.as_str()).unwrap_or("");
        let spec = if map.contains_key("start_line") || map.contains_key("end_line") {
            let start = map.get("start_line").map(|v| v.to_string()).unwrap_or_else(|| "1".into());
            if let Some(end) = map.get("end_line") {
                format!(" (lines {start}-{end})")
            } else {
                format!(" (line {start}+)")
            }
        } else {
            String::new()
        };
        return format!("- **Read** `{path}`{spec}");
    }
    if label == "Write" {
        let path = map.get("path").and_then(|v| v.as_str()).unwrap_or("");
        let content = map.get("contents").or_else(|| map.get("content")).and_then(|v| v.as_str()).unwrap_or("");
        let n = py_line_count(content);
        let extra = if n > 0 { format!(" (+{n} lines)") } else { String::new() };
        return format!("- **Write** `{path}`{extra}");
    }
    if label == "StrReplace" {
        let path = map.get("path").and_then(|v| v.as_str()).unwrap_or("");
        let old_n = py_line_count(map.get("old_string").or_else(|| map.get("old_str")).and_then(|v| v.as_str()).unwrap_or(""));
        let new_n = py_line_count(map.get("new_string").or_else(|| map.get("new_str")).and_then(|v| v.as_str()).unwrap_or(""));
        return format!("- **Edit** `{path}` (+{new_n} −{old_n})");
    }
    if label == "Glob" {
        let pat = map.get("glob_pattern").or_else(|| map.get("pattern")).and_then(|v| v.as_str()).unwrap_or("");
        return format!("- **Glob** `{pat}`");
    }
    if label == "Grep" {
        let pat = map.get("pattern").and_then(|v| v.as_str()).unwrap_or("");
        return format!("- **Grep** `{pat}`");
    }
    let bits: Vec<String> = map
        .iter()
        .filter(|(k, _)| !matches!(k.as_str(), "contents" | "new_string" | "old_string" | "content" | "old_str"))
        .map(|(k, v)| {
            let piece = format!("{k}={v}");
            piece.chars().take(80).collect()
        })
        .collect();
    let detail = bits.join(", ");
    if detail.is_empty() { format!("- **{label}**") } else { format!("- **{label}** — {detail}") }
}

pub fn markdown_session_label(target: &str, full_id: &str) -> String {
    let raw = target.trim();
    if !raw.is_empty() && !uuidish_re().is_match(raw) {
        return raw.to_string();
    }
    let fid = if full_id.trim().is_empty() { raw } else { full_id.trim() };
    let records = load_all_session_names();
    for rec in records {
        let sess = rec.get("session").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
        let cid = rec.get("chat_id").or_else(|| rec.get("resumed_from")).and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
        if sess.is_empty() {
            continue;
        }
        let fid8: String = fid.chars().take(8).collect();
        if !cid.is_empty() && (fid.starts_with(&cid) || cid.starts_with(&fid8)) {
            return sess;
        }
        if fid.starts_with(&sess) || sess.starts_with(&fid8) {
            return sess;
        }
    }
    fid.chars().take(8).collect()
}

pub fn format_session_markdown(audit: &SessionAudit) -> String {
    let meta = &audit.meta;
    let title = markdown_session_label(&audit.label, &audit.full_id);
    let mut lines = vec![
        format!("# {title}"),
        String::new(),
        format!("`{}` · {} · {}", audit.full_id, meta.model, meta.duration),
        String::new(),
        format!("- **Started:** {}", meta.created_utc),
        format!("- **Ended:** {}", meta.updated_utc),
        format!("- **Workspace:** `{}`", meta.cwd),
        format!(
            "- **Turns:** {} user · {} agent · {} tools",
            audit.user_turns, audit.agent_turns, audit.tool_calls
        ),
        format!("- **Est. cost:** ~${:.2}", audit.realized_cost),
        String::new(),
        "---".into(),
        String::new(),
    ];
    for item in &audit.dialogue {
        match item.role.as_str() {
            "USER" => {
                let heading = if is_harness_prompt(&item.text) { "## ⚡ Harness" } else { "## 👤 User" };
                lines.push(heading.into());
                lines.push(String::new());
                lines.extend(md_blockquote(&item.text));
                lines.push(String::new());
            }
            "THOUGHT" => {
                let raw_lines = super::lines::py_splitlines(&item.text);
                let thought_title = raw_lines.first().map(|s| s.replace("**", "").trim().to_string()).unwrap_or_else(|| "mulling".into());
                let body = if raw_lines.len() > 1 { raw_lines[1..].join("\n").trim().to_string() } else { String::new() };
                lines.push(format!("## 🧠 Mulling: {thought_title}"));
                lines.push(String::new());
                if !body.is_empty() {
                    lines.extend(md_blockquote(&body));
                    lines.push(String::new());
                }
            }
            "MILESTONE" => {
                let (m_title, m_body) = parse_milestone_heading_and_body(&item.text);
                lines.push(format!("## {} {m_title}", milestone_emoji(&m_title)));
                lines.push(String::new());
                if !m_body.is_empty() {
                    lines.extend(md_blockquote(&m_body));
                    lines.push(String::new());
                }
            }
            "DRAFT" => {
                lines.push("## ✍️ Draft".into());
                lines.push(String::new());
                lines.push(item.text.trim_end().to_string());
                lines.push(String::new());
            }
            "AGENT" => {
                lines.push("## ✅ Ready".into());
                lines.push(String::new());
                lines.push(item.text.trim_end().to_string());
                lines.push(String::new());
            }
            "TOOL" => {
                lines.push(format_tool_markdown(&item.tool_name, &item.tool_args));
                lines.push(String::new());
            }
            _ => {}
        }
    }
    let mut text = lines.join("\n");
    text = text.trim().to_string();
    text.push('\n');
    text
}

pub fn slice_last_user_turns(dialogue: &[DialogueEntry], last_turns: Option<u64>) -> (Vec<DialogueEntry>, u64, u64) {
    let idxs: Vec<usize> = dialogue.iter().enumerate().filter(|(_, d)| d.role == "USER").map(|(i, _)| i).collect();
    let total = idxs.len() as u64;
    let Some(n) = last_turns else {
        return (dialogue.to_vec(), total, total);
    };
    if n == 0 {
        return (Vec::new(), 0, total);
    }
    if idxs.is_empty() || n as usize >= idxs.len() {
        return (dialogue.to_vec(), total, total);
    }
    let start = idxs[idxs.len() - n as usize];
    (dialogue[start..].to_vec(), n, total)
}

pub fn opening_turns_banner(shown: u64, total: u64, resuming: bool) -> String {
    if resuming {
        format!("Opening last {shown} of {total} user turns before resume")
    } else if shown < total {
        format!("Opening last {shown} of {total} user turns")
    } else {
        format!("Opening {total} user turns")
    }
}

pub fn session_markdown_dump(target: &str, last_turns: Option<u64>, name_only: bool) -> Result<String, crate::history::HistoryError> {
    let Some((fpath, full_id)) = resolve_for_show(target, name_only)? else {
        return Ok(String::new());
    };
    let mut audit = super::loaders::load_session_audit(&fpath, &full_id);
    let (shown, _, _) = slice_last_user_turns(&audit.dialogue, last_turns);
    audit.dialogue = shown;
    audit.label = target.to_string();
    Ok(format_session_markdown(&audit))
}

pub fn print_dialogue(dialogue: &[DialogueEntry]) {
    let c = palette();
    for item in dialogue {
        match item.role.as_str() {
            "USER" => {
                if is_harness_prompt(&item.text) {
                    out_println(&format!("\n{}{}⚡ HARNESS CALLBACK:{}", c.magenta, c.bold, c.reset));
                    out_println(&format!("{}\n", wrap_indent(&item.text, &format!("  {}│{} ", c.gray, c.reset), None)));
                } else {
                    out_println(&format!("\n{}{}👤 USER:{}", c.cyan, c.bold, c.reset));
                    out_println(&format!("{}\n", wrap_indent(&item.text, "  ", None)));
                }
            }
            "THOUGHT" => {
                let lines = super::lines::py_splitlines(&item.text);
                let title = lines.first().map(|s| s.replace("**", "").trim().to_string()).unwrap_or_default();
                let body = if lines.len() > 1 { lines[1..].join("\n").trim().to_string() } else { String::new() };
                out_println(&format!("\n  {}💭 {}{title}{}", c.gray, c.bold, c.reset));
                if !body.is_empty() {
                    out_println(&wrap_indent(&format_inline_md(&body), &format!("    {}│{} ", c.gray, c.reset), None));
                }
            }
            "MILESTONE" => {
                let (m_title, m_body) = parse_milestone_heading_and_body(&item.text);
                out_println(&format!("\n  {}{} {}{m_title}{}", c.cyan, milestone_emoji(&m_title), c.bold, c.reset));
                if !m_body.is_empty() {
                    out_println(&wrap_indent(&format_inline_md(&m_body), &format!("    {}│{} ", c.gray, c.reset), None));
                }
            }
            "AGENT" => {
                out_println(&format!("\n{}{}🤖 AGENT:{}", c.green, c.bold, c.reset));
                out_println(&format!("{}\n", render_markdown(&item.text, "  ")));
            }
            "TOOL" => out_println(&format!("  {}", item.text)),
            _ => {}
        }
    }
}

pub struct ShowRequest<'a> {
    pub target: &'a str,
    pub summary_only: bool,
    pub name_only: bool,
    pub last_turns: Option<u64>,
    pub depth_only: bool,
    pub resuming: bool,
    pub missing_ok: bool,
    pub markdown: bool,
}

pub fn show_session(req: ShowRequest<'_>) -> i32 {
    let resolved = match resolve_for_show(req.target, req.name_only) {
        Ok(v) => v,
        Err(err) => {
            out_println(&err.to_string());
            return 1;
        }
    };
    let Some((fpath, full_id)) = resolved else {
        if req.missing_ok {
            return 0;
        }
        let kind = if req.name_only { "name" } else { "id/name" };
        out_println(&format!("Error: Session {kind} '{}' not found.", req.target));
        return 1;
    };
    let mut audit = super::loaders::load_session_audit(&fpath, &full_id);
    let c = palette();
    if req.depth_only {
        out_println(&format!(
            "{}SESSION DEPTH{} {}{full_id}{}\n  {}",
            c.bold,
            c.reset,
            c.cyan,
            c.reset,
            turn_accounting(audit.user_turns, audit.agent_turns, audit.tool_calls)
        ));
        return 0;
    }
    let (shown_dialogue, shown, total) = slice_last_user_turns(&audit.dialogue, req.last_turns);
    if req.markdown {
        audit.dialogue = shown_dialogue;
        audit.label = req.target.to_string();
        out_print(&format_session_markdown(&audit));
        return 0;
    }
    print_audit_header(&audit);
    if req.summary_only {
        return 0;
    }
    if req.last_turns.is_some() || req.resuming {
        out_println(&format!("{}{}{}", c.bold, opening_turns_banner(shown, total, req.resuming), c.reset));
        if req.resuming {
            out_println(&format!(
                "{}Live history replay is skipped. Use --last N to open more, --last all for the full log, or asessions <id> --depth for totals.{}\n",
                c.gray, c.reset
            ));
        } else if shown < total {
            let short: String = full_id.chars().take(8).collect();
            out_println(&format!(
                "{}Use --last N (or omit it) to open more. Totals: asessions {short} --depth{}\n",
                c.gray, c.reset
            ));
        }
    }
    print_dialogue(&shown_dialogue);
    out_println(&format!("\n{}", "─".repeat(80)));
    let short: String = full_id.chars().take(8).collect();
    out_println(&format!(
        "✨ {}Session {short}{} · {}{}{} · {} user | {} agent | {} tools · {}~${:.2}{}",
        c.bold, c.reset, c.cyan, audit.meta.model, c.reset, audit.user_turns, audit.agent_turns, audit.tool_calls, c.green, audit.realized_cost, c.reset
    ));
    out_println(&format!("{}\n", "─".repeat(80)));
    0
}

#[cfg(test)]
mod tests {
    use super::{format_session_markdown, format_tool_markdown, opening_turns_banner, slice_last_user_turns, turn_accounting};
    use crate::audit::{AuditMeta, DialogueEntry, SessionAudit};
    use serde_json::json;

    fn entry(role: &str, text: &str) -> DialogueEntry {
        DialogueEntry {
            role: role.to_string(),
            text: text.to_string(),
            tool_name: String::new(),
            tool_args: json!(null),
        }
    }

    fn sample() -> SessionAudit {
        let mut tool = entry("TOOL", "");
        tool.tool_name = "Shell".into();
        tool.tool_args = json!({"command": "echo ok", "description": "probe"});
        SessionAudit {
            meta: AuditMeta {
                model: "auto".into(),
                title: "Wave 5".into(),
                duration: "2m".into(),
                created_ms: None,
                updated_ms: None,
                created_utc: "Wed, Dec 09, 2026 · 18:00 UTC".into(),
                updated_utc: "Wed, Dec 09, 2026 · 18:02 UTC".into(),
                cwd: "/work/asessions".into(),
                approval_mode: String::new(),
            },
            full_id: "abc123def456".into(),
            label: "wave5-fix".into(),
            total_db_messages: 4,
            dialogue: vec![
                entry("USER", "briefly inform the user about the task result and stop"),
                entry("USER", "Show the summary"),
                entry("AGENT", "Summary ready."),
                tool,
            ],
            user_turns: 2,
            agent_turns: 1,
            tool_calls: 1,
            dialogue_chars: 40,
            total_in: 100,
            cum_cached: 80,
            cum_fresh: 20,
            cum_out: 10,
            total_tokens: 110,
            cache_pct: 80.0,
            realized_cost: 1.25,
            uncached_cost: 2.5,
            blended: 0.5,
            plan_pct: 6.25,
        }
    }

    #[test]
    fn summary_depth_and_markdown_rendering() {
        let audit = sample();
        assert_eq!(
            turn_accounting(audit.user_turns, audit.agent_turns, audit.tool_calls),
            "2 user turns | 1 agent turns | 1 tool calls"
        );
        let md = format_session_markdown(&audit);
        assert!(md.starts_with("# wave5-fix\n"), "{md}");
        assert!(md.contains("`abc123def456` · auto · 2m"));
        assert!(md.contains("- **Started:** Wed, Dec 09, 2026 · 18:00 UTC"));
        assert!(md.contains("- **Turns:** 2 user · 1 agent · 1 tools"));
        assert!(md.contains("- **Est. cost:** ~$1.25"));
        assert!(md.contains("## ⚡ Harness"));
        assert!(md.contains("## 👤 User"));
        assert!(md.contains("> Show the summary"));
        assert!(md.contains("## ✅ Ready"));
        assert!(md.contains("Summary ready."));
        assert!(md.contains("- **Shell** — probe"));
        assert!(md.contains("echo ok"));
        assert_eq!(
            format_tool_markdown("Write", &json!({"path": "a.rs", "contents": "one\ntwo\n"})),
            "- **Write** `a.rs` (+2 lines)"
        );
        assert_eq!(
            format_tool_markdown(
                "StrReplace",
                &json!({"path": "a.rs", "old_string": "one\n", "new_string": "one\ntwo"})
            ),
            "- **Edit** `a.rs` (+2 −1)"
        );
        assert_eq!(
            format_tool_markdown("Read", &json!({"path": "a.rs", "start_line": 3, "end_line": 9})),
            "- **Read** `a.rs` (lines 3-9)"
        );
        assert_eq!(
            format_tool_markdown("Write", &json!({"path": "empty.rs", "contents": ""})),
            "- **Write** `empty.rs`"
        );
        assert_eq!(super::py_line_count(""), 0);
        assert_eq!(super::py_line_count("\n"), 1);
        assert_eq!(super::py_line_count("one\ntwo\n"), 2);
        assert_eq!(super::py_line_count("one\r\ntwo\r\n"), 2);
        assert_eq!(super::py_line_count("only\r"), 1);
        assert_eq!(
            format_tool_markdown("Write", &json!({"path": "a.rs", "contents": "one\r\ntwo\r\n"})),
            "- **Write** `a.rs` (+2 lines)"
        );
        assert_eq!(
            format_tool_markdown("StrReplace", &json!({"path": "a.rs", "old_string": "", "new_string": "one\r\n"})),
            "- **Edit** `a.rs` (+1 −0)"
        );

        let (shown, n, total) = slice_last_user_turns(&audit.dialogue, Some(1));
        assert_eq!((n, total), (1, 2));
        assert_eq!(shown[0].text, "Show the summary");
        assert!(!shown.iter().any(|item| item.text.contains("task result")));
        assert_eq!(opening_turns_banner(n, total, false), "Opening last 1 of 2 user turns");
        assert_eq!(opening_turns_banner(2, 2, false), "Opening 2 user turns");
        assert_eq!(
            opening_turns_banner(1, 2, true),
            "Opening last 1 of 2 user turns before resume"
        );
    }
}
