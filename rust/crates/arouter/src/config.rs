//! Tier maps, mode presets, and `~/.atools/arouter/config.json`.

use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::io;
use std::path::PathBuf;

use serde_json::{json, Map, Value};

use crate::io_util::{writeln_stderr, writeln_stdout};

pub const DEFAULT_ENGINE: &str = "grok";

#[derive(Debug)]
pub enum ConfigError {
    Contract(String),
    Io(String),
}

impl std::fmt::Display for ConfigError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Contract(m) | Self::Io(m) => write!(f, "{m}"),
        }
    }
}

pub fn config_path() -> PathBuf {
    for key in ["ATOOLS_CONFIG", "ATOOLS_ROUTER_CONFIG"] {
        if let Some(p) = env::var_os(key) {
            if !p.is_empty() {
                return PathBuf::from(p);
            }
        }
    }
    let mut home = env::var_os("HOME").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("."));
    home.push(".atools");
    home.push("arouter");
    home.push("config.json");
    home
}

pub fn default_engines() -> Value {
    json!({
        "grok": {
            "smart": "grok-4.7-xhigh-fast",
            "balanced": "grok-4.7",
            "cheap": "default"
        },
        "cursor": {
            "smart": "grok-4.7-xhigh-fast",
            "balanced": "grok-4.7",
            "cheap": "default"
        },
        "goose": {
            "smart": "gemini-3.8-flash",
            "balanced": "gemini-3.8-flash",
            "cheap": "gemini-3.8-flash"
        }
    })
}

pub fn canonical_engine_name(engine: &str) -> String {
    let low = engine.trim().to_ascii_lowercase();
    if low == "cursor" || low == "cursor-agent" || low == "grok-cli" {
        "grok".into()
    } else if low.is_empty() {
        DEFAULT_ENGINE.into()
    } else {
        low
    }
}

pub fn tier_map() -> BTreeMap<&'static str, &'static str> {
    BTreeMap::from([
        ("cheap", "cheap"),
        ("acheap", "cheap"),
        ("balanced", "balanced"),
        ("abalanced", "balanced"),
        ("smart", "smart"),
        ("asmart", "smart"),
        ("auto", "auto"),
        ("aauto", "auto"),
    ])
}

pub fn normalize_tier(raw: &str) -> Option<&'static str> {
    tier_map().get(raw.trim().to_ascii_lowercase().as_str()).copied()
}

pub fn default_modes() -> Value {
    json!({
        "zero": {"label": "🆓 zero mode", "tier": "cheap", "engine": "goose", "model": "nvidia:mistralai/mistral-large-4-1t-a52b", "description": "Free NVIDIA Mistral on Goose"},
        "pennies": {"label": "🪙 pennies mode", "tier": "cheap", "engine": "grok", "model": "default", "description": "Grok CLI default low-cost routing"},
        "drink": {"label": "🥤 drink mode", "tier": "balanced", "engine": "grok", "model": "grok-4.7", "description": "Grok 4.7 balanced coding"},
        "lunch": {"label": "🌮 lunch mode", "tier": "smart", "engine": "goose", "model": "gemini-3.8-flash", "description": "Goose Gemini Neon smart reasoning"},
        "expert": {"label": "🎓 expert mode", "tier": "manual", "engine": "", "model": "", "description": "Manual engine & tier selection"}
    })
}

fn fallback_config() -> Value {
    json!({"engines": default_engines(), "default_engine": DEFAULT_ENGINE})
}

fn legacy_config_path() -> PathBuf {
    let mut home = env::var_os("HOME").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("."));
    home.push(".atools");
    home.push("arouter-config.json");
    home
}

