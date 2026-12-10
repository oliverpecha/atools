//! Load a session audit from Goose, a raw log, or a JSONL transcript.

use std::fs;
use std::path::Path;

use serde_json::{Map, Value};

use super::{AuditMeta, DialogueEntry, SessionAudit};
use crate::reader::{
    clean_text, format_pretty_utc, goose_db_path, goose_message_maps, match_goose_session_for_arouter,
    GooseSession,
};
use crate::storage::primitives::parse_utc_to_epoch;

const CONTEXT_PLATEAU_PEAK: i64 = 86_000;
const CONTEXT_PLATEAU_FLOOR: i64 = 62_000;
const COMPACTION_START_TURN: i64 = 32;
const ESTIMATED_TOOL_RETURN_TOKENS: i64 = 3_200;
const ESTIMATED_REASONING_PER_TURN: i64 = 580;

const MILESTONE_KEYWORDS: [&str; 5] = ["plan", "finding", "pivot", "milestone", "blocked"];

fn json_truthy(v: Option<&Value>) -> bool {
    match v {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64().unwrap_or(0.0) != 0.0,
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
    }
}

pub fn is_milestone_text(text: &str) -> bool {
    let s = text.trim_start();
    let s = s.trim_start_matches(|c: char| !c.is_ascii_alphanumeric() && c != '*');
    if let Some(rest) = s.strip_prefix("**") {
        let rest = rest.trim_start_matches(|c: char| !c.is_ascii_alphanumeric());
        for key in MILESTONE_KEYWORDS {
            if rest.len() >= key.len() && rest[..key.len()].eq_ignore_ascii_case(key) {
                let after = rest[key.len()..].trim_start_matches(':').trim_start();
                if after.starts_with("**") {
                    return true;
                }
            }
        }
    }
    for key in MILESTONE_KEYWORDS {
        if s.len() >= key.len() && s[..key.len()].eq_ignore_ascii_case(key) {
            let after = s[key.len()..].trim_start();
            if after.starts_with(':') {
                return true;
            }
        }
    }
    false
}

pub fn parse_milestone_heading_and_body(text: &str) -> (String, String) {
    let lines = super::lines::py_splitlines(text);
    if lines.is_empty() {
        return ("Milestone".into(), String::new());
    }
    let first = lines[0].trim();
    if let Some(rest) = first.strip_prefix("**").or_else(|| {
        let idx = first.find("**");
        idx.and_then(|i| first[i..].strip_prefix("**"))
    }) {
        if let Some(end) = rest.find("**") {
            let title = rest[..end].trim().trim_end_matches(':').trim().to_string();
            let rest_first = rest[end + 2..].trim_start_matches([' ', ':', '—', '-']).trim().to_string();
            let mut tail = Vec::new();
            if !rest_first.is_empty() {
                tail.push(rest_first);
            }
            tail.extend(lines.iter().skip(1).map(|s| (*s).to_string()));
            return (if title.is_empty() { "Milestone".into() } else { title }, tail.join("\n").trim().to_string());
        }
    }
    for key in MILESTONE_KEYWORDS {
        if first.len() >= key.len() && first[..key.len()].eq_ignore_ascii_case(key) {
            let after = first[key.len()..].trim_start();
            if let Some(body) = after.strip_prefix(':') {
                let mut tail = Vec::new();
                let body = body.trim();
                if !body.is_empty() {
                    tail.push(body.to_string());
                }
                tail.extend(lines.iter().skip(1).map(|s| (*s).to_string()));
                let title = {
                    let mut c = key.chars();
                    match c.next() {
                        Some(f) => f.to_uppercase().collect::<String>() + c.as_str(),
                        None => "Milestone".into(),
                    }
                };
                return (title, tail.join("\n").trim().to_string());
            }
        }
    }
    let cleaned = first.replace("**", "").trim().to_string();
    let body = lines.iter().skip(1).copied().collect::<Vec<_>>().join("\n");
    (if cleaned.is_empty() { "Milestone".into() } else { cleaned }, body.trim().to_string())
}

pub fn milestone_emoji(title: &str) -> &'static str {
    if title.trim().eq_ignore_ascii_case("plan") {
        "📝"
    } else {
        "📍"
    }
}

pub use super::tools::format_tool;

