//! Model thinking capability and Goose wire checks.

use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::net::{SocketAddr, TcpStream};
use std::path::Path;
use std::time::Duration;

use serde_json::{json, Map, Value};

use super::discovery::{canonical_engine, get_catalog_path, NVIDIA_ENDPOINT_404_MODELS};

#[derive(Clone, Debug)]
struct Rule {
    prov: &'static str,
    sub: &'static str,
    vendor: &'static str,
    mode: &'static str,
    levels: &'static [&'static str],
    floor: Option<&'static str>,
    can_disable: bool,
    default_level: Option<&'static str>,
    supported: Option<bool>,
}

fn rules() -> &'static [Rule] {
    &[
        Rule { prov: "*", sub: "gemini-4-neon", vendor: "google", mode: "configurable", levels: &["low", "medium", "high"], floor: Some("low"), can_disable: false, default_level: None, supported: None },
        Rule { prov: "*", sub: "gemini-4-hydrogen", vendor: "google", mode: "configurable", levels: &["low", "medium", "high"], floor: Some("low"), can_disable: false, default_level: None, supported: None },
        Rule { prov: "*", sub: "gemini-4-carbon", vendor: "google", mode: "configurable", levels: &["low", "medium", "high"], floor: Some("low"), can_disable: false, default_level: None, supported: None },
        Rule { prov: "*", sub: "gemini-4-", vendor: "google", mode: "configurable", levels: &["low", "medium", "high"], floor: Some("low"), can_disable: false, default_level: None, supported: None },
        Rule { prov: "*", sub: "gemini-3.8-flash", vendor: "google", mode: "configurable", levels: &["low", "medium", "high"], floor: Some("low"), can_disable: false, default_level: None, supported: None },
        Rule { prov: "*", sub: "gemini-3", vendor: "google", mode: "configurable", levels: &["none", "minimal", "low", "medium", "high"], floor: Some("none"), can_disable: true, default_level: None, supported: None },
        Rule { prov: "*", sub: "claude-opus-5", vendor: "anthropic", mode: "configurable", levels: &["none", "low", "medium", "high"], floor: Some("none"), can_disable: true, default_level: None, supported: None },
        Rule { prov: "*", sub: "claude-fable-5", vendor: "anthropic", mode: "configurable", levels: &["none", "low", "medium", "high"], floor: Some("none"), can_disable: true, default_level: None, supported: None },
        Rule { prov: "*", sub: "claude-sonnet-5", vendor: "anthropic", mode: "configurable", levels: &["none", "low", "medium", "high"], floor: Some("none"), can_disable: true, default_level: None, supported: None },
        Rule { prov: "*", sub: "claude-opus-4", vendor: "anthropic", mode: "configurable", levels: &["none", "low", "medium", "high"], floor: Some("none"), can_disable: true, default_level: None, supported: None },
        Rule { prov: "*", sub: "claude-sonnet-4", vendor: "anthropic", mode: "configurable", levels: &["none", "low", "medium", "high"], floor: Some("none"), can_disable: true, default_level: None, supported: None },
        Rule { prov: "*", sub: "claude-3.7-sonnet", vendor: "anthropic", mode: "configurable", levels: &["none", "low", "medium", "high"], floor: Some("none"), can_disable: true, default_level: None, supported: None },
        Rule { prov: "*", sub: "gpt-5", vendor: "openai", mode: "configurable", levels: &["low", "medium", "high"], floor: Some("low"), can_disable: false, default_level: None, supported: None },
        Rule { prov: "*", sub: "o4", vendor: "openai", mode: "configurable", levels: &["low", "medium", "high"], floor: Some("low"), can_disable: false, default_level: None, supported: None },
        Rule { prov: "*", sub: "o3", vendor: "openai", mode: "configurable", levels: &["low", "medium", "high"], floor: Some("low"), can_disable: false, default_level: None, supported: None },
        Rule { prov: "*", sub: "o1", vendor: "openai", mode: "configurable", levels: &["low", "medium", "high"], floor: Some("low"), can_disable: false, default_level: None, supported: None },
        Rule { prov: "*", sub: "mistral-large-4", vendor: "mistralai", mode: "configurable", levels: &["low", "medium", "high"], floor: Some("low"), can_disable: false, default_level: None, supported: None },
        Rule { prov: "*", sub: "laguna-xs-2.1", vendor: "poolside", mode: "opt_in", levels: &["none", "high"], floor: Some("none"), can_disable: true, default_level: Some("none"), supported: None },
        Rule { prov: "*", sub: "step-5-preview", vendor: "stepfun-ai", mode: "always_on", levels: &["high"], floor: Some("high"), can_disable: false, default_level: None, supported: None },
        Rule { prov: "*", sub: "nemotron-3-ultra-550b-a55b", vendor: "nvidia", mode: "always_on", levels: &["high"], floor: Some("high"), can_disable: false, default_level: None, supported: None },
        Rule { prov: "*", sub: "nemotron-3.5-super-vl-120b-a12b", vendor: "nvidia", mode: "always_on", levels: &["high"], floor: Some("high"), can_disable: false, default_level: None, supported: None },
        Rule { prov: "*", sub: "nemotron-3-nano-omni-30b-a3b-reasoning", vendor: "nvidia", mode: "always_on", levels: &["high"], floor: Some("high"), can_disable: false, default_level: None, supported: None },
        Rule { prov: "*", sub: "nemotron-3.5-lightning-30b-a3b", vendor: "nvidia", mode: "always_on", levels: &["high"], floor: Some("high"), can_disable: false, default_level: None, supported: None },
        Rule { prov: "*", sub: "nemotron-3.5-bolt-e4b", vendor: "nvidia", mode: "none", levels: &[], floor: None, can_disable: true, default_level: None, supported: Some(false) },
        Rule { prov: "*", sub: "deepseek-r1", vendor: "deepseek", mode: "configurable", levels: &["low", "medium", "high"], floor: Some("low"), can_disable: false, default_level: None, supported: None },
        Rule { prov: "*", sub: "grok-4.7", vendor: "x-ai", mode: "configurable", levels: &["low", "medium", "high", "xhigh"], floor: Some("low"), can_disable: false, default_level: None, supported: None },
        Rule { prov: "*", sub: "grok-4.6", vendor: "x-ai", mode: "configurable", levels: &["low", "medium", "high", "xhigh"], floor: Some("low"), can_disable: false, default_level: None, supported: None },
    ]
}

