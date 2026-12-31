//! Engine-scoped `arouter --show`, `--set`, and `--get`.

use std::collections::BTreeMap;
use std::env;
use std::fs::{self, File};
use std::io::{self, BufRead, Write};
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};

use serde_json::{json, Map, Value};
use tempfile::NamedTempFile;

use atools_core::duration::parse_duration;

use crate::config::{configure_interactive_from, load_tier_config, normalize_tier};
use crate::io_util::{write_stdout, writeln_stderr, writeln_stdout};
use crate::process::{resume_tracked_session, RESUME_WATCHDOG_DEFAULT};

pub fn router_config_path() -> PathBuf {
    for key in ["ATOOLS_ROUTER_CONFIG", "ATOOLS_CONFIG"] {
        if let Some(raw) = env::var_os(key) {
            if !raw.is_empty() {
                return PathBuf::from(raw);
            }
        }
    }
    let mut home = env::var_os("HOME").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("."));
    home.push(".atools");
    home.push("arouter");
    home.push("config.json");
    home
}

fn config_env_explicit() -> bool {
    env::var_os("ATOOLS_ROUTER_CONFIG").is_some_and(|v| !v.is_empty()) || env::var_os("ATOOLS_CONFIG").is_some_and(|v| !v.is_empty())
}

fn router_config_read_path() -> PathBuf {
    let path = router_config_path();
    if config_env_explicit() || path.is_file() {
        return path;
    }
    let mut legacy = env::var_os("HOME").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("."));
    legacy.push(".atools");
    legacy.push("arouter-config.json");
    if legacy.is_file() { legacy } else { path }
}

fn load_router_dict(path: &Path) -> Value {
    let Ok(text) = fs::read_to_string(path) else {
        return json!({});
    };
    match serde_json::from_str::<Value>(&text) {
        Ok(Value::Object(map)) => Value::Object(map),
        _ => json!({}),
    }
}

fn json_string(value: &Value) -> String {
    match value {
        Value::String(text) => text.clone(),
        other => other.to_string(),
    }
}

fn named_engine(value: Option<&str>, fallback: &str) -> String {
    let raw = value.unwrap_or("").trim().to_ascii_lowercase();
    if raw.is_empty() { fallback.to_string() } else { raw }
}

fn tier_table(full: &Value, active: &str, explicit: bool) -> BTreeMap<String, String> {
    let map = full
        .get("engines")
        .and_then(|v| v.as_object())
        .and_then(|m| m.get(active))
        .and_then(|v| v.as_object());
    if let Some(map) = map {
        if !map.is_empty() {
            return map.iter().map(|(k, v)| (k.clone(), json_string(v))).collect();
        }
    }
    if explicit { BTreeMap::new() } else { load_tier_config(None) }
}

pub fn render_active_tiers(tier_filter: Option<&str>, raw: bool, engine: Option<&str>) -> Result<String, i32> {
    let path = router_config_read_path();
    let full = load_router_dict(&path);
    let fallback = named_engine(full.get("default_engine").and_then(|v| v.as_str()), "grok");
    let explicit = engine.is_some_and(|s| !s.trim().is_empty());
    let active = named_engine(engine, &fallback);
    let cfg = tier_table(&full, &active, explicit);
    if let Some(filter) = tier_filter {
        let Some(norm) = normalize_tier(filter) else {
            let _ = writeln_stderr(&format!("⚠️ Invalid tier '{filter}'. Available: cheap, balanced, smart"));
            return Err(1);
        };
        let model = cfg.get(norm).map(|s| s.as_str()).unwrap_or("auto");
        if raw {
            return Ok(format!("{model}\n"));
        }
        return Ok(format!("  [a{norm:<8}] -> {model:<28}\n"));
    }
    let mut out = String::new();
    out.push('\n');
    out.push_str("======================================================================\n");
    out.push_str(&format!("  CURRENT ACTIVE {} TIERS\n", active.to_uppercase()));
    out.push_str("======================================================================\n");
    for tier in ["cheap", "balanced", "smart"] {
        let model = cfg.get(tier).map(|s| s.as_str()).unwrap_or("auto");
        out.push_str(&format!("  [a{tier:<8}] -> {model:<28}\n"));
    }
    out.push_str("======================================================================\n\n");
    Ok(out)
}

pub fn print_active_tiers(tier_filter: Option<&str>, raw: bool, engine: Option<&str>) -> i32 {
    match render_active_tiers(tier_filter, raw, engine) {
        Ok(text) => write_stdout(&text),
        Err(code) => code,
    }
}

