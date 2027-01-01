//! Localhost LLM proxy: path routing, pre-first-byte retries, reasoning injection.

pub mod forward;
pub mod inbound;
pub mod sentinel;
pub mod server;

use std::collections::BTreeMap;
use std::env;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::PathBuf;
use std::sync::{Mutex, OnceLock};
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{json, Value};

pub const VALID_EFFORTS: &[&str] = &["none", "minimal", "low", "medium", "high", "xhigh", "max"];
pub const RETRYABLE_STATUSES: &[u16] = &[429, 502, 503, 504, 529];
pub const DEFAULT_BACKOFF: [f64; 5] = [15.0, 30.0, 60.0, 90.0, 120.0];
pub const MAX_TOTAL_BACKOFF: f64 = 360.0;

#[derive(Clone, Debug)]
pub struct UpstreamConfig {
    pub name: String,
    pub base_url: String,
    pub max_concurrency: usize,
    pub thinking_style: String,
}

#[derive(Clone, Debug)]
pub struct ProxyRuntime {
    pub upstreams: BTreeMap<String, UpstreamConfig>,
    pub log_path: PathBuf,
    pub stream_idle_timeout: f64,
    pub upstream_timeout: f64,
    pub backoff: Vec<f64>,
    pub bind_host: String,
    pub bind_port: u16,
}

fn state() -> &'static Mutex<ProxyRuntime> {
    static RT: OnceLock<Mutex<ProxyRuntime>> = OnceLock::new();
    RT.get_or_init(|| Mutex::new(default_runtime()))
}

pub fn with_runtime<T>(f: impl FnOnce(&ProxyRuntime) -> T) -> T {
    let guard = state().lock().unwrap_or_else(|e| e.into_inner());
    f(&guard)
}

pub fn configure_runtime(update: impl FnOnce(&mut ProxyRuntime)) {
    let mut guard = state().lock().unwrap_or_else(|e| e.into_inner());
    update(&mut guard);
}

fn env_or(keys: &[&str], default: &str) -> String {
    for k in keys {
        if let Ok(v) = env::var(k) {
            if !v.is_empty() {
                return v;
            }
        }
    }
    default.to_string()
}

fn env_f64(keys: &[&str], default: f64) -> f64 {
    for key in keys {
        if let Ok(v) = env::var(key) {
            if let Ok(parsed) = v.trim().parse::<f64>() {
                return parsed;
            }
        }
    }
    default
}

/// Finite upstream budget in `0.2..=86_400` seconds. Non-finite values use 300s.
pub fn sanitize_upstream_timeout(secs: f64) -> f64 {
    if secs.is_finite() {
        secs.clamp(0.2, 86_400.0)
    } else {
        300.0
    }
}

/// Finite SSE idle budget in `0.0..=86_400` seconds. Non-finite values use 180s.
pub fn sanitize_idle_timeout(secs: f64) -> f64 {
    if secs.is_finite() {
        secs.clamp(0.0, 86_400.0)
    } else {
        180.0
    }
}

fn google_flex_base_url() -> String {
    if let Ok(v) = env::var("LLM_PROXY_GOOGLE_FLEX_UPSTREAM") {
        let trimmed = v.trim();
        if !trimmed.is_empty() {
            return trimmed.to_string();
        }
    }
    if let Ok(v) = env::var("GOOGLE_HOST") {
        let trimmed = v.trim().trim_end_matches('/');
        let local = trimmed.contains("127.0.0.1")
            || trimmed.contains("localhost")
            || trimmed.contains("/google_flex")
            || trimmed.contains("/gemini");
        if trimmed.starts_with("https://") && !local {
            return trimmed.to_string();
        }
    }
    let host = format!("{}.{}.{}", "generativelanguage", "googleapis", "com");
    format!("https://{host}")
}

