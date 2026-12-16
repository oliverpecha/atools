use serde_json::{Map, Value};

use crate::formatting::excerpt;
use crate::hooks;
use crate::jsonutil::{now_epoch, py_falsy, py_float, py_str, py_str_or_empty, take_chars};
use atools_core::duration::format_pretty_span;

use super::sanitize::{balance_md_code, md_quote_block, strip_legacy_turn_chrome, strip_tui_chrome_lines, strip_wrapping_quotes};

pub fn is_l2_execution(session_name: &str) -> bool {
    hooks::load_session_metadata(session_name)
        .and_then(|v| v.as_object().cloned())
        .and_then(|m| m.get("execution_class").map(py_str))
        .is_some_and(|class| class.trim().eq_ignore_ascii_case("L2"))
}

pub fn session_run_seconds(session_name: &str) -> f64 {
    if let Some(Value::Object(meta)) = hooks::load_session_metadata(session_name) {
        let start = py_float(meta.get("start_time").unwrap_or(&Value::Null)).unwrap_or(0.0);
        if start > 0.0 {
            return (now_epoch() - start).max(0.0);
        }
    }
    0.0
}

pub fn format_launch_header(session_name: &str, source: &str, display_label_fn: &dyn Fn(&str) -> String) -> String {
    let shown = display_label_fn(session_name);
    let phone = source.trim().eq_ignore_ascii_case("phone");
    let origin_bit = if phone { "Phone📱" } else { "VPS ☁️" };
    format!("{origin_bit}\n{shown} • started ⚡️")
}

pub fn format_launch_prompt_body(prompt: &str) -> String {
    let inner = strip_wrapping_quotes(prompt);
    if inner.is_empty() {
        "👤".to_string()
    } else {
        format!("👤\n“{inner}”")
    }
}

pub fn format_launch_card(
    session_name: &str,
    prompt: &str,
    source: &str,
    display_label_fn: &dyn Fn(&str) -> String,
) -> String {
    let head = format_launch_header(session_name, source, display_label_fn);
    let body = format_launch_prompt_body(prompt);
    format!("{head}\n──────\n{body}").trim().to_string()
}

pub fn format_vps_followup_card(prompt: &str) -> String {
    let inner = strip_wrapping_quotes(prompt);
    let quoted = if inner.is_empty() {
        "\"\"".to_string()
    } else {
        format!("\"{inner}\"")
    };
    format!("VPS ☁️\n──────\n👤\n{quoted}")
}

pub fn format_hijacked_card(
    session_name: &str,
    elapsed_s: f64,
    display_label_fn: &dyn Fn(&str) -> String,
) -> String {
    let shown = display_label_fn(session_name);
    let span = if elapsed_s > 0.0 {
        format_pretty_span(elapsed_s)
    } else {
        "its watchdog".to_string()
    };
    format!("🏴‍☠️ **{shown}** was hijacked at the end of **{span}**.\n\nResume by sending a follow-up message.")
}

pub fn ready_summary_lines(ready: &str) -> Vec<String> {
    let mut ready_bit = if ready.is_empty() {
        String::new()
    } else {
        excerpt(&strip_tui_chrome_lines(ready, ""), 1200)
    };
    if ready_bit.is_empty() && !ready.is_empty() {
        ready_bit = excerpt(ready, 1200);
    }
    ready_bit = balance_md_code(&ready_bit);
    if !ready_bit.is_empty() {
        vec!["✅ last ready".to_string(), md_quote_block(&ready_bit)]
    } else {
        vec!["☑️ no last ready".to_string()]
    }
}

pub fn format_telegram_header(_session_name: &str, _sha: &str, _mode: &str, _in_topic: bool) -> String {
    String::new()
}

pub fn format_turn_message_first(answer_text: &str, status_footer: &str, header: &str) -> String {
    let core = strip_legacy_turn_chrome(answer_text);
    let footer = status_footer.trim();
    let head = header.trim();
    let mut parts: Vec<String> = Vec::new();
    if !head.is_empty() {
        parts.push(format!("{head}\n──────"));
    }
    if !core.is_empty() {
        parts.push(core);
    }
    if !footer.is_empty() {
        parts.push(format!("──────\n{footer}"));
    }
    parts.join("\n\n").trim().to_string()
}

