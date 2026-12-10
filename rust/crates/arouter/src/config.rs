//! Tier maps, mode presets, and `~/.atools/arouter/config.json`.

use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::io::{self, BufRead, Write};
use std::path::{Path, PathBuf};

use serde_json::{json, Map, Value};

use crate::io_util::{writeln_stderr, writeln_stdout};

pub const DEFAULT_ENGINE: &str = "goose";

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
    if let Some(p) = env::var_os("ATOOLS_CONFIG") {
        if !p.is_empty() {
            return PathBuf::from(p);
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
        "cursor": {
            "smart": "grok-4.7-xhigh-fast",
            "balanced": "cursor-grok-4.6-medium",
            "cheap": "auto"
        },
        "goose": {
            "smart": "gemini-3.8-flash",
            "balanced": "gemini-3.8-flash",
            "cheap": "gemini-3.8-flash"
        }
    })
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
        "pennies": {"label": "🪙 pennies mode", "tier": "cheap", "engine": "cursor", "model": "auto", "description": "Cursor auto low-cost routing"},
        "drink": {"label": "🥤 drink mode", "tier": "balanced", "engine": "cursor", "model": "cursor-grok-4.6-medium", "description": "Cursor Grok 4.6 balanced coding"},
        "lunch": {"label": "🌮 lunch mode", "tier": "smart", "engine": "goose", "model": "gemini-3.8-flash", "description": "Goose Gemini Neon smart reasoning"},
        "expert": {"label": "🎓 expert mode", "tier": "manual", "engine": "", "model": "", "description": "Manual engine & tier selection"}
    })
}

fn fallback_config() -> Value {
    json!({"engines": default_engines(), "default_engine": DEFAULT_ENGINE})
}

pub fn load_config() -> Value {
    let path = config_path();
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
        let cursor_def = &defaults["cursor"];
        let cursor = json!({
            "smart": obj.get("smart").cloned().unwrap_or_else(|| cursor_def["smart"].clone()),
            "balanced": obj.get("balanced").cloned().unwrap_or_else(|| cursor_def["balanced"].clone()),
            "cheap": obj.get("cheap").cloned().unwrap_or_else(|| cursor_def["cheap"].clone()),
        });
        obj.insert(
            "engines".into(),
            json!({"cursor": cursor, "goose": defaults["goose"].clone()}),
        );
        obj.entry("default_engine".to_string())
            .or_insert_with(|| Value::String(DEFAULT_ENGINE.into()));
    }
    data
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
    let eng = engine
        .map(|s| s.to_string())
        .unwrap_or_else(|| cfg.get("default_engine").and_then(|v| v.as_str()).unwrap_or(DEFAULT_ENGINE).to_string());
    let engines = cfg.get("engines").cloned().unwrap_or_else(default_engines);
    let defaults = default_engines();
    let chosen = engines
        .get(&eng)
        .cloned()
        .or_else(|| defaults.get(&eng).cloned())
        .unwrap_or_else(|| defaults["cursor"].clone());
    let mut out = BTreeMap::new();
    if let Some(obj) = chosen.as_object() {
        for (k, v) in obj {
            out.insert(k.clone(), json_string(v));
        }
    }
    out
}

fn json_string(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        other => other.to_string(),
    }
}

pub fn save_config(cfg: &Value) -> Result<(), ConfigError> {
    let path = config_path();
    let parent = path.parent().unwrap_or_else(|| Path::new("."));
    fs::create_dir_all(parent).map_err(|e| ConfigError::Io(e.to_string()))?;
    let text = serde_json::to_string_pretty(cfg).map_err(|e| ConfigError::Contract(e.to_string()))?;
    let mut file = fs::File::create(&path).map_err(|e| ConfigError::Io(e.to_string()))?;
    file.write_all(text.as_bytes()).map_err(|e| ConfigError::Io(e.to_string()))?;
    file.write_all(b"\n").map_err(|e| ConfigError::Io(e.to_string()))?;
    Ok(())
}

pub fn save_tier_config(tier_cfg: &BTreeMap<String, String>, engine: Option<&str>) -> Result<(), ConfigError> {
    let mut cfg = load_config();
    let obj = cfg.as_object_mut().ok_or_else(|| ConfigError::Contract("config is not an object".into()))?;
    let eng = engine
        .map(|s| s.to_string())
        .unwrap_or_else(|| obj.get("default_engine").and_then(|v| v.as_str()).unwrap_or(DEFAULT_ENGINE).to_string());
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
    let defaults = default_engines();
    defaults
        .get(engine)
        .and_then(|v| v.as_object())
        .is_some_and(|o| o.contains_key("auto"))
        || engine == "cursor"
}