pub fn default_runtime() -> ProxyRuntime {
    let nim_url = env_or(&["LLM_PROXY_NVIDIA_UPSTREAM", "NIM_PROXY_UPSTREAM"], "https://integrate.api.nvidia.com");
    let nim_conc = env_or(&["LLM_PROXY_NVIDIA_MAX_CONCURRENCY", "NIM_PROXY_MAX_CONCURRENCY"], "2").parse().unwrap_or(2);
    let or_url = env_or(&["LLM_PROXY_OPENROUTER_UPSTREAM"], "https://openrouter.ai/api");
    let or_conc = env_or(&["LLM_PROXY_OPENROUTER_MAX_CONCURRENCY"], "8").parse().unwrap_or(8);
    let google = google_flex_base_url();
    let gconc = env_or(&["LLM_PROXY_GOOGLE_FLEX_MAX_CONCURRENCY"], "8").parse().unwrap_or(8);
    let mut upstreams = BTreeMap::new();
    for (name, url, conc, style) in [
        ("nvidia", nim_url.clone(), nim_conc, "openai"),
        ("openrouter", or_url, or_conc, "openrouter"),
        ("google_flex", google.clone(), gconc, "google_native_flex"),
        ("gemini_flex", google, gconc, "google_native_flex"),
    ] {
        upstreams.insert(
            name.to_string(),
            UpstreamConfig { name: name.into(), base_url: url, max_concurrency: conc, thinking_style: style.into() },
        );
    }
    if let Ok(raw) = env::var("LLM_PROXY_UPSTREAMS") {
        if let Ok(parsed) = serde_json::from_str::<Value>(raw.trim()) {
            if let Some(obj) = parsed.as_object() {
                for (name, cfg) in obj {
                    let base = cfg.get("base_url").and_then(|v| v.as_str()).unwrap_or("").to_string();
                    if base.is_empty() {
                        continue;
                    }
                    upstreams.insert(
                        name.clone(),
                        UpstreamConfig {
                            name: name.clone(),
                            base_url: base,
                            max_concurrency: usize::try_from(cfg.get("max_concurrency").and_then(|v| v.as_u64()).unwrap_or(4)).unwrap_or(usize::MAX),
                            thinking_style: cfg.get("thinking_style").and_then(|v| v.as_str()).unwrap_or("openai").to_string(),
                        },
                    );
                }
            }
        }
    }
    ProxyRuntime {
        upstreams,
        log_path: PathBuf::from(env_or(&["LLM_PROXY_LOG", "NIM_PROXY_LOG"], "/var/log/atools/llm_proxy.jsonl")),
        stream_idle_timeout: sanitize_idle_timeout(env_f64(&["LLM_PROXY_STREAM_IDLE_TIMEOUT"], 180.0)),
        upstream_timeout: sanitize_upstream_timeout(env_f64(&["LLM_PROXY_UPSTREAM_TIMEOUT", "NIM_PROXY_UPSTREAM_TIMEOUT"], 300.0)),
        backoff: DEFAULT_BACKOFF.to_vec(),
        bind_host: env_or(&["LLM_PROXY_HOST", "NIM_PROXY_HOST"], "127.0.0.1"),
        bind_port: env_or(&["LLM_PROXY_PORT", "NIM_PROXY_PORT"], "18432").parse().unwrap_or(18432),
    }
}

pub fn parse_base(url: &str) -> (String, String, u16, String) {
    let trimmed = url.trim().trim_end_matches('/');
    let (scheme, rest) = trimmed.split_once("://").unwrap_or(("http", trimmed));
    let (hostport, path) = match rest.find('/') {
        Some(i) => (&rest[..i], rest[i..].to_string()),
        None => (rest, String::new()),
    };
    let (host, port) = if let Some((h, p)) = hostport.rsplit_once(':') {
        if h.contains(']') || p.chars().all(|c| c.is_ascii_digit()) {
            (h.to_string(), p.parse().unwrap_or(if scheme == "https" { 443 } else { 80 }))
        } else {
            (hostport.to_string(), if scheme == "https" { 443 } else { 80 })
        }
    } else {
        (hostport.to_string(), if scheme == "https" { 443 } else { 80 })
    };
    (scheme.to_string(), host, port, path.trim_end_matches('/').to_string())
}

