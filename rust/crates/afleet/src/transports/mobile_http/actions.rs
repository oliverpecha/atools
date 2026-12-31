//! Session listing, artifact state, CAS merge-patch, stars, and ctl.sock actions.

use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::{json, Map, Value};

use super::{json_error, json_ok, safe_id, state_dir, Request, Response};
use crate::atomic_file::atomic_write_text;
use crate::state::session_meta_dir;

const RESERVED_DIRS: &[&str] = &["runs", "artifacts", "app", "sessions"];

pub(crate) fn handle_sessions() -> Response {
    json_ok(&json!({ "sessions": list_sessions() }))
}

pub(crate) fn handle_artifact_state(aid: &str) -> Response {
    if !safe_id(aid) {
        return json_error(400, "invalid artifact id");
    }
    match load_artifact_view(aid) {
        Ok(view) => json_ok(&view),
        Err(resp) => resp,
    }
}

pub(crate) fn handle_actions(req: &Request) -> Response {
    let Ok(Value::Object(body)) = serde_json::from_slice::<Value>(&req.body) else {
        return json_error(400, "invalid json");
    };
    let kind = action_kind(&body);
    match kind.as_str() {
        "state_patch" => handle_state_patch(&body),
        "toggle_star" => handle_toggle_star(&body),
        "steer" | "cancel" | "permission_reply" | "elicitation_reply" => handle_ctl(&kind, body),
        _ => json_error(400, "unknown action"),
    }
}

fn action_kind(body: &Map<String, Value>) -> String {
    for key in ["action", "kind", "type"] {
        if let Some(s) = body.get(key).and_then(Value::as_str) {
            return s.to_string();
        }
    }
    String::new()
}

fn list_sessions() -> Vec<Value> {
    let mut out = Vec::new();
    let mut seen = std::collections::HashSet::new();
    collect_session_dir(&state_dir().join("sessions"), &mut seen, &mut out, false);
    let meta = session_meta_dir();
    if meta != state_dir() {
        collect_session_dir(&meta, &mut seen, &mut out, false);
    } else {
        collect_session_dir(&meta, &mut seen, &mut out, true);
    }
    out
}

fn collect_session_dir(
    dir: &Path,
    seen: &mut std::collections::HashSet<String>,
    out: &mut Vec<Value>,
    skip_reserved: bool,
) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let name = entry.file_name().to_string_lossy().into_owned();
        if name.starts_with('.') || seen.contains(&name) {
            continue;
        }
        if skip_reserved && RESERVED_DIRS.contains(&name.as_str()) {
            continue;
        }
        let path = entry.path();
        let session = if path.is_dir() {
            name.clone()
        } else if path.extension().and_then(|s| s.to_str()) == Some("json") {
            path.file_stem()
                .and_then(|s| s.to_str())
                .unwrap_or(&name)
                .to_string()
        } else {
            continue;
        };
        if !safe_id(&session) || !seen.insert(session.clone()) {
            continue;
        }
        let meta = read_json(&path.join("meta.json")).or_else(|| read_json(&path));
        let status = meta
            .as_ref()
            .and_then(|v| v.get("status").and_then(Value::as_str))
            .unwrap_or("")
            .to_string();
        let starred = meta
            .as_ref()
            .and_then(|v| v.get("starred").and_then(Value::as_bool))
            .unwrap_or(false);
        out.push(json!({"session": session, "status": status, "starred": starred}));
    }
}

fn artifact_dir(aid: &str) -> PathBuf {
    state_dir().join("artifacts").join(aid)
}

fn read_json(path: &Path) -> Option<Value> {
    let text = fs::read_to_string(path).ok()?;
    serde_json::from_str(&text).ok()
}

fn load_artifact_view(aid: &str) -> Result<Value, Response> {
    let dir = artifact_dir(aid);
    let state = read_json(&dir.join("state.json")).ok_or_else(|| json_error(404, "artifact not found"))?;
    let meta = read_json(&dir.join("meta.json")).unwrap_or(Value::Object(Map::new()));
    let rev = json_u64(state.get("rev")).unwrap_or(0);
    let schema_ver = json_u64(state.get("schema_ver"))
        .or_else(|| json_u64(state.get("schema_version")))
        .unwrap_or(0);
    let data = state.get("data").cloned().unwrap_or_else(|| {
        if state.get("rev").is_some() {
            json!({})
        } else {
            state.clone()
        }
    });
    let dist_url = state
        .get("dist_url")
        .and_then(Value::as_str)
        .or_else(|| meta.get("dist_url").and_then(Value::as_str))
        .unwrap_or("")
        .to_string();
    let starred = meta
        .get("starred")
        .and_then(Value::as_bool)
        .or_else(|| state.get("starred").and_then(Value::as_bool))
        .unwrap_or(false);
    let lifecycle = state
        .get("lifecycle")
        .and_then(Value::as_str)
        .or_else(|| meta.get("lifecycle").and_then(Value::as_str))
        .unwrap_or("unknown")
        .to_string();
    Ok(json!({
        "rev": rev,
        "schema_ver": schema_ver,
        "data": data,
        "dist_url": dist_url,
        "starred": starred,
        "lifecycle": lifecycle,
    }))
}

fn json_u64(v: Option<&Value>) -> Option<u64> {
    let v = v?;
    v.as_u64()
        .or_else(|| v.as_i64().and_then(|n| u64::try_from(n).ok()))
}

