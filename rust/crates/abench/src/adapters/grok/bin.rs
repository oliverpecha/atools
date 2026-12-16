//! Grok CLI binary resolution, auth preflight, model names, and process env.

use std::fs;
use std::io::Read;
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::time::Duration;

use crate::util::{kill_process_group, wait_child, which};

const LEGACY_MODEL_MAP: &[(&str, &str)] = &[
    ("auto", "default"),
    ("cursor-grok-4.6-medium", "grok-4.7"),
    ("grok-4.7-medium", "grok-4.7"),
];

const VALID_EFFORTS: &[&str] = &["none", "minimal", "low", "medium", "high", "xhigh", "max"];

const UNAUTH_MARKERS: &[&str] = &[
    "not logged in",
    "not authenticated",
    "not signed in",
    "please log in",
    "please sign in",
];

pub fn normalize_grok_model(model: &str) -> String {
    let raw = model.trim();
    if raw.is_empty() {
        return "default".into();
    }
    let low = raw.to_ascii_lowercase();
    LEGACY_MODEL_MAP
        .iter()
        .find(|(k, _)| *k == low)
        .map(|(_, v)| (*v).to_string())
        .unwrap_or_else(|| raw.to_string())
}

pub fn normalize_grok_reasoning_effort(effort: Option<&str>) -> Option<String> {
    let val = effort?.trim().to_ascii_lowercase();
    if val.is_empty() {
        return None;
    }
    if VALID_EFFORTS.contains(&val.as_str()) {
        Some(val)
    } else {
        None
    }
}

pub fn resolve_grok_binary(preferred: Option<&str>) -> Result<String, String> {
    let explicit = preferred
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string)
        .or_else(|| env_nonempty("ATOOLS_GROK_BIN"));
    if let Some(explicit) = explicit {
        let expanded = expand_tilde(&explicit);
        if explicit.contains('/') || explicit.starts_with('.') {
            return which(&expanded)
                .map(|p| p.display().to_string())
                .ok_or_else(|| {
                    format!("Explicit Grok CLI binary not found or not executable: {explicit}")
                });
        }
        return which(&explicit)
            .map(|p| p.display().to_string())
            .ok_or_else(|| format!("Explicit Grok CLI binary not found on PATH: {explicit}"));
    }
    let host = home_agent_host();
    if which(&host.display().to_string()).is_some() {
        return Ok(host.display().to_string());
    }
    which("grok")
        .map(|p| p.display().to_string())
        .ok_or_else(|| {
            "Grok CLI not found (checked ATOOLS_GROK_BIN, ~/.grok/bin/agent-host, and `grok` on PATH)."
                .to_string()
        })
}

pub(super) fn check_grok_auth(binary: &str) -> Result<String, String> {
    if std::env::var("ATOOLS_SKIP_GROK_AUTH_PREFLIGHT").ok().as_deref() == Some("1") {
        return Ok("preflight skipped (ATOOLS_SKIP_GROK_AUTH_PREFLIGHT=1)".into());
    }
    if std::env::var("XAI_API_KEY")
        .ok()
        .is_some_and(|v| !v.trim().is_empty())
    {
        return Ok("authenticated via XAI_API_KEY".into());
    }
    let mut child = Command::new(binary)
        .arg("whoami")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("Failed to execute Grok CLI (`{binary}`): {e}"))?;
    let status = match wait_child(&mut child, Duration::from_secs(2)) {
        Ok(Some(status)) => status,
        Ok(None) => {
            kill_process_group(&mut child);
            return Err(format!(
                "Grok CLI auth preflight timed out after 2.0s (`{binary} whoami`)."
            ));
        }
        Err(err) => return Err(format!("Failed to execute Grok CLI (`{binary}`): {err}")),
    };
    let mut stdout = Vec::new();
    let mut stderr = Vec::new();
    if let Some(mut out) = child.stdout.take() {
        let _ = out.read_to_end(&mut stdout);
    }
    if let Some(mut err) = child.stderr.take() {
        let _ = err.read_to_end(&mut stderr);
    }
    let combined = strip_ansi(&format!(
        "{}\n{}",
        String::from_utf8_lossy(&stdout),
        String::from_utf8_lossy(&stderr)
    ));
    let combined = combined.trim().to_string();
    let low = combined.to_ascii_lowercase();
    if !status.success() {
        let detail = combined
            .lines()
            .next()
            .filter(|s| !s.is_empty())
            .unwrap_or("rc!=0");
        return Err(format!(
            "Grok CLI auth preflight failed ({detail}). Run `grok login --device-code` or set XAI_API_KEY."
        ));
    }
    if combined.is_empty() || UNAUTH_MARKERS.iter().any(|m| low.contains(m)) {
        let detail = combined
            .lines()
            .next()
            .filter(|s| !s.is_empty())
            .unwrap_or("empty whoami output");
        return Err(format!(
            "Grok CLI not authenticated ({detail}). Run `grok login --device-code` or set XAI_API_KEY."
        ));
    }
    Ok(combined.lines().next().unwrap_or("").to_string())
}

pub(super) fn load_effective_grok_env() -> Vec<(String, String)> {
    let ef = std::env::var_os("ATOOLS_ENV_FILE")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/root/.env"));
    let mut merged = Vec::new();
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
                    merged.push((key.to_string(), val.to_string()));
                }
            }
        }
    }
    for (k, v) in std::env::vars() {
        if v.is_empty() {
            continue;
        }
        if let Some(slot) = merged.iter_mut().find(|(ek, _)| ek == &k) {
            slot.1 = v;
        } else {
            merged.push((k, v));
        }
    }
    merged
}

fn env_nonempty(key: &str) -> Option<String> {
    std::env::var(key)
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
}

fn expand_tilde(raw: &str) -> String {
    if let Some(rest) = raw.strip_prefix("~/") {
        let mut home = std::env::var_os("HOME")
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("."));
        home.push(rest);
        home.display().to_string()
    } else {
        raw.to_string()
    }
}

fn home_agent_host() -> PathBuf {
    let mut home = std::env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."));
    home.push(".grok/bin/agent-host");
    home
}

fn strip_ansi(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let bytes = text.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == 0x1b && i + 1 < bytes.len() && bytes[i + 1] == b'[' {
            i += 2;
            while i < bytes.len() && !bytes[i].is_ascii_alphabetic() {
                i += 1;
            }
            if i < bytes.len() {
                i += 1;
            }
            continue;
        }
        let Some(ch) = text[i..].chars().next() else {
            break;
        };
        out.push(ch);
        i += ch.len_utf8();
    }
    out
}

pub(super) fn preferred_binary(spec_binary: Option<&str>) -> Option<String> {
    if let Some(bin) = spec_binary.map(str::trim).filter(|s| !s.is_empty()) {
        return Some(bin.to_string());
    }
    env_nonempty("ATOOLS_GROK_BIN").or_else(|| env_nonempty("CURSOR_AGENT_CMD"))
}