fn atomic_write(path: &Path, content: &str) -> std::io::Result<()> {
    let parent = path.parent().filter(|p| !p.as_os_str().is_empty()).unwrap_or_else(|| Path::new("."));
    fs::create_dir_all(parent)?;
    let mut tmp = NamedTempFile::new_in(parent)?;
    tmp.as_file().set_permissions(fs::Permissions::from_mode(0o600))?;
    tmp.write_all(content.as_bytes())?;
    tmp.as_file().sync_all()?;
    tmp.persist(path).map_err(|err| err.error)?;
    if let Ok(dir) = File::open(parent) {
        let _ = dir.sync_all();
    }
    Ok(())
}

fn force_object(value: &mut Value) -> &mut Map<String, Value> {
    loop {
        if let Value::Object(map) = value {
            return map;
        }
        *value = Value::Object(Map::new());
    }
}

pub fn apply_tier_set(tier_name: &str, model: &str, engine: Option<&str>) -> Result<String, i32> {
    let Some(norm) = normalize_tier(tier_name) else {
        let _ = writeln_stderr(&format!("⚠️ Invalid tier '{tier_name}'. Available: cheap, balanced, smart"));
        return Err(1);
    };
    let path = router_config_path();
    let mut data = load_router_dict(&router_config_read_path());
    let default_eng = named_engine(data.get("default_engine").and_then(|v| v.as_str()), "grok");
    let target = named_engine(engine, &default_eng);
    {
        let root = force_object(&mut data);
        let engines = force_object(root.entry("engines".to_string()).or_insert_with(|| json!({})));
        let eng_cfg = force_object(engines.entry(target.clone()).or_insert_with(|| json!({})));
        eng_cfg.insert(norm.to_string(), Value::String(model.to_string()));
        if target == default_eng {
            root.insert(norm.to_string(), Value::String(model.to_string()));
        }
    }
    let text = serde_json::to_string_pretty(&data).unwrap_or_else(|_| "{}".into());
    if atomic_write(&path, &format!("{text}\n")).is_err() {
        let _ = writeln_stderr("failed to save config");
        return Err(1);
    }
    Ok(format!("✅ [{target}] Tier '{norm}' mapped to '{model}'"))
}

pub fn set_active_tier(tier_name: &str, model: &str, engine: Option<&str>) -> i32 {
    match apply_tier_set(tier_name, model, engine) {
        Ok(msg) => writeln_stdout(&msg),
        Err(code) => code,
    }
}

fn parse_engine_and_rest(rest: &[String], lead: Option<&str>) -> (Option<String>, Vec<String>, bool) {
    let mut eng = lead.map(|s| s.to_string());
    let mut pos = Vec::new();
    let mut raw = false;
    let mut i = 0;
    while i < rest.len() {
        let tok = rest[i].as_str();
        if tok == "--raw" {
            raw = true;
            i += 1;
        } else if tok == "--engine" && i + 1 < rest.len() {
            eng = Some(rest[i + 1].clone());
            i += 2;
        } else if let Some(val) = tok.strip_prefix("--engine=") {
            eng = Some(val.to_string());
            i += 1;
        } else if !tok.starts_with('-') {
            pos.push(tok.to_string());
            i += 1;
        } else {
            i += 1;
        }
    }
    (eng, pos, raw)
}

pub fn cmd_show(rest: &[String], lead: Option<&str>) -> i32 {
    let (eng, pos, raw) = parse_engine_and_rest(rest, lead);
    print_active_tiers(pos.first().map(|s| s.as_str()), raw, eng.as_deref())
}

pub fn cmd_set(rest: &[String], lead: Option<&str>) -> i32 {
    let (eng, pos, _) = parse_engine_and_rest(rest, lead);
    if pos.len() < 2 {
        let _ = writeln_stderr("Usage: arouter [--engine <adapter>] --set <tier> <model>");
        return 1;
    }
    set_active_tier(&pos[0], &pos[1], eng.as_deref())
}

pub fn cmd_get(rest: &[String], lead: Option<&str>) -> i32 {
    let (eng, pos, _) = parse_engine_and_rest(rest, lead);
    let Some(tier) = pos.first() else {
        return print_active_tiers(Some("cheap"), true, eng.as_deref());
    };
    print_active_tiers(Some(&tier.to_ascii_lowercase()), true, eng.as_deref())
}

