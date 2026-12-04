//! Transcript export (Goose SQLite -> transcript.jsonl), /proc discovery, and artifact sync.

use std::collections::{HashMap, HashSet};
use std::env;
use std::fs::{self, Permissions};
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::thread;
use std::time::{Duration, Instant, UNIX_EPOCH};

use atools_core::config::TRANSCRIPTS_GLOB;
use rusqlite::types::Value as SqlValue;
use rusqlite::{Connection, OpenFlags};
use serde_json::{json, Map, Value};

use crate::storage::canonical::{
    execution_class_for_label, read_canonical_metadata_from_dir, write_canonical_metadata,
};
use crate::storage::primitives::{
    atomic_write_text, is_regular_non_symlink_file, resolve_canonical_dir, scrub_sensitive_text,
    utc_now_iso, uuid_re, StorageError,
};

pub fn open_sqlite_readonly(db_path: &Path) -> Result<Connection, rusqlite::Error> {
    let conn = Connection::open_with_flags(db_path, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    conn.busy_timeout(Duration::from_millis(5000))?;
    Ok(conn)
}

pub fn sql_value_to_string(v: &SqlValue) -> String {
    match v {
        SqlValue::Null => String::new(),
        SqlValue::Integer(i) => i.to_string(),
        SqlValue::Real(f) => f.to_string(),
        SqlValue::Text(s) => s.clone(),
        SqlValue::Blob(b) => String::from_utf8_lossy(b).into_owned(),
    }
}

pub fn sql_value_to_json(v: SqlValue) -> Value {
    match v {
        SqlValue::Null => Value::Null,
        SqlValue::Integer(i) => json!(i),
        SqlValue::Real(f) => json!(f),
        SqlValue::Text(s) => json!(s),
        SqlValue::Blob(b) => json!(String::from_utf8_lossy(&b).into_owned()),
    }
}

fn is_truthy(val: Option<&Value>) -> bool {
    match val {
        None | Some(Value::Null) => false,
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_f64().is_some_and(|f| f != 0.0),
        Some(Value::String(s)) => !s.is_empty(),
        Some(Value::Array(a)) => !a.is_empty(),
        Some(Value::Object(o)) => !o.is_empty(),
    }
}

fn value_as_non_empty_string(val: Option<&Value>) -> String {
    match val {
        None | Some(Value::Null) => String::new(),
        Some(Value::String(s)) => s.clone(),
        Some(Value::Number(n)) => n.to_string(),
        Some(Value::Bool(b)) => b.to_string(),
        Some(other) => other.to_string(),
    }
}

pub fn export_goose_sqlite_to_transcript_jsonl(
    db_path: &Path,
    engine_session_id: &str,
    dest_jsonl: &Path,
    canonical_id: &str,
    provenance_source: &str,
) -> bool {
    if is_regular_non_symlink_file(db_path).is_none() || engine_session_id.is_empty() {
        return false;
    }

    let conn = match open_sqlite_readonly(db_path) {
        Ok(c) => c,
        Err(_) => return false,
    };

    let has_session = conn
        .query_row(
            "SELECT id FROM sessions WHERE id = ?1 LIMIT 1",
            [engine_session_id],
            |row| row.get::<_, SqlValue>(0),
        )
        .ok()
        .is_some();
    if !has_session {
        return false;
    }

    let mut stmt = match conn.prepare(
        "SELECT id, role, content_json, metadata_json, created_timestamp \
         FROM messages WHERE session_id = ?1 ORDER BY id ASC",
    ) {
        Ok(s) => s,
        Err(_) => return false,
    };

    let rows_iter = match stmt.query_map([engine_session_id], |row| {
        let id_val: SqlValue = row.get(0)?;
        let role_val: SqlValue = row.get(1)?;
        let content_val: SqlValue = row.get(2)?;
        let meta_val: SqlValue = row.get(3)?;
        Ok((id_val, role_val, content_val, meta_val))
    }) {
        Ok(it) => it,
        Err(_) => return false,
    };

    let mut rows: Vec<(SqlValue, SqlValue, SqlValue, SqlValue)> = Vec::new();
    for r in rows_iter {
        match r {
            Ok(item) => rows.push(item),
            Err(_) => return false,
        }
    }

    let mut lines: Vec<String> = Vec::new();
    for (id_val, role_val, content_val, meta_val) in rows {
        let meta_str = sql_value_to_string(&meta_val);
        let meta_j: Value = if !meta_str.is_empty() {
            serde_json::from_str(&meta_str).unwrap_or_else(|_| json!({}))
        } else {
            json!({})
        };

        if let Some(meta_obj) = meta_j.as_object() {
            if is_truthy(meta_obj.get("turnContext"))
                || meta_obj.get("userVisible") == Some(&Value::Bool(false))
            {
                continue;
            }
        }

        let role_str = sql_value_to_string(&role_val).to_lowercase();
        let content_str = sql_value_to_string(&content_val);
        let blocks: Value = if !content_str.is_empty() {
            serde_json::from_str(&content_str).unwrap_or_else(|_| json!([]))
        } else {
            json!([])
        };

        let mut norm_blocks: Vec<Value> = Vec::new();
        if let Some(arr) = blocks.as_array() {
            for b in arr {
                let Some(b_obj) = b.as_object() else {
                    continue;
                };
                let btype = b_obj
                    .get("type")
                    .and_then(|v| v.as_str())
                    .unwrap_or("");
                if btype == "text" {
                    let raw_text = value_as_non_empty_string(b_obj.get("text"));
                    if !raw_text.trim().is_empty() {
                        let mut nb = Map::new();
                        nb.insert("type".to_string(), json!("text"));
                        nb.insert("text".to_string(), json!(raw_text));
                        norm_blocks.push(Value::Object(nb));
                    }
                } else if matches!(btype, "thinking" | "reasoning" | "thought") {
                    let candidate = [
                        b_obj.get("thinking"),
                        b_obj.get("text"),
                        b_obj.get("content"),
                    ]
                    .into_iter()
                    .find(|v| is_truthy(*v))
                    .flatten();
                    let raw_th = value_as_non_empty_string(candidate).trim().to_string();
                    if !raw_th.is_empty() {
                        let mut nb = Map::new();
                        nb.insert("type".to_string(), json!("thinking"));
                        nb.insert("thinking".to_string(), json!(raw_th));
                        norm_blocks.push(Value::Object(nb));
                    }
                } else if matches!(btype, "toolRequest" | "tool_use" | "tool_call") {
                    let mut tc = b_obj.get("toolCall").unwrap_or(b);
                    if let Some(tc_obj) = tc.as_object() {
                        if let Some(inner) = tc_obj.get("value") {
                            tc = inner;
                        }
                    }
                    let (t_name, t_in) = if let Some(tc_obj) = tc.as_object() {
                        let name = tc_obj
                            .get("name")
                            .cloned()
                            .unwrap_or_else(|| json!("Tool"));
                        let input = tc_obj
                            .get("arguments")
                            .or_else(|| tc_obj.get("input"))
                            .cloned()
                            .unwrap_or_else(|| json!({}));
                        (name, input)
                    } else {
                        (json!("Tool"), json!({}))
                    };
                    let mut nb = Map::new();
                    nb.insert("type".to_string(), json!("tool_use"));
                    nb.insert("name".to_string(), t_name);
                    nb.insert("input".to_string(), t_in);
                    norm_blocks.push(Value::Object(nb));
                }
            }
        }

        if norm_blocks.is_empty() {
            continue;
        }

        let norm_role = if role_str == "user" || role_str == "human" {
            "user"
        } else {
            "assistant"
        };

        let mut msg_map = Map::new();
        msg_map.insert("content".to_string(), Value::Array(norm_blocks));

        let mut prov_map = Map::new();
        prov_map.insert("canonical_id".to_string(), json!(canonical_id));
        prov_map.insert("engine".to_string(), json!("goose"));
        prov_map.insert("engine_session_id".to_string(), json!(engine_session_id));
        prov_map.insert("source_db".to_string(), json!(provenance_source));
        prov_map.insert("message_id".to_string(), sql_value_to_json(id_val));

        let mut entry = Map::new();
        entry.insert("role".to_string(), json!(norm_role));
        entry.insert("message".to_string(), Value::Object(msg_map));
        entry.insert("provenance".to_string(), Value::Object(prov_map));

        if let Ok(line) = serde_json::to_string(&Value::Object(entry)) {
            lines.push(line);
        }
    }

    let body = if lines.is_empty() {
        String::new()
    } else {
        format!("{}\n", lines.join("\n"))
    };
    let scrubbed = scrub_sensitive_text(&body);
    atomic_write_text(dest_jsonl, &scrubbed, 0o600).is_ok()
}

fn find_in_path(bin: &str) -> Option<PathBuf> {
    let path_var = env::var_os("PATH")?;
    for dir in env::split_paths(&path_var) {
        let cand = dir.join(bin);
        if let Ok(meta) = fs::metadata(&cand) {
            if meta.is_file() && (meta.permissions().mode() & 0o111 != 0) {
                return Some(cand);
            }
        }
    }
    None
}

pub fn discover_proven_cursor_native_id_from_proc(session_label: &str) -> Option<String> {
    if session_label.is_empty() {
        return None;
    }
    let tmux_bin = find_in_path("tmux")?;
    let mut child = Command::new(tmux_bin)
        .args(["list-panes", "-t", session_label, "-F", "#{pane_pid}"])
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .ok()?;

    let deadline = Instant::now() + Duration::from_secs(2);
    let status = loop {
        match child.try_wait() {
            Ok(Some(st)) => break st,
            Ok(None) => {
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    return None;
                }
                thread::sleep(Duration::from_millis(25));
            }
            Err(_) => return None,
        }
    };
    if !status.success() {
        return None;
    }
    let mut out_str = String::new();
    if let Some(mut stdout) = child.stdout.take() {
        use std::io::Read;
        let _ = stdout.read_to_string(&mut out_str);
    }
    let root_pids: HashSet<u32> = out_str
        .split_whitespace()
        .filter_map(|s| s.parse::<u32>().ok())
        .collect();
    if root_pids.is_empty() {
        return None;
    }

    let proc_entries = fs::read_dir("/proc").ok()?;
    let all_pids: Vec<u32> = proc_entries
        .filter_map(|e| e.ok())
        .filter_map(|e| e.file_name().to_str()?.parse::<u32>().ok())
        .collect();

    let mut parent_map: HashMap<u32, u32> = HashMap::new();
    for &pid in &all_pids {
        if let Ok(stat_txt) = fs::read_to_string(format!("/proc/{pid}/stat")) {
            if let Some(rparen) = stat_txt.rfind(')') {
                let rest = stat_txt.get(rparen + 2..).unwrap_or("");
                if let Some(ppid_str) = rest.split_whitespace().nth(1) {
                    if let Ok(ppid) = ppid_str.parse::<u32>() {
                        parent_map.insert(pid, ppid);
                    }
                }
            }
        }
    }

    let under_pane = |pid: u32| -> bool {
        let mut cur = Some(pid);
        let mut seen = HashSet::new();
        for _ in 0..40 {
            let Some(c) = cur else {
                return false;
            };
            if c <= 1 || seen.contains(&c) {
                return false;
            }
            if root_pids.contains(&c) {
                return true;
            }
            seen.insert(c);
            cur = parent_map.get(&c).copied();
        }
        false
    };

    let mut found_uuids: HashSet<String> = HashSet::new();
    for pid in all_pids {
        if !under_pane(pid) {
            continue;
        }
        let fd_dir = format!("/proc/{pid}/fd");
        let Ok(fds) = fs::read_dir(&fd_dir) else {
            continue;
        };
        for fd_entry in fds.flatten() {
            if let Ok(target) = fs::read_link(fd_entry.path()) {
                let t_str = target.to_string_lossy();
                if t_str.contains("agent-transcripts") || t_str.contains("/chats/") {
                    if let Some(m) = uuid_re().find(&t_str) {
                        found_uuids.insert(m.as_str().to_lowercase());
                    }
                }
            }
        }
    }

    if found_uuids.len() == 1 {
        found_uuids.into_iter().next()
    } else {
        None
    }
}