fn tool_parts(block: &Map<String, Value>) -> (String, Value) {
    let mut tc = block.get("toolCall").cloned().unwrap_or_else(|| Value::Object(block.clone()));
    if let Some(obj) = tc.as_object() {
        if obj.contains_key("value") {
            tc = obj.get("value").cloned().unwrap_or(tc);
        }
    }
    let Some(obj) = tc.as_object() else {
        return ("Tool".into(), Value::Object(Map::new()));
    };
    let name = obj.get("name").and_then(|v| v.as_str()).unwrap_or("Tool").to_string();
    let args = if let Some(a) = obj.get("arguments") {
        a.clone()
    } else {
        obj.get("input").cloned().unwrap_or_else(|| Value::Object(Map::new()))
    };
    (name, args)
}

fn empty_meta(model: &str, title: &str, duration: &str, cwd: &str) -> AuditMeta {
    AuditMeta {
        model: model.to_string(),
        title: title.to_string(),
        duration: duration.to_string(),
        created_ms: None,
        updated_ms: None,
        created_utc: "N/A".into(),
        updated_utc: "N/A".into(),
        cwd: cwd.to_string(),
        approval_mode: "auto".into(),
    }
}

fn economics(dialogue_chars: i64, g: Option<&GooseSession>) -> (i64, i64, i64, i64, f64, f64, f64, f64) {
    let est_in = (dialogue_chars as f64 / 3.7) as i64;
    let est_out = (dialogue_chars as f64 / 7.4) as i64;
    let in_tok = g.map(|s| s.input_tokens).filter(|n| *n != 0).unwrap_or_else(|| est_in.max(100));
    let cached = g.map(|s| s.cache_read_tokens).unwrap_or(0);
    let fresh = (in_tok - cached).max(0);
    let out_tok = g.map(|s| s.output_tokens).filter(|n| *n != 0).unwrap_or_else(|| est_out.max(10));
    let tot = g.map(|s| s.total_tokens).filter(|n| *n != 0).unwrap_or(in_tok + out_tok);
    let cost = g.map(|s| s.cost).filter(|c| *c != 0.0).unwrap_or_else(|| (in_tok as f64 * 0.15 + out_tok as f64 * 0.60) / 1e6);
    let cache_pct = if in_tok == 0 { 0.0 } else { cached as f64 / in_tok as f64 * 100.0 };
    let blended = if tot == 0 { 0.0 } else { cost / (tot as f64 / 1e6) };
    (in_tok, cached, fresh, out_tok, tot as f64, cache_pct, cost, blended)
}

