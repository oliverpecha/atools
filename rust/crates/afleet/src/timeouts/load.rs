//! Hot-reload `timers.json` plus `ATOOLS_FLEET_*` env overrides.

use std::collections::HashMap;
use std::fs;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use serde_json::Value;

use crate::atomic_file::atomic_write_text;
use atools_core::config::router_config_path;

use super::error::TimersConfigError;
use super::model::{
    get_val, group_header, set_val, timeout_as_f64, timer_comment, TimeoutVal, DAEMON_KEYS,
    DEFAULT_TIMEOUTS, TRANSPORT_KEYS, UI_KEYS, FleetTimeouts,
};
use super::parse::{flatten_and_validate, parse_env_value, strip_json_comments};

type TimerReporter = Arc<dyn Fn(&Path, &str) + Send + Sync>;

struct TimerCache {
    files: HashMap<String, (i64, u64, HashMap<String, TimeoutVal>)>,
    last_good: HashMap<String, HashMap<String, TimeoutVal>>,
    reported: HashMap<String, (i64, u64)>,
    config_path: Option<PathBuf>,
    reporter: Option<TimerReporter>,
}

fn cache() -> &'static Mutex<TimerCache> {
    static CACHE: std::sync::OnceLock<Mutex<TimerCache>> = std::sync::OnceLock::new();
    CACHE.get_or_init(|| {
        Mutex::new(TimerCache {
            files: HashMap::new(),
            last_good: HashMap::new(),
            reported: HashMap::new(),
            config_path: None,
            reporter: None,
        })
    })
}

fn lock() -> std::sync::MutexGuard<'static, TimerCache> {
    cache().lock().unwrap_or_else(|e| e.into_inner())
}

pub fn set_timers_config_path(path: Option<PathBuf>) {
    lock().config_path = path;
}

pub fn set_timers_error_reporter(reporter: Option<TimerReporter>) {
    lock().reporter = reporter;
}

