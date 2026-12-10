//! Opt-in Telegram Bot API wiretap (`ATOOLS_TELEGRAM_AUDIT_LOG` and per-session `tg_wire.jsonl`).

use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use regex::Regex;
use serde_json::{Map, Value};

use super::common::HeaderMap;
use super::config::sessions_root;
use super::timefmt::epoch_round3;
use crate::jsonutil::py_int;
use crate::notifiers::python_json_dumps;
use crate::state::session_meta_dir;

pub const MAX_WIRETAP_BYTES: u64 = 20 * 1024 * 1024;

fn token_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(/bot)([^/]+)(/)").expect("telegram token regex"))
}

pub fn rotate_wiretap_if_needed(path: &Path, max_bytes: Option<u64>) {
    let limit = max_bytes.unwrap_or(MAX_WIRETAP_BYTES);
    if limit == 0 {
        return;
    }
    let Ok(meta) = std::fs::metadata(path) else { return };
    if !meta.is_file() || meta.len() < limit {
        return;
    }
    let backup = PathBuf::from(format!("{}.1", path.display()));
    let _ = std::fs::remove_file(&backup);
    let _ = std::fs::rename(path, backup);
}

fn loose_positive(value: Option<&Value>, min_exclusive: i64) -> Option<i64> {
    let v = value?;
    let n = py_int(v)?;
    if n > min_exclusive {
        Some(n)
    } else {
        None
    }
}

fn read_obj(path: &Path) -> Option<Value> {
    let text = std::fs::read_to_string(path).ok()?;
    serde_json::from_str(&text).ok()
}

pub fn resolve_canonical_id_for_wire(payload: Option<&Map<String, Value>>, session_hint: &str) -> String {
    let hint = session_hint.trim();
    let req = payload;
    let tid = req.and_then(|m| loose_positive(m.get("message_thread_id"), 1));
    let mid = req.and_then(|m| loose_positive(m.get("message_id"), 0));
    if hint.is_empty() && tid.is_none() && mid.is_none() {
        return String::new();
    }
    let mut roots = vec![sessions_root()];
    let meta = session_meta_dir();
    if !roots.iter().any(|p| p == &meta) {
        roots.push(meta);
    }
    let mut matched_label = hint.to_string();
    for root in roots {
        if !root.is_dir() {
            continue;
        }
        let topics_file = root.join("arouter-fleet.topics.json");
        if topics_file.is_file() {
            if let Some(Value::Object(tdata)) = read_obj(&topics_file) {
                if let Some(Value::Object(tmap)) = tdata.get("topics") {
                    for (k, val) in tmap {
                        let k_str = k.trim();
                        let (rec_cid, rec_tid) = if let Some(obj) = val.as_object() {
                            let cid = obj.get("canonical_id").map(crate::jsonutil::py_str).unwrap_or_default();
                            let rec_tid = obj
                                .get("thread_id")
                                .or_else(|| obj.get("topic_id"))
                                .or_else(|| obj.get("message_thread_id"));
                            (cid.trim().to_string(), rec_tid.and_then(py_int))
                        } else {
                            (String::new(), py_int(val))
                        };
                        let tid_hit = tid.is_some() && rec_tid == tid;
                        let hint_hit = !hint.is_empty() && (hint == k_str || hint == rec_cid);
                        if tid_hit || hint_hit {
                            if !rec_cid.is_empty() {
                                return rec_cid;
                            }
                            if !k_str.is_empty() {
                                matched_label = k_str.to_string();
                            }
                        }
                    }
                }
            }
        }
        if (tid.is_some() || mid.is_some()) && matched_label.is_empty() {
            if let Ok(rd) = std::fs::read_dir(&root) {
                for ent in rd.flatten() {
                    let name = ent.file_name();
                    let Some(name) = name.to_str() else { continue };
                    if !name.ends_with(".tg_msgs") {
                        continue;
                    }
                    let stem = &name[..name.len() - ".tg_msgs".len()];
                    if stem == "arouter-fleet" {
                        continue;
                    }
                    let Some(raw_m) = read_obj(&ent.path()) else { continue };
                    let rows = if let Some(Value::Object(obj)) = raw_m.as_object().map(|_| raw_m.clone()) {
                        obj.get("messages").and_then(|v| v.as_array()).cloned()
                    } else {
                        None
                    };
                    let rows = rows.or_else(|| raw_m.as_array().cloned()).unwrap_or_default();
                    for row in &rows {
                        let Some(row) = row.as_object() else { continue };
                        let r_th = row.get("thread").or_else(|| row.get("message_thread_id")).and_then(py_int);
                        let r_id = row.get("id").or_else(|| row.get("message_id")).and_then(py_int);
                        let hit = tid.is_some_and(|t| r_th == Some(t)) || mid.is_some_and(|m| r_id == Some(m));
                        if hit {
                            matched_label = stem.to_string();
                            break;
                        }
                    }
                    if !matched_label.is_empty() {
                        break;
                    }
                }
            }
        }
        for cand in [hint.to_string(), matched_label.clone()].into_iter().filter(|s| !s.is_empty()) {
            let cand_dir = root.join(&cand);
            if cand_dir.join("meta.json").is_file() {
                return cand;
            }
            if let Ok(rd) = std::fs::read_dir(&root) {
                for ent in rd.flatten() {
                    let meta_file = ent.path().join("meta.json");
                    if !meta_file.is_file() {
                        continue;
                    }
                    let Some(Value::Object(m_data)) = read_obj(&meta_file) else { continue };
                    let parent_name = ent.file_name().to_string_lossy().to_string();
                    let cid = m_data
                        .get("canonical_id")
                        .or_else(|| m_data.get("id"))
                        .map(crate::jsonutil::py_str)
                        .unwrap_or_else(|| parent_name.clone());
                    let cid = cid.trim().to_string();
                    let lbl = m_data
                        .get("label")
                        .or_else(|| m_data.get("session_name"))
                        .map(crate::jsonutil::py_str)
                        .unwrap_or_default();
                    let lbl = lbl.trim();
                    if cand == cid || cand == lbl || (!cid.is_empty() && cid.starts_with(&cand)) {
                        return cid;
                    }
                }
            }
        }
    }
    String::new()
}