pub fn load_config() -> Value {
    let mut path = config_path();
    let explicit = env::var_os("ATOOLS_CONFIG").is_some_and(|v| !v.is_empty())
        || env::var_os("ATOOLS_ROUTER_CONFIG").is_some_and(|v| !v.is_empty());
    if !explicit && !path.is_file() {
        let legacy = legacy_config_path();
        if legacy.is_file() {
            path = legacy;
        }
    }
    if !path.is_file() {
        return fallback_config();
    }
    let Ok(text) = fs::read_to_string(&path) else {
        return fallback_config();
    };
    let Ok(mut data) = serde_json::from_str::<Value>(&text) else {
        return fallback_config();
    };
    let Some(obj) = data.as_object_mut() else {
        return fallback_config();
    };
    if !obj.contains_key("engines") {
        let defaults = default_engines();
        let grok_def = &defaults["grok"];
        let grok = json!({
            "smart": normalize_cfg_model(obj.get("smart").unwrap_or(&grok_def["smart"])),
            "balanced": normalize_cfg_model(obj.get("balanced").unwrap_or(&grok_def["balanced"])),
            "cheap": normalize_cfg_model(obj.get("cheap").unwrap_or(&grok_def["cheap"])),
        });
        let cursor = grok.clone();
        obj.insert(
            "engines".into(),
            json!({"grok": grok, "cursor": cursor, "goose": defaults["goose"].clone()}),
        );
        obj.entry("default_engine".to_string())
            .or_insert_with(|| Value::String(DEFAULT_ENGINE.into()));
    } else if let Some(engs) = obj.get_mut("engines").and_then(|v| v.as_object_mut()) {
        if !engs.contains_key("grok") {
            let defaults = default_engines();
            let base = engs.get("cursor").cloned().unwrap_or_else(|| defaults["grok"].clone());
            let grok = json!({
                "smart": normalize_cfg_model(base.get("smart").unwrap_or(&defaults["grok"]["smart"])),
                "balanced": normalize_cfg_model(base.get("balanced").unwrap_or(&defaults["grok"]["balanced"])),
                "cheap": normalize_cfg_model(base.get("cheap").unwrap_or(&defaults["grok"]["cheap"])),
            });
            engs.insert("grok".into(), grok);
        }
    }
    if let Some(eng) = obj.get("default_engine").and_then(|v| v.as_str()) {
        let canon = canonical_engine_name(eng);
        if canon == "grok" && eng != "grok" {
            obj.insert("default_engine".into(), Value::String("grok".into()));
        }
    }
    migrate_mode_engines(obj);
    data
}

fn normalize_cfg_model(value: &Value) -> Value {
    let raw = match value {
        Value::String(s) => s.clone(),
        other => other.to_string(),
    };
    Value::String(crate::grok_cli::normalize_grok_model(&raw))
}

fn migrate_mode_engines(obj: &mut Map<String, Value>) {
    let Some(modes) = obj.get_mut("modes").and_then(|v| v.as_object_mut()) else {
        return;
    };
    for mode in modes.values_mut() {
        let Some(rec) = mode.as_object_mut() else { continue };
        let eng = rec.get("engine").and_then(|v| v.as_str()).unwrap_or("");
        if eng.eq_ignore_ascii_case("cursor") || eng.eq_ignore_ascii_case("cursor-agent") {
            rec.insert("engine".into(), Value::String("grok".into()));
            if let Some(model) = rec.get("model").and_then(|v| v.as_str()) {
                rec.insert("model".into(), Value::String(crate::grok_cli::normalize_grok_model(model)));
            }
        }
    }
}

pub fn load_modes_config() -> Map<String, Value> {
    let cfg = load_config();
    let mut merged = default_modes()
        .as_object()
        .cloned()
        .unwrap_or_default();
    if let Some(raw) = cfg.get("modes").and_then(|v| v.as_object()) {
        for (k, v) in raw {
            if let Some(over) = v.as_object() {
                let mut base = merged
                    .get(k)
                    .and_then(|b| b.as_object())
                    .cloned()
                    .unwrap_or_default();
                for (sk, sv) in over {
                    if let Some(s) = sv.as_str() {
                        base.insert(sk.clone(), Value::String(s.to_string()));
                    } else if !sv.is_null() {
                        base.insert(sk.clone(), Value::String(sv.to_string()));
                    }
                }
                merged.insert(k.clone(), Value::Object(base));
            }
        }
    }
    merged
}