pub fn thinking_aliases() -> BTreeMap<&'static str, &'static str> {
    BTreeMap::from([
        ("off", "none"),
        ("disable", "none"),
        ("disabled", "none"),
        ("false", "none"),
        ("0", "none"),
        ("none", "none"),
        ("minimal", "minimal"),
        ("min", "minimal"),
        ("low", "low"),
        ("med", "medium"),
        ("medium", "medium"),
        ("high", "high"),
        ("max", "high"),
        ("xhigh", "high"),
    ])
}

pub fn tier_default_thinking(tier: &str) -> &'static str {
    match tier {
        "cheap" => "low",
        "balanced" | "auto" | "direct" => "medium",
        "smart" => "high",
        _ => "medium",
    }
}

pub fn nim_orchestrator_policy() -> Value {
    json!({
        "concurrency": 1,
        "cooldown_seconds": 15,
        "per_model_timeout_seconds": 90,
        "fail_closed_on_timeout": true,
        "endpoint_404_models": NVIDIA_ENDPOINT_404_MODELS,
        "slow_streaming_only_models": [
            "moonshotai/kimi-k3.1-pro",
            "minimaxai/minimax-m3.1-flash",
            "z-ai/glm-5.3-flash"
        ]
    })
}

fn spec_from_rule(rule: &Rule) -> Value {
    let supported = rule.supported.unwrap_or(rule.mode != "none");
    let mut obj = json!({
        "vendor": rule.vendor,
        "mode": rule.mode,
        "levels": rule.levels,
        "floor": rule.floor,
        "can_disable": rule.can_disable,
        "supported": supported,
    });
    if let Some(d) = rule.default_level {
        obj["default_level"] = json!(d);
    }
    obj
}

