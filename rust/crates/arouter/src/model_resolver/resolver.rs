//! Deterministic `--model` resolution against route priority.

use std::collections::BTreeMap;
use std::path::Path;

use serde_json::{json, Value};

use super::discovery::{
    canonical_engine, custom_goose_provider_path, discover_route_models, load_env_keys, load_or_refresh_catalog, load_route_priority,
    DEFAULT_CATALOG_TTL_SECONDS,
};
use super::seq::get_close_matches;
use super::thinking::resolve_thinking;
use crate::io_util::{shell_quote, writeln_stderr, writeln_stdout};

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ModelResolverError {
    Contract(String),
    Ambiguous(String),
}

impl std::fmt::Display for ModelResolverError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Contract(m) | Self::Ambiguous(m) => write!(f, "{m}"),
        }
    }
}

const KNOWN_PROVIDERS: &[&str] = &[
    "nvidia",
    "google",
    "google_flex",
    "gemini_flex",
    "openrouter",
    "anthropic",
    "openai",
    "native",
];

pub fn parse_model_spec(model_spec: &str) -> (Option<String>, String) {
    let raw = model_spec.trim();
    if let Some((prefix, rest)) = raw.split_once(':') {
        let pref = prefix.trim().to_ascii_lowercase();
        if KNOWN_PROVIDERS.contains(&pref.as_str()) || custom_goose_provider_path(&pref).is_file() {
            return (Some(pref), rest.trim().to_string());
        }
    }
    (None, raw.to_string())
}

pub fn format_dispatch_model(engine: &str, provider: &str, model_id: &str) -> String {
    if engine == "goose" {
        format!("{provider}:{model_id}")
    } else {
        model_id.to_string()
    }
}

fn route_models_of(catalog: &Value) -> BTreeMap<String, Vec<String>> {
    let mut out = BTreeMap::new();
    if let Some(obj) = catalog.get("routes").and_then(|v| v.as_object()) {
        for (k, v) in obj {
            let models = v.as_array().map(|arr| arr.iter().filter_map(|x| x.as_str().map(|s| s.to_string())).collect()).unwrap_or_default();
            out.insert(k.clone(), models);
        }
    }
    if !out.contains_key("grok/native") {
        if let Some(models) = out.get("cursor/native").cloned() {
            out.insert("grok/native".into(), models);
        }
    }
    out
}

pub fn resolve_model(
    model_spec: &str,
    explicit_engine: Option<&str>,
    config_path: Option<&Path>,
    catalog_path: Option<&Path>,
    env_file: Option<&Path>,
    force_refresh: bool,
) -> Result<Value, ModelResolverError> {
    if model_spec.trim().is_empty() {
        return Err(ModelResolverError::Contract("Model specification cannot be empty.".into()));
    }
    let (explicit_provider, bare_model) = parse_model_spec(model_spec);
    let eng_filter = canonical_engine(explicit_engine);
    let route_priority = load_route_priority(config_path);
    let mut catalog = load_or_refresh_catalog(
        Some(&route_priority),
        DEFAULT_CATALOG_TTL_SECONDS,
        force_refresh,
        catalog_path,
        env_file,
    );
    let mut route_models = route_models_of(&catalog);
    let mut effective = route_priority.clone();
    if let Some(pref) = explicit_provider.as_deref() {
        if pref == "google_flex" || pref == "gemini_flex" {
            let route = format!("goose/{pref}");
            if !effective.iter().any(|r| r == &route) {
                effective.push(route.clone());
            }
            if !route_models.contains_key(&route) {
                let env_map = load_env_keys(env_file);
                if let Some(dm) = discover_route_models(&route, &env_map) {
                    route_models.insert(route.clone(), dm.clone());
                    if let Some(obj) = catalog.get_mut("routes").and_then(|v| v.as_object_mut()) {
                        obj.insert(route, json!(dm));
                    }
                }
            }
        }
    }
    let mut eligible = Vec::new();
    for route in &effective {
        if !route_models.contains_key(route) {
            continue;
        }
        let Some((r_eng, r_prov)) = route.split_once('/') else {
            continue;
        };
        if let Some(filt) = eng_filter.as_deref() {
            if canonical_engine(Some(r_eng)).as_deref() != Some(filt) {
                continue;
            }
        }
        if let Some(pref) = explicit_provider.as_deref() {
            if r_prov != pref {
                continue;
            }
        }
        eligible.push(route.clone());
    }
    for route in &eligible {
        if route_models.get(route).is_some_and(|ms| ms.iter().any(|m| m == &bare_model)) {
            let (r_eng, r_prov) = route.split_once('/').unwrap_or(("", ""));
            return Ok(json!({
                "engine": r_eng,
                "provider": r_prov,
                "route": route,
                "model": bare_model,
                "dispatch_model": format_dispatch_model(r_eng, r_prov, &bare_model),
            }));
        }
    }
    let bare_low = bare_model.to_ascii_lowercase();
    for route in &eligible {
        if let Some(m) = route_models.get(route).and_then(|ms| ms.iter().find(|m| m.to_ascii_lowercase() == bare_low)) {
            let (r_eng, r_prov) = route.split_once('/').unwrap_or(("", ""));
            return Ok(json!({
                "engine": r_eng,
                "provider": r_prov,
                "route": route,
                "model": m,
                "dispatch_model": format_dispatch_model(r_eng, r_prov, m),
            }));
        }
    }
    let pool_routes: Vec<String> = if eligible.is_empty() {
        effective.into_iter().filter(|r| route_models.contains_key(r)).collect()
    } else {
        eligible.clone()
    };
    let mut unique = Vec::new();
    for route in &pool_routes {
        let Some((r_eng, r_prov)) = route.split_once('/') else {
            continue;
        };
        for m in route_models.get(route).into_iter().flatten() {
            let cand = if r_eng == "goose" { format!("{r_prov}:{m}") } else { m.clone() };
            if !unique.contains(&cand) {
                unique.push(cand);
            }
        }
    }
    let mut close: Vec<String> = get_close_matches(&bare_model, &unique, 5, 0.35).into_iter().map(|s| s.to_string()).collect();
    if close.is_empty() && !unique.is_empty() {
        let sub: Vec<String> = unique.iter().filter(|c| c.to_ascii_lowercase().contains(&bare_low)).cloned().collect();
        close = if sub.is_empty() { unique.iter().take(5).cloned().collect() } else { sub.into_iter().take(5).collect() };
    }
    let hint = if eligible.is_empty() { "none".to_string() } else { eligible.join(", ") };
    let mut msg = format!("Model '{model_spec}' not found in eligible routes ({hint}).");
    if !close.is_empty() {
        msg.push_str(" Closest valid candidates: ");
        msg.push_str(&close.join(", "));
    }
    Err(ModelResolverError::Contract(msg))
}

