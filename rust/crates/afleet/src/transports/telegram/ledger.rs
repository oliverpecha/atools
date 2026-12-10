//! Append-only Forum Topic ledger and the unclosed-topic cross-check.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use serde_json::{Map, Value};

use super::bridge::{find_canonical_dirs, list_active_tmux, load_tier_config};
use super::common::json_f64;
use super::config::file_mtime;
use super::http::default_is_pytest;
use super::timefmt::{epoch_round3, utc_stamp_now};
use super::topic_store::{load_topics_registry, meta_dir};
use crate::jsonutil::py_int;
use crate::notifiers::python_json_dumps;
use atools_core::config::router_config_path;

pub const TOPIC_LEDGER_PATH: &str = "/var/log/atools/telegram_topics_ledger.jsonl";

pub fn topic_ledger_path() -> PathBuf {
    let custom = std::env::var("ATOOLS_TOPIC_LEDGER_PATH").unwrap_or_default();
    let custom = custom.trim();
    if custom.is_empty() {
        PathBuf::from(TOPIC_LEDGER_PATH)
    } else {
        PathBuf::from(custom)
    }
}

pub fn append_topic_ledger(
    event: &str,
    chat_id: &str,
    thread_id: i64,
    session_name: &str,
    title: &str,
    extra: Option<&Map<String, Value>>,
) {
    let custom = std::env::var("ATOOLS_TOPIC_LEDGER_PATH").unwrap_or_default();
    if default_is_pytest() && custom.trim().is_empty() {
        return;
    }
    let ledger_file = topic_ledger_path();
    let mut sha = String::new();
    let mut full_id = String::new();
    let mut canonical_id = String::new();
    let mut meta_path = String::new();
    let mut router_cfg = Map::new();
    if let Some(pack) = session_pack(session_name) {
        sha = pack.sha;
        full_id = pack.full_id;
        canonical_id = pack.canonical_id;
        meta_path = pack.meta_path;
        router_cfg = pack.router_cfg;
    }
    let mut record = Map::new();
    record.insert("ts".into(), Value::String(utc_stamp_now()));
    record.insert("epoch".into(), json_f64(epoch_round3()));
    record.insert("event".into(), Value::String(event.to_string()));
    record.insert("chat_id".into(), Value::String(chat_id.to_string()));
    record.insert("thread_id".into(), Value::from(thread_id));
    record.insert("session".into(), Value::String(session_name.to_string()));
    let canon = if !canonical_id.is_empty() {
        canonical_id
    } else if !full_id.is_empty() {
        full_id.clone()
    } else {
        session_name.to_string()
    };
    record.insert("canonical_id".into(), Value::String(canon));
    record.insert("sha".into(), Value::String(sha));
    record.insert("full_id".into(), Value::String(full_id));
    record.insert("meta_path".into(), Value::String(meta_path));
    record.insert("router_config".into(), Value::Object(router_cfg));
    record.insert("title".into(), Value::String(title.to_string()));
    record.insert("pid".into(), Value::from(std::process::id()));
    record.insert("session_dir".into(), Value::String(meta_dir().display().to_string()));
    if let Some(extra) = extra {
        for (k, v) in extra {
            record.insert(k.clone(), v.clone());
        }
    }
    if let Some(parent) = ledger_file.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    if let Ok(mut fh) = std::fs::OpenOptions::new().create(true).append(true).open(&ledger_file) {
        let line = format!("{}\n", python_json_dumps(&Value::Object(record)));
        use std::io::Write;
        let _ = fh.write_all(line.as_bytes());
        let _ = fh.flush();
    }
}

struct Pack {
    sha: String,
    full_id: String,
    canonical_id: String,
    meta_path: String,
    router_cfg: Map<String, Value>,
}