fn glob_match_segment(pattern: &str, name: &str) -> bool {
    if pattern == "*" {
        return true;
    }
    if !pattern.contains('*') && !pattern.contains('?') {
        return pattern == name;
    }
    let p_chars: Vec<char> = pattern.chars().collect();
    let n_chars: Vec<char> = name.chars().collect();
    let mut pi = 0;
    let mut ni = 0;
    let mut star_idx: Option<usize> = None;
    let mut match_idx = 0;
    while ni < n_chars.len() {
        if pi < p_chars.len() && (p_chars[pi] == '?' || p_chars[pi] == n_chars[ni]) {
            pi += 1;
            ni += 1;
        } else if pi < p_chars.len() && p_chars[pi] == '*' {
            star_idx = Some(pi);
            match_idx = ni;
            pi += 1;
        } else if let Some(si) = star_idx {
            pi = si + 1;
            match_idx += 1;
            ni = match_idx;
        } else {
            return false;
        }
    }
    while pi < p_chars.len() && p_chars[pi] == '*' {
        pi += 1;
    }
    pi == p_chars.len()
}

fn expand_simple_glob(pattern: &str) -> Vec<PathBuf> {
    let p = Path::new(pattern);
    let mut comps = p.components().peekable();
    let mut current: Vec<PathBuf> = if p.is_absolute() {
        let _ = comps.next();
        vec![PathBuf::from("/")]
    } else {
        vec![PathBuf::from(".")]
    };

    for comp in comps {
        let seg = comp.as_os_str().to_string_lossy();
        let mut next = Vec::new();
        for base in current {
            if !seg.contains('*') && !seg.contains('?') {
                let cand = base.join(comp.as_os_str());
                if cand.exists() {
                    next.push(cand);
                }
            } else if let Ok(entries) = fs::read_dir(&base) {
                for entry in entries.flatten() {
                    let fname = entry.file_name();
                    let fname_str = fname.to_string_lossy();
                    if fname_str.starts_with('.') && !seg.starts_with('.') {
                        continue;
                    }
                    if glob_match_segment(&seg, &fname_str) {
                        next.push(entry.path());
                    }
                }
            }
        }
        current = next;
        if current.is_empty() {
            break;
        }
    }
    current
}

