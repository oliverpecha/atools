//! Route catalog discovery for provider CLIs and HTTP model lists.

use std::collections::{BTreeMap, BTreeSet};
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::OnceLock;
use regex::Regex;
use serde_json::{Map, Value};

pub const DEFAULT_ROUTE_PRIORITY: &[&str] = &[
    "goose/nvidia",
    "goose/google",
    "grok/native",
    "goose/openrouter",
    "claude/native",
    "codex/native",
];

pub const DEFAULT_CATALOG_TTL_SECONDS: i64 = 3600;

pub fn engine_aliases() -> BTreeMap<&'static str, &'static str> {
    BTreeMap::from([
        ("grok", "grok"),
        ("grok-cli", "grok"),
        ("cursor", "grok"),
        ("cursor-agent", "grok"),
        ("claude", "claude"),
        ("claude-code", "claude"),
        ("codex", "codex"),
        ("openai-codex", "codex"),
        ("agy", "agy"),
        ("google-agy", "agy"),
        ("goose", "goose"),
    ])
}

pub fn provider_env_keys(provider: &str) -> &'static [&'static str] {
    match provider {
        "nvidia" => &["NVIDIA_API_KEY"],
        "google" | "google_flex" | "gemini_flex" => &["GOOGLE_API_KEY", "GEMINI_API_KEY"],
        "openrouter" => &["OPENROUTER_API_KEY"],
        "anthropic" => &["ANTHROPIC_API_KEY"],
        "openai" => &["OPENAI_API_KEY"],
        _ => &[],
    }
}

pub fn cli_binaries(engine: &str) -> &'static [&'static str] {
    match engine {
        "grok" => &["grok"],
        "cursor" => &["cursor-agent", "cursor", "agent"],
        "claude" => &["claude"],
        "codex" => &["codex"],
        "agy" => &["agy"],
        "goose" => &["goose"],
        _ => &[],
    }
}

pub const NVIDIA_ENDPOINT_404_MODELS: &[&str] = &["google/gemma-3-12b-it", "google/gemma-3-4b-it"];

pub fn get_config_path() -> PathBuf {
    for key in ["ATOOLS_CONFIG", "ATOOLS_ROUTER_CONFIG"] {
        if let Some(p) = env::var_os(key) {
            if !p.is_empty() {
                return PathBuf::from(p);
            }
        }
    }
    let nested = home_join(".atools/arouter/config.json");
    if nested.is_file() {
        return nested;
    }
    let legacy = home_join(".atools/arouter-config.json");
    if legacy.is_file() {
        return legacy;
    }
    nested
}

pub fn get_catalog_path() -> PathBuf {
    if let Some(p) = env::var_os("ATOOLS_MODEL_CATALOG") {
        if !p.is_empty() {
            return PathBuf::from(p);
        }
    }
    home_join(".atools/model_catalog.json")
}

pub fn get_env_file_path() -> PathBuf {
    env::var_os("ATOOLS_ENV_FILE")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/root/.env"))
}

fn home_join(rel: &str) -> PathBuf {
    let mut p = env::var_os("HOME").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("."));
    p.push(rel);
    p
}

pub fn canonical_engine(engine: Option<&str>) -> Option<String> {
    let raw = engine?.trim();
    if raw.is_empty() {
        return None;
    }
    let low = raw.to_ascii_lowercase();
    Some(engine_aliases().get(low.as_str()).copied().unwrap_or(low.as_str()).to_string())
}

pub fn load_env_keys(env_file: Option<&Path>) -> BTreeMap<String, String> {
    let mut merged = BTreeMap::new();
    let ef = env_file.map(Path::to_path_buf).unwrap_or_else(get_env_file_path);
    if ef.is_file() {
        if let Ok(text) = fs::read_to_string(&ef) {
            for raw_line in text.lines() {
                let mut line = raw_line.trim().to_string();
                if line.is_empty() || line.starts_with('#') || !line.contains('=') {
                    continue;
                }
                if let Some(rest) = line.strip_prefix("export ") {
                    line = rest.trim().to_string();
                }
                let Some((k, v)) = line.split_once('=') else {
                    continue;
                };
                let key = k.trim();
                let val = v.trim().trim_matches('"').trim_matches('\'');
                if !key.is_empty() && !val.is_empty() {
                    merged.insert(key.to_string(), val.to_string());
                }
            }
        }
    }
    for (k, v) in env::vars() {
        if !v.is_empty() {
            merged.insert(k, v);
        }
    }
    merged
}

pub fn normalize_route_name(route: &str) -> String {
    let low = route.trim().to_ascii_lowercase();
    if low == "cursor/native" || low == "cursor-agent/native" {
        "grok/native".into()
    } else {
        route.to_string()
    }
}

