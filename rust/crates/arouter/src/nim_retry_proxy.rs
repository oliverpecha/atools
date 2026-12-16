//! Scoped pre-first-byte retry proxy for NVIDIA NIM `/v1/*`.

use std::collections::BTreeMap;
use std::env;
use std::path::PathBuf;

use serde_json::Value;

use crate::io_util::writeln_stdout;
use crate::llm_proxy::{next_backoff, parse_retry_after, ProxyRuntime, UpstreamConfig, DEFAULT_BACKOFF, MAX_TOTAL_BACKOFF};

#[derive(Clone, Debug)]
pub struct NimConfig {
    pub bind_host: String,
    pub bind_port: u16,
    pub upstream_base: String,
    pub log_path: PathBuf,
    pub max_concurrency: usize,
    pub upstream_timeout: u64,
    pub backoff: Vec<f64>,
}

pub fn config_from_env() -> NimConfig {
    NimConfig {
        bind_host: env::var("NIM_PROXY_HOST").unwrap_or_else(|_| "127.0.0.1".into()),
        bind_port: env::var("NIM_PROXY_PORT").ok().and_then(|s| s.parse().ok()).unwrap_or(18432),
        upstream_base: env::var("NIM_PROXY_UPSTREAM").unwrap_or_else(|_| "https://integrate.api.nvidia.com".into()),
        log_path: PathBuf::from(env::var("NIM_PROXY_LOG").unwrap_or_else(|_| "/var/log/atools/nim_retry_proxy.jsonl".into())),
        max_concurrency: env::var("NIM_PROXY_MAX_CONCURRENCY").ok().and_then(|s| s.parse().ok()).unwrap_or(2),
        upstream_timeout: env::var("NIM_PROXY_UPSTREAM_TIMEOUT").ok().and_then(|s| s.parse().ok()).unwrap_or(300),
        backoff: DEFAULT_BACKOFF.to_vec(),
    }
}

pub fn extract_model(body: &[u8]) -> String {
    if body.is_empty() {
        return String::new();
    }
    let Ok(obj) = serde_json::from_slice::<Value>(body) else {
        return String::new();
    };
    obj.get("model").and_then(|v| v.as_str()).unwrap_or("").to_string()
}

pub fn health_payload() -> &'static [u8] {
    b"{\"ok\": true}\n"
}

/// Plan retries the way the NIM handler does: status in the retry set and budget left.
pub fn plan_attempt(status: i32, attempt: usize, headers: &[(String, String)], backoff_total: f64, jitter: f64, backoff: &[f64]) -> Option<f64> {
    if status > 0 && crate::llm_proxy::RETRYABLE_STATUSES.contains(&(status as u16)) && attempt < backoff.len() {
        let ra = parse_retry_after(headers);
        return next_backoff(attempt, ra, backoff, backoff_total, jitter);
    }
    if status < 0 && attempt < backoff.len() {
        return next_backoff(attempt, None, backoff, backoff_total, jitter);
    }
    None
}

pub fn status_after_exhaustion(final_status: i32, statuses: &[i32]) -> i32 {
    if final_status > 0 {
        final_status
    } else if let Some(last) = statuses.iter().rev().find(|s| **s > 0) {
        *last
    } else {
        502
    }
}

/// NIM listens on its own bind address and routes `/v1/*` at `upstream_base`.
fn safe_timeout_secs(raw: u64) -> f64 {
    const MAX_SECS: u64 = 86_400;
    raw.min(MAX_SECS) as f64
}

pub fn runtime_from_nim(cfg: &NimConfig) -> ProxyRuntime {
    let mut upstreams = BTreeMap::new();
    upstreams.insert(
        "nvidia".to_string(),
        UpstreamConfig {
            name: "nvidia".into(),
            base_url: cfg.upstream_base.clone(),
            max_concurrency: cfg.max_concurrency.max(1),
            thinking_style: "openai".into(),
        },
    );
    ProxyRuntime {
        upstreams,
        log_path: cfg.log_path.clone(),
        stream_idle_timeout: 180.0,
        upstream_timeout: safe_timeout_secs(cfg.upstream_timeout),
        backoff: cfg.backoff.clone(),
        bind_host: cfg.bind_host.clone(),
        bind_port: cfg.bind_port,
    }
}

pub fn main() -> i32 {
    let cfg = config_from_env();
    let rt = runtime_from_nim(&cfg);
    let _ = writeln_stdout(&format!(
        "nim_retry_proxy listening on http://{}:{} -> {} (concurrency {}, backoff cap {MAX_TOTAL_BACKOFF})",
        cfg.bind_host, cfg.bind_port, cfg.upstream_base, cfg.max_concurrency
    ));
    crate::llm_proxy::server::serve_with_runtime(rt)
}

#[cfg(test)]
mod tests {
    use std::env;
    use std::ffi::OsString;

    use super::*;

    struct EnvSet {
        key: &'static str,
        prev: Option<OsString>,
    }

