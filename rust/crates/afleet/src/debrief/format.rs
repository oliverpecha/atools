//! Technical session debrief card.

use serde_json::{Map, Value};

use crate::cards::{md_quote_block, session_run_seconds};
use crate::cards::strip_wrapping_quotes;
use crate::formatting::excerpt;
use crate::hooks;
use crate::jsonutil::{fmt_commas_i64, now_epoch, py_float, py_int, py_str, py_str_or_empty, take_chars};
use crate::state::get_session_origin;
use atools_core::duration::{duration_to_seconds, format_pretty_span};

use super::git::git_dirty_count;

const COMPACTION_START_TURN: i64 = 32;
const CONTEXT_PLATEAU_FLOOR: i64 = 62000;
const CONTEXT_PLATEAU_PEAK: i64 = 86000;

fn obj(v: Option<&Value>) -> Option<&Map<String, Value>> {
    v.and_then(|val| val.as_object())
}

fn sec(title: &str, emoji: &str) -> Vec<String> {
    vec![String::new(), "────────".to_string(), format!("{emoji} **{title}**"), String::new()]
}

pub fn format_session_debrief(session_name: &str, sha: &str) -> String {
    let run_v = hooks::load_session_metadata(session_name);
    let run = obj(run_v.as_ref());
    let mut tel_v = hooks::get_session_turn_telemetry(session_name);
    let sha_param = sha.trim();
    if obj(tel_v.as_ref())
        .and_then(|m| m.get("sha"))
        .map(|v| py_str_or_empty(Some(v)))
        .unwrap_or_default()
        .is_empty()
        && !sha_param.is_empty()
        && sha_param != "-"
    {
        if let Some(alt) = hooks::get_session_turn_telemetry(sha_param) {
            tel_v = Some(alt);
        }
    }
    let tel = obj(tel_v.as_ref());
    let name = run
        .map(|m| py_str_or_empty(m.get("session")).trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| {
            if session_name.trim().is_empty() {
                "—".to_string()
            } else {
                session_name.trim().to_string()
            }
        });
    let mut sha_s = tel
        .map(|m| py_str_or_empty(m.get("sha")))
        .unwrap_or_default();
    if sha_s.trim().is_empty() {
        sha_s = if sha_param == "-" { String::new() } else { sha_param.to_string() };
    }
    if sha_s.trim().is_empty() {
        sha_s = run.map(|m| py_str_or_empty(m.get("sha"))).unwrap_or_default();
    }
    sha_s = sha_s.trim().to_string();
    if sha_s == "-" {
        sha_s.clear();
    }
    sha_s = take_chars(&sha_s, 8).to_string();
    let mut full_id = tel.map(|m| py_str_or_empty(m.get("full_id")).trim().to_string()).unwrap_or_default();
    let mut model = tel
        .map(|m| py_str_or_empty(m.get("model")))
        .filter(|s| !s.trim().is_empty())
        .or_else(|| run.map(|m| py_str_or_empty(m.get("model"))))
        .unwrap_or_default();
    model = model.trim().to_string();
    let tier = run.map(|m| py_str_or_empty(m.get("tier")).trim().to_string()).unwrap_or_default();
    let origin = get_session_origin(session_name, None);
    let mut cwd = tel
        .map(|m| py_str_or_empty(m.get("cwd")))
        .filter(|s| !s.trim().is_empty())
        .or_else(|| run.map(|m| py_str_or_empty(m.get("cwd"))))
        .unwrap_or_default();
    cwd = cwd.trim().to_string();
    let mut approval = String::new();
    let mut title = String::new();
    let mut created_utc = String::new();
    let mut updated_utc = String::new();
    let meta_key = if !sha_s.is_empty() {
        sha_s.clone()
    } else if !full_id.is_empty() {
        full_id.clone()
    } else {
        name.clone()
    };
    if let Some(Value::Object(sm)) = hooks::get_session_meta(&meta_key) {
        approval = py_str_or_empty(sm.get("approval_mode")).trim().to_string();
        title = py_str_or_empty(sm.get("title")).trim().to_string();
        created_utc = py_str_or_empty(sm.get("created_utc")).trim().to_string();
        updated_utc = py_str_or_empty(sm.get("updated_utc")).trim().to_string();
        if cwd.is_empty() || cwd == "unknown" {
            let alt = py_str_or_empty(sm.get("cwd")).trim().to_string();
            if !alt.is_empty() {
                cwd = alt;
            }
        }
        if model.is_empty() || model == "gemini-3.8-flash" {
            model = match sm.get("model") {
                Some(raw) if !crate::jsonutil::py_falsy(raw) => py_str(raw),
                _ => model,
            };
        }
    }
    let mut elapsed_s = session_run_seconds(session_name);
    if elapsed_s <= 0.0 {
        let start = run.and_then(|m| m.get("start_time")).and_then(py_float).unwrap_or(0.0);
        let mtime = tel.and_then(|m| m.get("mtime")).and_then(py_float).unwrap_or(0.0);
        elapsed_s = if start > 0.0 && mtime > start { mtime - start } else { 0.0 };
    }
    let elapsed_bit = if elapsed_s > 0.0 { format_pretty_span(elapsed_s) } else { "—".to_string() };
    let wd = run.map(|m| py_str_or_empty(m.get("watchdog")).trim().to_string()).unwrap_or_default();
    let cap = if wd.is_empty() { None } else { duration_to_seconds(&wd) };
    let start = run.and_then(|m| m.get("start_time")).and_then(py_float).unwrap_or(0.0);
    let timeout_bit = if let Some(cap) = cap {
        if start > 0.0 && cap > 0 {
            let left = ((start + cap as f64) - now_epoch()).max(0.0);
            if left <= 0.0 {
                format!("expired ({wd})")
            } else {
                format!("{} left of {wd}", format_pretty_span(left))
            }
        } else if wd.is_empty() || wd == "0" || wd == "off" {
            "off".to_string()
        } else {
            wd.clone()
        }
    } else if wd.is_empty() || wd == "0" || wd == "off" {
        "off".to_string()
    } else {
        if wd.is_empty() { "off".to_string() } else { wd.clone() }
    };
    let mut carried = "—".to_string();
    let mut cache_bit = String::new();
    let mut fresh_bit = String::new();
    let mut out_bit = String::new();
    let mut wire_bit = String::new();
    let mut cost_bit = String::new();
    let mut user_n = tel.and_then(|m| m.get("user_turns")).cloned();
    let mut agent_n = tel.and_then(|m| m.get("assistant_turns")).cloned();
    let mut tool_n: i64 = 0;
    let mut dialogue: Vec<Value> = Vec::new();
    if let Some(Value::Object(audit)) = hooks::load_session_audit(session_name).or_else(|| {
        if sha_s.is_empty() { None } else { hooks::load_session_audit(&sha_s) }
    }) {
        if full_id.is_empty() {
            full_id = py_str_or_empty(audit.get("full_id"));
            if full_id.is_empty() {
                full_id = py_str_or_empty(audit.get("fid"));
            }
        }
        let carried_n = audit.get("total_in").and_then(py_int).unwrap_or(0);
        let cached_n = audit.get("cum_cached").and_then(py_int).unwrap_or(0);
        let fresh_n = audit.get("cum_fresh").and_then(py_int).unwrap_or(0);
        let out_n = audit.get("cum_out").and_then(py_int).unwrap_or(0);
        let wire_n = audit.get("total_tokens").and_then(py_int).unwrap_or(0);
        tool_n = audit.get("tool_calls").and_then(py_int).unwrap_or(0);
        if carried_n != 0 {
            carried = format!("~{}", fmt_commas_i64(carried_n));
        }
        if cached_n != 0 {
            let pct = audit.get("cache_pct").and_then(py_float).unwrap_or(0.0);
            cache_bit = format!("~{} ({:.0}%)", fmt_commas_i64(cached_n), pct);
        }
        if fresh_n != 0 {
            fresh_bit = format!("~{}", fmt_commas_i64(fresh_n));
        }
        if out_n != 0 {
            out_bit = format!("~{}", fmt_commas_i64(out_n));
        }
        if wire_n != 0 {
            wire_bit = format!("~{}", fmt_commas_i64(wire_n));
        }
        if let Some(cost) = audit.get("realized_cost").and_then(py_float) {
            if cost > 0.0 {
                cost_bit = format!("~${cost:.2} heuristic");
            }
        }
        if audit.get("user_turns").is_some_and(|v| !v.is_null()) {
            user_n = audit.get("user_turns").cloned();
        }
        if audit.get("agent_turns").is_some_and(|v| !v.is_null()) {
            agent_n = audit.get("agent_turns").cloned();
        }
        if let Some(d) = audit.get("dialogue").and_then(|v| v.as_array()) {
            dialogue = d.clone();
        }
        if let Some(Value::Object(ameta)) = audit.get("meta") {
            if title.is_empty() {
                title = py_str_or_empty(ameta.get("title"));
            }
            if created_utc.is_empty() {
                created_utc = py_str_or_empty(ameta.get("created_utc"));
            }
            if updated_utc.is_empty() {
                updated_utc = py_str_or_empty(ameta.get("updated_utc"));
            }
        }
    }
    let tools_s = tel
        .and_then(|m| m.get("recent_tools"))
        .and_then(|v| v.as_array())
        .filter(|a| !a.is_empty())
        .map(|tools| tools.iter().map(|t| format!("`{}`", py_str(t))).collect::<Vec<_>>().join(", "))
        .unwrap_or_else(|| "_none this turn_".to_string());
    let dirty = git_dirty_count(if cwd.is_empty() || cwd == "unknown" { None } else { Some(cwd.as_str()) });
    let last_user = tel.map(|m| py_str_or_empty(m.get("last_user_msg")).trim().to_string()).unwrap_or_default();
    let resumed = run.map(|m| py_str_or_empty(m.get("resumed_from")).trim().to_string()).unwrap_or_default();
    let mut exit_code = run.and_then(|m| m.get("exit_code")).cloned();
    if let Some(code) = hooks::read_exit_code(session_name) {
        exit_code = Some(Value::from(code));
    }
    let mut lines = vec!["🛠 **debrief**".to_string()];
    lines.extend(sec("identity", "🪪"));
    lines.push(format!("session  `{name}`"));
    if !title.is_empty() && title != "N/A" && title != name {
        lines.push(format!("title  _{title}_"));
    }
    lines.push(format!("sha  `{}`", if sha_s.is_empty() { "—".to_string() } else { sha_s.clone() }));
    if !full_id.is_empty() {
        lines.push(format!("uuid  `{full_id}`"));
    }
    let mut model_line = format!("model  `{}`", if model.is_empty() { "—".to_string() } else { model });
    if !tier.is_empty() {
        model_line.push_str("  ·  ");
        model_line.push_str(&tier);
    }
    lines.push(model_line);
    if !origin.is_empty() {
        lines.push(format!("origin  {origin}"));
    }
    lines.extend(sec("clock", "⏱"));
    lines.push(format!("elapsed  **{elapsed_bit}**"));
    lines.push(format!("timeout  **{timeout_bit}**"));
    if !created_utc.is_empty() && created_utc != "N/A" {
        lines.push(format!("started  {created_utc}"));
    }
    if !updated_utc.is_empty() && updated_utc != "N/A" {
        lines.push(format!("updated  {updated_utc}"));
    }
    lines.extend(sec("tokens", "🎟"));
    lines.push(format!("carried  **{carried}**"));
    if !cache_bit.is_empty() { lines.push(format!("cache  {cache_bit}")); }
    if !fresh_bit.is_empty() { lines.push(format!("fresh  {fresh_bit}")); }
    if !out_bit.is_empty() { lines.push(format!("output  {out_bit}")); }
    if !wire_bit.is_empty() { lines.push(format!("wire  {wire_bit}")); }
    if !cost_bit.is_empty() { lines.push(format!("est.  {cost_bit}")); }
    lines.push(format!(
        "compaction  peak `{}`  ·  floor `{}`  ·  after turn {COMPACTION_START_TURN}",
        fmt_commas_i64(CONTEXT_PLATEAU_PEAK),
        fmt_commas_i64(CONTEXT_PLATEAU_FLOOR)
    ));
    lines.extend(sec("run", "📂"));
    if !cwd.is_empty() && cwd != "unknown" {
        lines.push(format!("cwd  `{cwd}`"));
    }
    if dirty != 0 {
        lines.push(format!("dirty  **{dirty}** files"));
    }
    let mut turn_bits = Vec::new();
    if let Some(user) = user_n.as_ref().filter(|user| count_visible(Some(user))) {
        turn_bits.push(format!("{} user", py_str(user)));
    }
    if let Some(agent) = agent_n.as_ref().filter(|agent| count_visible(Some(agent))) {
        turn_bits.push(format!("{} agent", py_str(agent)));
    }
    if tool_n != 0 {
        turn_bits.push(format!("{tool_n} tool calls"));
    }
    if !turn_bits.is_empty() {
        lines.push(format!("turns  {}", turn_bits.join(" · ")));
    }
    if !approval.is_empty() {
        lines.push(format!("approval  {approval}"));
    }
    if let Some(code) = exit_code.as_ref() {
        if !code.is_null() {
            let shown = py_str(code);
            if !shown.is_empty() {
                lines.push(format!("exit  `{shown}`"));
            }
        }
    }
    if !resumed.is_empty() {
        lines.push(format!("resumed from  `{resumed}`"));
    }
    let open_id = if !full_id.is_empty() {
        full_id.clone()
    } else if !sha_s.is_empty() {
        sha_s.clone()
    } else {
        name.clone()
    };
    lines.push(format!("open  `asessions {open_id}`"));
    lines.extend(sec("tools", "🔧"));
    lines.push(tools_s);
    if !last_user.is_empty() {
        lines.extend(sec("last prompt", "👤"));
        lines.push(md_quote_block(&excerpt(&strip_wrapping_quotes(&last_user), 600)));
    }
    let mut tail = Vec::new();
    let start_i = dialogue.len().saturating_sub(4);
    for item in &dialogue[start_i..] {
        let (role, text) = match item {
            Value::Array(pair) if pair.len() >= 2 => (py_str(&pair[0]), py_str(&pair[1])),
            Value::Object(m) => (py_str_or_empty(m.get("role")), py_str_or_empty(m.get("text"))),
            _ => continue,
        };
        let tag = match role.to_lowercase().as_str() {
            "user" => "👤",
            "agent" | "assistant" => "🤖",
            "thought" => "💭",
            "tool" => "🔧",
            _ => "•",
        };
        let clip = excerpt(&text, 280);
        if !clip.is_empty() {
            tail.push(format!("{tag} {clip}"));
        }
    }
    if !tail.is_empty() {
        lines.extend(sec("transcript tail", "📜"));
        lines.extend(tail);
        lines.push(String::new());
        lines.push(format!("_full dump:_ `asessions {open_id}`"));
    }
    lines.join("\n").trim().to_string()
}