pub fn load_route_priority(config_path: Option<&Path>) -> Vec<String> {
    let cfg_path = config_path.map(Path::to_path_buf).unwrap_or_else(get_config_path);
    if cfg_path.is_file() {
        if let Ok(text) = fs::read_to_string(&cfg_path) {
            if let Ok(data) = serde_json::from_str::<Value>(&text) {
                if let Some(rp) = data.get("route_priority").and_then(|v| v.as_array()) {
                    if rp.iter().all(|x| x.as_str().is_some_and(|s| s.contains('/'))) {
                        let mut out = Vec::new();
                        for item in rp.iter().filter_map(|x| x.as_str()) {
                            let norm = normalize_route_name(item);
                            if !out.iter().any(|existing| existing == &norm) {
                                out.push(norm);
                            }
                        }
                        return out;
                    }
                }
            }
        }
    }
    DEFAULT_ROUTE_PRIORITY.iter().map(|s| (*s).to_string()).collect()
}

pub fn has_provider_key(provider: &str, env_map: &BTreeMap<String, String>) -> Option<String> {
    for key in provider_env_keys(provider) {
        if let Some(val) = env_map.get(*key) {
            let t = val.trim();
            if !t.is_empty() {
                return Some(t.to_string());
            }
        }
    }
    None
}

pub fn find_cli_binary(engine: &str) -> Option<String> {
    let bins = cli_binaries(engine);
    let candidates: Vec<&str> = if bins.is_empty() { vec![engine] } else { bins.to_vec() };
    for cand in candidates {
        if let Ok(out) = Command::new("which").arg(cand).output() {
            if out.status.success() {
                let path = String::from_utf8_lossy(&out.stdout).trim().to_string();
                if !path.is_empty() {
                    return Some(path);
                }
            }
        }
    }
    None
}

fn ansi_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\x1b\[[0-9;]*[A-Za-z]").expect("ansi"))
}

fn model_token_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$").expect("token"))
}

pub fn parse_nvidia_models(data: &Value) -> Vec<String> {
    let items = data.get("data").and_then(|v| v.as_array());
    let mut set = BTreeSet::new();
    if let Some(items) = items {
        for m in items {
            if let Some(id) = m.get("id").and_then(|v| v.as_str()) {
                let id = id.trim();
                if !id.is_empty() && !NVIDIA_ENDPOINT_404_MODELS.iter().any(|b| b.eq_ignore_ascii_case(id)) {
                    set.insert(id.to_string());
                }
            }
        }
    }
    set.into_iter().collect()
}

pub fn parse_google_models(data: &Value) -> Vec<String> {
    let mut models = BTreeSet::new();
    let items = data.get("models").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    for m in items {
        let methods = m.get("supportedGenerationMethods").and_then(|v| v.as_array());
        if let Some(methods) = methods {
            if !methods.is_empty() && !methods.iter().any(|x| x.as_str() == Some("generateContent")) {
                continue;
            }
        }
        let mut name = m.get("name").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
        if let Some(rest) = name.strip_prefix("models/") {
            name = rest.to_string();
        }
        if !name.is_empty() {
            models.insert(name);
        }
    }
    models.into_iter().collect()
}

pub fn parse_openrouter_catalog(data: &Value) -> (Vec<String>, Map<String, Value>) {
    let mut ids = BTreeSet::new();
    let mut meta = Map::new();
    let items = data.get("data").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    for m in items {
        let Some(mid) = m.get("id").and_then(|v| v.as_str()).map(|s| s.trim().to_string()) else {
            continue;
        };
        if mid.is_empty() {
            continue;
        }
        ids.insert(mid.clone());
        let mut entry = Map::new();
        if m.get("context_length").is_some() {
            entry.insert("context_length".into(), m.get("context_length").cloned().unwrap_or(Value::Null));
        }
        if let Some(sp) = m.get("supported_parameters").and_then(|v| v.as_array()) {
            entry.insert(
                "supported_parameters".into(),
                Value::Array(sp.iter().filter_map(|p| p.as_str().map(|s| Value::String(s.to_string()))).collect()),
            );
        }
        if m.get("reasoning").is_some() {
            entry.insert("reasoning".into(), m.get("reasoning").cloned().unwrap_or(Value::Null));
        }
        meta.insert(mid, Value::Object(entry));
    }
    (ids.into_iter().collect(), meta)
}