fn session_pack(session_name: &str) -> Option<Pack> {
    let mut meta = crate::hooks::load_session_metadata(session_name)
        .and_then(|v| v.as_object().cloned())
        .unwrap_or_default();
    let sroot = meta_dir();
    let mut cdirs = canonical_dirs(&sroot, session_name);
    if cdirs.is_empty() && !session_name.is_empty() {
        cdirs = find_canonical_dirs(session_name).into_iter().filter(|d| d.is_dir()).collect();
    }
    cdirs.sort_by(|a, b| file_mtime(a).partial_cmp(&file_mtime(b)).unwrap_or(std::cmp::Ordering::Equal));
    let mut canonical_id = String::new();
    let mut meta_path = String::new();
    if let Some(dir) = cdirs.last() {
        canonical_id = dir.file_name().and_then(|s| s.to_str()).unwrap_or("").to_string();
        let mfile = dir.join("meta.json");
        meta_path = mfile.display().to_string();
        if meta.is_empty() {
            if let Some(Value::Object(loaded)) = crate::jsonutil::read_json_value(&mfile) {
                meta = loaded;
            }
        }
    }
    let mut full_id = meta
        .get("id")
        .or_else(|| meta.get("chat_id"))
        .or_else(|| meta.get("goose_session_id"))
        .map(crate::jsonutil::py_str)
        .unwrap_or_default();
    if full_id.is_empty() {
        full_id = canonical_id.clone();
    }
    if meta_path.is_empty() && !full_id.is_empty() && sroot.join(&full_id).join("meta.json").is_file() {
        meta_path = sroot.join(&full_id).join("meta.json").display().to_string();
        if canonical_id.is_empty() {
            canonical_id = full_id.clone();
        }
    }
    let suffix_sha = if !canonical_id.is_empty() && !session_name.is_empty() && canonical_id.starts_with(&format!("{session_name}-"))
    {
        canonical_id[session_name.len() + 1..].to_string()
    } else {
        String::new()
    };
    let sha_meta = meta.get("sha").map(crate::jsonutil::py_str).unwrap_or_default();
    let sha = if !sha_meta.is_empty() {
        sha_meta
    } else if !suffix_sha.is_empty() {
        suffix_sha
    } else {
        super::common::trunc_chars(&full_id, 8)
    };
    let tcfg = load_tier_config();
    let tmap = tcfg.as_object();
    let engine = meta
        .get("engine")
        .map(crate::jsonutil::py_str)
        .filter(|s| !s.is_empty())
        .or_else(|| tmap.and_then(|m| m.get("default_engine")).map(crate::jsonutil::py_str))
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "cursor".into());
    let cfg_path = std::env::var("ATOOLS_CONFIG").unwrap_or_else(|_| router_config_path().display().to_string());
    let mut router_cfg = Map::new();
    router_cfg.insert("config_path".into(), Value::String(cfg_path));
    router_cfg.insert("engine".into(), Value::String(engine));
    router_cfg.insert("tier".into(), Value::String(meta.get("tier").map(crate::jsonutil::py_str).unwrap_or_default()));
    router_cfg.insert("model".into(), Value::String(meta.get("model").map(crate::jsonutil::py_str).unwrap_or_default()));
    router_cfg.insert(
        "watchdog_timeout".into(),
        Value::String(meta.get("watchdog_timeout").map(crate::jsonutil::py_str).unwrap_or_default()),
    );
    let mut tiers = Map::new();
    if let Some(tmap) = tmap {
        for key in ["cheap", "balanced", "smart"] {
            if let Some(v) = tmap.get(key) {
                tiers.insert(key.into(), v.clone());
            }
        }
    }
    router_cfg.insert("tiers".into(), Value::Object(tiers));
    Some(Pack { sha, full_id, canonical_id, meta_path, router_cfg })
}

fn canonical_dirs(root: &Path, session_name: &str) -> Vec<PathBuf> {
    if !root.is_dir() || session_name.is_empty() {
        return Vec::new();
    }
    let Ok(rd) = std::fs::read_dir(root) else { return Vec::new() };
    let mut out = Vec::new();
    let prefix = format!("{session_name}-");
    for ent in rd.flatten() {
        if !ent.path().is_dir() {
            continue;
        }
        let name = ent.file_name();
        let Some(name) = name.to_str() else { continue };
        if name == session_name || name.starts_with(&prefix) {
            out.push(ent.path());
        }
    }
    out
}

pub fn load_unclosed_ledger_topics(chat_id: Option<&str>) -> BTreeMap<i64, Map<String, Value>> {
    let ledger_file = topic_ledger_path();
    let mut active = BTreeMap::new();
    let Ok(text) = std::fs::read_to_string(&ledger_file) else {
        return active;
    };
    for line in text.lines() {
        if line.trim().is_empty() {
            continue;
        }
        let Ok(Value::Object(rec)) = serde_json::from_str::<Value>(line) else { continue };
        if let Some(chat) = chat_id {
            if rec.get("chat_id").map(crate::jsonutil::py_str).as_deref().unwrap_or("") != chat {
                continue;
            }
        }
        let tid = rec.get("thread_id").and_then(py_int).unwrap_or(0);
        if tid <= 1 {
            continue;
        }
        let ev = rec.get("event").and_then(|v| v.as_str()).unwrap_or("");
        if ev == "created" {
            active.insert(tid, rec);
        } else if ev == "deleted" || ev == "invalid" {
            active.remove(&tid);
        }
    }
    active
}