fn resolve_cursor_home() -> PathBuf {
    if let Ok(v) = env::var("ATOOLS_CURSOR_HOME") {
        let t = v.trim();
        if !t.is_empty() {
            return PathBuf::from(t);
        }
    }
    if let Ok(home) = env::var("HOME") {
        if !home.is_empty() {
            return PathBuf::from(home).join(".cursor");
        }
    }
    PathBuf::from("/root/.cursor")
}

pub fn get_unique_session_files() -> Vec<PathBuf> {
    let mut all_files = if let Ok(ov) = env::var("ATOOLS_TRANSCRIPTS_GLOB") {
        if !ov.is_empty() {
            expand_simple_glob(&ov)
        } else {
            Vec::new()
        }
    } else {
        let home = resolve_cursor_home();
        let pattern = home
            .join("projects")
            .join("*")
            .join("agent-transcripts")
            .join("*")
            .join("*.jsonl");
        let mut files = expand_simple_glob(&pattern.to_string_lossy());
        if files.is_empty() {
            files = expand_simple_glob(TRANSCRIPTS_GLOB);
        }
        files
    };

    all_files.sort_by(|a, b| {
        let ma = fs::metadata(a)
            .and_then(|m| m.modified())
            .ok()
            .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
            .unwrap_or_default();
        let mb = fs::metadata(b)
            .and_then(|m| m.modified())
            .ok()
            .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
            .unwrap_or_default();
        mb.cmp(&ma)
    });

    let mut seen: HashMap<String, PathBuf> = HashMap::new();
    let mut order: Vec<String> = Vec::new();
    for f in all_files {
        let uid = f
            .parent()
            .and_then(|p| p.file_name())
            .map(|s| s.to_string_lossy().into_owned())
            .unwrap_or_default();
        let is_tx = f.file_name().and_then(|s| s.to_str()) == Some("transcript.jsonl");
        use std::collections::hash_map::Entry;
        match seen.entry(uid.clone()) {
            Entry::Vacant(e) => {
                order.push(uid);
                e.insert(f);
            }
            Entry::Occupied(mut e) if is_tx => {
                e.insert(f);
            }
            Entry::Occupied(_) => {}
        }
    }

    order.into_iter().filter_map(|k| seen.remove(&k)).collect()
}