pub fn load_goose_session_audit(fpath: &str, full_id: &str) -> SessionAudit {
    let gid = fpath.strip_prefix("goose:").unwrap_or(full_id);
    let g = match_goose_session_for_arouter(gid, true, None, None, None, false).ok().flatten();
    let db = g.as_ref().and_then(|s| s.db_path.as_ref().map(|p| p.into())).unwrap_or_else(goose_db_path);
    let real_sid = g.as_ref().map(|s| s.id.as_str()).unwrap_or(gid);
    let rows = goose_message_maps(Path::new(&db), real_sid);
    let mut dialogue = Vec::new();
    let mut user_turns = 0_i64;
    let mut agent_turns = 0_i64;
    let mut tool_calls = 0_i64;
    let mut dialogue_chars = 0_i64;
    for row in &rows {
        let meta_json = row.get("metadata_json").and_then(|v| v.as_str()).unwrap_or("");
        if let Ok(meta) = serde_json::from_str::<Value>(meta_json) {
            if json_truthy(meta.get("turnContext")) || meta.get("userVisible") == Some(&Value::Bool(false)) {
                continue;
            }
        }
        let role = row.get("role").and_then(|v| v.as_str()).unwrap_or("").to_lowercase();
        let content = row.get("content_json").and_then(|v| v.as_str()).unwrap_or("[]");
        let blocks: Vec<Value> = serde_json::from_str::<Value>(content).ok().and_then(|v| v.as_array().cloned()).unwrap_or_default();
        if role == "user" || role == "human" {
            let texts: Vec<String> = blocks.iter().filter_map(|b| {
                let obj = b.as_object()?;
                if obj.get("type").and_then(|v| v.as_str()) != Some("text") {
                    return None;
                }
                let t = obj.get("text").and_then(|v| v.as_str()).unwrap_or("").trim();
                if t.is_empty() { None } else { Some(t.to_string()) }
            }).collect();
            let txt = texts.join("\n").trim().to_string();
            if !txt.is_empty() {
                user_turns += 1;
                dialogue_chars += txt.chars().count() as i64;
                dialogue.push(DialogueEntry { role: "USER".into(), text: txt, tool_name: String::new(), tool_args: Value::Null });
            }
        } else if role == "assistant" || role == "agent" || role == "model" {
            agent_turns += 1;
            for b in &blocks {
                let Some(obj) = b.as_object() else { continue };
                let btype = obj.get("type").and_then(|v| v.as_str()).unwrap_or("");
                if matches!(btype, "thinking" | "reasoning" | "thought") {
                    let mut raw = obj.get("thinking").or_else(|| obj.get("text")).or_else(|| obj.get("content")).and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
                    if !raw.is_empty() {
                        if !raw.starts_with("**") {
                            raw = format!("**Thinking**\n{raw}");
                        }
                        dialogue_chars += raw.chars().count() as i64;
                        dialogue.push(DialogueEntry { role: "THOUGHT".into(), text: raw, tool_name: String::new(), tool_args: Value::Null });
                    }
                } else if btype == "text" {
                    let txt = obj.get("text").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
                    if txt.is_empty() {
                        continue;
                    }
                    dialogue_chars += txt.chars().count() as i64;
                    let role_name = if is_milestone_text(&txt) {
                        "MILESTONE"
                    } else if txt.starts_with("**") && txt.contains('\n') && !txt.starts_with("###") {
                        "THOUGHT"
                    } else {
                        "AGENT"
                    };
                    dialogue.push(DialogueEntry { role: role_name.into(), text: txt, tool_name: String::new(), tool_args: Value::Null });
                } else if matches!(btype, "toolRequest" | "tool_use" | "tool_call") {
                    tool_calls += 1;
                    let (t_name, t_in) = tool_parts(obj);
                    let rendered = format_tool(&t_name, &t_in);
                    dialogue.push(DialogueEntry { role: "TOOL".into(), text: rendered, tool_name: t_name, tool_args: t_in });
                }
            }
        }
    }
    let (in_tok, cached, fresh, out_tok, _tot_f, cache_pct, cost, blended) = economics(dialogue_chars, g.as_ref());
    let tot = if let Some(g) = g.as_ref() {
        if g.total_tokens != 0 { g.total_tokens } else { in_tok + out_tok }
    } else {
        in_tok + out_tok
    };
    let model = g.as_ref().map(|s| s.model.clone()).unwrap_or_else(|| "gemini-3.8-flash".into());
    let title = g.as_ref().map(|s| s.name.clone()).unwrap_or_else(|| gid.to_string());
    let duration = g.as_ref().map(|s| s.duration.clone()).unwrap_or_else(|| "0s".into());
    let cwd = g.as_ref().map(|s| s.cwd.clone()).unwrap_or_else(|| "unknown".into());
    let mut meta = empty_meta(&model, &title, &duration, &cwd);
    if let Some(g) = g.as_ref() {
        meta.created_ms = g.created_ms;
        meta.updated_ms = g.updated_ms;
        meta.created_utc = g.created_utc.clone();
        meta.updated_utc = g.updated_utc.clone();
    }
    SessionAudit {
        meta,
        full_id: if full_id.is_empty() { gid.to_string() } else { full_id.to_string() },
        label: String::new(),
        total_db_messages: rows.len(),
        dialogue,
        user_turns,
        agent_turns,
        tool_calls,
        dialogue_chars,
        total_in: in_tok,
        cum_cached: cached,
        cum_fresh: fresh,
        cum_out: out_tok,
        total_tokens: tot,
        cache_pct,
        realized_cost: cost,
        uncached_cost: cost,
        blended,
        plan_pct: (cost / 20.0) * 100.0,
    }
}

