//! Non-interactive runtime defaults (`arouter --set-default`).

use serde_json::{json, Value};

use crate::config::{load_config, normalize_tier, save_config, supports_auto_tier};
use crate::io_util::{writeln_stderr, writeln_stdout};

const RUNTIME_KEYS: &[(&str, &str)] = &[
    ("default_engine", "default_engine"),
    ("engine", "default_engine"),
    ("default_tier", "default_tier"),
    ("tier", "default_tier"),
    ("default_turns", "default_turns"),
    ("turns", "default_turns"),
    ("default_timeout", "default_timeout"),
    ("timeout", "default_timeout"),
];

const ENGINE_ALIASES: &[(&str, &str)] = &[
    ("cursor", "grok"),
    ("cursor-agent", "grok"),
    ("grok-cli", "grok"),
];

const VALID_ENGINES: &[&str] = &["goose", "grok", "codex", "claude", "agy", "aider", "vibe"];

fn canonical_runtime_key(key: &str) -> Result<&'static str, String> {
    let low = key.trim().to_ascii_lowercase();
    RUNTIME_KEYS
        .iter()
        .find(|(alias, _)| *alias == low)
        .map(|(_, canon)| *canon)
        .ok_or_else(|| {
            format!(
                "Unknown runtime default key '{key}'. Expected default_engine, default_tier, default_turns, or default_timeout."
            )
        })
}

fn normalize_engine(value: &str) -> Result<String, String> {
    let mut eng = value.trim().to_ascii_lowercase();
    if eng.is_empty() {
        return Err(
            "default_engine must be a non-empty adapter (goose, grok, codex, claude, agy, aider, vibe)."
                .into(),
        );
    }
    if let Some((_, mapped)) = ENGINE_ALIASES.iter().find(|(alias, _)| *alias == eng) {
        eng = (*mapped).to_string();
    }
    if !VALID_ENGINES.contains(&eng.as_str()) {
        return Err(format!(
            "Invalid engine '{value}'. Choose goose, grok, codex, claude, agy, aider, or vibe."
        ));
    }
    Ok(eng)
}

fn normalize_tier_value(value: &str, cfg: &Value) -> Result<String, String> {
    let Some(mapped) = normalize_tier(value) else {
        return Err(format!("Invalid tier '{value}'. Choose cheap, balanced, smart, or auto."));
    };
    let mut curr = cfg
        .get("default_engine")
        .and_then(|v| v.as_str())
        .unwrap_or("goose")
        .trim()
        .to_ascii_lowercase();
    if let Some((_, mapped_eng)) = ENGINE_ALIASES.iter().find(|(alias, _)| *alias == curr) {
        curr = (*mapped_eng).to_string();
    }
    if mapped == "auto" && !supports_auto_tier(&curr) {
        return Err(format!(
            "Engine '{curr}' does not support tier 'auto'. Choose cheap, balanced, or smart."
        ));
    }
    Ok(mapped.to_string())
}

fn normalize_turns(value: &str) -> Result<i64, String> {
    let text = value.trim();
    if !text.chars().all(|c| c.is_ascii_digit()) || text.is_empty() {
        return Err("default_turns must be an integer >= 0 (0 means unlimited).".into());
    }
    text.parse::<i64>()
        .map_err(|_| "default_turns must be an integer >= 0 (0 means unlimited).".to_string())
}

fn timeout_shape_ok(normalized: &str) -> bool {
    if normalized == "off" {
        return true;
    }
    let mut chars = normalized.chars().peekable();
    let mut saw_digit = false;
    let mut saw_dot = false;
    while let Some(ch) = chars.peek().copied() {
        if ch.is_ascii_digit() {
            saw_digit = true;
            chars.next();
            continue;
        }
        if ch == '.' && !saw_dot && saw_digit {
            saw_dot = true;
            chars.next();
            continue;
        }
        break;
    }
    let unit: String = chars.collect();
    saw_digit && matches!(unit.as_str(), "s" | "m" | "h" | "d")
}

fn normalize_timeout(value: &str) -> Result<String, String> {
    let raw = value.trim();
    if raw.is_empty() {
        return Err("default_timeout must be a non-empty duration (30m, 1h, 0, or off).".into());
    }
    let normalized = atools_core::duration::parse_duration(raw).map_err(|_| {
        "default_timeout must be a non-empty duration (30m, 1h, 0, or off).".to_string()
    })?;
    if !timeout_shape_ok(&normalized) {
        return Err(format!(
            "Invalid timeout '{value}'. Use off, 0, or a duration like 30m, 1h, or 45s."
        ));
    }
    Ok(normalized)
}

fn render_value(value: &Value) -> String {
    match value {
        Value::String(text) => text.clone(),
        Value::Number(num) => num.to_string(),
        Value::Bool(flag) => flag.to_string(),
        other => other.to_string(),
    }
}

/// Set one runtime default and persist it.
pub fn set_runtime_default(key: &str, value: &str) -> Result<Value, String> {
    let canon = canonical_runtime_key(key)?;
    let mut cfg = load_config();
    let stored = match canon {
        "default_engine" => Value::String(normalize_engine(value)?),
        "default_tier" => Value::String(normalize_tier_value(value, &cfg)?),
        "default_turns" => json!(normalize_turns(value)?),
        _ => Value::String(normalize_timeout(value)?),
    };
    let Some(obj) = cfg.as_object_mut() else {
        return Err("config is not an object".into());
    };
    obj.insert(canon.to_string(), stored);
    save_config(&cfg).map_err(|err| err.to_string())?;
    Ok(cfg)
}

fn split_set_default_args(args: &[String]) -> Result<(String, String), String> {
    if args.len() == 1 {
        if let Some((key, value)) = args[0].split_once('=') {
            return Ok((key.to_string(), value.to_string()));
        }
    }
    if args.len() >= 2 {
        return Ok((args[0].clone(), args[1].clone()));
    }
    Err("Usage: arouter --set-default <key> <value>  |  arouter --set-default <key>=<value>".into())
}

/// Handle `--set-default` argv. Returns 0 on success and 2 on usage or validation errors.
pub fn dispatch_set_default(args: &[String]) -> i32 {
    match split_set_default_args(args).and_then(|(key, value)| {
        let updated = set_runtime_default(&key, &value)?;
        let canon = canonical_runtime_key(&key)?;
        let rendered = updated.get(canon).map(render_value).unwrap_or_default();
        Ok((canon, rendered))
    }) {
        Ok((canon, rendered)) => writeln_stdout(&format!("✅ {canon}={rendered}")),
        Err(msg) => {
            let _ = writeln_stderr(&msg);
            2
        }
    }
}

/// Dispatch `--set-default` and `--set-default=<key>=<value>` from the top-level CLI.
pub fn try_dispatch_set_default(raw: &str, tail: &[String]) -> Option<i32> {
    if raw.eq_ignore_ascii_case("--set-default") {
        return Some(dispatch_set_default(tail));
    }
    let low = raw.to_ascii_lowercase();
    let prefix = "--set-default=";
    if let Some(rest) = low.strip_prefix(prefix) {
        let value = &raw[raw.len() - rest.len()..];
        return Some(dispatch_set_default(&[value.to_string()]));
    }
    None
}