pub fn default_thinking_spec() -> Value {
    json!({"supported": false, "mode": "none", "levels": [], "floor": null, "can_disable": true})
}

pub fn infer_vendor(provider: &str, model: &str, spec: Option<&Value>) -> String {
    if let Some(v) = spec.and_then(|s| s.get("vendor")).and_then(|v| v.as_str()) {
        let t = v.trim();
        if !t.is_empty() {
            return t.to_ascii_lowercase();
        }
    }
    if let Some((head, _)) = model.split_once('/') {
        return head.trim().to_ascii_lowercase();
    }
    let ml = model.to_ascii_lowercase();
    if ml.contains("gemini") || ml.contains("gemma") {
        return "google".into();
    }
    if ml.contains("claude") {
        return "anthropic".into();
    }
    if ml.starts_with("gpt-") || ml.starts_with("o1") || ml.starts_with("o3") || ml.starts_with("o4") {
        return "openai".into();
    }
    if ml.contains("mistral") {
        return "mistralai".into();
    }
    if ml.contains("deepseek") {
        return "deepseek".into();
    }
    if ml.contains("grok") {
        return "x-ai".into();
    }
    if provider.is_empty() { "unknown".into() } else { provider.to_string() }
}

pub fn infer_provider(provider: &str, model: &str, engine: &str, vendor: &str) -> String {
    if !provider.is_empty() {
        return provider.to_string();
    }
    if engine == "goose" {
        if matches!(vendor, "google" | "anthropic" | "openai") {
            return vendor.to_string();
        }
        if model.contains('/') {
            return "nvidia".into();
        }
        return "google".into();
    }
    "native".into()
}

pub fn lookup_cached_model_meta(provider: &str, model: &str, catalog_path: Option<&Path>) -> Option<Value> {
    if provider != "openrouter" {
        return None;
    }
    let cpath = catalog_path.map(Path::to_path_buf).unwrap_or_else(get_catalog_path);
    let text = fs::read_to_string(cpath).ok()?;
    let cached: Value = serde_json::from_str(&text).ok()?;
    let meta_map = cached.get("metadata")?.get("goose/openrouter")?.as_object()?;
    if let Some(entry) = meta_map.get(model) {
        if entry.is_object() {
            return Some(entry.clone());
        }
    }
    let ml = model.to_ascii_lowercase();
    for (k, v) in meta_map {
        if k.to_ascii_lowercase() == ml && v.is_object() {
            return Some(v.clone());
        }
    }
    None
}