    impl EnvSet {
        fn new(key: &'static str, value: &str) -> Self {
            let prev = env::var_os(key);
            env::set_var(key, value);
            Self { key, prev }
        }
    }

    impl Drop for EnvSet {
        fn drop(&mut self) {
            match self.prev.take() {
                Some(v) => env::set_var(self.key, v),
                None => env::remove_var(self.key),
            }
        }
    }

    #[test]
    fn model_health_and_retry_plan() {
        assert_eq!(extract_model(br#"{"model":"nvidia/mistral"}"#), "nvidia/mistral");
        assert_eq!(extract_model(b"not-json"), "");
        assert_eq!(health_payload(), b"{\"ok\": true}\n");
        let wait = plan_attempt(429, 0, &[("Retry-After".into(), "10".into())], 0.0, 1.0, &DEFAULT_BACKOFF);
        assert_eq!(wait, Some(10.0));
        assert!(plan_attempt(200, 0, &[], 0.0, 1.0, &DEFAULT_BACKOFF).is_none());
        assert_eq!(status_after_exhaustion(0, &[429, -1]), 429);
        assert_eq!(status_after_exhaustion(0, &[-1]), 502);
        let cfg = config_from_env();
        assert!(!cfg.upstream_base.is_empty());
        assert!(cfg.max_concurrency >= 1);
        let rt = runtime_from_nim(&NimConfig {
            bind_host: "127.0.0.1".into(),
            bind_port: 18499,
            upstream_base: "https://integrate.api.nvidia.com".into(),
            log_path: PathBuf::from("/tmp/nim-retry-proxy.jsonl"),
            max_concurrency: 3,
            upstream_timeout: 12,
            backoff: vec![0.5, 1.0],
        });
        assert_eq!(rt.bind_host, "127.0.0.1");
        assert_eq!(rt.bind_port, 18499);
        assert_eq!(rt.log_path, PathBuf::from("/tmp/nim-retry-proxy.jsonl"));
        assert_eq!(rt.upstream_timeout, 12.0);
        assert_eq!(rt.backoff, vec![0.5, 1.0]);
        assert_eq!(rt.upstreams.len(), 1);
        let up = rt.upstreams.get("nvidia").unwrap();
        assert_eq!(up.base_url, "https://integrate.api.nvidia.com");
        assert_eq!(up.max_concurrency, 3);
        let (routed, path, _) = crate::llm_proxy::resolve_route("/v1/chat/completions", &rt.upstreams);
        assert_eq!(routed.unwrap().name, "nvidia");
        assert!(path.ends_with("/v1/chat/completions"));
        assert!(crate::llm_proxy::resolve_route("/openrouter/v1/models", &rt.upstreams).0.is_none());
        let mapped = runtime_from_nim(&cfg);
        assert_eq!(mapped.bind_port, cfg.bind_port);
        assert_eq!(mapped.upstreams["nvidia"].base_url, cfg.upstream_base);
        assert_eq!(mapped.upstreams["nvidia"].max_concurrency, cfg.max_concurrency.max(1));
    }

    #[test]
    fn env_overrides_bind_upstream_and_limits() {
        let _guard = crate::test_lock::env_guard();
        let _host = EnvSet::new("NIM_PROXY_HOST", "192.0.2.9");
        let _port = EnvSet::new("NIM_PROXY_PORT", "19001");
        let _up = EnvSet::new("NIM_PROXY_UPSTREAM", "http://127.0.0.1:9");
        let _log = EnvSet::new("NIM_PROXY_LOG", "/tmp/nim-env.jsonl");
        let _conc = EnvSet::new("NIM_PROXY_MAX_CONCURRENCY", "5");
        let _timeout = EnvSet::new("NIM_PROXY_UPSTREAM_TIMEOUT", "17");
        let cfg = config_from_env();
        assert_eq!(cfg.bind_host, "192.0.2.9");
        assert_eq!(cfg.bind_port, 19001);
        assert_eq!(cfg.upstream_base, "http://127.0.0.1:9");
        assert_eq!(cfg.log_path, PathBuf::from("/tmp/nim-env.jsonl"));
        assert_eq!(cfg.max_concurrency, 5);
        assert_eq!(cfg.upstream_timeout, 17);
        let rt = runtime_from_nim(&cfg);
        assert_eq!(rt.bind_host, "192.0.2.9");
        assert_eq!(rt.bind_port, 19001);
        assert_eq!(rt.log_path, PathBuf::from("/tmp/nim-env.jsonl"));
        assert_eq!(rt.upstream_timeout, 17.0);
        assert_eq!(rt.upstreams["nvidia"].base_url, "http://127.0.0.1:9");
        assert_eq!(rt.upstreams["nvidia"].max_concurrency, 5);
        let (routed, path, _) = crate::llm_proxy::resolve_route("/v1/chat/completions", &rt.upstreams);
        assert_eq!(routed.unwrap().name, "nvidia");
        assert_eq!(path, "/v1/chat/completions");
    }
}