pub fn load_raw_log_session_audit(fpath: &str, full_id: &str) -> SessionAudit {
    let p = Path::new(fpath);
    let sdir = p.parent().unwrap_or(Path::new("."));
    let mut mdata = Map::new();
    let meta_path = sdir.join("meta.json");
    if let Ok(raw) = fs::read_to_string(&meta_path) {
        if let Ok(Value::Object(obj)) = serde_json::from_str::<Value>(&raw) {
            mdata = obj;
        }
    }
    let mut raw_text = String::new();
    let mut seen = std::collections::HashSet::new();
    let mut candidates = Vec::new();
    if p.file_name().and_then(|s| s.to_str()) != Some("meta.json") {
        candidates.push(p.to_path_buf());
    }
    candidates.push(sdir.join("console.log"));
    candidates.push(sdir.join("authoritative.log"));
    candidates.push(sdir.join("digest.txt"));
    for cand in candidates {
        let key = fs::canonicalize(&cand).unwrap_or_else(|_| cand.clone());
        if !seen.insert(key) || !cand.is_file() {
            continue;
        }
        if let Ok(t) = fs::read_to_string(&cand) {
            let t = t.trim();
            if !t.is_empty() {
                let name = cand.file_name().and_then(|s| s.to_str()).unwrap_or("log");
                if raw_text.is_empty() {
                    raw_text = t.to_string();
                } else {
                    raw_text = format!("{raw_text}\n--- {name} ---\n{t}");
                }
            }
        }
    }
    let prompt = mdata.get("prompt").and_then(|v| v.as_str()).unwrap_or("Session execution").to_string();
    let mut dialogue = vec![DialogueEntry { role: "USER".into(), text: prompt.clone(), tool_name: String::new(), tool_args: Value::Null }];
    if !raw_text.is_empty() {
        dialogue.push(DialogueEntry { role: "AGENT".into(), text: raw_text.clone(), tool_name: String::new(), tool_args: Value::Null });
    }
    let in_tok = (prompt.chars().count() as f64 / 3.7) as i64;
    let in_tok = in_tok.max(10);
    let out_tok = (raw_text.chars().count() as f64 / 3.7) as i64;
    let out_tok = out_tok.max(10);
    let tot = in_tok + out_tok;
    let cost = (in_tok as f64 * 0.15 + out_tok as f64 * 0.60) / 1e6;
    let created_utc = match mdata.get("start_time") {
        Some(Value::Number(n)) => format_pretty_utc(n.as_f64().map(|f| (f * 1000.0) as i64)),
        Some(other) => {
            if let Some(secs) = parse_utc_to_epoch(Some(other)) {
                format_pretty_utc(Some((secs * 1000.0) as i64))
            } else {
                other.as_str().unwrap_or("N/A").to_string()
            }
        }
        None => "N/A".into(),
    };
    let model = mdata.get("model").and_then(|v| v.as_str()).unwrap_or("gemini-3.8-flash");
    let title = mdata.get("label").or_else(|| mdata.get("session")).and_then(|v| v.as_str()).unwrap_or(full_id);
    let cwd = mdata.get("cwd").and_then(|v| v.as_str()).unwrap_or("unknown");
    let mut meta = empty_meta(model, title, "1s", cwd);
    meta.created_utc = created_utc;
    meta.updated_utc = mdata.get("updated_at").and_then(|v| v.as_str()).unwrap_or("N/A").to_string();
    let id = mdata.get("id").and_then(|v| v.as_str()).unwrap_or(full_id).to_string();
    SessionAudit {
        meta,
        full_id: id,
        label: String::new(),
        total_db_messages: 0,
        dialogue,
        user_turns: 1,
        agent_turns: i64::from(!raw_text.is_empty()),
        tool_calls: 0,
        dialogue_chars: (prompt.chars().count() + raw_text.chars().count()) as i64,
        total_in: in_tok,
        cum_cached: 0,
        cum_fresh: in_tok,
        cum_out: out_tok,
        total_tokens: tot,
        cache_pct: 0.0,
        realized_cost: cost,
        uncached_cost: cost,
        blended: if tot == 0 { 0.0 } else { cost / (tot as f64 / 1e6) },
        plan_pct: (cost / 20.0) * 100.0,
    }
}