pub fn resolve_route(path: &str, upstreams: &BTreeMap<String, UpstreamConfig>) -> (Option<UpstreamConfig>, String, String) {
    let clean = if path.starts_with('/') { path.to_string() } else { format!("/{path}") };
    let parts: Vec<&str> = clean.trim_start_matches('/').split('/').filter(|p| !p.is_empty()).collect();
    if let Some(raw_name) = parts.first() {
        let routed = if upstreams.contains_key(*raw_name) {
            *raw_name
        } else if matches!(*raw_name, "gemini" | "google") {
            "google_flex"
        } else {
            *raw_name
        };
        if let Some(up) = upstreams.get(routed) {
            let mut rest = &parts[1..];
            let mut effort = String::new();
            if rest.len() >= 2 && rest[0] == "effort" && VALID_EFFORTS.contains(&rest[1].to_ascii_lowercase().as_str()) {
                effort = rest[1].to_ascii_lowercase();
                rest = &rest[2..];
            }
            let rel = format!("/{}", rest.join("/"));
            let base = parse_base(&up.base_url).3;
            let upstream_path = if rel == "/" { base.clone() } else { format!("{base}{rel}") };
            return (Some(up.clone()), if upstream_path.is_empty() { "/".into() } else { upstream_path }, effort);
        }
    }
    if clean == "/v1" || clean.starts_with("/v1/") {
        if let Some(up) = upstreams.get("nvidia") {
            let base = parse_base(&up.base_url).3;
            return (Some(up.clone()), format!("{base}{clean}"), String::new());
        }
    }
    (None, clean, String::new())
}

fn ensure_thinking_level(obj: &mut Value, level: &str) {
    if level.is_empty() {
        return;
    }
    let Some(root) = obj.as_object_mut() else {
        return;
    };
    let gen_slot = root.entry("generationConfig").or_insert_with(|| json!({}));
    if !gen_slot.is_object() {
        *gen_slot = json!({});
    }
    let Some(gen) = gen_slot.as_object_mut() else {
        return;
    };
    let think_slot = gen.entry("thinkingConfig").or_insert_with(|| json!({}));
    if !think_slot.is_object() {
        *think_slot = json!({});
    }
    let Some(think) = think_slot.as_object_mut() else {
        return;
    };
    let existing = think.get("thinkingLevel").and_then(|v| v.as_str()).unwrap_or("");
    if existing.is_empty() {
        think.insert("thinkingLevel".to_string(), json!(level));
    }
}

