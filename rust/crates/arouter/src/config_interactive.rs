//! Interactive `arouter config` defaults editor.

use std::io::{self, BufRead, Write};

use serde_json::{json, Value};

use crate::config::{
    canonical_engine_name, config_path, default_engines, json_string, load_config, normalize_tier, save_config, supports_auto_tier, DEFAULT_ENGINE,
};
use crate::io_util::{writeln_stderr, writeln_stdout};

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
    let available = ["grok", "goose"];
    let mut curr_eng = canonical_engine_name(cfg.get("default_engine").and_then(|v| v.as_str()).unwrap_or(DEFAULT_ENGINE));
    let mut curr_tier = cfg.get("default_tier").and_then(|v| v.as_str()).unwrap_or("auto").to_string();
    let mut curr_turns = cfg.get("default_turns").and_then(|v| v.as_i64()).unwrap_or(50);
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
        let mut val_eng = match prompt_line(reader, &format!("👉 Default engine ({}) [{curr_eng}]: ", available.join("/"))) {
            Ok(Some(v)) => v.to_ascii_lowercase(),
            Ok(None) => {
                let _ = writeln_stdout("\nAborted.");
                return 0;
            }
            Err(_) => return 0,
        };
        if val_eng == "cursor" || val_eng == "cursor-agent" {
            val_eng = "grok".into();
        }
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
        let choice = match prompt_line(reader, &format!("👉 Edit tier models for which engine? (grok / goose / [n]one) [{curr_eng}]: ")) {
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

    let engine_name = canonical_engine_name(&engine_owned.unwrap_or_else(|| DEFAULT_ENGINE.into()));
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
