//! Notify config, Telegram credentials, and transmit gate used by the transport.

use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use regex::Regex;
use serde_json::{Map, Value};

use super::timefmt::utc_stamp_now;
use crate::jsonutil::{py_falsy, py_str};
use crate::state::session_meta_dir;
use atools_core::config::router_config_path;
use atools_core::labels::label_depth_level;

fn level_display_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)(?:-L\d+|L\d+)$").expect("level display regex"))
}

pub fn expanduser(raw: &str) -> PathBuf {
    if let Some(rest) = raw.strip_prefix("~/") {
        if let Some(home) = std::env::var_os("HOME") {
            return PathBuf::from(home).join(rest);
        }
    }
    if raw == "~" {
        if let Some(home) = std::env::var_os("HOME") {
            return PathBuf::from(home);
        }
    }
    PathBuf::from(raw)
}

pub fn telegram_creds(cfg: &Value) -> (String, String) {
    let Some(tg) = cfg.get("telegram").and_then(|v| v.as_object()) else {
        return (String::new(), String::new());
    };
    let token_val = tg
        .get("bot_token")
        .filter(|v| !py_falsy(v))
        .or_else(|| tg.get("token").filter(|v| !py_falsy(v)));
    let token = token_val.map(|v| py_str(v).trim().to_string()).unwrap_or_default();
    let chat = match tg.get("chat_id") {
        None | Some(Value::Null) => String::new(),
        Some(v) => py_str(v).trim().to_string(),
    };
    (token, chat)
}

pub fn configured_chat_id() -> Option<String> {
    let cfg = load_notify_cfg();
    let tg = cfg.get("telegram")?.as_object()?;
    let cid = tg.get("chat_id")?;
    if cid.is_null() {
        return None;
    }
    if let Some(s) = cid.as_str() {
        if s.is_empty() {
            return None;
        }
        return Some(s.trim().to_string());
    }
    let rendered = py_str(cid);
    if rendered.is_empty() {
        None
    } else {
        Some(rendered)
    }
}

pub fn tg_token() -> String {
    telegram_creds(&load_notify_cfg()).0
}

pub fn load_notify_cfg() -> Value {
    let mut cfg = Map::new();
    if let Ok(text) = std::fs::read_to_string(router_config_path()) {
        if let Ok(Value::Object(data)) = serde_json::from_str::<Value>(&text) {
            if let Some(Value::Object(nested)) = data.get("notify") {
                for (k, v) in nested {
                    cfg.insert(k.clone(), v.clone());
                }
            }
            if let Some(url) = data.get("notify_url") {
                let current = cfg.get("url").and_then(|v| v.as_str()).unwrap_or("").trim();
                if current.is_empty() {
                    cfg.insert("url".into(), url.clone());
                }
            }
        }
    }
    if let Ok(env_url) = std::env::var("ATOOLS_NOTIFY_URL") {
        let env_url = env_url.trim();
        if !env_url.is_empty() {
            cfg.insert("url".into(), Value::String(env_url.to_string()));
        }
    }
    if let Ok(env_token) = std::env::var("ATOOLS_NOTIFY_TOKEN") {
        let env_token = env_token.trim();
        if !env_token.is_empty() {
            cfg.insert("token".into(), Value::String(env_token.to_string()));
        }
    }
    if let Ok(env_bark) = std::env::var("ATOOLS_BARK_URL") {
        let env_bark = env_bark.trim();
        if !env_bark.is_empty() {
            match cfg.get("bark") {
                Some(Value::Object(existing)) => {
                    let mut bark = existing.clone();
                    bark.insert("url".into(), Value::String(env_bark.to_string()));
                    cfg.insert("bark".into(), Value::Object(bark));
                }
                _ => {
                    cfg.insert("bark".into(), Value::String(env_bark.to_string()));
                }
            }
        }
    }
    let env_tg_token = std::env::var("ATOOLS_TG_BOT_TOKEN").unwrap_or_default();
    let env_tg_chat = std::env::var("ATOOLS_TG_CHAT_ID").unwrap_or_default();
    let env_tg_token = env_tg_token.trim();
    let env_tg_chat = env_tg_chat.trim();
    if !env_tg_token.is_empty() || !env_tg_chat.is_empty() {
        let mut tg = cfg
            .get("telegram")
            .and_then(|v| v.as_object())
            .cloned()
            .unwrap_or_default();
        if !env_tg_token.is_empty() {
            tg.insert("bot_token".into(), Value::String(env_tg_token.to_string()));
        }
        if !env_tg_chat.is_empty() {
            tg.insert("chat_id".into(), Value::String(env_tg_chat.to_string()));
        }
        cfg.insert("telegram".into(), Value::Object(tg));
    }
    Value::Object(cfg)
}