pub fn thinking_shell_script(res: &Value) -> String {
    if res.get("fail_fast").and_then(|v| v.as_bool()).unwrap_or(false) {
        let err = res.get("error").and_then(|v| v.as_str()).unwrap_or("");
        let msg = if err.is_empty() {
            "requested --thinking cannot be propagated by this engine/provider".to_string()
        } else {
            err.to_string()
        };
        return format!("echo {} >&2\nexit 2\n", shell_quote(&format!("🚨 [ERROR] {msg}")));
    }
    let mut out = String::new();
    if let Some(env_map) = res.get("env").and_then(|v| v.as_object()) {
        for (key, value) in env_map {
            let rendered = match value {
                Value::String(text) => text.clone(),
                Value::Null => String::new(),
                other => other.to_string(),
            };
            out.push_str(&format!("export {key}={}\n", shell_quote(&rendered)));
        }
    }
    if let Some(model) = res.get("dispatch_model").and_then(|v| v.as_str()).filter(|s| !s.is_empty()) {
        out.push_str(&format!("MODEL={}\n", shell_quote(model)));
    }
    if let Some(tier) = res.get("override_tier").and_then(|v| v.as_str()).filter(|s| !s.is_empty()) {
        out.push_str(&format!("TARGET={}\nexport ATOOLS_TIER={}\n", shell_quote(tier), shell_quote(tier)));
    }
    if res.get("clamped").and_then(|v| v.as_bool()).unwrap_or(false) {
        if let Some(reason) = res.get("reason").and_then(|v| v.as_str()).filter(|s| !s.is_empty()) {
            out.push_str(&format!("echo {} >&2\n", shell_quote(&format!("ℹ️ [arouter] {reason}"))));
        }
    }
    out
}