pub fn parse_id_list(data: &Value) -> Vec<String> {
    let mut set = BTreeSet::new();
    if let Some(items) = data.get("data").and_then(|v| v.as_array()) {
        for m in items {
            if let Some(id) = m.get("id").and_then(|v| v.as_str()) {
                let id = id.trim();
                if !id.is_empty() {
                    set.insert(id.to_string());
                }
            }
        }
    }
    set.into_iter().collect()
}

pub fn parse_cursor_cli_models(stdout: &str) -> Vec<String> {
    let mut models = BTreeSet::new();
    for raw_line in stdout.lines() {
        let line = ansi_re().replace_all(raw_line, "").trim().to_string();
        let low = line.to_ascii_lowercase();
        if line.is_empty() || low.starts_with("available") || low.starts_with("models") || low.starts_with("tip:") || low.starts_with("usage:") {
            continue;
        }
        let token = line.split_whitespace().next().unwrap_or("").trim_matches([',', ':']);
        if model_token_re().is_match(token) {
            models.insert(token.to_string());
        }
    }
    models.into_iter().collect()
}

pub fn custom_goose_provider_path(provider: &str) -> PathBuf {
    let mut cand = home_join(".config/goose/custom_providers");
    cand.push(format!("{provider}.json"));
    if cand.is_file() {
        return cand;
    }
    cand
}

pub fn discover_custom_goose_models(provider: &str, env_map: &BTreeMap<String, String>) -> Option<Vec<String>> {
    let cfg = custom_goose_provider_path(provider);
    if !cfg.is_file() {
        return None;
    }
    let data: Value = fs::read_to_string(&cfg).ok().and_then(|t| serde_json::from_str(&t).ok())?;
    let key_env = data.get("api_key_env").and_then(|v| v.as_str()).unwrap_or("").trim();
    if !key_env.is_empty() && env_map.get(key_env).map(|s| s.is_empty()).unwrap_or(true) {
        return None;
    }
    let mut models = Vec::new();
    if let Some(items) = data.get("models").and_then(|v| v.as_array()) {
        for item in items {
            if let Some(name) = item.get("name").and_then(|v| v.as_str()) {
                if !name.is_empty() {
                    models.push(name.to_string());
                }
            } else if let Some(s) = item.as_str() {
                if !s.is_empty() {
                    models.push(s.to_string());
                }
            }
        }
    }
    Some(models)
}

pub type HttpGet = dyn Fn(&str, &[(&str, &str)]) -> Result<Value, String>;

pub fn discover_route_models_with(route: &str, env_map: &BTreeMap<String, String>, http: &HttpGet) -> Option<Vec<String>> {
    let (engine_raw, provider) = route.split_once('/')?;
    let engine = canonical_engine(Some(engine_raw)).unwrap_or_else(|| engine_raw.to_string());
    if engine == "goose" {
        find_cli_binary("goose")?;
        if provider == "google_flex" || provider == "gemini_flex" {
            if let Some(key) = has_provider_key("google", env_map) {
                let base = http(&format!("https://generativelanguage.googleapis.com/v1beta/models?key={key}"), &[("Accept", "application/json")])
                    .map(|d| parse_google_models(&d))
                    .unwrap_or_default();
                let custom = discover_custom_goose_models(provider, env_map).unwrap_or_default();
                let mut merged = BTreeSet::from_iter(base.iter().cloned());
                for m in &base {
                    if m.starts_with("gemini-") {
                        merged.insert(format!("{m}-flex"));
                    }
                }
                merged.extend(custom);
                return Some(merged.into_iter().collect());
            }
        }
        if let Some(custom) = discover_custom_goose_models(provider, env_map) {
            return Some(custom);
        }
        let api_key = has_provider_key(provider, env_map)?;
        let models = match provider {
            "nvidia" => http("https://integrate.api.nvidia.com/v1/models", &[("Authorization", &format!("Bearer {api_key}")), ("Accept", "application/json")])
                .map(|d| parse_nvidia_models(&d))
                .unwrap_or_default(),
            "google" => http(
                &format!("https://generativelanguage.googleapis.com/v1beta/models?key={api_key}"),
                &[("Accept", "application/json")],
            )
            .map(|d| parse_google_models(&d))
            .unwrap_or_default(),
            "openrouter" => http("https://openrouter.ai/api/v1/models", &[("Authorization", &format!("Bearer {api_key}")), ("Accept", "application/json")])
                .map(|d| parse_openrouter_catalog(&d).0)
                .unwrap_or_default(),
            "anthropic" => http(
                "https://api.anthropic.com/v1/models",
                &[("x-api-key", &api_key), ("anthropic-version", "2023-06-01"), ("Accept", "application/json")],
            )
            .map(|d| parse_id_list(&d))
            .unwrap_or_default(),
            "openai" => http("https://api.openai.com/v1/models", &[("Authorization", &format!("Bearer {api_key}")), ("Accept", "application/json")])
                .map(|d| parse_id_list(&d))
                .unwrap_or_default(),
            _ => Vec::new(),
        };
        return Some(models);
    }
    if engine == "grok" {
        return Some(crate::grok_cli::discover_grok_cli_models());
    }
    let binary = find_cli_binary(&engine)?;
    if engine == "cursor" {
        let out = Command::new(&binary).arg("--list-models").output().ok()?;
        if !out.status.success() {
            return Some(Vec::new());
        }
        return Some(parse_cursor_cli_models(&String::from_utf8_lossy(&out.stdout)));
    }
    if engine == "claude" {
        let Some(api_key) = has_provider_key("anthropic", env_map) else {
            return Some(Vec::new());
        };
        return Some(
            http(
                "https://api.anthropic.com/v1/models",
                &[("x-api-key", &api_key), ("anthropic-version", "2023-06-01"), ("Accept", "application/json")],
            )
            .map(|d| parse_id_list(&d))
            .unwrap_or_default(),
        );
    }
    if engine == "codex" {
        let Some(api_key) = has_provider_key("openai", env_map) else {
            return Some(Vec::new());
        };
        return Some(
            http("https://api.openai.com/v1/models", &[("Authorization", &format!("Bearer {api_key}")), ("Accept", "application/json")])
                .map(|d| parse_id_list(&d))
                .unwrap_or_default(),
        );
    }
    Some(Vec::new())
}