pub fn thinking_spec_from_openrouter_meta(model: &str, meta: &Value) -> Value {
    let vendor = model.split_once('/').map(|(h, _)| h.trim().to_ascii_lowercase()).unwrap_or_else(|| "openrouter".into());
    let params: Vec<String> = meta
        .get("supported_parameters")
        .and_then(|v| v.as_array())
        .map(|a| a.iter().filter_map(|p| p.as_str().map(|s| s.to_ascii_lowercase())).collect())
        .unwrap_or_default();
    let reasoning = meta.get("reasoning");
    let has = params.iter().any(|p| p == "reasoning" || p == "reasoning_effort") || reasoning.is_some_and(|r| r.is_object());
    if !has {
        return json!({"vendor": vendor, "supported": false, "mode": "none", "levels": [], "floor": null, "can_disable": true, "source": "openrouter_catalog"});
    }
    let rdict = reasoning.filter(|r| r.is_object());
    let mandatory = rdict.and_then(|r| r.get("mandatory")).and_then(|v| v.as_bool()).unwrap_or(false);
    let aliases = thinking_aliases();
    let mut levels: Vec<String> = Vec::new();
    if let Some(raw) = rdict.and_then(|r| r.get("supported_efforts")).and_then(|v| v.as_array()) {
        if !raw.is_empty() {
            for eff in raw {
                let key = eff.as_str().unwrap_or("").trim().to_ascii_lowercase();
                let e = aliases.get(key.as_str()).copied().unwrap_or(key.as_str()).to_string();
                if !e.is_empty() && !levels.contains(&e) {
                    levels.push(e);
                }
            }
        }
    }
    if levels.is_empty() {
        levels = if mandatory {
            vec!["low".into(), "medium".into(), "high".into()]
        } else {
            vec!["none".into(), "low".into(), "medium".into(), "high".into()]
        };
    }
    let mut can_disable = !mandatory && levels.iter().any(|l| l == "none");
    if !can_disable && levels.iter().any(|l| l == "none") {
        levels.retain(|l| l != "none");
        if levels.is_empty() {
            levels = vec!["low".into(), "medium".into(), "high".into()];
        }
        can_disable = false;
    }
    let floor = if can_disable { "none".to_string() } else { levels.first().cloned().unwrap_or_else(|| "low".into()) };
    json!({"vendor": vendor, "supported": true, "mode": "configurable", "levels": levels, "floor": floor, "can_disable": can_disable, "source": "openrouter_catalog"})
}

pub fn get_model_thinking_spec(provider: &str, model: &str, catalog_path: Option<&Path>) -> Value {
    let mut prov = provider.trim().to_ascii_lowercase();
    let mut raw_mod = model.trim().to_string();
    let mut mod_l = raw_mod.to_ascii_lowercase();
    if mod_l.contains(':') && prov.is_empty() {
        if let Some((p, m)) = raw_mod.split_once(':') {
            prov = p.trim().to_ascii_lowercase();
            raw_mod = m.trim().to_string();
            mod_l = raw_mod.to_ascii_lowercase();
        }
    }
    if prov == "openrouter" {
        if let Some(meta) = lookup_cached_model_meta(&prov, &raw_mod, catalog_path) {
            return thinking_spec_from_openrouter_meta(&raw_mod, &meta);
        }
    }
    for rule in rules() {
        if rule.prov != "*" && rule.prov != prov {
            continue;
        }
        if mod_l.contains(rule.sub) {
            return spec_from_rule(rule);
        }
    }
    default_thinking_spec()
}

pub fn is_llm_proxy_active(provider: &str) -> bool {
    let explicit = env::var("ATOOLS_LLM_PROXY_ACTIVE").unwrap_or_default();
    if !explicit.trim().is_empty() {
        return explicit.trim() == "1";
    }
    if env::var("ATOOLS_LLM_PROXY").ok().as_deref() == Some("0")
        || env::var("ATOOLS_NIM_PROXY").ok().as_deref() == Some("0")
        || env::var("ATOOLS_TEST_MODE").ok().as_deref() == Some("1")
        || env::var_os("PYTEST_CURRENT_TEST").is_some()
    {
        return false;
    }
    if provider != "google_flex" && provider != "gemini_flex" {
        let cfg = crate::model_resolver::discovery::custom_goose_provider_path(&format!("{provider}_proxy"));
        if !cfg.is_file() {
            return false;
        }
    }
    let port: u16 = env::var("LLM_PROXY_PORT")
        .ok()
        .and_then(|s| s.parse().ok())
        .or_else(|| env::var("NIM_PROXY_PORT").ok().and_then(|s| s.parse().ok()))
        .unwrap_or(18432);
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    TcpStream::connect_timeout(&addr, Duration::from_millis(50)).is_ok()
}