pub fn resolve_canonical_session_wiretap_path(
    payload: Option<&Map<String, Value>>,
    session_hint: &str,
) -> Option<PathBuf> {
    let cid = resolve_canonical_id_for_wire(payload, session_hint);
    if cid.is_empty() || cid.contains('/') || cid.contains("..") || cid.contains('\0') {
        return None;
    }
    let root = sessions_root();
    let sess_dir = root.join(&cid);
    if !sess_dir.is_dir() {
        return None;
    }
    let sess_res = sess_dir.canonicalize().ok()?;
    let root_res = root.canonicalize().ok()?;
    if sess_res.parent() != Some(root_res.as_path()) {
        return None;
    }
    Some(sess_dir.join("tg_wire.jsonl"))
}

fn append_wire_line(target: &Path, line: &str) {
    if let Some(parent) = target.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    rotate_wiretap_if_needed(target, None);
    let Ok(mut fh) = std::fs::OpenOptions::new().create(true).append(true).open(target) else {
        return;
    };
    if fh.lock().is_err() {
        return;
    }
    let _ = fh.write_all(line.as_bytes());
    let _ = fh.flush();
    let _ = fh.unlock();
}

pub fn audit_telegram_wire(
    url: &str,
    body: &[u8],
    headers: &HeaderMap,
    status: Option<u16>,
    raw_response: &[u8],
    error: &str,
    session_hint: &str,
) {
    if !url.contains("api.telegram.org") {
        return;
    }
    let audit_path = std::env::var("ATOOLS_TELEGRAM_AUDIT_LOG").unwrap_or_default();
    let audit_path = audit_path.trim().to_string();
    let sanitized = token_re().replace_all(url, "${1}<REDACTED>${3}").to_string();
    let method = sanitized
        .trim_end_matches('/')
        .rsplit('/')
        .next()
        .unwrap_or("")
        .split('?')
        .next()
        .unwrap_or("")
        .to_string();
    let ctype = headers
        .iter()
        .find(|(k, _)| k.eq_ignore_ascii_case("content-type"))
        .map(|(_, v)| v.to_lowercase())
        .unwrap_or_default();
    let req_payload = if ctype.contains("application/json") {
        serde_json::from_slice::<Value>(body).unwrap_or_else(|_| serde_json::json!({"_raw_len": body.len()}))
    } else {
        serde_json::json!({"_multipart_bytes": body.len(), "_content_type": ctype})
    };
    let req_map = req_payload.as_object();
    let session_wire = resolve_canonical_session_wiretap_path(req_map, session_hint);
    if audit_path.is_empty() && session_wire.is_none() {
        return;
    }
    let resp_payload = if raw_response.is_empty() {
        Value::Null
    } else if let Ok(parsed) = serde_json::from_slice::<Value>(raw_response) {
        parsed
    } else {
        let n = raw_response.len().min(512);
        Value::String(String::from_utf8_lossy(&raw_response[..n]).into_owned())
    };
    let mut rec = Map::new();
    rec.insert("ts".into(), super::common::json_f64(epoch_round3()));
    rec.insert("method".into(), Value::String(method));
    rec.insert("url".into(), Value::String(sanitized));
    rec.insert("request".into(), req_payload);
    rec.insert("status".into(), status.map(|s| Value::from(s as i64)).unwrap_or(Value::Null));
    rec.insert("response".into(), if raw_response.is_empty() { Value::Null } else { resp_payload });
    rec.insert(
        "error".into(),
        if error.is_empty() { Value::Null } else { Value::String(error.to_string()) },
    );
    let line = python_json_dumps(&Value::Object(rec)) + "\n";
    let mut targets = Vec::new();
    if !audit_path.is_empty() {
        if let Ok(abs) = std::fs::canonicalize(Path::new(&audit_path).parent().unwrap_or(Path::new("."))) {
            let name = Path::new(&audit_path).file_name().unwrap_or_default();
            targets.push(abs.join(name));
        } else if let Some(parent) = Path::new(&audit_path).parent() {
            let _ = std::fs::create_dir_all(parent);
            if let Ok(abs) = std::fs::canonicalize(parent) {
                let name = Path::new(&audit_path).file_name().unwrap_or_default();
                targets.push(abs.join(name));
            } else {
                targets.push(PathBuf::from(&audit_path));
            }
        }
    }
    if let Some(sp) = session_wire {
        if !targets.iter().any(|p| p == &sp) {
            targets.push(sp);
        }
    }
    for tp in targets {
        append_wire_line(&tp, &line);
    }
}