fn expanduser(raw: &str) -> PathBuf {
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

pub fn timers_config_path() -> PathBuf {
    if let Some(p) = lock().config_path.clone() {
        return p;
    }
    if let Ok(env_p) = std::env::var("ATOOLS_TIMERS_CONFIG") {
        let trimmed = env_p.trim();
        if !trimmed.is_empty() {
            return expanduser(trimmed);
        }
    }
    router_config_path().parent().unwrap_or_else(|| Path::new(".")).join("timers.json")
}

fn mtime_ns(meta: &fs::Metadata) -> i64 {
    meta.mtime().saturating_mul(1_000_000_000).saturating_add(meta.mtime_nsec())
}

fn report_error(path: &Path, sig: (i64, u64), msg: &str) {
    let key = path.display().to_string();
    let mut guard = lock();
    if guard.reported.get(&key) == Some(&sig) {
        return;
    }
    guard.reported.insert(key, sig);
    let reporter = guard.reporter.clone();
    drop(guard);
    if let Some(rep) = reporter {
        rep(path, msg);
    }
}

fn read_timers_file(path: &Path, strict: bool) -> Result<HashMap<String, TimeoutVal>, TimersConfigError> {
    let key = path.display().to_string();
    let meta = match fs::metadata(path) {
        Ok(m) => m,
        Err(_) => {
            let mut guard = lock();
            guard.files.remove(&key);
            guard.reported.remove(&key);
            return Ok(HashMap::new());
        }
    };
    let sig = (mtime_ns(&meta), meta.len());
    {
        let guard = lock();
        if let Some(hit) = guard.files.get(&key) {
            if hit.0 == sig.0 && hit.1 == sig.1 {
                return Ok(hit.2.clone());
            }
        }
    }
    let parsed = (|| {
        let text = fs::read_to_string(path).map_err(|e| {
            TimersConfigError::Contract(format!("{}: {e}", path.display()))
        })?;
        let cleaned = strip_json_comments(&text);
        let loaded: Value = serde_json::from_str(&cleaned).map_err(|err| {
            TimersConfigError::Contract(format!(
                "line {}, col {}: {}",
                err.line(),
                err.column(),
                err
            ))
        })?;
        flatten_and_validate(&loaded, path)
    })();
    match parsed {
        Ok(map) => {
            let mut guard = lock();
            guard.files.insert(key.clone(), (sig.0, sig.1, map.clone()));
            guard.last_good.insert(key, map.clone());
            guard.reported.remove(&path.display().to_string());
            Ok(map)
        }
        Err(err) => {
            if strict {
                return Err(TimersConfigError::Contract(format!(
                    "{}: {}",
                    path.display(),
                    err.message()
                )));
            }
            report_error(path, sig, err.message());
            let guard = lock();
            Ok(guard.last_good.get(&key).cloned().unwrap_or_default())
        }
    }
}

pub fn format_commented_timers_json(t: Option<&FleetTimeouts>) -> String {
    let src = t.copied().unwrap_or(DEFAULT_TIMEOUTS);
    let mut lines = vec![
        "// arouter-fleet timers & timeouts (~/.atools/timers.json)".to_string(),
        "//".to_string(),
        "// HOW TO APPLY CHANGES:".to_string(),
        "//   1. Edit values below and save (in nano: Ctrl+O, Enter, Ctrl+X).".to_string(),
        "//   2. Live reload: 'ui' and 'daemon' timers apply automatically on the next".to_string(),
        "//      button click or daemon tick (~2s) — NO service restart needed.".to_string(),
        "//   3. Validate syntax after editing:".to_string(),
        "//        PYTHONPATH=/root/atools/src python3 -c \"from fleet.timeouts import validate_timers_file; print(validate_timers_file())\"".to_string(),
        "//   4. Force immediate reload (or apply env overrides):".to_string(),
        "//        systemctl --user restart arouter-fleet.service".to_string(),
        "//   5. Optional env override: ATOOLS_FLEET_<KEY_UPPER> (e.g. ATOOLS_FLEET_KILL_AUTOCLOSE_S=12).".to_string(),
        "{".to_string(),
    ];
    let groups = [("ui", UI_KEYS), ("daemon", DAEMON_KEYS), ("transport", TRANSPORT_KEYS)];
    for (g_idx, (group, keys)) in groups.iter().enumerate() {
        lines.push(format!("  // === {group}: {} ===", group_header(group)));
        lines.push(format!("  \"{group}\": {{"));
        for (k_idx, k) in keys.iter().enumerate() {
            let val = get_val(&src, k).map(TimeoutVal::json_literal).unwrap_or_else(|| "null".into());
            let comma = if k_idx + 1 < keys.len() { "," } else { "" };
            let comment = timer_comment(k);
            if !comment.is_empty() {
                lines.push(format!("    // {comment}"));
            }
            lines.push(format!("    \"{k}\": {val}{comma}"));
        }
        let g_comma = if g_idx + 1 < groups.len() { "," } else { "" };
        lines.push(format!("  }}{g_comma}"));
        if g_idx + 1 < groups.len() {
            lines.push(String::new());
        }
    }
    lines.push("}".to_string());
    lines.join("\n") + "\n"
}

pub fn write_default_timers_file(path: Option<&Path>, overwrite: bool) -> Result<PathBuf, TimersConfigError> {
    let target = path.map(Path::to_path_buf).unwrap_or_else(timers_config_path);
    let mut effective = DEFAULT_TIMEOUTS;
    if !overwrite && target.exists() {
        let existing = read_timers_file(&target, true)?;
        for (k, v) in existing {
            set_val(&mut effective, &k, v);
        }
    }
    let content = format_commented_timers_json(Some(&effective));
    atomic_write_text(&target, &content).map_err(|e| {
        TimersConfigError::Contract(format!("failed to write {}: {e}", target.display()))
    })?;
    lock().files.remove(&target.display().to_string());
    Ok(target)
}

pub fn validate_timers_file(path: Option<&Path>) -> Result<FleetTimeouts, TimersConfigError> {
    let target = path.map(Path::to_path_buf).unwrap_or_else(timers_config_path);
    let parsed = read_timers_file(&target, true)?;
    let mut t = DEFAULT_TIMEOUTS;
    for (k, v) in parsed {
        set_val(&mut t, &k, v);
    }
    Ok(t)
}

fn topic_ttl_from_cfg(cfg: &Value) -> Option<f64> {
    let obj = cfg.as_object()?;
    let notify = obj.get("notify").and_then(|v| v.as_object());
    let mut tg = notify.and_then(|n| n.get("telegram")).and_then(|v| v.as_object());
    if tg.is_none() {
        tg = obj.get("telegram").and_then(|v| v.as_object());
    }
    let tg = tg?;
    let raw = tg.get("topic_ttl_hours")?;
    if raw.is_null() {
        return None;
    }
    crate::jsonutil::py_float(raw)
}

pub fn load_fleet_timeouts(cfg: Option<&Value>, strict: bool) -> Result<FleetTimeouts, TimersConfigError> {
    let path = timers_config_path();
    let mut overrides = read_timers_file(&path, strict)?;
    if let Some(cfg) = cfg {
        if !overrides.contains_key("topic_ttl_hours") {
            if let Some(hours) = topic_ttl_from_cfg(cfg) {
                overrides.insert("topic_ttl_hours".to_string(), TimeoutVal::Float(hours));
            }
        }
    }
    let mut t = DEFAULT_TIMEOUTS;
    for (name, val) in &overrides {
        set_val(&mut t, name, *val);
    }
    for name in field_names() {
        let env_key = format!("ATOOLS_FLEET_{}", name.to_uppercase());
        let mut env_raw = std::env::var(&env_key).ok();
        if env_raw.is_none() && *name == "topic_ttl_hours" {
            env_raw = std::env::var("ATOOLS_TOPIC_TTL_HOURS").ok();
        }
        if let Some(raw) = env_raw {
            if raw.trim().is_empty() {
                continue;
            }
            match parse_env_value(name, &raw) {
                Ok(val) => {
                    set_val(&mut t, name, val);
                }
                Err(err) => {
                    if strict {
                        return Err(err);
                    }
                }
            }
        }
    }
    Ok(t)
}

fn field_names() -> &'static [&'static str] {
    &[
        "kill_autoclose_s",
        "session_panel_ttl_s",
        "session_panel_safety_s",
        "fleet_options_ttl_s",
        "readme_card_ttl_s",
        "empty_sweep_ttl_s",
        "spawn_error_ttl_s",
        "pending_launch_ttl_s",
        "reaction_delay_s",
        "topic_ttl_hours",
        "daemon_loop_sleep_s",
        "daemon_poll_timeout_s",
        "daemon_autoclose_poll_timeout_s",
        "daemon_reconcile_interval_s",
        "daemon_watch_interval_during_autoclose_s",
        "http_default_timeout_s",
        "http_fast_timeout_s",
        "http_typing_timeout_s",
        "http_topic_create_timeout_s",
        "http_attachment_upload_timeout_s",
        "http_file_lookup_timeout_s",
        "spawn_cmd_timeout_s",
        "slash_cmd_timeout_s",
        "tmux_cmd_timeout_s",
        "debrief_cmd_timeout_s",
    ]
}

pub fn get_timeout(name: &str, cfg: Option<&Value>, strict: bool) -> Result<f64, TimersConfigError> {
    let t = load_fleet_timeouts(cfg, strict)?;
    timeout_as_f64(&t, name).ok_or_else(|| {
        TimersConfigError::Ambiguous(format!("Unknown fleet timeout: '{name}'"))
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn commented_defaults_and_validate() {
        let text = format_commented_timers_json(None);
        assert!(text.contains("\"kill_autoclose_s\": 10.0,"));
        assert!(text.contains("\"daemon_poll_timeout_s\": 2,"));
        let dir = tempfile::tempdir().expect("temp");
        let path = dir.path().join("timers.json");
        std::fs::write(
            &path,
            "{\n  // c\n  \"ui\": { \"kill_autoclose_s\": 12 }\n}\n",
        )
        .unwrap();
        let t = validate_timers_file(Some(&path)).expect("valid");
        assert_eq!(t.kill_autoclose_s, 12.0);
        assert_eq!(t.daemon_poll_timeout_s, 2);
    }
}