pub fn check_engine_thinking_wire(engine: &str, provider: &str, vendor: &str, model: &str, spec: &Value) -> (bool, String) {
    let eng = canonical_engine(Some(engine)).unwrap_or_else(|| if engine.trim().is_empty() { "goose".into() } else { engine.trim().to_ascii_lowercase() });
    let prov = provider.trim().to_ascii_lowercase();
    let ml = model.trim().to_ascii_lowercase();
    let mode = spec.get("mode").and_then(|v| v.as_str()).unwrap_or("none");
    let supported = spec.get("supported").and_then(|v| v.as_bool()).unwrap_or(false);
    if !supported || mode == "none" {
        return (false, format!("{prov}:{model} does not support configurable thinking levels"));
    }
    if mode == "always_on" {
        return (false, format!("{prov}:{model} runs always-on reasoning by default with no configurable thinking level control"));
    }
    if eng == "grok" {
        return (true, String::new());
    }
    if eng != "goose" {
        return (false, format!("engine '{eng}' does not have a verified --thinking wire adapter for {prov}:{model}"));
    }
    if prov == "google" {
        if ml.contains("gemini-4-") || ml.contains("gemini-3") {
            return (true, String::new());
        }
        return (false, format!("upstream Goose 1.61.1 google provider has no verified thinkingConfig wire mapping for {model}"));
    }
    if prov == "anthropic" && vendor == "anthropic" {
        return (true, String::new());
    }
    if prov == "openai" && vendor == "openai" {
        return (true, String::new());
    }
    let proxy_active = is_llm_proxy_active(&prov);
    if prov == "openrouter" {
        if proxy_active {
            return (true, String::new());
        }
        if ml.contains("gemini-4-") {
            return (false, format!("upstream Goose omits reasoning on the wire for openrouter:{model}; enable atools-llm-proxy (ATOOLS_LLM_PROXY_ACTIVE=1) or omit --thinking"));
        }
        if vendor == "anthropic" || vendor == "openai" || ml.contains("gemini-3") {
            return (true, String::new());
        }
        return (false, format!("upstream Goose openrouter provider has no native reasoning wire mapping for {model}; enable atools-llm-proxy"));
    }
    if prov == "nvidia" {
        if proxy_active {
            return (true, String::new());
        }
        return (false, format!("upstream Goose OpenAiCompatibleProvider omits reasoning_effort on /v1/chat/completions for nvidia:{model}; enable atools-llm-proxy (ATOOLS_LLM_PROXY_ACTIVE=1)"));
    }
    if prov == "gemini_flex" || prov == "google_flex" {
        if proxy_active {
            return (true, String::new());
        }
        return (false, format!("{prov}:{model} requires active atools-llm-proxy (ATOOLS_LLM_PROXY_ACTIVE=1) on :18432 to inject serviceTier=flex natively"));
    }
    (false, format!("upstream Goose 1.60.1 provider '{prov}' has no verified thinking wire forwarding for {model}"))
}

fn levels_of(spec: &Value) -> Vec<String> {
    spec.get("levels")
        .and_then(|v| v.as_array())
        .map(|a| a.iter().filter_map(|x| x.as_str().map(|s| s.to_string())).collect())
        .filter(|v: &Vec<String>| !v.is_empty())
        .unwrap_or_else(|| vec!["low".into(), "medium".into(), "high".into()])
}