fn count_visible(v: Option<&Value>) -> bool {
    match v {
        None => false,
        Some(val) if val.is_null() => false,
        Some(Value::String(s)) if s.is_empty() => false,
        Some(val) => py_int(val).map(|n| n != 0).unwrap_or(true),
    }
}

#[cfg(test)]
mod tests {
    use std::sync::Arc;

    use serde_json::json;

    use super::*;
    use crate::hooks;

    struct HookReset;
    impl Drop for HookReset {
        fn drop(&mut self) {
            hooks::update_hooks(|h| {
                h.load_session_metadata = None;
                h.get_session_turn_telemetry = None;
                h.get_session_meta = None;
                h.load_session_audit = None;
                h.read_exit_code = None;
            });
        }
    }

    #[test]
    fn debrief_missing_fields_skips_model_and_turns() {
        let _guard = crate::test_env::lock();
        let _reset = HookReset;
        let dir = tempfile::tempdir().expect("temp");
        let cwd = dir.path().display().to_string();
        let cwd_meta = cwd.clone();
        hooks::update_hooks(|h| {
            h.load_session_metadata = Some(Arc::new(|name| Some(json!({"session": name, "model": "gemini-3.8-flash"}))));
            h.get_session_turn_telemetry = Some(Arc::new({
                let cwd_meta = cwd_meta.clone();
                move |_| Some(json!({"sha": "deadbeef", "cwd": cwd_meta.clone()}))
            }));
            h.get_session_meta = Some(Arc::new(|_| Some(json!({"title": "untitled", "cwd": "unknown"}))));
            h.load_session_audit = Some(Arc::new(|_| Some(json!({"meta": {}}))));
            h.read_exit_code = None;
        });
        let text = format_session_debrief("missing-fields", "deadbeef");
        assert!(text.contains("missing-fields"));
        assert!(text.contains("gemini-3.8-flash"));
        assert!(!text.contains(" user"));
        assert!(!text.contains(" agent"));

        let cwd_turns = cwd.clone();
        hooks::update_hooks(|h| {
            h.load_session_metadata = Some(Arc::new(|name| Some(json!({"session": name}))));
            h.get_session_turn_telemetry = Some(Arc::new({
                let cwd_turns = cwd_turns.clone();
                move |_| Some(json!({"sha": "cafebabe", "cwd": cwd_turns.clone()}))
            }));
            h.get_session_meta = Some(Arc::new(|_| Some(json!({}))));
            h.load_session_audit = Some(Arc::new(|_| Some(json!({"user_turns": 3}))));
        });
        let text = format_session_debrief("partial-turns", "cafebabe");
        assert!(text.contains("3 user"));
        assert!(!text.contains(" agent"));
        assert!(text.contains("`—`") || text.contains("model  `—`"));
    }
}
