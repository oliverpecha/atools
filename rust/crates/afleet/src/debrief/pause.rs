use serde_json::Value;

use crate::cards::{
    format_approval_reasoning_section, is_max_turns_prompt_text, md_quote_block, session_run_seconds,
    strip_tui_chrome_lines,
};
use crate::cards::session_name_is_l2;
use crate::formatting::excerpt;
use crate::hooks;
use crate::jsonutil::{py_int, py_str, py_str_or_empty};
use atools_core::duration::format_pretty_span;

use super::git::git_status_short;
use super::session_cwd;

pub fn format_max_turns_pause_card(session_name: &str, telemetry: &Value) -> String {
    let tel = telemetry.as_object();
    let cwd_tel = tel.map(|m| py_str_or_empty(m.get("cwd"))).unwrap_or_default();
    let cwd = if cwd_tel.trim().is_empty() {
        session_cwd(session_name)
    } else {
        cwd_tel.trim().to_string()
    };
    let elapsed_s = session_run_seconds(session_name);
    let elapsed_bit = if elapsed_s > 0.0 {
        format_pretty_span(elapsed_s)
    } else {
        "—".to_string()
    };
    let u_turns = tel
        .and_then(|m| m.get("user_turns"))
        .and_then(py_int)
        .unwrap_or(0);
    let batch_num = u_turns.max(1);
    let recent_tools: Vec<String> = tel
        .and_then(|m| m.get("recent_tools"))
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .map(py_str)
                .filter(|s| !s.is_empty())
                .collect()
        })
        .unwrap_or_default();
    let mut batch_tools = tel
        .and_then(|m| m.get("batch_tool_calls"))
        .and_then(py_int)
        .unwrap_or(0);
    let mut total_tools = tel
        .and_then(|m| m.get("total_tool_calls"))
        .and_then(py_int)
        .unwrap_or(0);
    let engine = tel
        .map(|m| py_str_or_empty(m.get("engine")))
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "goose".to_string())
        .to_lowercase();
    if batch_tools == 0 && engine == "goose" {
        if let Some(Value::Object(g)) = hooks::match_goose_session(session_name) {
            batch_tools = g.get("batch_tool_calls").and_then(py_int).unwrap_or(batch_tools);
            total_tools = g.get("total_tool_calls").and_then(py_int).unwrap_or(total_tools);
        }
    }
    let smeta = hooks::load_session_metadata(session_name).and_then(|v| match v {
        Value::Object(m) => Some(m),
        _ => None,
    });
    let mut max_turns_val = smeta
        .as_ref()
        .and_then(|m| m.get("max_turns"))
        .filter(|v| !crate::jsonutil::py_falsy(v))
        .and_then(py_int)
        .unwrap_or(0);
    if max_turns_val <= 0 {
        let class = smeta
            .as_ref()
            .map(|m| py_str_or_empty(m.get("execution_class")))
            .unwrap_or_default();
        let is_l2 = class.to_uppercase() == "L2" || session_name_is_l2(session_name);
        if is_l2 {
            max_turns_val = 15;
        } else {
            max_turns_val = hooks::load_router_config()
                .and_then(|v| v.get("default_turns").and_then(py_int))
                .unwrap_or(50);
        }
    }
    let bubbles: Vec<String> = tel
        .and_then(|m| m.get("turn_bubbles"))
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .map(|b| py_str(b).trim().to_string())
                .filter(|s| !s.is_empty())
                .collect()
        })
        .unwrap_or_default();
    let prior: Vec<&String> = bubbles.iter().filter(|b| !is_max_turns_prompt_text(b)).collect();
    let last_note = prior.last().map(|b| {
        excerpt(&strip_tui_chrome_lines(b, &engine), 700)
    });
    let git_lines = if !cwd.is_empty() && std::path::Path::new(&cwd).is_dir() {
        git_status_short(&cwd)
    } else {
        Vec::new()
    };
    let fence = "`".repeat(3);
    let mut tool_bit = format!("`{batch_tools}` tool calls");
    if total_tools > batch_tools {
        tool_bit.push_str(&format!(" (`{total_tools}` total)"));
    }
    let mut parts = vec![
        format!("⏸️ **{max_turns_val}-Turn Cap Reached — Awaiting Approval**"),
        format!("• **Progress:** Batch #{batch_num} · {tool_bit} · elapsed **{elapsed_bit}**"),
    ];
    if !cwd.is_empty() && cwd != "unknown" {
        parts.push(format!("• **Worktree:** `{cwd}`"));
    }
    if !git_lines.is_empty() {
        parts.push("• **Modified Files (`git status -s`):**".to_string());
        parts.push(format!("{fence}\n{}\n{fence}", git_lines.join("\n")));
    } else {
        parts.push("• **Modified Files:** _working tree clean_".to_string());
    }
    if !recent_tools.is_empty() {
        parts.push("• **Recent Actions:**".to_string());
        let start = recent_tools.len().saturating_sub(5);
        for t in &recent_tools[start..] {
            parts.push(format!("  ◦ `{t}`"));
        }
    }
    let mut reasoning_section = String::new();
    if hooks::reasoning_hooks_ready() {
        let thoughts_on = hooks::forward_thinking_enabled(session_name);
        let user_turns = tel
            .and_then(|m| m.get("user_turns"))
            .and_then(py_int)
            .unwrap_or(0);
        let emitted = hooks::watch_emitted_thoughts(session_name, user_turns);
        let cur = string_list(tel.and_then(|m| m.get("turn_thoughts")));
        let prev = string_list(tel.and_then(|m| m.get("prev_turn_thoughts")));
        reasoning_section = format_approval_reasoning_section(
            Some(&cur),
            Some(&prev),
            emitted,
            thoughts_on,
        );
    }
    if let Some(note) = last_note {
        if !note.is_empty() {
            parts.push(String::new());
            parts.push("📝 **Last Agent Note:**".to_string());
            parts.push(md_quote_block(&note));
        }
    }
    if !reasoning_section.is_empty() {
        parts.push(String::new());
        parts.push(reasoning_section);
    }
    parts.push(String::new());
    parts.push("Tap **▶️ Continue (Yes)** below (or reply `Yes`) to grant another turn batch.".to_string());
    parts.join("\n").trim().to_string()
}

fn string_list(v: Option<&Value>) -> Vec<String> {
    v.and_then(|val| val.as_array())
        .map(|arr| arr.iter().map(py_str).collect())
        .unwrap_or_default()
}