pub fn load_tier_config(engine: Option<&str>) -> BTreeMap<String, String> {
    let cfg = load_config();
    let eng = canonical_engine_name(&engine
        .map(|s| s.to_string())
        .unwrap_or_else(|| cfg.get("default_engine").and_then(|v| v.as_str()).unwrap_or(DEFAULT_ENGINE).to_string()));
    let engines = cfg.get("engines").cloned().unwrap_or_else(default_engines);
    let defaults = default_engines();
    let chosen = engines
        .get(&eng)
        .cloned()
        .or_else(|| defaults.get(&eng).cloned())
        .unwrap_or_else(|| defaults["grok"].clone());
    let mut out = BTreeMap::new();
    if let Some(obj) = chosen.as_object() {
        for (k, v) in obj {
            out.insert(k.clone(), json_string(v));
        }
    }
    out
}

pub(crate) fn json_string(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        other => other.to_string(),
    }
}

pub fn save_config(cfg: &Value) -> Result<(), ConfigError> {
    let path = config_path();
    let text = serde_json::to_string_pretty(cfg).map_err(|e| ConfigError::Contract(e.to_string()))?;
    crate::process::store::atomic_write_text(&path, &format!("{text}\n"), 0o600).map_err(|e| ConfigError::Io(e.to_string()))
}

pub fn save_tier_config(tier_cfg: &BTreeMap<String, String>, engine: Option<&str>) -> Result<(), ConfigError> {
    let mut cfg = load_config();
    let obj = cfg.as_object_mut().ok_or_else(|| ConfigError::Contract("config is not an object".into()))?;
    let eng = canonical_engine_name(&engine
        .map(|s| s.to_string())
        .unwrap_or_else(|| obj.get("default_engine").and_then(|v| v.as_str()).unwrap_or(DEFAULT_ENGINE).to_string()));
    let engines = obj.entry("engines".to_string()).or_insert_with(|| json!({}));
    let eng_obj = engines.as_object_mut().ok_or_else(|| ConfigError::Contract("engines is not an object".into()))?;
    let mut map = Map::new();
    for (k, v) in tier_cfg {
        map.insert(k.clone(), Value::String(v.clone()));
    }
    eng_obj.insert(eng, Value::Object(map));
    save_config(&cfg)
}

pub fn supports_auto_tier(engine: &str) -> bool {
    let engine = canonical_engine_name(engine);
    let defaults = default_engines();
    engine == "grok"
        || defaults
            .get(&engine)
            .and_then(|v| v.as_object())
            .is_some_and(|o| o.contains_key("auto"))
}

pub fn resolve_tier_model(tier: &str, engine: &str) -> Result<String, ConfigError> {
    let cfg = load_config();
    let engine = canonical_engine_name(engine);
    let engines = cfg.get("engines").cloned().unwrap_or_else(default_engines);
    let defaults = default_engines();
    let eng_cfg = engines.get(&engine).cloned().unwrap_or_else(|| defaults.get(&engine).cloned().unwrap_or_else(|| json!({})));
    let has_auto = eng_cfg.get("auto").is_some();
    if tier == "auto" && !supports_auto_tier(&engine) && !has_auto {
        return Err(ConfigError::Contract(format!(
            "Engine '{engine}' does not support tier 'auto'. Choose cheap, balanced, or smart."
        )));
    }
    if let Some(v) = eng_cfg.get(tier) {
        return Ok(json_string(v));
    }
    if let Some(v) = defaults.get(engine).and_then(|e| e.get(tier)) {
        return Ok(json_string(v));
    }
    Ok(tier.to_string())
}