pub fn load_session_audit(fpath: &str, full_id: &str) -> SessionAudit {
    if fpath.starts_with("goose:") {
        return load_goose_session_audit(fpath, full_id);
    }
    let fp = Path::new(fpath);
    if fp.file_name().and_then(|s| s.to_str()) == Some("transcript.jsonl") {
        let (empty, t_mtime) = match fs::metadata(fp) {
            Ok(st) => (st.len() == 0, mtime_ns(fp)),
            Err(_) => (true, 0),
        };
        let meta_p = fp.parent().unwrap_or(Path::new(".")).join("meta.json");
        if let Ok(raw) = fs::read_to_string(&meta_p) {
            if let Ok(mdata) = serde_json::from_str::<Value>(&raw) {
                let eng = mdata.get("engine").and_then(|v| v.as_str()).unwrap_or("").to_lowercase();
                let exec_cls = mdata.get("execution_class").and_then(|v| v.as_str()).unwrap_or("").to_uppercase();
                let gsid = mdata.get("engine_session_id").or_else(|| mdata.get("native_session_id")).or_else(|| mdata.get("chat_id")).and_then(|v| v.as_str()).unwrap_or("").trim();
                if eng == "goose" && exec_cls != "L2" && !gsid.is_empty() {
                    let dbp = goose_db_path();
                    let wal = std::path::PathBuf::from(format!("{}-wal", dbp.display()));
                    let db_newer = mtime_ns(&dbp) > t_mtime || mtime_ns(&wal) > t_mtime;
                    if empty || db_newer {
                        let g_audit = load_goose_session_audit(&format!("goose:{gsid}"), full_id);
                        if g_audit.user_turns > 0 || g_audit.agent_turns > 0 || !empty {
                            return g_audit;
                        }
                    }
                }
            }
        }
        if empty {
            if let Some(parent) = fp.parent() {
                for name in ["authoritative.log", "console.log"] {
                    let fb = parent.join(name);
                    if fb.is_file() && fs::metadata(&fb).map(|m| m.len() > 0).unwrap_or(false) {
                        return load_raw_log_session_audit(&fb.display().to_string(), full_id);
                    }
                }
            }
        }
    }
    let lower = fpath.to_lowercase();
    if lower.ends_with(".log") || lower.ends_with(".txt") || lower.ends_with("meta.json") {
        return load_raw_log_session_audit(fpath, full_id);
    }
    load_jsonl_audit(fpath, full_id)
}

fn mtime_ns(path: &Path) -> u128 {
    fs::metadata(path)
        .and_then(|m| m.modified())
        .ok()
        .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
        .map(|d| d.as_nanos())
        .unwrap_or(0)
}