pub fn http_get_json(url: &str, headers: &[(&str, &str)]) -> Result<Value, String> {
    let mut cmd = Command::new("curl");
    cmd.args(["-fsS", "--max-time", "8", url]);
    for (k, v) in headers {
        cmd.arg("-H").arg(format!("{k}: {v}"));
    }
    let out = cmd.output().map_err(|e| e.to_string())?;
    if !out.status.success() {
        return Err(String::from_utf8_lossy(&out.stderr).to_string());
    }
    serde_json::from_slice(&out.stdout).map_err(|e| e.to_string())
}

pub fn discover_route_models(route: &str, env_map: &BTreeMap<String, String>) -> Option<Vec<String>> {
    discover_route_models_with(route, env_map, &http_get_json)
}

pub use super::catalog::load_or_refresh_catalog;

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn parsers_and_env_and_priority() {
        let nvidia = parse_nvidia_models(&json!({"data": [{"id": "a/b"}, {"id": "google/gemma-3-4b-it"}, {"id": ""}]}));
        assert_eq!(nvidia, vec!["a/b".to_string()]);
        let google = parse_google_models(&json!({"models": [
            {"name": "models/gemini-3", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/skip", "supportedGenerationMethods": ["embedContent"]}
        ]}));
        assert_eq!(google, vec!["gemini-3".to_string()]);
        let (ids, meta) = parse_openrouter_catalog(&json!({"data": [{"id": "google/gemini-3", "reasoning": {"mandatory": false}, "supported_parameters": ["reasoning"]}]}));
        assert_eq!(ids, vec!["google/gemini-3".to_string()]);
        assert!(meta.contains_key("google/gemini-3"));
        let cursor = parse_cursor_cli_models("\u{1b}[31mavailable models\ngpt-5 - GPT\nauto - Auto\n");
        assert_eq!(cursor, vec!["auto".to_string(), "gpt-5".to_string()]);
        let dir = std::env::temp_dir().join(format!("mr-env-{}", std::process::id()));
        let _ = fs::create_dir_all(&dir);
        let envf = dir.join("e.env");
        fs::write(&envf, "export FOO=\"bar\"\n# c\nBAZ=\n").unwrap();
        let map = load_env_keys(Some(&envf));
        assert_eq!(map.get("FOO").map(String::as_str), Some("bar"));
        let cfg = dir.join("c.json");
        fs::write(&cfg, r#"{"route_priority":["goose/google","cursor/native"]}"#).unwrap();
        assert_eq!(load_route_priority(Some(&cfg)), vec!["goose/google".to_string(), "grok/native".to_string()]);
        fs::write(&cfg, r#"{"route_priority":["goose/google","cursor/native","grok/native"]}"#).unwrap();
        assert_eq!(load_route_priority(Some(&cfg)), vec!["goose/google".to_string(), "grok/native".to_string()]);
        assert_eq!(canonical_engine(Some("Claude-Code")).as_deref(), Some("claude"));
        assert_eq!(canonical_engine(Some("cursor")).as_deref(), Some("grok"));
        assert!(canonical_engine(None).is_none());
        let _ = fs::remove_dir_all(&dir);
    }
}