fn handle_state_patch(body: &Map<String, Value>) -> Response {
    let Some(aid) = body
        .get("aid")
        .or_else(|| body.get("artifact_id"))
        .and_then(Value::as_str)
    else {
        return json_error(400, "missing aid");
    };
    if !safe_id(aid) {
        return json_error(400, "invalid artifact id");
    }
    let Some(expect_rev) = json_u64(body.get("expect_rev")) else {
        return json_error(400, "missing expect_rev");
    };
    let Some(schema_ver) = json_u64(body.get("schema_ver")) else {
        return json_error(400, "missing schema_ver");
    };
    let Some(patch) = body.get("patch") else {
        return json_error(400, "missing patch");
    };
    let path = artifact_dir(aid).join("state.json");
    let Some(mut state) = read_json(&path) else {
        return json_error(404, "artifact not found");
    };
    let cur_rev = json_u64(state.get("rev")).unwrap_or(0);
    let cur_schema = json_u64(state.get("schema_ver"))
        .or_else(|| json_u64(state.get("schema_version")))
        .unwrap_or(0);
    if cur_rev != expect_rev || cur_schema != schema_ver {
        return json_error(409, "conflict");
    }
    if state.get("data").is_none() {
        let data = state.clone();
        if let Some(obj) = state.as_object_mut() {
            obj.insert("data".into(), data);
        }
    }
    if let Some(data) = state.get_mut("data") {
        merge_patch(data, patch);
    }
    let next = cur_rev.saturating_add(1);
    if let Some(obj) = state.as_object_mut() {
        obj.insert("rev".into(), json!(next));
        obj.insert("schema_ver".into(), json!(cur_schema));
    }
    let Ok(text) = serde_json::to_string_pretty(&state) else {
        return json_error(500, "encode failed");
    };
    if atomic_write_text(&path, &text).is_err() {
        return json_error(500, "write failed");
    }
    json_ok(&json!({ "rev": next }))
}

fn merge_patch(target: &mut Value, patch: &Value) {
    let Value::Object(pmap) = patch else {
        *target = patch.clone();
        return;
    };
    if !target.is_object() {
        *target = Value::Object(Map::new());
    }
    let Some(tmap) = target.as_object_mut() else {
        return;
    };
    for (key, value) in pmap {
        if value.is_null() {
            tmap.remove(key);
        } else {
            let entry = tmap.entry(key.clone()).or_insert(Value::Null);
            merge_patch(entry, value);
        }
    }
}

fn handle_toggle_star(body: &Map<String, Value>) -> Response {
    let Some(aid) = body
        .get("aid")
        .or_else(|| body.get("artifact_id"))
        .or_else(|| body.get("session"))
        .and_then(Value::as_str)
    else {
        return json_error(400, "missing aid");
    };
    if !safe_id(aid) {
        return json_error(400, "invalid artifact id");
    }
    let art_meta = artifact_dir(aid).join("meta.json");
    let sess_meta = state_dir().join("sessions").join(aid).join("meta.json");
    let path = if art_meta.is_file() || artifact_dir(aid).is_dir() {
        art_meta
    } else {
        sess_meta
    };
    let mut meta = read_json(&path).unwrap_or_else(|| json!({}));
    let cur = meta.get("starred").and_then(Value::as_bool).unwrap_or(false);
    if let Some(obj) = meta.as_object_mut() {
        obj.insert("starred".into(), json!(!cur));
    }
    let Ok(text) = serde_json::to_string_pretty(&meta) else {
        return json_error(500, "encode failed");
    };
    if atomic_write_text(&path, &text).is_err() {
        return json_error(500, "write failed");
    }
    json_ok(&json!({ "starred": !cur }))
}

fn handle_ctl(kind: &str, mut body: Map<String, Value>) -> Response {
    if kind == "permission_reply" {
        strip_allow_always_map(&mut body);
    }
    let Some(rid) = body
        .get("rid")
        .or_else(|| body.get("run_id"))
        .and_then(Value::as_str)
        .map(str::to_string)
    else {
        return json_error(400, "missing rid");
    };
    if !safe_id(&rid) {
        return json_error(400, "invalid run id");
    }
    body.insert("action".into(), json!(kind));
    let sock = state_dir().join("runs").join(&rid).join("ctl.sock");
    match forward_ndjson(&sock, &Value::Object(body)) {
        Ok(()) => json_ok(&json!({ "ok": true })),
        Err(_) => json_error(502, "ctl.sock unavailable"),
    }
}

fn strip_allow_always_map(map: &mut Map<String, Value>) {
    map.remove("allow_always");
    let keys: Vec<String> = map.keys().cloned().collect();
    for key in keys {
        if let Some(val) = map.get_mut(&key) {
            strip_allow_always(val);
        }
    }
}

fn strip_allow_always(value: &mut Value) {
    match value {
        Value::Object(map) => strip_allow_always_map(map),
        Value::Array(items) => {
            items.retain(|item| item.as_str() != Some("allow_always"));
            for item in items {
                strip_allow_always(item);
            }
        }
        Value::String(s) if s == "allow_always" => {
            *s = "deny".into();
        }
        _ => {}
    }
}

fn forward_ndjson(sock: &Path, payload: &Value) -> std::io::Result<()> {
    let mut stream = UnixStream::connect(sock)?;
    stream.set_write_timeout(Some(Duration::from_secs(2)))?;
    stream.set_read_timeout(Some(Duration::from_millis(200)))?;
    let mut line = serde_json::to_string(payload).unwrap_or_else(|_| "{}".into());
    line.push('\n');
    stream.write_all(line.as_bytes())?;
    stream.flush()?;
    let mut reader = BufReader::new(stream);
    let mut ack = String::new();
    let _ = reader.read_line(&mut ack);
    Ok(())
}