pub fn main(argv: &[String]) -> i32 {
    if argv.is_empty() {
        let _ = writeln_stderr("Usage: python3 -m router.model_resolver resolve <model> [engine] | refresh");
        return 1;
    }
    match argv[0].as_str() {
        "refresh" => {
            let cat = load_or_refresh_catalog(None, DEFAULT_CATALOG_TTL_SECONDS, true, None, None);
            if let Some(routes) = cat.get("routes").and_then(|v| v.as_object()) {
                for (r, ms) in routes {
                    let n = ms.as_array().map(|a| a.len()).unwrap_or(0);
                    let _ = writeln_stdout(&format!("{r}: {n} models"));
                }
            }
            0
        }
        "thinking" => {
            const USAGE: &str = "Usage: arouter model-resolver thinking <model> <tier> <req> <role> <engine> [--shell]";
            let mut shell = false;
            let mut pos: Vec<&str> = Vec::new();
            for arg in argv.iter().skip(1) {
                if arg == "--shell" {
                    shell = true;
                    continue;
                }
                if arg.starts_with("--") {
                    let _ = writeln_stderr(USAGE);
                    return 2;
                }
                pos.push(arg.as_str());
            }
            if pos.len() < 5 {
                let _ = writeln_stderr(USAGE);
                return 2;
            }
            let spec = pos[0];
            let tier = pos[1];
            let req = pos[2];
            let role = pos[3];
            let engine = if pos[4].is_empty() { "goose" } else { pos[4] };
            let (mut prov, mut model) = ("", spec);
            if let Some((p, m)) = spec.split_once(':') {
                prov = p;
                model = m;
            }
            let res = resolve_thinking(prov, model, tier, if req.is_empty() { None } else { Some(req) }, if role.is_empty() { None } else { Some(role) }, engine);
            if shell {
                writeln_stdout(&thinking_shell_script(&res))
            } else {
                writeln_stdout(&res.to_string())
            }
        }
        "resolve" => {
            if argv.len() < 2 {
                let _ = writeln_stderr("Usage: python3 -m router.model_resolver resolve <model> [engine]");
                return 1;
            }
            let eng = argv.get(2).map(|s| s.as_str()).filter(|s| !s.is_empty());
            match resolve_model(&argv[1], eng, None, None, None, false) {
                Ok(res) => writeln_stdout(&format!(
                    "{}|{}|{}",
                    res["engine"].as_str().unwrap_or(""),
                    res["dispatch_model"].as_str().unwrap_or(""),
                    res["route"].as_str().unwrap_or("")
                )),
                Err(err) => {
                    let _ = writeln_stderr(&err.to_string());
                    2
                }
            }
        }
        other => {
            let _ = writeln_stderr(&format!("Unknown subcommand: {other}"));
            1
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_lock::env_guard;
    use std::fs;

    #[test]
    fn exact_case_and_close_candidates() {
        let _g = env_guard();
        let dir = std::env::temp_dir().join(format!("mr-res-{}", std::process::id()));
        let _ = fs::create_dir_all(&dir);
        let cat = dir.join("cat.json");
        let cfg = dir.join("cfg.json");
        fs::write(&cfg, r#"{"route_priority":["goose/google","cursor/native"]}"#).unwrap();
        let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_secs_f64();
        fs::write(
            &cat,
            serde_json::to_string(&json!({
                "fetched_at": now,
                "ttl_seconds": 3600,
                "routes": {
                    "goose/google": ["gemini-3.8-flash", "Gemini-Extra"],
                    "grok/native": ["gpt-4o", "auto", "grok-4.6"]
                },
                "metadata": {}
            }))
            .unwrap(),
        )
        .unwrap();
        let hit = resolve_model("gemini-3.8-flash", None, Some(&cfg), Some(&cat), None, false).unwrap();
        assert_eq!(hit["dispatch_model"], "google:gemini-3.8-flash");
        assert_eq!(hit["route"], "goose/google");
        let grok = resolve_model("grok-4.6", Some("grok"), Some(&cfg), Some(&cat), None, false).unwrap();
        assert_eq!(grok["route"], "grok/native");
        assert_eq!(grok["engine"], "grok");
        assert_eq!(grok["dispatch_model"], "grok-4.6");
        let ci = resolve_model("gemini-extra", Some("goose"), Some(&cfg), Some(&cat), None, false).unwrap();
        assert_eq!(ci["model"], "Gemini-Extra");
        let err = resolve_model("geminii", None, Some(&cfg), Some(&cat), None, false).unwrap_err();
        let msg = err.to_string();
        assert!(msg.contains("Closest valid candidates"), "{msg}");
        assert!(resolve_model("  ", None, Some(&cfg), Some(&cat), None, false).is_err());
        assert_eq!(parse_model_spec("OpenAI:gpt-4o").0.as_deref(), Some("openai"));
        assert_eq!(format_dispatch_model("cursor", "native", "gpt-4o"), "gpt-4o");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn thinking_shell_exports_or_exit_2() {
        let clamped = resolve_thinking("google", "gemini-3.8-flash", "cheap", Some("none"), None, "goose");
        let script = thinking_shell_script(&clamped);
        assert!(script.contains("export ATOOLS_THINKING=low\n"), "{script}");
        assert!(script.contains("export GOOSE_THINKING_EFFORT=low\n"), "{script}");
        assert!(script.contains("echo "), "{script}");
        assert!(script.contains(">&2\n"), "{script}");
        let blocked = resolve_thinking("google", "gemini-3.8-flash", "cheap", Some("high"), None, "codex");
        assert!(blocked["fail_fast"].as_bool().unwrap());
        let err = blocked["error"].as_str().unwrap();
        let expected = format!("echo {} >&2\nexit 2\n", shell_quote(&format!("🚨 [ERROR] {err}")));
        assert_eq!(thinking_shell_script(&blocked), expected);
        let quoted = json!({
            "fail_fast": false,
            "clamped": false,
            "env": {"ATOOLS_THINKING": "it's high"}
        });
        assert_eq!(thinking_shell_script(&quoted), format!("export ATOOLS_THINKING={}\n", shell_quote("it's high")));
        let json_out = main(&[
            "thinking".into(),
            "google:gemini-3.8-flash".into(),
            "cheap".into(),
            "".into(),
            "".into(),
            "goose".into(),
        ]);
        assert_eq!(json_out, 0);
        assert_eq!(main(&["thinking".into(), "--shell".into()]), 2);
        assert_eq!(
            main(&[
                "thinking".into(),
                "google:gemini-3.8-flash".into(),
                "cheap".into(),
                "low".into(),
                "".into(),
                "goose".into(),
                "--shell".into(),
            ]),
            0
        );
    }
}