pub fn resolve_cfg(cfg: Option<&Value>) -> Value {
    match cfg {
        Some(v) => v.clone(),
        None => load_notify_cfg(),
    }
}

pub fn configured(cfg: &Value) -> bool {
    if std::env::var("ATOOLS_NOTIFY_DISABLE").ok().as_deref() == Some("1") {
        return false;
    }
    if cfg.get("url").and_then(|v| v.as_str()).unwrap_or("").trim().is_empty()
        && crate::notifiers::bark_url(cfg.get("bark").unwrap_or(&Value::Null)).is_empty()
    {
        let (token, chat) = telegram_creds(cfg);
        return !token.is_empty() && !chat.is_empty();
    }
    true
}

pub fn display_session_label(session_name: &str) -> String {
    let raw = session_name.trim();
    if raw.is_empty() {
        return String::new();
    }
    let stripped = level_display_re().replace(raw, "");
    let stripped = stripped.trim_end_matches(['-', '_']);
    if stripped.is_empty() {
        raw.to_string()
    } else {
        stripped.to_string()
    }
}

pub fn telegram_transmit_allowed(session_name: &str) -> bool {
    let sname = session_name.trim();
    if sname.starts_with("test-proof-") {
        return false;
    }
    if let Some(rec) = super::topic_store::get_topic_record(sname, &session_meta_dir()) {
        if rec.get("manual_attach").is_some_and(|v| !py_falsy(v)) {
            return true;
        }
    }
    if label_depth_level(sname).is_some_and(|level| level > 1) {
        return false;
    }
    if let Some(Value::Object(meta)) = crate::hooks::load_session_metadata(sname) {
        if meta.get("notify_disabled").is_some_and(|v| !py_falsy(v)) {
            return false;
        }
        let policy = meta.get("notify_policy").map(py_str).unwrap_or_default().trim().to_ascii_lowercase();
        if matches!(policy.as_str(), "silent" | "rollup" | "escalate_only") {
            return false;
        }
        let class = meta
            .get("execution_class")
            .map(py_str)
            .unwrap_or_default()
            .trim()
            .to_ascii_uppercase();
        if class == "L2" {
            return false;
        }
        if !meta
            .get("parent_id")
            .map(py_str)
            .unwrap_or_default()
            .trim()
            .is_empty()
        {
            return false;
        }
        let cwd = meta.get("cwd").map(py_str).unwrap_or_default();
        if cwd.contains("/pytest-of-") {
            return false;
        }
    }
    true
}

fn log_path() -> PathBuf {
    let env = std::env::var("ATOOLS_LOG_DIR").unwrap_or_default();
    let env = env.trim();
    if !env.is_empty() {
        PathBuf::from(env).join("arouter-fleet.log")
    } else if let Some(home) = std::env::var_os("HOME") {
        PathBuf::from(home).join(".atools/logs/arouter-fleet.log")
    } else {
        PathBuf::from(".atools/logs/arouter-fleet.log")
    }
}

pub fn fleet_log(msg: &str) {
    if super::http::default_is_pytest() && std::env::var("ATOOLS_LOG_DIR").unwrap_or_default().trim().is_empty() {
        return;
    }
    append_log_line(msg);
}

pub fn notify_fail(msg: &str) {
    append_log_line(msg);
}

fn append_log_line(msg: &str) {
    let path = log_path();
    let line = format!("{} {msg}\n", utc_stamp_now());
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    if let Ok(mut fp) = std::fs::OpenOptions::new().create(true).append(true).open(&path) {
        let _ = std::io::Write::write_all(&mut fp, line.as_bytes());
    }
}

pub fn sessions_root() -> PathBuf {
    let raw = std::env::var("ATOOLS_SESSIONS_ROOT").unwrap_or_default();
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        PathBuf::from("/var/log/atools/sessions")
    } else {
        expanduser(trimmed)
    }
}

pub fn file_mtime(path: &Path) -> f64 {
    crate::state::file_mtime(path)
}
