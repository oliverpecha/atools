//! Deterministic `resolved_family` mapper (Q1) and D-61 audit fields.

use serde_json::{json, Map, Value};

use atools_core::labels::label_depth_level;

const ROUTE_PREFIXES: &[&str] = &[
    "openrouter:",
    "google_flex:",
    "gemini_flex:",
    "google:",
    "nvidia:",
    "anthropic:",
    "openai:",
    "native:",
];

const VENDOR_PREFIXES: &[&str] = &[
    "anthropic/",
    "google/",
    "meta-llama/",
    "mistralai/",
    "deepseek/",
    "qwen/",
    "x-ai/",
];

fn strip_model_prefixes(model: &str) -> String {
    let mut s = model.trim().to_string();
    let lower = s.to_ascii_lowercase();
    for prefix in ROUTE_PREFIXES {
        if lower.starts_with(prefix) {
            s = s[prefix.len()..].to_string();
            break;
        }
    }
    let lower = s.to_ascii_lowercase();
    for prefix in VENDOR_PREFIXES {
        if lower.starts_with(prefix) {
            s = s[prefix.len()..].to_string();
            break;
        }
    }
    s.trim().to_string()
}

fn family_from_prefix(bare: &str) -> Option<&'static str> {
    if bare.starts_with("claude") {
        return Some("anthropic");
    }
    if bare.starts_with("gemini") || bare.starts_with("gemma") {
        return Some("google");
    }
    if bare.starts_with("grok") {
        return Some("xai");
    }
    if bare.starts_with("gpt")
        || bare.starts_with("o1")
        || bare.starts_with("o3")
        || bare.starts_with("o4")
        || bare.starts_with("codex")
        || bare.starts_with("chatgpt")
    {
        return Some("openai");
    }
    if bare.starts_with("mistral") || bare.starts_with("codestral") || bare.starts_with("ministral") || bare.starts_with("pixtral")
    {
        return Some("mistral");
    }
    if bare.starts_with("deepseek") {
        return Some("deepseek");
    }
    if bare.starts_with("qwen") || bare.starts_with("qwq") {
        return Some("qwen");
    }
    if bare.starts_with("llama") {
        return Some("meta");
    }
    None
}

fn family_from_substring(bare: &str) -> Option<&'static str> {
    if bare.contains("claude") {
        return Some("anthropic");
    }
    if bare.contains("gemini") || bare.contains("gemma") {
        return Some("google");
    }
    if bare.contains("grok") {
        return Some("xai");
    }
    if bare.contains("chatgpt") || bare.contains("codex") || bare.contains("gpt-") {
        return Some("openai");
    }
    if bare.contains("mistral") || bare.contains("codestral") || bare.contains("ministral") || bare.contains("pixtral") {
        return Some("mistral");
    }
    if bare.contains("deepseek") {
        return Some("deepseek");
    }
    if bare.contains("qwen") || bare.contains("qwq") {
        return Some("qwen");
    }
    if bare.contains("llama") {
        return Some("meta");
    }
    None
}

fn family_from_bare_slug(bare: &str) -> Option<&'static str> {
    family_from_prefix(bare).or_else(|| family_from_substring(bare))
}

fn family_from_engine(engine: &str) -> Option<&'static str> {
    match engine.trim().to_ascii_lowercase().as_str() {
        "grok" | "cursor" | "grok-cli" | "cursor-agent" => Some("xai"),
        "claude" | "claude-code" => Some("anthropic"),
        "codex" | "openai-codex" => Some("openai"),
        "vibe" | "mistral-vibe" => Some("mistral"),
        "agy" | "google-agy" => Some("google"),
        _ => None,
    }
}

pub fn resolved_family(model: &str, engine: &str) -> String {
    let bare = strip_model_prefixes(model).to_ascii_lowercase();
    if let Some(fam) = family_from_bare_slug(&bare) {
        return fam.to_string();
    }
    if bare.is_empty() || bare == "default" || bare == "auto" {
        if let Some(fam) = family_from_engine(engine) {
            return fam.to_string();
        }
    }
    "unknown".into()
}