fn load_jsonl_audit(fpath: &str, full_id: &str) -> SessionAudit {
    let mut meta_map = crate::reader::get_session_meta(full_id);
    crate::reader::enrich_meta_from_transcript(&mut meta_map, fpath);
    let model = meta_map.get("model").and_then(|v| v.as_str()).unwrap_or("-").to_string();
    let is_frontier = ["sonnet", "opus", "gpt-4", "o1", "o3"].iter().any(|x| model.to_lowercase().contains(x));
    let in_rate = if is_frontier { 3.00 } else { 0.75 };
    let cache_rate = if is_frontier { 0.30 } else { 0.075 };
    let out_rate = if is_frontier { 15.00 } else { 3.50 };
    let mut current_context = 4200_i64;
    let mut prev_context = 0_i64;
    let mut cum_cached = 0_i64;
    let mut cum_fresh = 0_i64;
    let mut cum_out = 0_i64;
    let mut user_turns = 0_i64;
    let mut agent_turns = 0_i64;
    let mut tool_calls = 0_i64;
    let mut dialogue_chars = 0_i64;
    let mut dialogue = Vec::new();
    if let Ok(raw) = fs::read_to_string(fpath) {
        for line in raw.lines() {
            let Ok(entry) = serde_json::from_str::<Value>(line) else { continue };
            let Some(entry) = entry.as_object() else { continue };
            let role = entry.get("role").and_then(|v| v.as_str()).unwrap_or("").to_lowercase();
            let msg = entry.get("message").or_else(|| entry.get("content")).cloned().unwrap_or(Value::Null);
            if role == "user" || role == "human" {
                user_turns += 1;
                let txt = clean_text(&msg);
                dialogue_chars += txt.chars().count() as i64;
                let u_toks = (txt.chars().count() as f64 / 3.7) as i64;
                let u_toks = u_toks.max(1);
                current_context = CONTEXT_PLATEAU_PEAK.min(current_context + u_toks);
                dialogue.push(DialogueEntry { role: "USER".into(), text: txt, tool_name: String::new(), tool_args: Value::Null });
            } else if role == "assistant" || role == "agent" {
                agent_turns += 1;
                let raw_txt = msg.to_string();
                dialogue_chars += raw_txt.chars().count() as i64;
                let out_toks = ((raw_txt.chars().count() as f64 / 3.7) as i64).max(10) + ESTIMATED_REASONING_PER_TURN;
                cum_out += out_toks;
                let active_ceiling = if agent_turns <= COMPACTION_START_TURN {
                    CONTEXT_PLATEAU_PEAK
                } else {
                    CONTEXT_PLATEAU_FLOOR.max(CONTEXT_PLATEAU_PEAK - (agent_turns - COMPACTION_START_TURN) * 550)
                };
                let cached = prev_context.min(active_ceiling);
                let fresh = (current_context.min(active_ceiling) - cached).max(0);
                cum_cached += cached;
                cum_fresh += fresh;
                current_context = active_ceiling.min(current_context + out_toks);
                prev_context = current_context;
                let blocks = if let Some(obj) = msg.as_object() {
                    obj.get("content").cloned().unwrap_or(msg.clone())
                } else {
                    msg.clone()
                };
                let blocks = match blocks {
                    Value::String(s) => vec![serde_json::json!({"type": "text", "text": s})],
                    Value::Array(items) => items,
                    other => vec![other],
                };
                for b in blocks {
                    let Some(obj) = b.as_object() else { continue };
                    let btype = obj.get("type").and_then(|v| v.as_str()).unwrap_or("");
                    if matches!(btype, "thinking" | "reasoning" | "thought") {
                        let mut raw_th = obj.get("thinking").or_else(|| obj.get("text")).or_else(|| obj.get("content")).and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
                        if !raw_th.is_empty() {
                            if !raw_th.starts_with("**") {
                                raw_th = format!("**Thinking**\n{raw_th}");
                            }
                            dialogue.push(DialogueEntry { role: "THOUGHT".into(), text: raw_th, tool_name: String::new(), tool_args: Value::Null });
                        }
                    } else if btype == "text" {
                        let raw_t = obj.get("text").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
                        if raw_t.is_empty() { continue; }
                        let role_name = if is_milestone_text(&raw_t) {
                            "MILESTONE"
                        } else if raw_t.starts_with("**") && raw_t.contains('\n') && !raw_t.starts_with("###") {
                            "THOUGHT"
                        } else {
                            "AGENT"
                        };
                        dialogue.push(DialogueEntry { role: role_name.into(), text: raw_t, tool_name: String::new(), tool_args: Value::Null });
                    } else if btype == "tool_use" || btype == "tool_call" || obj.contains_key("name") {
                        tool_calls += 1;
                        let t_name = obj.get("name").and_then(|v| v.as_str()).unwrap_or("Tool").to_string();
                        let t_in = obj.get("input").or_else(|| obj.get("arguments")).cloned().unwrap_or_else(|| Value::Object(Map::new()));
                        let rendered = format_tool(&t_name, &t_in);
                        dialogue.push(DialogueEntry { role: "TOOL".into(), text: rendered, tool_name: t_name, tool_args: t_in });
                        current_context = active_ceiling.min(current_context + ESTIMATED_TOOL_RETURN_TOKENS);
                    }
                }
            } else if role.contains("tool") {
                tool_calls += 1;
            }
        }
    }
    let total_in = cum_cached + cum_fresh;
    let total_tokens = total_in + cum_out;
    let realized = (cum_cached as f64 / 1e6) * cache_rate + (cum_fresh as f64 / 1e6) * in_rate + (cum_out as f64 / 1e6) * out_rate;
    let uncached = (total_in as f64 / 1e6) * in_rate + (cum_out as f64 / 1e6) * out_rate;
    let cache_pct = if total_in == 0 { 0.0 } else { cum_cached as f64 / total_in as f64 * 100.0 };
    let blended = if total_tokens == 0 { 0.0 } else { realized / (total_tokens as f64 / 1e6) };
    let meta = AuditMeta {
        model: model.clone(),
        title: meta_map.get("title").and_then(|v| v.as_str()).unwrap_or("N/A").to_string(),
        duration: meta_map.get("duration").and_then(|v| v.as_str()).unwrap_or("N/A").to_string(),
        created_ms: meta_map.get("created_ms").and_then(|v| v.as_i64()),
        updated_ms: meta_map.get("updated_ms").and_then(|v| v.as_i64()),
        created_utc: meta_map.get("created_utc").and_then(|v| v.as_str()).unwrap_or("N/A").to_string(),
        updated_utc: meta_map.get("updated_utc").and_then(|v| v.as_str()).unwrap_or("N/A").to_string(),
        cwd: meta_map.get("cwd").and_then(|v| v.as_str()).unwrap_or("unknown").to_string(),
        approval_mode: meta_map.get("approval_mode").and_then(|v| v.as_str()).unwrap_or("default").to_string(),
    };
    SessionAudit {
        meta,
        full_id: full_id.to_string(),
        label: String::new(),
        total_db_messages: 0,
        dialogue,
        user_turns,
        agent_turns,
        tool_calls,
        dialogue_chars,
        total_in,
        cum_cached,
        cum_fresh,
        cum_out,
        total_tokens,
        cache_pct,
        realized_cost: realized,
        uncached_cost: uncached,
        blended,
        plan_pct: (realized / 20.0) * 100.0,
    }
}
