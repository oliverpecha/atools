//! Outbound HTTP for the Bot API. Live `api.telegram.org` is refused from test binaries.

use std::collections::HashMap;
use std::io::Write;
use std::process::Command;
use std::sync::OnceLock;

use regex::Regex;
use serde_json::Value;
use tempfile::NamedTempFile;

use super::common::HeaderMap;
use super::error::{ApiError, ApiErrorKind};
use super::wiretap::audit_telegram_wire;

pub fn default_is_pytest() -> bool {
    if std::env::var_os("PYTEST_CURRENT_TEST").is_some()
        || std::env::var_os("ATOOLS_RUST_TEST").is_some()
        || std::env::var("ATOOLS_TEST_MODE").ok().as_deref() == Some("1")
    {
        return true;
    }
    if cfg!(test) {
        return true;
    }
    let Ok(path) = std::env::current_exe() else {
        return false;
    };
    if path.to_str().is_some_and(|s| s.contains("/deps/")) {
        return true;
    }
    let Some(name) = path.file_name().and_then(|s| s.to_str()) else {
        return false;
    };
    cargo_test_bin_re().is_match(name)
}

fn cargo_test_bin_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"-[0-9a-f]{16}$").expect("cargo test bin regex"))
}

fn url_hostname(url: &str) -> String {
    let Some(rest) = url.split_once("://").map(|(_, rest)| rest) else {
        return String::new();
    };
    let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
    let hostport = authority.rsplit_once('@').map(|(_, host)| host).unwrap_or(authority);
    if let Some(rest) = hostport.strip_prefix('[') {
        return rest.split(']').next().unwrap_or("").trim().to_ascii_lowercase();
    }
    hostport.split(':').next().unwrap_or(hostport).trim().to_ascii_lowercase()
}

pub fn is_loopback_url(url: &str) -> bool {
    matches!(url_hostname(url).as_str(), "127.0.0.1" | "localhost" | "::1")
}

pub fn is_live_outbound_blocked(url: &str) -> bool {
    if url.is_empty() || is_loopback_url(url) {
        return false;
    }
    if !default_is_pytest() {
        return false;
    }
    std::env::var("ATOOLS_ALLOW_LIVE_TG_IN_PYTEST").ok().as_deref() != Some("1")
}

pub fn post(url: &str, body: &[u8], headers: &HeaderMap, timeout: f64) -> Result<Vec<u8>, ApiError> {
    if is_live_outbound_blocked(url) {
        let target = if url.contains("api.telegram.org") { "api.telegram.org" } else { "outbound notification" };
        let err = ApiError::url(format!("Live {target} calls are blocked under pytest"));
        audit_telegram_wire(url, body, headers, None, b"", &err.message, "");
        return Err(err);
    }
    match curl_exchange("POST", url, Some(body), headers, timeout) {
        Ok((status, raw)) if status >= 400 => {
            let err = ApiError::http(status, raw.clone());
            audit_telegram_wire(url, body, headers, Some(status), &raw, &err.message, "");
            Err(err)
        }
        Ok((status, raw)) => {
            audit_telegram_wire(url, body, headers, Some(status), &raw, "", "");
            if let Ok(Value::Object(map)) = serde_json::from_slice::<Value>(&raw) {
                if map.get("ok") == Some(&Value::Bool(false)) {
                    let desc = map
                        .get("description")
                        .and_then(|v| v.as_str())
                        .filter(|s| !s.is_empty())
                        .unwrap_or("telegram ok=false");
                    return Err(ApiError::url(desc));
                }
            }
            Ok(raw)
        }
        Err(err) => {
            audit_telegram_wire(url, body, headers, None, b"", &err.message, "");
            Err(err)
        }
    }
}

pub fn get_bytes(url: &str, timeout: f64) -> Result<Vec<u8>, ApiError> {
    if is_live_outbound_blocked(url) {
        return Err(ApiError::url("Live api.telegram.org calls are blocked under pytest"));
    }
    let headers = HeaderMap::new();
    let (status, raw) = curl_exchange("GET", url, None, &headers, timeout)?;
    if status >= 400 {
        return Err(ApiError::http(status, raw));
    }
    Ok(raw)
}

pub fn telegram_message_id(raw: &[u8]) -> Option<i64> {
    let data: Value = serde_json::from_slice(raw).ok()?;
    let mid = data.get("result")?.get("message_id")?;
    let id = super::common::loose_i64(mid)?;
    if id == 0 {
        None
    } else {
        Some(id)
    }
}

fn curl_exchange(
    method: &str,
    url: &str,
    body: Option<&[u8]>,
    headers: &HashMap<String, String>,
    timeout: f64,
) -> Result<(u16, Vec<u8>), ApiError> {
    let out = NamedTempFile::new().map_err(|e| ApiError::url(e.to_string()))?;
    let hdr = NamedTempFile::new().map_err(|e| ApiError::url(e.to_string()))?;
    let mut cmd = Command::new("curl");
    cmd.arg("--silent")
        .arg("--show-error")
        .arg("--location")
        .arg("--globoff")
        .arg("--max-time")
        .arg(format_timeout(timeout))
        .arg("-X")
        .arg(method)
        .arg("-D")
        .arg(hdr.path())
        .arg("-o")
        .arg(out.path())
        .arg("-w")
        .arg("%{http_code}");
    for (key, value) in headers {
        cmd.arg("-H").arg(format!("{key}: {value}"));
    }
    let body_tmp = if let Some(bytes) = body {
        let mut tmp = NamedTempFile::new().map_err(|e| ApiError::url(e.to_string()))?;
        tmp.write_all(bytes).map_err(|e| ApiError::url(e.to_string()))?;
        tmp.flush().map_err(|e| ApiError::url(e.to_string()))?;
        cmd.arg("--data-binary").arg(format!("@{}", tmp.path().display()));
        Some(tmp)
    } else {
        None
    };
    cmd.arg(url);
    let output = cmd.output().map_err(|e| ApiError::url(format!("curl: {e}")))?;
    drop(body_tmp);
    let raw = std::fs::read(out.path()).unwrap_or_default();
    if !output.status.success() {
        let err = String::from_utf8_lossy(&output.stderr);
        let msg = err.trim();
        let msg = if msg.is_empty() {
            format!("curl exited {}", output.status)
        } else {
            msg.to_string()
        };
        return Err(ApiError {
            kind: ApiErrorKind::Url,
            message: msg,
            status: None,
            body: Vec::new(),
        });
    }
    let code_txt = String::from_utf8_lossy(&output.stdout);
    let status: u16 = code_txt.trim().parse().unwrap_or(0);
    if status == 0 {
        return Err(ApiError::url("empty http status"));
    }
    Ok((status, raw))
}

fn format_timeout(timeout: f64) -> String {
    if !timeout.is_finite() || timeout <= 0.0 {
        return "0.001".to_string();
    }
    format!("{timeout}")
}