pub fn sync_session_transcript_artifact(canonical_id: &str) -> Result<Option<PathBuf>, StorageError> {
    let sdir = resolve_canonical_dir(canonical_id, false)?;
    if !sdir.join("meta.json").is_file() {
        return Ok(None);
    }
    let mut meta = read_canonical_metadata_from_dir(&sdir, false)?;
    let engine = meta
        .get("engine")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_lowercase();
    let mut native_id = meta
        .get("engine_session_id")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string();
    if native_id == canonical_id {
        native_id.clear();
    }
    let label = meta
        .get("label")
        .or_else(|| meta.get("session"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string();
    let exec_class = meta
        .get("execution_class")
        .and_then(|v| v.as_str())
        .filter(|s| !s.is_empty())
        .map(|s| s.to_string())
        .unwrap_or_else(|| execution_class_for_label(&label, &engine, None));
    let tpath = sdir.join("transcript.jsonl");
    let mut artifacts = meta
        .get("artifacts")
        .and_then(|v| v.as_object())
        .cloned()
        .unwrap_or_default();

    if engine == "goose" {
        let db_path = if exec_class == "L2" {
            let pod_root = env::var("ATOOLS_PODS_ROOT")
                .ok()
                .filter(|s| !s.is_empty())
                .unwrap_or_else(|| "/var/lib/atools/pods".to_string());
            let default_db = format!("{pod_root}/{label}/home/.local/share/goose/sessions/sessions.db");
            PathBuf::from(
                artifacts
                    .get("pod_db")
                    .and_then(|v| v.as_str())
                    .filter(|s| !s.is_empty())
                    .unwrap_or(&default_db),
            )
        } else if let Ok(custom_db) = env::var("GOOSE_SESSIONS_DB") {
            if !custom_db.is_empty() {
                PathBuf::from(custom_db)
            } else {
                let home = env::var("HOME").unwrap_or_else(|_| "/root".to_string());
                PathBuf::from(home).join(".local/share/goose/sessions/sessions.db")
            }
        } else {
            let home = env::var("HOME").unwrap_or_else(|_| "/root".to_string());
            PathBuf::from(home).join(".local/share/goose/sessions/sessions.db")
        };

        if native_id.is_empty() && db_path.is_file() {
            if let Ok(conn) = open_sqlite_readonly(&db_path) {
                if let Ok(mut stmt) =
                    conn.prepare("SELECT id FROM sessions WHERE id = ?1 OR name = ?1")
                {
                    if let Ok(rows_it) =
                        stmt.query_map([canonical_id], |r| r.get::<_, SqlValue>(0))
                    {
                        let rows: Vec<String> = rows_it
                            .filter_map(|r| r.ok())
                            .map(|v| sql_value_to_string(&v))
                            .collect();
                        if rows.len() == 1 && !rows[0].is_empty() {
                            native_id = rows[0].clone();
                            meta.insert("engine_session_id".to_string(), json!(native_id));
                            meta.insert("chat_id".to_string(), json!(native_id));
                            meta.insert("session_id".to_string(), json!(native_id));
                        }
                    }
                }
            }
        }

        if !native_id.is_empty() && db_path.is_file() {
            let db_str = db_path.to_string_lossy().into_owned();
            if export_goose_sqlite_to_transcript_jsonl(
                &db_path,
                &native_id,
                &tpath,
                canonical_id,
                &db_str,
            ) {
                artifacts.insert("transcript_state".to_string(), json!("exported"));
                artifacts.insert(
                    "transcript_source".to_string(),
                    json!(format!("sqlite://{db_str}#session_id={native_id}")),
                );
                artifacts.insert(
                    "transcript_jsonl".to_string(),
                    json!(tpath.to_string_lossy()),
                );
                meta.insert("artifacts".to_string(), Value::Object(artifacts));
                meta.insert("updated_at".to_string(), json!(utc_now_iso()));
                write_canonical_metadata(canonical_id, &meta)?;
                return Ok(Some(tpath));
            }
        }

        artifacts.insert(
            "transcript_state".to_string(),
            json!(if native_id.is_empty() {
                "unavailable_in_sqlite"
            } else {
                "sqlite_source_only"
            }),
        );
        artifacts.insert(
            "transcript_source".to_string(),
            json!(db_path.to_string_lossy()),
        );
        meta.insert("artifacts".to_string(), Value::Object(artifacts));
        write_canonical_metadata(canonical_id, &meta)?;
        return Ok(if tpath.is_file() { Some(tpath) } else { None });
    }

    if engine == "cursor" || engine == "cursor-agent" {
        if native_id.is_empty() {
            if let Some(proven_uid) = discover_proven_cursor_native_id_from_proc(&label) {
                native_id = proven_uid;
                meta.insert("engine_session_id".to_string(), json!(native_id));
                meta.insert("chat_id".to_string(), json!(native_id));
                meta.insert("session_id".to_string(), json!(native_id));
            }
        }

        if !native_id.is_empty() {
            for cf in get_unique_session_files() {
                let parent_name = cf
                    .parent()
                    .and_then(|p| p.file_name())
                    .map(|s| s.to_string_lossy().to_lowercase())
                    .unwrap_or_default();
                if parent_name == native_id.to_lowercase() {
                    fs::copy(&cf, &tpath).map_err(|e| {
                        StorageError::Contract(format!(
                            "Failed to copy transcript {}: {e}",
                            cf.display()
                        ))
                    })?;
                    fs::set_permissions(&tpath, Permissions::from_mode(0o600)).map_err(|e| {
                        StorageError::Contract(format!(
                            "Failed to chmod transcript {}: {e}",
                            tpath.display()
                        ))
                    })?;
                    artifacts.insert("transcript_state".to_string(), json!("exported"));
                    artifacts.insert(
                        "transcript_source".to_string(),
                        json!(cf.to_string_lossy()),
                    );
                    artifacts.insert(
                        "transcript_jsonl".to_string(),
                        json!(tpath.to_string_lossy()),
                    );
                    meta.insert("artifacts".to_string(), Value::Object(artifacts));
                    meta.insert("updated_at".to_string(), json!(utc_now_iso()));
                    write_canonical_metadata(canonical_id, &meta)?;
                    return Ok(Some(tpath));
                }
            }
        }

        artifacts.insert(
            "transcript_state".to_string(),
            json!(if tpath.is_file() {
                "exported"
            } else {
                "unavailable_unverified_native_id"
            }),
        );
        let fallback_src = artifacts
            .get("transcript_source")
            .and_then(|v| v.as_str())
            .filter(|s| !s.is_empty())
            .unwrap_or("cursor_agent_store")
            .to_string();
        artifacts.insert("transcript_source".to_string(), json!(fallback_src));
        meta.insert("artifacts".to_string(), Value::Object(artifacts));
        write_canonical_metadata(canonical_id, &meta)?;
        return Ok(if tpath.is_file() { Some(tpath) } else { None });
    }

    artifacts.insert(
        "transcript_state".to_string(),
        json!(if tpath.is_file() {
            "exported"
        } else {
            "unavailable_engine_unsupported"
        }),
    );
    artifacts.insert(
        "transcript_source".to_string(),
        json!(format!("engine:{engine}:console_only")),
    );
    meta.insert("artifacts".to_string(), Value::Object(artifacts));
    write_canonical_metadata(canonical_id, &meta)?;
    Ok(if tpath.is_file() { Some(tpath) } else { None })
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::TempDir;

    #[test]
    fn test_export_goose_sqlite_blocks_and_filtering() {
        let dir = TempDir::new().unwrap();
        let db = dir.path().join("sessions.db");
        let conn = Connection::open(&db).unwrap();
        conn.execute_batch(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, name TEXT, working_dir TEXT, created_at TEXT, updated_at TEXT);
             CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, role TEXT NOT NULL, content_json TEXT NOT NULL, metadata_json TEXT, created_timestamp INTEGER);",
        )
        .unwrap();
        conn.execute(
            "INSERT INTO sessions (id, name, working_dir, created_at, updated_at) VALUES ('s1', 'n1', '/tmp', '2026-12-04T00:00:00Z', '2026-12-04T00:00:00Z')",
            [],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp) VALUES ('s1', 'user', '[{\"type\":\"text\",\"text\":\"hidden\"}]', '{\"turnContext\":true}', 1)",
            [],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp) VALUES ('s1', 'assistant', '[{\"type\":\"thinking\",\"thinking\":\"ponder\"},{\"type\":\"toolRequest\",\"toolCall\":{\"value\":{\"name\":\"shell\",\"arguments\":{\"cmd\":\"ls\"}}}},{\"type\":\"text\",\"text\":\"sk-1234567890abcdefghij1234\"}]', '{}', 2)",
            [],
        )
        .unwrap();
        drop(conn);

        let dest = dir.path().join("transcript.jsonl");
        let ok = export_goose_sqlite_to_transcript_jsonl(
            &db,
            "s1",
            &dest,
            "cid_test",
            db.to_str().unwrap(),
        );
        assert!(ok);
        let txt = fs::read_to_string(&dest).unwrap();
        let lines: Vec<&str> = txt.lines().collect();
        assert_eq!(lines.len(), 1);
        let parsed: Value = serde_json::from_str(lines[0]).unwrap();
        assert_eq!(parsed["role"], "assistant");
        assert_eq!(parsed["message"]["content"][0]["type"], "thinking");
        assert_eq!(parsed["message"]["content"][1]["type"], "tool_use");
        assert_eq!(parsed["message"]["content"][1]["name"], "shell");
        assert_eq!(parsed["message"]["content"][2]["text"], "[REDACTED_SECRET]");
        assert_eq!(parsed["provenance"]["message_id"], 2);
    }
}