pub fn cross_check_ledger_sessions(chat_id: Option<&str>) -> Vec<Map<String, Value>> {
    let unclosed = load_unclosed_ledger_topics(chat_id);
    let reg = load_topics_registry(&meta_dir());
    let reg_topics = reg.get("topics").and_then(|v| v.as_object()).cloned().unwrap_or_default();
    let live: HashSetWrap = HashSetWrap(list_active_tmux().into_iter().collect());
    let sroot = meta_dir();
    let mut report = Vec::new();
    for (tid, rec) in unclosed {
        let sess = rec.get("session").map(crate::jsonutil::py_str).unwrap_or_default();
        let mut cid = rec.get("canonical_id").map(crate::jsonutil::py_str).unwrap_or_default();
        let mut cdirs = dirs_for(&sroot, &sess, &cid);
        if cdirs.is_empty() && !sess.is_empty() {
            cdirs = find_canonical_dirs(&sess).into_iter().filter(|d| d.is_dir()).collect();
        }
        cdirs.sort_by(|a, b| file_mtime(a).partial_cmp(&file_mtime(b)).unwrap_or(std::cmp::Ordering::Equal));
        if cid.is_empty() {
            if let Some(dir) = cdirs.last() {
                cid = dir.file_name().and_then(|s| s.to_str()).unwrap_or("").to_string();
            }
        }
        let mpath = rec.get("meta_path").map(crate::jsonutil::py_str).unwrap_or_default();
        let has_meta = cdirs.last().is_some_and(|d| d.join("meta.json").is_file())
            || (!cid.is_empty() && sroot.join(&cid).join("meta.json").is_file())
            || (!mpath.is_empty() && Path::new(&mpath).is_file());
        let in_reg = reg_topics.contains_key(&sess);
        let is_live = live.0.contains(&sess);
        let status = if is_live {
            "BOUND_LIVE"
        } else if has_meta || in_reg {
            "BOUND_EXITED"
        } else {
            "ORPHANED_NO_SESSION"
        };
        let rcfg = rec.get("router_config").and_then(|v| v.as_object()).cloned().unwrap_or_default();
        let mut item = Map::new();
        item.insert("thread_id".into(), Value::from(tid));
        item.insert("session".into(), Value::String(sess));
        item.insert("canonical_id".into(), Value::String(if cid.is_empty() { "-".into() } else { cid }));
        let sha = rec.get("sha").map(crate::jsonutil::py_str).filter(|s| !s.is_empty()).unwrap_or_else(|| "-".into());
        item.insert("sha".into(), Value::String(sha));
        for (key, label) in [("engine", "engine"), ("tier", "tier"), ("model", "model")] {
            let v = rcfg.get(key).map(crate::jsonutil::py_str).filter(|s| !s.is_empty()).unwrap_or_else(|| "-".into());
            item.insert(label.into(), Value::String(v));
        }
        item.insert("router_config".into(), Value::Object(rcfg));
        item.insert("in_registry".into(), Value::Bool(in_reg));
        item.insert("has_canonical_meta".into(), Value::Bool(has_meta));
        item.insert("status".into(), Value::String(status.into()));
        item.insert("created".into(), Value::String(rec.get("ts").map(crate::jsonutil::py_str).unwrap_or_default()));
        report.push(item);
    }
    report
}

struct HashSetWrap(std::collections::HashSet<String>);

fn dirs_for(root: &Path, sess: &str, cid: &str) -> Vec<PathBuf> {
    if !root.is_dir() || (sess.is_empty() && cid.is_empty()) {
        return Vec::new();
    }
    let Ok(rd) = std::fs::read_dir(root) else { return Vec::new() };
    let mut out = Vec::new();
    let prefix = format!("{sess}-");
    for ent in rd.flatten() {
        if !ent.path().is_dir() {
            continue;
        }
        let name = ent.file_name().to_string_lossy().to_string();
        if name == sess || (!sess.is_empty() && name.starts_with(&prefix)) || (!cid.is_empty() && name == cid) {
            out.push(ent.path());
        }
    }
    out
}