fn na_text(s: &str) -> String {
    let s = s.trim();
    if s.is_empty() || s == "-" {
        "n/a".to_string()
    } else {
        s.to_string()
    }
}

fn val_or<'a>(m: &'a Map<String, Value>, keys: &[&str], fallback: &'a str) -> String {
    for k in keys {
        if let Some(v) = m.get(*k) {
            if !py_falsy(v) {
                return py_str(v);
            }
        }
    }
    fallback.to_string()
}

pub fn format_params_card(session_name: &str, meta: Option<&Map<String, Value>>, sha: &str) -> String {
    let empty = Map::new();
    let m = meta.unwrap_or(&empty);
    let raw_model = py_str_or_empty(m.get("model"));
    let mut provider = py_str_or_empty(m.get("provider"));
    let mut vendor = py_str_or_empty(m.get("vendor"));
    provider = provider.trim().to_string();
    vendor = vendor.trim().to_string();
    let mut model_body = raw_model.trim().to_string();
    if let Some((pref, rest)) = model_body.split_once(':') {
        if provider.is_empty() {
            provider = pref.trim().to_string();
        }
        model_body = rest.trim().to_string();
    }
    if let Some((v_pref, m_rest)) = model_body.split_once('/') {
        if vendor.is_empty() {
            vendor = v_pref.trim().to_string();
        }
        if !vendor.is_empty() && v_pref.trim().eq_ignore_ascii_case(&vendor) {
            model_body = m_rest.trim().to_string();
        }
    }
    if vendor.is_empty() && !provider.is_empty() {
        vendor = provider.clone();
    }
    if provider.is_empty() && !vendor.is_empty() {
        provider = vendor.clone();
    }
    let effort = na_text(&val_or(m, &["thinking", "thinking_effort", "reasoning_effort"], ""));
    let mut sess_id = na_text(&val_or(m, &["id"], sha));
    if sess_id != "n/a" {
        sess_id = take_chars(&sess_id, 12).to_string();
    }
    let mut parent_id = na_text(&val_or(m, &["parent_id"], ""));
    if parent_id != "n/a" {
        parent_id = take_chars(&parent_id, 12).to_string();
    }
    let launch = if m.get("resumed_from").is_some_and(|v| !py_falsy(v)) {
        "resumed"
    } else {
        "new"
    };
    let class = na_text(&val_or(m, &["execution_class"], "L0"));
    let label = na_text(&val_or(m, &["label", "session"], session_name));
    let run_type = if m.get("single_shot").is_some_and(|v| !py_falsy(v)) {
        "one-shot run"
    } else {
        "session"
    };
    let watchdog = val_or(m, &["watchdog", "timeout"], "");
    let groups: Vec<Vec<(&str, String)>> = vec![
        vec![("class", class), ("type", run_type.to_string()), ("label", label)],
        vec![
            ("tier", na_text(&val_or(m, &["tier"], ""))),
            ("engine", na_text(&val_or(m, &["engine"], ""))),
            ("provider", na_text(&provider)),
            ("vendor", na_text(&vendor)),
            ("model", na_text(&model_body)),
            ("reasoning_effort", effort),
        ],
        vec![
            ("max_turns", na_text(&val_or(m, &["max_turns"], ""))),
            ("watchdog", na_text(&watchdog)),
            ("kill_grace", na_text(&val_or(m, &["kill_grace"], ""))),
        ],
        vec![
            ("launch", launch.to_string()),
            ("status", na_text(&val_or(m, &["status"], ""))),
            ("id", sess_id),
            ("parent_id", parent_id),
            ("cwd", na_text(&val_or(m, &["cwd"], ""))),
        ],
    ];
    let blocks: Vec<String> = groups
        .into_iter()
        .map(|grp| {
            grp.into_iter()
                .map(|(k, v)| format!("- {k}: `{v}`"))
                .collect::<Vec<_>>()
                .join("\n")
        })
        .collect();
    format!("⚙️ Session parameters\n──────\n{}", blocks.join("\n\n"))
}
