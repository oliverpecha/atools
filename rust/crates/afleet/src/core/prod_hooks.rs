//! Production `IntegrationHooks` shared by the fleet daemon and `afleet notify`.

use std::path::{Path, PathBuf};
use std::sync::Arc;

use serde_json::{json, Value};

use crate::hooks::{self, IntegrationHooks};
use crate::state::{is_valid_session_key, session_meta_dir};

pub fn install_production_hooks() {
    hooks::update_hooks(|h: &mut IntegrationHooks| {
        h.reasoning_hooks_ready = true;
        h.forward_thinking_enabled = Some(Arc::new(|session| crate::notify::forward_thinking_enabled(session, None)));
        h.get_topic_record = Some(Arc::new(|session| crate::notify::get_topic_record(session).map(Value::Object)));
        h.watch_emitted_thoughts = Some(Arc::new(crate::core::watcher::emitted_thought_count));
        h.router_metadata_path = Some(Arc::new(metadata_path));
        h.router_log_path = Some(Arc::new(|session| sibling_path(session, ".log")));
        h.router_exit_path = Some(Arc::new(|session| sibling_path(session, ".exit")));
        h.load_session_metadata = Some(Arc::new(load_metadata));
        h.read_exit_code = Some(Arc::new(read_exit));
        h.load_router_config = Some(Arc::new(load_router));
        h.load_modes_config = Some(Arc::new(load_modes));
        h.get_session_turn_telemetry = Some(Arc::new(telemetry_value));
        h.get_session_meta = Some(Arc::new(session_meta_value));
        h.match_goose_session = Some(Arc::new(goose_value));
        h.load_session_audit = Some(Arc::new(audit_value));
    });
}

fn meta_dir() -> PathBuf {
    session_meta_dir()
}

fn sibling_path(session: &str, suffix: &str) -> Option<PathBuf> {
    if !is_valid_session_key(session) {
        return None;
    }
    let flat = meta_dir().join(format!("{session}{suffix}"));
    let nested = meta_dir().join(session).join(suffix.trim_start_matches('.'));
    if flat.is_file() {
        Some(flat)
    } else if nested.is_file() {
        Some(nested)
    } else {
        Some(flat)
    }
}

fn metadata_path(session: &str) -> Option<PathBuf> {
    if !is_valid_session_key(session) {
        return None;
    }
    let dir = meta_dir();
    let flat = dir.join(format!("{session}.json"));
    let nested = dir.join(session).join("meta.json");
    if flat.is_file() {
        Some(flat)
    } else if nested.is_file() {
        Some(nested)
    } else {
        Some(flat)
    }
}

fn read_object(path: &Path) -> Option<Value> {
    let text = std::fs::read_to_string(path).ok()?;
    match serde_json::from_str::<Value>(&text).ok()? {
        value @ Value::Object(_) => Some(value),
        _ => None,
    }
}

fn load_metadata(session: &str) -> Option<Value> {
    let path = metadata_path(session)?;
    if !path.is_file() {
        return None;
    }
    read_object(&path)
}

fn read_exit(session: &str) -> Option<i64> {
    let path = sibling_path(session, ".exit")?;
    if !path.is_file() {
        return None;
    }
    let text = std::fs::read_to_string(path).ok()?;
    text.trim().parse::<i64>().ok()
}

fn router_file() -> PathBuf {
    if let Some(path) = std::env::var_os("ATOOLS_ROUTER_CONFIG") {
        if !path.is_empty() {
            return PathBuf::from(path);
        }
    }
    atools_core::config::router_config_path()
}

fn load_router() -> Option<Value> {
    read_object(&router_file())
}

fn load_modes() -> Option<Value> {
    load_router().and_then(|cfg| cfg.get("modes").cloned()).filter(|v| v.is_object())
}

fn telemetry_value(session: &str) -> Option<Value> {
    if !is_valid_session_key(session) {
        return None;
    }
    let tel = asessions::reader::get_session_turn_telemetry(session, "").ok()?;
    let dialogue: Vec<Value> = tel
        .dialogue
        .into_iter()
        .map(|(role, text)| json!({"role": role, "text": text}))
        .collect();
    Some(json!({
        "engine": tel.engine,
        "sha": tel.sha,
        "full_id": tel.full_id,
        "model": tel.model,
        "duration": tel.duration,
        "cwd": tel.cwd,
        "last_role": tel.last_role,
        "assistant_turns": tel.assistant_turns,
        "user_turns": tel.user_turns,
        "turn_id": tel.turn_id,
        "last_user_msg": tel.last_user_msg,
        "last_msg": tel.last_msg,
        "is_error": tel.is_error,
        "turn_bubbles": tel.turn_bubbles,
        "turn_thoughts": tel.turn_thoughts,
        "prev_turn_thoughts": tel.prev_turn_thoughts,
        "recent_tools": tel.recent_tools,
        "dialogue": dialogue,
        "question_events": tel.question_events,
        "mtime": tel.mtime,
        "latest_pending_tool_id": tel.latest_pending_tool_id,
    }))
}

fn session_meta_value(id: &str) -> Option<Value> {
    if !is_valid_session_key(id) {
        return None;
    }
    Some(Value::Object(asessions::reader::get_session_meta(id)))
}

fn goose_value(session: &str) -> Option<Value> {
    if !is_valid_session_key(session) {
        return None;
    }
    let matched = asessions::reader::match_goose_session_for_arouter(session, true, None, None, None, false).ok()??;
    Some(json!({
        "id": matched.id,
        "name": matched.name,
        "cwd": matched.cwd,
        "model": matched.model,
        "user_turns": matched.user_turns,
        "agent_turns": matched.agent_turns,
        "batch_tool_calls": matched.batch_tool_calls,
        "total_tool_calls": matched.total_tool_calls,
        "last_msg": matched.last_msg,
        "last_role": matched.last_role,
        "duration": matched.duration,
        "recent_tools": matched.recent_tools,
    }))
}

fn audit_value(key: &str) -> Option<Value> {
    if !is_valid_session_key(key) {
        return None;
    }
    let (fpath, full_id) = asessions::reader::resolve_session_transcript(key).ok().flatten()?;
    if fpath.is_empty() {
        return None;
    }
    let audit = asessions::audit::load_session_audit(&fpath, &full_id);
    let dialogue: Vec<Value> = audit
        .dialogue
        .iter()
        .map(|row| json!({"role": row.role, "text": row.text, "tool_name": row.tool_name}))
        .collect();
    Some(json!({
        "full_id": audit.full_id,
        "fid": audit.full_id,
        "label": audit.label,
        "user_turns": audit.user_turns,
        "agent_turns": audit.agent_turns,
        "tool_calls": audit.tool_calls,
        "total_in": audit.total_in,
        "cum_cached": audit.cum_cached,
        "cum_fresh": audit.cum_fresh,
        "cum_out": audit.cum_out,
        "total_tokens": audit.total_tokens,
        "cache_pct": audit.cache_pct,
        "realized_cost": audit.realized_cost,
        "uncached_cost": audit.uncached_cost,
        "meta": {
            "model": audit.meta.model,
            "title": audit.meta.title,
            "duration": audit.meta.duration,
            "created_utc": audit.meta.created_utc,
            "updated_utc": audit.meta.updated_utc,
            "cwd": audit.meta.cwd,
            "approval_mode": audit.meta.approval_mode,
        },
        "dialogue": dialogue,
    }))
}
