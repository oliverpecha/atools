//! Endpoint resolution and chat-completion payload for `direct_openai_sse`.

use serde_json::{json, Map, Value};

use crate::schema::{RunSpec, SuiteConfig};
use crate::util::{num_f, num_i, obj_pairs, py_float, py_int, py_str, py_truthy};

pub(super) fn build_payload(
    suite: &SuiteConfig,
    spec: &RunSpec,
    prompt: &str,
    model_id: &str,
) -> Result<Value, String> {
    let mut messages = Vec::new();
    if !suite.system_prompt.is_empty() {
        messages.push(obj_pairs(vec![
            ("role", Value::String("system".into())),
            ("content", Value::String(suite.system_prompt.clone())),
        ]));
    }
    messages.push(obj_pairs(vec![
        ("role", Value::String("user".into())),
        ("content", Value::String(prompt.to_string())),
    ]));
    let max_tokens = int_param(spec, "max_tokens", 65536)?;
    let temp_default = json!(0.2);
    let temperature = py_float(spec.params.get("temperature").unwrap_or(&temp_default))?;
    let mut payload = Map::new();
    payload.insert("model".into(), Value::String(model_id.to_string()));
    payload.insert("messages".into(), Value::Array(messages));
    payload.insert("max_tokens".into(), num_i(max_tokens));
    payload.insert("temperature".into(), num_f(temperature));
    payload.insert("stream".into(), Value::Bool(true));
    payload.insert(
        "stream_options".into(),
        obj_pairs(vec![("include_usage", Value::Bool(true))]),
    );
    if let Some(v) = spec.params.get("reasoning_effort") {
        payload.insert("reasoning_effort".into(), v.clone());
    }
    if let Some(Value::Object(obj)) = spec.params.get("chat_template_kwargs") {
        payload.insert("chat_template_kwargs".into(), Value::Object(obj.clone()));
    }
    if let Some(Value::Object(extra)) = spec.params.get("extra_body") {
        for (k, v) in extra {
            payload.insert(k.clone(), v.clone());
        }
    }
    Ok(Value::Object(payload))
}

pub(crate) fn resolve_endpoint(spec: &RunSpec) -> (String, String, String, Vec<String>) {
    let (provider, model_id) = if let Some((prov, rest)) = spec.model.split_once(':') {
        (prov.to_string(), rest.to_string())
    } else {
        let prov = spec
            .params
            .get("provider")
            .filter(|v| py_truthy(v))
            .map(py_str)
            .unwrap_or_else(|| "nvidia".into());
        (prov, spec.model.clone())
    };
    let (default_url, default_envs) = provider_defaults(&provider);
    let explicit = spec
        .params
        .get("api_url")
        .filter(|v| py_truthy(v))
        .or_else(|| spec.params.get("api_base").filter(|v| py_truthy(v)));
    let api_url = match explicit {
        Some(v) => normalize_chat_url(&py_str(v)),
        None => default_url,
    };
    let env_names = match spec.params.get("api_key_envs") {
        Some(Value::Array(items)) if !items.is_empty() => items.iter().map(py_str).collect(),
        _ => default_envs,
    };
    (provider, api_url, model_id, env_names)
}

fn provider_defaults(provider: &str) -> (String, Vec<String>) {
    match provider {
        "nvidia" => (
            "https://integrate.api.nvidia.com/v1/chat/completions".into(),
            vec!["NVIDIA_API_KEY".into(), "NGC_API_KEY".into()],
        ),
        "openrouter" => (
            "https://openrouter.ai/api/v1/chat/completions".into(),
            vec!["OPENROUTER_API_KEY".into()],
        ),
        "openai" => (
            "https://api.openai.com/v1/chat/completions".into(),
            vec!["OPENAI_API_KEY".into()],
        ),
        "ollama" => ("http://127.0.0.1:11434/v1/chat/completions".into(), vec![]),
        "vllm" => ("http://127.0.0.1:8000/v1/chat/completions".into(), vec![]),
        other => (
            String::new(),
            vec![format!("{}_API_KEY", other.to_uppercase())],
        ),
    }
}

fn normalize_chat_url(raw: &str) -> String {
    let u = raw.trim().trim_end_matches('/');
    if u.is_empty() {
        return String::new();
    }
    if u.ends_with("/chat/completions") {
        u.to_string()
    } else if u.ends_with("/v1") {
        format!("{u}/chat/completions")
    } else {
        format!("{u}/v1/chat/completions")
    }
}

pub(super) fn int_param(spec: &RunSpec, key: &str, default: i64) -> Result<i64, String> {
    match spec.params.get(key) {
        None => Ok(default),
        Some(v) => py_int(v),
    }
}
