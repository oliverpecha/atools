// SPDX-License-Identifier: Apache-2.0
//! Token and cost accumulator fed by ACP usage_update notifications and end_turn results.

use crate::protocol::InboundFrame;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::fs::{self, File};
use std::io::{self, Write};
use std::os::unix::fs::PermissionsExt;
use std::path::Path;
use tempfile::NamedTempFile;

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct Ledger {
    pub input_tokens: u64,
    pub output_tokens: u64,
    pub cache_read_tokens: u64,
    pub cache_write_tokens: u64,
    pub total_cost_usd: f64,
    pub turns: u64,
}

impl Ledger {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn observe_inbound(&mut self, frame: &InboundFrame) {
        if frame.method.as_deref() == Some("session/update") {
            if let Some(update) = frame.params.as_ref().and_then(|p| p.get("update")) {
                if update.get("sessionUpdate").and_then(Value::as_str) == Some("usage_update") {
                    self.apply_usage_update(update);
                }
            }
        }
        if frame.stop_reason() == Some("end_turn") {
            self.turns = self.turns.saturating_add(1);
            if let Some(usage) = frame.result.as_ref().and_then(|r| r.get("usage")) {
                self.add_usage(usage);
            }
        }
    }

    pub fn apply_usage_update(&mut self, update: &Value) {
        if let Some(cost) = update.get("cost") {
            apply_cost(self, cost);
        } else if let Some(amount) = update.get("costUsd").and_then(Value::as_f64) {
            self.total_cost_usd = amount;
        }
        if has_token_fields(update) {
            self.add_usage(update);
        } else if let Some(usage) = update.get("usage") {
            self.add_usage(usage);
        }
    }

    pub fn add_usage(&mut self, usage: &Value) {
        self.input_tokens = self
            .input_tokens
            .saturating_add(token_field(usage, &["inputTokens", "input_tokens"]));
        self.output_tokens = self
            .output_tokens
            .saturating_add(token_field(usage, &["outputTokens", "output_tokens"]));
        self.cache_read_tokens = self.cache_read_tokens.saturating_add(token_field(
            usage,
            &["cachedReadTokens", "cache_read_tokens", "cached_read_tokens"],
        ));
        self.cache_write_tokens = self.cache_write_tokens.saturating_add(token_field(
            usage,
            &[
                "cachedWriteTokens",
                "cache_write_tokens",
                "cached_write_tokens",
            ],
        ));
    }

    pub fn write_atomic(&self, path: impl AsRef<Path>) -> io::Result<()> {
        let bytes = serde_json::to_vec_pretty(self).map_err(io::Error::other)?;
        atomic_write(path.as_ref(), &bytes)
    }

    pub fn load(path: impl AsRef<Path>) -> io::Result<Self> {
        let bytes = fs::read(path)?;
        serde_json::from_slice(&bytes).map_err(io::Error::other)
    }
}

fn apply_cost(ledger: &mut Ledger, cost: &Value) {
    if let Some(amount) = cost.as_f64() {
        ledger.total_cost_usd = amount;
        return;
    }
    let currency = cost.get("currency").and_then(Value::as_str).unwrap_or("USD");
    if currency.eq_ignore_ascii_case("USD") {
        if let Some(amount) = cost.get("amount").and_then(Value::as_f64) {
            ledger.total_cost_usd = amount;
        }
    }
}

fn has_token_fields(usage: &Value) -> bool {
    [
        "inputTokens",
        "input_tokens",
        "outputTokens",
        "output_tokens",
        "cachedReadTokens",
        "cache_read_tokens",
        "cached_read_tokens",
        "cachedWriteTokens",
        "cache_write_tokens",
        "cached_write_tokens",
    ]
    .iter()
    .any(|k| usage.get(*k).is_some())
}

fn token_field(usage: &Value, keys: &[&str]) -> u64 {
    for key in keys {
        if let Some(n) = usage.get(*key).and_then(Value::as_u64) {
            return n;
        }
        if let Some(n) = usage.get(*key).and_then(Value::as_i64) {
            if n >= 0 {
                return n as u64;
            }
        }
    }
    0
}

fn atomic_write(path: &Path, data: &[u8]) -> io::Result<()> {
    let parent = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    fs::create_dir_all(parent)?;
    let mut tmp = NamedTempFile::new_in(parent)?;
    tmp.as_file()
        .set_permissions(fs::Permissions::from_mode(0o600))?;
    tmp.write_all(data)?;
    tmp.as_file().sync_all()?;
    tmp.persist(path).map_err(|e| e.error)?;
    if let Ok(dir) = File::open(parent) {
        let _ = dir.sync_all();
    }
    Ok(())
}