pub fn resolve_thinking(provider: &str, model: &str, tier: &str, requested: Option<&str>, role: Option<&str>, engine: &str) -> Value {
    let eng = canonical_engine(Some(engine)).unwrap_or_else(|| if engine.trim().is_empty() { "goose".into() } else { engine.trim().to_ascii_lowercase() });
    let mut prov = provider.trim().to_ascii_lowercase();
    let mut model_s = model.trim().to_string();
    if model_s.contains(':') && prov.is_empty() {
        if let Some((p, m)) = model_s.split_once(':') {
            prov = p.trim().to_ascii_lowercase();
            model_s = m.trim().to_string();
        }
    }
    let spec = get_model_thinking_spec(&prov, &model_s, None);
    let vendor = infer_vendor(&prov, &model_s, Some(&spec));
    prov = infer_provider(&prov, &model_s, &eng, &vendor);
    let supported = spec.get("supported").and_then(|v| v.as_bool()).unwrap_or(false);
    let mode = spec.get("mode").and_then(|v| v.as_str()).unwrap_or("none").to_string();
    let raw_req = requested.unwrap_or("").trim().to_ascii_lowercase();
    if !supported || mode == "none" {
        let gap = format!("{prov}:{model_s} does not support thinking levels");
        return json!({
            "engine": eng, "provider": prov, "vendor": vendor, "model": model_s, "mode": mode,
            "thinking": null, "effort": null, "supported": false, "wire_supported": false,
            "fail_fast": !raw_req.is_empty(), "error": if raw_req.is_empty() { "" } else { &gap },
            "clamped": false, "reason": "", "env": {}
        });
    }
    let levels = levels_of(&spec);
    let floor = spec.get("floor").and_then(|v| v.as_str()).unwrap_or(levels.first().map(|s| s.as_str()).unwrap_or("low")).to_string();
    let role_norm = role.unwrap_or("").trim().to_ascii_uppercase();
    let aliases = thinking_aliases();
    let mut norm = if !raw_req.is_empty() {
        if raw_req == "xhigh" && levels.iter().any(|level| level == "xhigh") {
            "xhigh".to_string()
        } else {
            aliases.get(raw_req.as_str()).copied().unwrap_or(raw_req.as_str()).to_string()
        }
    } else if mode == "opt_in" && spec.get("default_level").and_then(|v| v.as_str()).is_some() {
        spec["default_level"].as_str().unwrap_or("none").to_string()
    } else if mode == "always_on" {
        floor.clone()
    } else if role_norm == "L2" {
        "low".into()
    } else if role_norm == "L1" {
        let tier_eff = tier_default_thinking(tier.trim().to_ascii_lowercase().as_str());
        if tier_eff == "low" { "medium".into() } else { tier_eff.into() }
    } else {
        let raw = if tier.trim().is_empty() { "balanced" } else { tier.trim() };
        let key = crate::config::normalize_tier(raw).unwrap_or("balanced");
        tier_default_thinking(key).to_string()
    };
    let mut clamped = false;
    let mut reason = String::new();
    if !levels.iter().any(|l| l == &norm) {
        let can_disable = spec.get("can_disable").and_then(|v| v.as_bool()).unwrap_or(true);
        if norm == "none" && !can_disable {
            norm = floor.clone();
            clamped = true;
            reason = format!("{prov}:{model_s} does not support disabling thinking; clamped to '{floor}'");
        } else if norm == "minimal" && !levels.iter().any(|l| l == "minimal") {
            norm = if levels.iter().any(|l| l == "low") { "low".into() } else { floor.clone() };
            clamped = true;
            reason = format!("{prov}:{model_s} does not support 'minimal'; clamped to '{norm}'");
        } else {
            norm = if levels.iter().any(|l| l == &floor) { floor.clone() } else { levels.first().cloned().unwrap_or_else(|| floor.clone()) };
            clamped = true;
            let shown = if raw_req.is_empty() { norm.clone() } else { raw_req.clone() };
            reason = format!("unsupported thinking level '{shown}' for {prov}:{model_s}; clamped to '{norm}'");
        }
    }
    let (wire_supported, wire_gap) = check_engine_thinking_wire(&eng, &prov, &vendor, &model_s, &spec);
    let fail_fast = !raw_req.is_empty() && !wire_supported;
    let error = if fail_fast { wire_gap } else { String::new() };
    let mut env_map = Map::new();
    if wire_supported {
        env_map.insert("ATOOLS_THINKING".into(), json!(norm));
        if eng == "goose" {
            let effort = if norm == "none" { "off" } else { norm.as_str() };
            env_map.insert("GOOSE_THINKING_EFFORT".into(), json!(effort));
        }
    }
    let mut result = json!({
        "engine": eng, "provider": prov, "vendor": vendor, "model": model_s, "mode": mode,
        "thinking": norm, "effort": norm, "supported": true, "wire_supported": wire_supported,
        "fail_fast": fail_fast, "error": error, "clamped": clamped, "reason": reason, "env": env_map
    });
    if eng == "grok" && !raw_req.is_empty() && wire_supported {
        result["dispatch_model"] = json!(crate::grok_cli::rewrite_grok_model_for_thinking(&model_s, &norm));
        result["override_tier"] = json!("direct");
    }
    result
}