pub fn cmd_resume(args: &[String]) -> i32 {
    super::wire_optional_fleet_hooks();
    let mut detach = false;
    let mut watchdog = RESUME_WATCHDOG_DEFAULT.to_string();
    let mut name_only = false;
    let mut engine = None;
    let mut positionals = Vec::new();
    let mut follow_flag: Option<String> = None;
    let mut i = 0;
    while i < args.len() {
        let a = args[i].as_str();
        if a == "-d" {
            return super::reject_short_flag("-d", "--detach");
        }
        if a == "-e" || a.starts_with("-e=") {
            return super::reject_short_flag("-e", "--engine");
        }
        if a == "-t" || a.starts_with("-t=") {
            return super::reject_short_flag("-t", "--timeout");
        }
        if a == "-l" || a.starts_with("-l=") {
            return super::reject_short_flag("-l", "--label");
        }
        if a == "-n" || a.starts_with("-n=") {
            return super::reject_short_flag("-n", "--name (or --label)");
        }
        if a == "--detach" {
            detach = true;
            i += 1;
            continue;
        }
        if a == "--followup" {
            let Some(val) = args.get(i + 1) else {
                let _ = writeln_stderr("Usage: arouter resume <id|label> [--detach] [--followup text]");
                return 1;
            };
            follow_flag = Some(val.clone());
            i += 2;
            continue;
        }
        if let Some(val) = a.strip_prefix("--followup=") {
            follow_flag = Some(val.to_string());
            i += 1;
            continue;
        }
        if a == "--engine" {
            let Some(val) = args.get(i + 1) else {
                let _ = writeln_stderr("Usage: arouter resume <id|label> [--detach] [--timeout dur] [--engine engine]");
                return 1;
            };
            engine = Some(val.clone());
            i += 2;
            continue;
        }
        if let Some(val) = a.strip_prefix("--engine=") {
            engine = Some(val.to_string());
            i += 1;
            continue;
        }
        if a == "--timeout" {
            let Some(val) = args.get(i + 1) else {
                let _ = writeln_stderr("Usage: arouter resume <id|label> [--detach] [--timeout dur]");
                return 1;
            };
            match parse_duration(val) {
                Ok(parsed) => watchdog = parsed,
                Err(err) => {
                    let _ = writeln_stderr(&err);
                    return 1;
                }
            }
            i += 2;
            continue;
        }
        if let Some(val) = a.strip_prefix("--timeout=") {
            match parse_duration(val) {
                Ok(parsed) => watchdog = parsed,
                Err(err) => {
                    let _ = writeln_stderr(&err);
                    return 1;
                }
            }
            i += 1;
            continue;
        }
        if a == "--label" || a == "--name" {
            let Some(val) = args.get(i + 1) else {
                let _ = writeln_stderr("Usage: arouter resume --label <label> [--detach] [--timeout dur]");
                return 1;
            };
            name_only = true;
            positionals.push(val.clone());
            i += 2;
            continue;
        }
        if let Some(val) = a.strip_prefix("--label=").or_else(|| a.strip_prefix("--name=")) {
            name_only = true;
            positionals.push(val.to_string());
            i += 1;
            continue;
        }
        if a.starts_with('-') {
            let _ = writeln_stderr("Usage: arouter resume <id|label> [--detach] [--timeout dur]");
            return 1;
        }
        positionals.push(a.to_string());
        i += 1;
    }
    if positionals.is_empty() {
        let _ = writeln_stderr("Usage: arouter resume <id|label> [--detach] [--timeout dur]");
        return 1;
    }
    let mut follow = positionals[1..].join(" ");
    if follow.trim().is_empty() {
        if let Some(flagged) = follow_flag {
            follow = flagged;
        }
    }
    resume_tracked_session(&positionals[0], &follow, &watchdog, detach, name_only, engine.as_deref())
}