pub fn resolve_tier_model(tier: &str, engine: &str) -> Result<String, ConfigError> {
    let cfg = load_config();
    let engines = cfg.get("engines").cloned().unwrap_or_else(default_engines);
    let defaults = default_engines();
    let eng_cfg = engines.get(engine).cloned().unwrap_or_else(|| defaults.get(engine).cloned().unwrap_or_else(|| json!({})));
    let has_auto = eng_cfg.get("auto").is_some();
    if tier == "auto" && !supports_auto_tier(engine) && !has_auto {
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

pub fn resolve_runtime_defaults() -> Value {
    let cfg = load_config();
    let turns = cfg
        .get("default_turns")
        .and_then(|v| v.as_i64().or_else(|| v.as_str().and_then(|s| s.parse().ok())))
        .unwrap_or(50);
    json!({
        "default_engine": cfg.get("default_engine").and_then(|v| v.as_str()).unwrap_or("goose"),
        "default_tier": cfg.get("default_tier").and_then(|v| v.as_str()).unwrap_or("auto"),
        "default_turns": turns,
        "default_timeout": cfg.get("default_timeout").and_then(|v| v.as_str()).unwrap_or("30m"),
    })
}

fn prompt_line(reader: &mut dyn BufRead, prompt: &str) -> Result<Option<String>, io::Error> {
    let _ = write!(io::stdout().lock(), "{prompt}");
    let _ = io::stdout().lock().flush();
    let mut line = String::new();
    let n = reader.read_line(&mut line)?;
    if n == 0 {
        return Ok(None);
    }
    Ok(Some(line.trim().to_string()))
}

/// Interactive defaults editor. `None` from the reader is EOF (abort, exit 0).
pub fn configure_interactive_from(engine: Option<&str>, reader: &mut dyn BufRead) -> i32 {
    let mut cfg = load_config();
    if cfg.get("engines").is_none() {
        if let Some(obj) = cfg.as_object_mut() {
            obj.insert("engines".into(), default_engines());
        }
    }
    let available = ["goose", "cursor"];
    let mut curr_eng = cfg.get("default_engine").and_then(|v| v.as_str()).unwrap_or("goose").to_string();
    let mut curr_tier = cfg.get("default_tier").and_then(|v| v.as_str()).unwrap_or("auto").to_string();
    let mut curr_turns = cfg.get("default_turns").and_then(|v| v.as_i64()).unwrap_or(25);
    let mut curr_timeout = cfg.get("default_timeout").and_then(|v| v.as_str()).unwrap_or("30m").to_string();

    let _ = writeln_stdout("");
    let _ = writeln_stdout("======================================================================");
    let _ = writeln_stdout("  ⚙️  AROUTER GLOBAL DEFAULTS & TIER CONFIGURATION");
    let _ = writeln_stdout("======================================================================");
    let _ = writeln_stdout(&format!("  Default Engine   : {curr_eng} (used when -e is omitted)"));
    let _ = writeln_stdout(&format!("  Default Tier     : {curr_tier} (used when tier is omitted)"));
    let _ = writeln_stdout(&format!("  Default Turns    : {curr_turns} (ATOOLS_MAX_TURNS / GOOSE_MAX_TURNS)"));
    let _ = writeln_stdout(&format!("  Default Watchdog : {curr_timeout} (used when -t is omitted)"));
    let engines = cfg.get("engines").cloned().unwrap_or_else(default_engines);
    for eng_name in available {
        let tmap = engines.get(eng_name).cloned().unwrap_or_else(|| default_engines()[eng_name].clone());
        let cheap = tmap.get("cheap").map(json_string).unwrap_or_else(|| "auto".into());
        let balanced = tmap.get("balanced").map(json_string).unwrap_or_else(|| "auto".into());
        let smart = tmap.get("smart").map(json_string).unwrap_or_else(|| "auto".into());
        let _ = writeln_stdout(&format!("  [{eng_name:<6} tiers]   : cheap={cheap} | balanced={balanced} | smart={smart}"));
    }
    let _ = writeln_stdout("======================================================================");

    let mut engine_owned = engine.map(|s| s.to_string());
    if engine_owned.is_none() {
        let val_eng = match prompt_line(reader, &format!("👉 Default engine ({}) [{curr_eng}]: ", available.join("/"))) {
            Ok(Some(v)) => v.to_ascii_lowercase(),
            Ok(None) => {
                let _ = writeln_stdout("\nAborted.");
                return 0;
            }
            Err(_) => return 0,
        };
        if available.contains(&val_eng.as_str()) {
            curr_eng = val_eng;
        }
        if let Some(obj) = cfg.as_object_mut() {
            obj.insert("default_engine".into(), Value::String(curr_eng.clone()));
        }
        let allow_auto = supports_auto_tier(&curr_eng);
        let tier_opts = if allow_auto { "auto/cheap/balanced/smart" } else { "cheap/balanced/smart" };
        if !allow_auto && curr_tier == "auto" {
            curr_tier = "smart".into();
        }
        loop {
            let val_tier = match prompt_line(reader, &format!("👉 Default tier ({tier_opts}) [{curr_tier}]: ")) {
                Ok(Some(v)) => v.to_ascii_lowercase(),
                Ok(None) => {
                    let _ = writeln_stdout("\nAborted.");
                    return 0;
                }
                Err(_) => return 0,
            };
            if val_tier.is_empty() {
                break;
            }
            match normalize_tier(&val_tier) {
                Some("auto") if !allow_auto => {
                    let _ = writeln_stdout(&format!("⚠️  Engine '{curr_eng}' does not support 'auto' tier. Choose cheap, balanced, or smart."));
                }
                Some(mapped) => {
                    curr_tier = mapped.to_string();
                    break;
                }
                _ => {
                    let _ = writeln_stdout(&format!("⚠️  Invalid tier '{val_tier}'. Choose from: {tier_opts}"));
                }
            }
        }
        if let Some(obj) = cfg.as_object_mut() {
            obj.insert("default_tier".into(), Value::String(curr_tier.clone()));
        }
        let val_turns = match prompt_line(reader, &format!("👉 Default max turns (1..100) [{curr_turns}]: ")) {
            Ok(Some(v)) => v,
            Ok(None) => {
                let _ = writeln_stdout("\nAborted.");
                return 0;
            }
            Err(_) => return 0,
        };
        if let Ok(n) = val_turns.parse::<i64>() {
            if (1..=100).contains(&n) {
                curr_turns = n;
            }
        }
        if let Some(obj) = cfg.as_object_mut() {
            obj.insert("default_turns".into(), json!(curr_turns));
        }
        let val_timeout = match prompt_line(reader, &format!("👉 Default watchdog timeout (e.g. 30m, 1h, off) [{curr_timeout}]: ")) {
            Ok(Some(v)) => v,
            Ok(None) => {
                let _ = writeln_stdout("\nAborted.");
                return 0;
            }
            Err(_) => return 0,
        };
        if !val_timeout.is_empty() {
            curr_timeout = val_timeout;
        }
        if let Some(obj) = cfg.as_object_mut() {
            obj.insert("default_timeout".into(), Value::String(curr_timeout));
        }
        let choice = match prompt_line(reader, &format!("👉 Edit tier models for which engine? (goose / cursor / [n]one) [{curr_eng}]: ")) {
            Ok(Some(v)) => v.to_ascii_lowercase(),
            Ok(None) => {
                let _ = writeln_stdout("\nAborted.");
                return 0;
            }
            Err(_) => return 0,
        };
        if matches!(choice.as_str(), "n" | "none" | "q" | "quit") {
            if save_config(&cfg).is_err() {
                let _ = writeln_stderr("failed to save config");
                return 1;
            }
            let _ = writeln_stdout(&format!("\n✅ Global defaults saved to {}.\n", config_path().display()));
            return 0;
        }
        engine_owned = Some(if available.contains(&choice.as_str()) { choice } else { curr_eng });
    }

    let engine_name = engine_owned.unwrap_or_else(|| "goose".into());
    let defaults = default_engines();
    let seed = defaults
        .get(&engine_name)
        .cloned()
        .unwrap_or_else(|| json!({"smart": "auto", "balanced": "auto", "cheap": "auto"}));
    let engines_val = cfg.get("engines").cloned().unwrap_or_else(default_engines);
    let mut eng_data = engines_val.get(&engine_name).cloned().unwrap_or(seed);
    let _ = writeln_stdout(&format!("\n--- Configuring tier models for engine: [{engine_name}] ---"));
    for tier in ["smart", "balanced", "cheap"] {
        let curr = eng_data.get(tier).map(json_string).unwrap_or_else(|| {
            defaults.get(&engine_name).and_then(|e| e.get(tier)).map(json_string).unwrap_or_else(|| "auto".into())
        });
        let val = match prompt_line(reader, &format!("  {tier} model [{curr}]: ")) {
            Ok(Some(v)) => v,
            Ok(None) => {
                let _ = writeln_stdout("\nAborted.");
                return 0;
            }
            Err(_) => return 0,
        };
        if let Some(obj) = eng_data.as_object_mut() {
            obj.insert(tier.into(), Value::String(if val.is_empty() { curr } else { val }));
        }
    }
    if let Some(obj) = cfg.as_object_mut() {
        let engines = obj.entry("engines".to_string()).or_insert_with(|| json!({}));
        if let Some(em) = engines.as_object_mut() {
            em.insert(engine_name.clone(), eng_data);
        }
    }
    if save_config(&cfg).is_err() {
        let _ = writeln_stderr("failed to save config");
        return 1;
    }
    let de = cfg.get("default_engine").and_then(|v| v.as_str()).unwrap_or(DEFAULT_ENGINE);
    let _ = writeln_stdout(&format!("\n✅ Configuration saved to {} (default_engine={de}, edited={engine_name}).\n", config_path().display()));
    0
}

pub fn config_main(args: &[String]) -> i32 {
    if args.first().map(|s| s.as_str()) == Some("resolve") {
        let t = args.get(1).map(|s| s.as_str()).unwrap_or("cheap");
        let e = args.get(2).map(|s| s.as_str()).unwrap_or("cursor");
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
        assert_eq!(cfg["default_engine"], "goose");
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
        assert_eq!(cfg["engines"]["cursor"]["smart"], "s-model");
        assert_eq!(cfg["engines"]["cursor"]["balanced"], "cursor-grok-4.6-medium");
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
        assert_eq!(saved["default_engine"], "goose");
        let _ = fs::remove_dir_all(&dir);
    }
}