pub fn get_reasoning_capability(provider: &str, model: &str, catalog_path: Option<&Path>) -> Value {
    get_model_thinking_spec(provider, model, catalog_path)
}

pub fn resolve_reasoning_effort(provider: &str, model: &str, tier: &str, requested: Option<&str>, role: Option<&str>, engine: &str) -> Value {
    resolve_thinking(provider, model, tier, requested, role, engine)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_lock::env_guard;

    #[test]
    fn clamps_and_wires_gemini() {
        let _g = env_guard();
        env::set_var("ATOOLS_TEST_MODE", "1");
        let spec = get_model_thinking_spec("google", "gemini-3.8-flash", None);
        assert_eq!(spec["floor"], "low");
        assert_eq!(spec["can_disable"], false);
        let res = resolve_thinking("google", "gemini-3.8-flash", "cheap", Some("none"), None, "goose");
        assert_eq!(res["thinking"], "low");
        assert_eq!(res["clamped"], true);
        assert_eq!(res["wire_supported"], true);
        assert_eq!(res["env"]["GOOSE_THINKING_EFFORT"], "low");
        let l2 = resolve_thinking("", "claude-sonnet-5", "smart", None, Some("L2"), "goose");
        assert_eq!(l2["provider"], "anthropic");
        assert_eq!(l2["thinking"], "low");
        let bolt = resolve_thinking("nvidia", "nemotron-3.5-bolt-e4b", "balanced", Some("high"), None, "goose");
        assert_eq!(bolt["supported"], false);
        assert_eq!(bolt["fail_fast"], true);
        let policy = nim_orchestrator_policy();
        assert_eq!(policy["concurrency"], 1);
        assert!(policy["endpoint_404_models"].as_array().unwrap().len() >= 2);
        env::remove_var("ATOOLS_TEST_MODE");
    }

    #[test]
    fn openrouter_meta_and_proxy_gate() {
        let meta = json!({"supported_parameters": ["reasoning"], "reasoning": {"mandatory": true, "supported_efforts": ["high", "xhigh"]}});
        let spec = thinking_spec_from_openrouter_meta("anthropic/claude", &meta);
        assert_eq!(spec["can_disable"], false);
        let levels = spec["levels"].as_array().unwrap();
        assert!(levels.iter().any(|v| v == "high"));
        let _g = env_guard();
        env::set_var("ATOOLS_LLM_PROXY_ACTIVE", "1");
        let (ok, _) = check_engine_thinking_wire("goose", "nvidia", "nvidia", "mistral-large-4", &get_model_thinking_spec("nvidia", "mistral-large-4", None));
        assert!(ok);
        env::remove_var("ATOOLS_LLM_PROXY_ACTIVE");
        env::set_var("ATOOLS_TEST_MODE", "1");
        let (no, msg) = check_engine_thinking_wire("goose", "nvidia", "nvidia", "mistral-large-4", &get_model_thinking_spec("nvidia", "mistral-large-4", None));
        assert!(!no);
        assert!(msg.contains("llm-proxy"));
        env::remove_var("ATOOLS_TEST_MODE");
    }
}