pub fn execution_class_for_session(session_name: &str, explicit_class: Option<&str>, subworker_active: Option<bool>) -> String {
    let raw = explicit_class.unwrap_or("").trim().to_ascii_uppercase();
    if matches!(raw.as_str(), "L0" | "L1" | "L2") {
        return raw;
    }
    let sub = subworker_active.unwrap_or_else(|| {
        std::env::var("ATOOLS_SUBWORKER_ACTIVE").ok().as_deref() == Some("1")
            || std::env::var("ATOOLS_ROLE").ok().as_deref().is_some_and(|r| r.trim().eq_ignore_ascii_case("subworker"))
    });
    let level = label_depth_level(session_name);
    if sub || level.is_some_and(|n| n >= 2) {
        return "L2".into();
    }
    if level == Some(0) {
        return "L0".into();
    }
    "L1".into()
}

pub fn d61_audit_fields(session_name: &str, model: &str, engine: &str) -> Map<String, Value> {
    let env_class = std::env::var("ATOOLS_EXECUTION_CLASS").ok();
    let class = execution_class_for_session(session_name, env_class.as_deref(), None);
    let mut map = Map::new();
    map.insert("resolved_engine".into(), json!(engine));
    map.insert("resolved_model".into(), json!(model));
    map.insert("resolved_family".into(), json!(resolved_family(model, engine)));
    map.insert("execution_class".into(), json!(class));
    map
}

pub fn inject_d61_fields(data: &mut Value, session_name: &str, model: &str, engine: &str) {
    let fields = d61_audit_fields(session_name, model, engine);
    if let Some(obj) = data.as_object_mut() {
        for (k, v) in fields {
            obj.entry(k).or_insert(v);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_lock::env_guard;

    #[test]
    fn q1_mapper_routes_defaults_and_unknown() {
        assert_eq!(resolved_family("openrouter:anthropic/claude-sonnet-4", "goose"), "anthropic");
        assert_eq!(resolved_family("google_flex:gemini-2.5-pro", "goose"), "google");
        assert_eq!(resolved_family("nvidia:mistralai/mistral-large", "goose"), "mistral");
        assert_eq!(resolved_family("default", "grok"), "xai");
        assert_eq!(resolved_family("auto", "cursor"), "xai");
        assert_eq!(resolved_family("", "claude-code"), "anthropic");
        assert_eq!(resolved_family("default", "codex"), "openai");
        assert_eq!(resolved_family("auto", "vibe"), "mistral");
        assert_eq!(resolved_family("default", "agy"), "google");
        assert_eq!(resolved_family("weird-vendor-xyz", "goose"), "unknown");
        assert_eq!(resolved_family("gpt-4.1", "goose"), "openai");
        assert_eq!(resolved_family("llama-3.1-70b", "goose"), "meta");
        assert_eq!(resolved_family("nvidia:nvidia/llama-3.1-nemotron-70b", "goose"), "meta");
        assert_eq!(resolved_family("weird-vendor-foo1", "goose"), "unknown");
        assert_eq!(resolved_family("qwen2.5-coder", "goose"), "qwen");
        assert_eq!(resolved_family("deepseek-chat", "goose"), "deepseek");
        assert_eq!(resolved_family("grok-4.7", "goose"), "xai");
    }

    #[test]
    fn d61_fields_from_label_and_env() {
        let _g = env_guard();
        std::env::remove_var("ATOOLS_SUBWORKER_ACTIVE");
        std::env::remove_var("ATOOLS_EXECUTION_CLASS");
        let fields = d61_audit_fields("job-L2", "openrouter:anthropic/claude-3-haiku", "goose");
        assert_eq!(fields["resolved_engine"], json!("goose"));
        assert_eq!(fields["resolved_model"], json!("openrouter:anthropic/claude-3-haiku"));
        assert_eq!(fields["resolved_family"], json!("anthropic"));
        assert_eq!(fields["execution_class"], json!("L2"));
        std::env::set_var("ATOOLS_EXECUTION_CLASS", "L0");
        let fields = d61_audit_fields("plain", "default", "grok");
        assert_eq!(fields["execution_class"], json!("L0"));
        assert_eq!(fields["resolved_family"], json!("xai"));
        std::env::remove_var("ATOOLS_EXECUTION_CLASS");
    }
}