// STIGMERGY [doc-coupling: arouter-runtime-defaults]:
// Default keys/values here are coupled to bin/arouter and docs/guide/arouter_guide.md.
pub fn resolve_runtime_defaults() -> Value {
    let cfg = load_config();
    let turns = cfg
        .get("default_turns")
        .and_then(|v| v.as_i64().or_else(|| v.as_str().and_then(|s| s.parse().ok())))
        .unwrap_or(50);
    json!({
        "default_engine": cfg.get("default_engine").and_then(|v| v.as_str()).unwrap_or(DEFAULT_ENGINE),
        "default_tier": cfg.get("default_tier").and_then(|v| v.as_str()).unwrap_or("auto"),
        "default_turns": turns,
        "default_timeout": cfg.get("default_timeout").and_then(|v| v.as_str()).unwrap_or("30m"),
    })
}

pub use crate::config_interactive::configure_interactive_from;


pub fn config_main(args: &[String]) -> i32 {
    if args.first().map(|s| s.as_str()) == Some("resolve") {
        let t = args.get(1).map(|s| s.as_str()).unwrap_or("cheap");
        let e = args.get(2).map(|s| s.as_str()).unwrap_or("grok");
        match resolve_tier_model(t, e) {
            Ok(model) => writeln_stdout(&model),
            Err(err) => {
                let _ = writeln_stderr(&err.to_string());
                2
            }
        }
    } else if args.first().map(|s| s.as_str()) == Some("defaults") {
        let d = resolve_runtime_defaults();
        writeln_stdout(&format!(
            "{}|{}|{}|{}",
            d["default_engine"].as_str().unwrap_or(""),
            d["default_tier"].as_str().unwrap_or(""),
            d["default_turns"].as_i64().unwrap_or(0),
            d["default_timeout"].as_str().unwrap_or("")
        ))
    } else if args.first().map(|s| s.as_str()) == Some("set-default") {
        crate::config_defaults::dispatch_set_default(&args[1..])
    } else if args.first().map(|s| s.as_str()) == Some("config") {
        let eng = args.get(1).filter(|s| !s.is_empty()).map(|s| s.as_str());
        let stdin = io::stdin();
        let mut lock = stdin.lock();
        configure_interactive_from(eng, &mut lock)
    } else {
        0
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_lock::env_guard;
    use std::io::Cursor;

    #[test]
    fn missing_file_uses_defaults() {
        let _g = env_guard();
        let dir = std::env::temp_dir().join(format!("arouter-cfg-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        env::set_var("ATOOLS_CONFIG", dir.join("nope.json"));
        let cfg = load_config();
        assert_eq!(cfg["default_engine"], "grok");
        assert_eq!(cfg["engines"]["grok"]["cheap"], "default");
        assert_eq!(cfg["engines"]["goose"]["cheap"], "gemini-3.8-flash");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn flat_schema_migrates_and_resolves() {
        let _g = env_guard();
        let dir = std::env::temp_dir().join(format!("arouter-cfg2-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("config.json");
        fs::write(&path, r#"{"smart":"s-model","cheap":"c-model"}"#).unwrap();
        env::set_var("ATOOLS_CONFIG", &path);
        let cfg = load_config();
        assert_eq!(cfg["engines"]["grok"]["smart"], "s-model");
        assert_eq!(cfg["engines"]["grok"]["balanced"], "grok-4.7");
        assert_eq!(cfg["default_engine"], "grok");
        assert_eq!(resolve_tier_model("cheap", "cursor").unwrap(), "c-model");
        assert!(resolve_tier_model("auto", "goose").is_err());
        assert!(supports_auto_tier("cursor"));
        assert!(!supports_auto_tier("goose"));
        let modes = load_modes_config();
        assert!(modes.contains_key("lunch"));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn interactive_none_saves_defaults() {
        let _g = env_guard();
        let dir = std::env::temp_dir().join(format!("arouter-cfg3-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("config.json");
        env::set_var("ATOOLS_CONFIG", &path);
        let mut input = Cursor::new(b"\n\n\n\nnone\n");
        let code = configure_interactive_from(None, &mut input);
        assert_eq!(code, 0);
        let saved: Value = serde_json::from_str(&fs::read_to_string(&path).unwrap()).unwrap();
        assert_eq!(saved["default_engine"], "grok");
        let _ = fs::remove_dir_all(&dir);
    }
}