pub(crate) fn cmd_config(rest: &[String]) -> i32 {
    match rest.first().map(|s| s.as_str()) {
        Some("resolve") | Some("defaults") | Some("set-default") => return crate::config::config_main(rest),
        _ => {}
    }
    let mut eng = None;
    let mut i = 0;
    while i < rest.len() {
        let tok = rest[i].as_str();
        if tok == "-e" || tok.starts_with("-e=") {
            return super::reject_short_flag("-e", "--engine");
        }
        if tok == "--engine" {
            if let Some(val) = rest.get(i + 1) {
                eng = Some(val.clone());
            }
            i += 2;
            continue;
        }
        if let Some(val) = tok.strip_prefix("--engine=") {
            eng = Some(val.to_string());
            i += 1;
            continue;
        }
        if !tok.starts_with('-') && eng.is_none() {
            eng = Some(tok.to_string());
        }
        i += 1;
    }
    let stdin = io::stdin();
    let mut lock = stdin.lock();
    configure_interactive_from(eng.as_deref(), &mut lock as &mut dyn BufRead)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_lock::env_guard;

    #[test]
    fn show_and_set_default_and_engine_tiers() {
        let _g = env_guard();
        let dir = std::env::temp_dir().join(format!("tiers-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let cfg_path = dir.join("config.json");
        fs::write(
            &cfg_path,
            r#"{"default_engine":"goose","cheap":"gemini:gemini-3.8-flash","balanced":"gemini:gemini-4-hydrogen","smart":"gemini:gemini-4-neon","engines":{"goose":{"cheap":"gemini:gemini-3.8-flash","balanced":"gemini:gemini-4-hydrogen","smart":"gemini:gemini-4-neon"},"grok":{"cheap":"auto","balanced":"grok-4.7","smart":"grok-4.7-xhigh-fast"}}}"#,
        )
        .unwrap();
        env::set_var("ATOOLS_ROUTER_CONFIG", &cfg_path);
        env::remove_var("ATOOLS_CONFIG");
        let goose = render_active_tiers(None, false, None).unwrap();
        assert!(goose.contains("CURRENT ACTIVE GOOSE TIERS"), "{goose}");
        assert!(goose.contains("gemini:gemini-3.8-flash"), "{goose}");
        let grok = render_active_tiers(None, false, Some("grok")).unwrap();
        assert!(grok.contains("CURRENT ACTIVE GROK TIERS"), "{grok}");
        assert!(grok.contains("grok-4.7"), "{grok}");
        let msg = apply_tier_set("acheap", "nvidia:nvidia/nemotron-3.5-lightning-30b-a3b", None).unwrap();
        assert_eq!(msg, "✅ [goose] Tier 'cheap' mapped to 'nvidia:nvidia/nemotron-3.5-lightning-30b-a3b'");
        let data: Value = serde_json::from_str(&fs::read_to_string(&cfg_path).unwrap()).unwrap();
        assert_eq!(data["engines"]["goose"]["cheap"], "nvidia:nvidia/nemotron-3.5-lightning-30b-a3b");
        assert_eq!(data["cheap"], "nvidia:nvidia/nemotron-3.5-lightning-30b-a3b");
        assert_eq!(data["engines"]["grok"]["cheap"], "auto");
        let mode = fs::metadata(&cfg_path).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, 0o600);
        assert_eq!(
            crate::cli::run_from(&[
                "arouter".into(),
                "--engine".into(),
                "grok".into(),
                "--set".into(),
                "cheap".into(),
                "grok-4.7-low".into(),
            ]),
            0
        );
        let data2: Value = serde_json::from_str(&fs::read_to_string(&cfg_path).unwrap()).unwrap();
        assert_eq!(data2["engines"]["grok"]["cheap"], "grok-4.7-low");
        assert_eq!(data2["engines"]["goose"]["cheap"], "nvidia:nvidia/nemotron-3.5-lightning-30b-a3b");
        assert_eq!(data2["cheap"], "nvidia:nvidia/nemotron-3.5-lightning-30b-a3b");
        assert_eq!(
            crate::cli::run_from(&["arouter".into(), "--show".into(), "--engine".into(), "grok".into(), "balanced".into(), "--raw".into()]),
            0
        );
        let raw = render_active_tiers(Some("balanced"), true, Some("grok")).unwrap();
        assert_eq!(raw, "grok-4.7\n");
        assert_eq!(apply_tier_set("nope", "x", None).unwrap_err(), 1);
        assert_eq!(crate::cli::run_from(&["arouter".into(), "--set".into(), "cheap".into()]), 1);
        env::remove_var("ATOOLS_ROUTER_CONFIG");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn set_normalizes_malformed_engine_json() {
        let _g = env_guard();
        let dir = std::env::temp_dir().join(format!("tiers-bad-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let cfg_path = dir.join("config.json");
        env::set_var("ATOOLS_ROUTER_CONFIG", &cfg_path);
        env::remove_var("ATOOLS_CONFIG");

        fs::write(&cfg_path, "[]").unwrap();
        let msg = apply_tier_set("cheap", "m-root", None).unwrap();
        assert!(msg.contains("[grok]"), "{msg}");
        let data: Value = serde_json::from_str(&fs::read_to_string(&cfg_path).unwrap()).unwrap();
        assert_eq!(data["engines"]["grok"]["cheap"], "m-root");

        fs::write(&cfg_path, r#"{"engines":null,"default_engine":"goose"}"#).unwrap();
        apply_tier_set("balanced", "m-null", None).unwrap();
        let data: Value = serde_json::from_str(&fs::read_to_string(&cfg_path).unwrap()).unwrap();
        assert_eq!(data["engines"]["goose"]["balanced"], "m-null");
        assert!(data["engines"].is_object());

        fs::write(&cfg_path, r#"{"engines":{"goose":"bad"},"default_engine":"goose"}"#).unwrap();
        apply_tier_set("smart", "m-bad", None).unwrap();
        let data: Value = serde_json::from_str(&fs::read_to_string(&cfg_path).unwrap()).unwrap();
        assert_eq!(data["engines"]["goose"]["smart"], "m-bad");
        assert!(data["engines"]["goose"].is_object());

        env::remove_var("ATOOLS_ROUTER_CONFIG");
        let _ = fs::remove_dir_all(&dir);
    }
}