pub fn maybe_inject_thinking(body: &[u8], upstream_path: &str, thinking_style: &str, effort: &str) -> (Vec<u8>, String, String) {
    if body.is_empty() {
        return (body.to_vec(), String::new(), String::new());
    }
    let Ok(mut obj) = serde_json::from_slice::<Value>(body) else {
        return (body.to_vec(), String::new(), String::new());
    };
    if !obj.is_object() {
        return (body.to_vec(), String::new(), String::new());
    }
    let mut model = obj.get("model").and_then(|v| v.as_str()).unwrap_or("").to_string();
    let eff = effort.trim().to_ascii_lowercase();
    if thinking_style == "google_native_flex" && (upstream_path.contains(":generateContent") || upstream_path.contains(":streamGenerateContent")) {
        let m_part = upstream_path.split_once("/models/").map(|(_, rest)| rest.split_once(':').map(|(m, _)| m).unwrap_or(rest)).unwrap_or("");
        model = if let Some(stripped) = m_part.strip_suffix("-flex") { stripped.to_string() } else { m_part.to_string() };
        obj["serviceTier"] = json!("flex");
        let t_lvl = obj
            .get("generationConfig")
            .and_then(|g| g.get("thinkingConfig"))
            .and_then(|t| t.get("thinkingLevel"))
            .and_then(|v| v.as_str())
            .unwrap_or("");
        let injected = if t_lvl.is_empty() { if eff.is_empty() { "native".into() } else { eff.clone() } } else { t_lvl.to_ascii_lowercase() };
        if t_lvl.is_empty() && !eff.is_empty() {
            ensure_thinking_level(&mut obj, &eff);
        }
        let bytes = serde_json::to_vec(&obj).unwrap_or_else(|_| body.to_vec());
        return (bytes, model, injected);
    }
    let mut injected = String::new();
    if upstream_path.trim_end_matches('/').ends_with("/chat/completions") && VALID_EFFORTS.contains(&eff.as_str()) {
        if thinking_style == "openrouter" && obj.get("reasoning").is_none() {
            obj["reasoning"] = json!({"effort": eff});
            injected = eff.clone();
        } else if thinking_style == "openai" && obj.get("reasoning_effort").is_none() {
            obj["reasoning_effort"] = json!(eff);
            injected = eff;
        }
    }
    if !injected.is_empty() {
        let bytes = serde_json::to_vec(&obj).unwrap_or_else(|_| body.to_vec());
        return (bytes, model, injected);
    }
    (body.to_vec(), model, String::new())
}

pub fn has_substantive_sse_payload(chunk: &[u8]) -> bool {
    for raw in chunk.split(|b| *b == b'\n') {
        let line = trim_ascii(raw);
        if line.is_empty() || line.first() == Some(&b':') {
            continue;
        }
        return true;
    }
    false
}

fn trim_ascii(bytes: &[u8]) -> &[u8] {
    let start = bytes.iter().position(|b| !b.is_ascii_whitespace()).unwrap_or(bytes.len());
    let end = bytes.iter().rposition(|b| !b.is_ascii_whitespace()).map(|i| i + 1).unwrap_or(start);
    &bytes[start..end]
}

pub fn parse_retry_after(headers: &[(String, String)]) -> Option<f64> {
    for (k, v) in headers {
        if k.eq_ignore_ascii_case("retry-after") {
            return v.trim().parse::<f64>().ok().map(|val| val.clamp(1.0, 180.0));
        }
    }
    None
}

/// `Some(wait)` when another pre-first-byte attempt should be scheduled.
pub fn next_backoff(attempt: usize, retry_after: Option<f64>, backoff: &[f64], backoff_total: f64, jitter: f64) -> Option<f64> {
    if attempt >= backoff.len() {
        return None;
    }
    let base = retry_after.unwrap_or(backoff[attempt]);
    let wait = (base * jitter * 100.0).round() / 100.0;
    if backoff_total + wait > MAX_TOTAL_BACKOFF {
        None
    } else {
        Some(wait)
    }
}

pub fn filtered_req_headers(raw: &[(String, String)], host: &str) -> Vec<(String, String)> {
    let skip = ["host", "content-length", "connection", "transfer-encoding", "accept-encoding", "x-atools-reasoning-effort"];
    let mut out = Vec::new();
    for (k, v) in raw {
        if skip.iter().any(|s| k.eq_ignore_ascii_case(s)) {
            continue;
        }
        out.push((k.clone(), v.clone()));
    }
    out.push(("Host".into(), host.into()));
    out.push(("Accept-Encoding".into(), "identity".into()));
    out
}

fn log_lock() -> &'static Mutex<()> {
    static L: OnceLock<Mutex<()>> = OnceLock::new();
    L.get_or_init(|| Mutex::new(()))
}

