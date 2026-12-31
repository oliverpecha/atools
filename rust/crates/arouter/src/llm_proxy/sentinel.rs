//! Per-Run ephemeral sentinel tokens swapped for host provider API keys.

use std::collections::HashMap;
use std::env;
use std::fs::File;
use std::io::Read;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

pub const SENTINEL_PREFIX: &str = "r_sent_";

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SentinelGrant {
    pub run_id: String,
    pub provider: String,
}

struct Entry {
    run_id: String,
    provider: String,
    expires_at: Instant,
    revoked: bool,
}

/// Thread-safe registry of ephemeral per-Run sentinel tokens.
pub struct SentinelRegistry {
    inner: Mutex<HashMap<String, Entry>>,
}

impl Default for SentinelRegistry {
    fn default() -> Self {
        Self::new()
    }
}

impl SentinelRegistry {
    pub fn new() -> Self {
        Self { inner: Mutex::new(HashMap::new()) }
    }

    /// Mint `r_sent_<32hex>` and register `(run_id, provider, ttl)`.
    pub fn mint(&self, run_id: &str, provider: &str, ttl: Duration) -> String {
        let now = Instant::now();
        let expires_at = now.checked_add(ttl).unwrap_or(now);
        let mut map = self.lock();
        let token = loop {
            let candidate = mint_token();
            if !map.contains_key(&candidate) {
                break candidate;
            }
        };
        map.insert(
            token.clone(),
            Entry { run_id: run_id.to_string(), provider: provider.to_string(), expires_at, revoked: false },
        );
        token
    }

    pub fn revoke(&self, token: &str) -> bool {
        let mut map = self.lock();
        match map.get_mut(token) {
            Some(entry) => {
                entry.revoked = true;
                true
            }
            None => false,
        }
    }

    pub fn revoke_run(&self, run_id: &str) -> usize {
        let mut map = self.lock();
        let mut n = 0;
        for entry in map.values_mut() {
            if entry.run_id == run_id && !entry.revoked {
                entry.revoked = true;
                n += 1;
            }
        }
        n
    }

    pub fn lookup(&self, token: &str) -> Option<SentinelGrant> {
        let map = self.lock();
        let entry = map.get(token)?;
        if entry.revoked || Instant::now() >= entry.expires_at {
            return None;
        }
        Some(SentinelGrant { run_id: entry.run_id.clone(), provider: entry.provider.clone() })
    }

    /// Swap live `r_sent_*` credentials for the host provider key.
    /// Unknown, expired, or revoked sentinels fail closed. Non-sentinel
    /// credentials are left unchanged (legacy pass-through).
    pub fn apply_to_headers(&self, headers: &mut [(String, String)]) -> Result<(), SentinelDenied> {
        for (name, value) in headers.iter_mut() {
            let Some(cred) = header_credential(name, value) else {
                continue;
            };
            if !cred.starts_with(SENTINEL_PREFIX) {
                continue;
            }
            let Some(grant) = self.lookup(&cred) else {
                return Err(SentinelDenied);
            };
            let Some(real) = host_api_key(&grant.provider) else {
                return Err(SentinelDenied);
            };
            *value = swapped_header_value(name, value, &real);
        }
        Ok(())
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, HashMap<String, Entry>> {
        self.inner.lock().unwrap_or_else(|e| e.into_inner())
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct SentinelDenied;

pub fn global_registry() -> &'static SentinelRegistry {
    static REG: OnceLock<SentinelRegistry> = OnceLock::new();
    REG.get_or_init(SentinelRegistry::new)
}

pub fn apply_inbound_headers(headers: &mut [(String, String)]) -> Result<(), SentinelDenied> {
    global_registry().apply_to_headers(headers)
}

pub fn host_api_key(provider: &str) -> Option<String> {
    let keys: &[&str] = match provider {
        "openai" => &["OPENAI_API_KEY"],
        "anthropic" => &["ANTHROPIC_API_KEY"],
        "xai" | "grok" | "grok-cli" => &["XAI_API_KEY"],
        "google" | "google_flex" | "gemini" | "gemini_flex" => &["GOOGLE_API_KEY", "GEMINI_API_KEY"],
        "nvidia" => &["NVIDIA_API_KEY", "OPENAI_API_KEY"],
        "openrouter" => &["OPENROUTER_API_KEY"],
        _ => &[],
    };
    for key in keys {
        if let Ok(val) = env::var(key) {
            if !val.is_empty() {
                return Some(val);
            }
        }
    }
    let fallback = format!("{}_API_KEY", provider.to_ascii_uppercase().replace('-', "_"));
    env::var(&fallback).ok().filter(|v| !v.is_empty())
}

fn header_credential(name: &str, value: &str) -> Option<String> {
    let trimmed = value.trim();
    if name.eq_ignore_ascii_case("authorization") {
        Some(strip_bearer(trimmed).to_string())
    } else if name.eq_ignore_ascii_case("x-api-key") {
        Some(trimmed.to_string())
    } else {
        None
    }
}

fn strip_bearer(value: &str) -> &str {
    if value.len() >= 7 && value[..7].eq_ignore_ascii_case("bearer ") {
        value[7..].trim()
    } else {
        value
    }
}

fn swapped_header_value(name: &str, original: &str, real: &str) -> String {
    if name.eq_ignore_ascii_case("authorization") {
        let trimmed = original.trim();
        if trimmed.len() >= 7 && trimmed[..7].eq_ignore_ascii_case("bearer ") {
            format!("Bearer {real}")
        } else {
            real.to_string()
        }
    } else {
        real.to_string()
    }
}

fn mint_token() -> String {
    static CTR: AtomicU64 = AtomicU64::new(1);
    let mut bytes = [0u8; 16];
    let filled = File::open("/dev/urandom").ok().and_then(|mut f| f.read_exact(&mut bytes).ok()).is_some();
    if !filled {
        let n = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(1);
        bytes.copy_from_slice(&n.to_le_bytes());
        let c = CTR.fetch_add(1, Ordering::Relaxed).to_le_bytes();
        for i in 0..8 {
            bytes[i] ^= c[i];
        }
    }
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::from(SENTINEL_PREFIX);
    for b in bytes {
        out.push(HEX[(b >> 4) as usize] as char);
        out.push(HEX[(b & 0x0f) as usize] as char);
    }
    out
}