pub fn log_event(record: &mut Value) {
    let ts = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    let formatted = chrono_like(ts);
    if let Some(obj) = record.as_object_mut() {
        obj.insert("ts".into(), json!(formatted));
    }
    let line = serde_json::to_string(record).unwrap_or_else(|_| "{}".into());
    let path = with_runtime(|rt| rt.log_path.clone());
    let _guard = log_lock().lock().unwrap_or_else(|e| e.into_inner());
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    if let Ok(mut fp) = OpenOptions::new().create(true).append(true).open(&path) {
        let _ = writeln!(fp, "{line}");
    }
}

fn chrono_like(secs: u64) -> String {
    // UTC timestamp YYYY-MM-DDTHH:MM:SSZ without extra crates.
    let days = secs / 86400;
    let tod = secs % 86400;
    let hh = tod / 3600;
    let mm = (tod % 3600) / 60;
    let ss = tod % 60;
    let (y, m, d) = civil_from_days(days as i64);
    format!("{y:04}-{m:02}-{d:02}T{hh:02}:{mm:02}:{ss:02}Z")
}

fn civil_from_days(z: i64) -> (i64, u32, u32) {
    let z = z + 719468;
    let era = if z >= 0 { z } else { z - 146096 } / 146097;
    let doe = (z - era * 146097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let y = yoe as i64 + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = if m <= 2 { y + 1 } else { y };
    (y, m as u32, d as u32)
}

pub fn health_body() -> Vec<u8> {
    with_runtime(|rt| {
        let names: Vec<&str> = rt.upstreams.keys().map(|s| s.as_str()).collect();
        let payload = json!({
            "ok": true,
            "service": "atools-llm-proxy",
            "upstreams": names,
            "stream_idle_timeout_sec": rt.stream_idle_timeout,
        });
        format!("{payload}\n").into_bytes()
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn route_inject_retry_and_sse() {
        let rt = default_runtime();
        let (up, path, effort) = resolve_route("/openrouter/effort/High/v1/chat/completions", &rt.upstreams);
        assert_eq!(up.unwrap().name, "openrouter");
        assert!(path.ends_with("/v1/chat/completions"));
        assert_eq!(effort, "high");
        let (up, path, _) = resolve_route("/v1/models", &rt.upstreams);
        assert_eq!(up.unwrap().name, "nvidia");
        assert!(path.ends_with("/v1/models"));
        assert!(resolve_route("/nope", &rt.upstreams).0.is_none());
        let (body, model, inj) = maybe_inject_thinking(br#"{"model":"m"}"#, "/v1/chat/completions", "openai", "low");
        let v: Value = serde_json::from_slice(&body).unwrap();
        assert_eq!(v["reasoning_effort"], "low");
        assert_eq!(model, "m");
        assert_eq!(inj, "low");
        let (body, model, inj) = maybe_inject_thinking(br#"{"generationConfig":{}}"#, "/v1/models/gemini-3-flex:generateContent", "google_native_flex", "");
        let v: Value = serde_json::from_slice(&body).unwrap();
        assert_eq!(v["serviceTier"], "flex");
        assert_eq!(model, "gemini-3");
        assert_eq!(inj, "native");
        assert!(has_substantive_sse_payload(b": keep\n\ndata: {}\n"));
        assert!(!has_substantive_sse_payload(b": ping\n\n"));
        assert_eq!(parse_retry_after(&[("Retry-After".into(), "2.5".into())]), Some(2.5));
        assert_eq!(parse_retry_after(&[("Retry-After".into(), "0.1".into())]), Some(1.0));
        assert!(next_backoff(0, None, &DEFAULT_BACKOFF, 0.0, 1.0).is_some());
        assert!(next_backoff(0, Some(180.0), &DEFAULT_BACKOFF, 200.0, 1.0).is_none());
        let hdrs = filtered_req_headers(&[("Host".into(), "x".into()), ("Authorization".into(), "Bearer z".into())], "up.test");
        assert!(hdrs.iter().any(|(k, v)| k == "Authorization" && v == "Bearer z"));
        assert!(!hdrs.iter().any(|(k, v)| k.eq_ignore_ascii_case("host") && v == "x"));
    }
}
