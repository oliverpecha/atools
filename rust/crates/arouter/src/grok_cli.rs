//! Grok CLI binary resolution, auth preflight, and model normalization.
//!
//! Never falls back to a legacy bare `agent` or `cursor-agent` binary on PATH.

use std::collections::BTreeSet;
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::OnceLock;
use std::time::Duration;

use regex::Regex;

const LEGACY_MODEL_MAP: &[(&str, &str)] = &[
    ("auto", "default"),
    ("cursor-grok-4.6-medium", "grok-4.7"),
];

pub const GROK_47_THINKING_LEVELS: &[&str] = &["low", "medium", "high", "xhigh"];

const VALID_EFFORTS: &[&str] = &["none", "minimal", "low", "medium", "high", "xhigh", "max"];

const UNAUTH_MARKERS: &[&str] = &[
    "not logged in",
    "not authenticated",
    "not signed in",
    "please log in",
    "please sign in",
];

fn ansi_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\x1b\[[0-9;]*[A-Za-z]").expect("ansi"))
}

fn model_token_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$").expect("model token"))
}

fn grok_47_model_re() -> Option<&'static Regex> {
    static RE: OnceLock<Result<Regex, ()>> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)^grok-4\.7(?:-(?:low|medium|high|xhigh))?(-fast)?$").map_err(|_| ())
    })
    .as_ref()
    .ok()
}

pub fn grok_telegram_rules_path() -> PathBuf {
    let mut roots = Vec::new();
    for key in ["ATOOLS_REPO", "ATOOLS_DOCS_ROOT"] {
        if let Ok(raw) = env::var(key) {
            let raw = raw.trim();
            if !raw.is_empty() {
                roots.push(PathBuf::from(raw));
            }
        }
    }
    if let Ok(cwd) = env::current_dir() {
        let mut dir = Some(cwd.as_path());
        while let Some(current) = dir {
            roots.push(current.to_path_buf());
            dir = current.parent();
        }
    }
    if let Ok(exe) = env::current_exe() {
        let mut dir = exe.parent();
        while let Some(current) = dir {
            roots.push(current.to_path_buf());
            dir = current.parent();
        }
    }
    roots.push(PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../.."));
    for root in &roots {
        let path = root.join("engines").join("grok.telegram.rules");
        if path.is_file() {
            return path;
        }
    }
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../engines/grok.telegram.rules")
}

pub fn load_grok_telegram_rules() -> Result<String, String> {
    let path = grok_telegram_rules_path();
    let text = fs::read_to_string(&path)
        .map_err(|err| format!("grok telegram rules unreadable: {path}: {err}", path = path.display()))?;
    let text = text.trim().to_string();
    if !text.contains(".tg_attach") {
        return Err(format!(
            "grok telegram rules missing .tg_attach contract: {}",
            path.display()
        ));
    }
    Ok(text)
}

pub fn expand_grok_discovered_models(models: &[String]) -> Vec<String> {
    let mut expanded: BTreeSet<String> = models.iter().cloned().collect();
    if expanded.contains("grok-4.7") {
        for lvl in GROK_47_THINKING_LEVELS {
            expanded.insert(format!("grok-4.7-{lvl}"));
            expanded.insert(format!("grok-4.7-{lvl}-fast"));
        }
    }
    expanded.into_iter().collect()
}

pub fn rewrite_grok_model_for_thinking(model: &str, effort: &str) -> String {
    let raw = model.trim();
    let eff = effort.trim().to_ascii_lowercase();
    if raw.is_empty() || !GROK_47_THINKING_LEVELS.contains(&eff.as_str()) {
        return raw.to_string();
    }
    let Some(re) = grok_47_model_re() else {
        return raw.to_string();
    };
    let Some(caps) = re.captures(raw) else {
        return raw.to_string();
    };
    let is_fast = caps.get(1).is_some();
    if is_fast {
        format!("grok-4.7-{eff}-fast")
    } else {
        format!("grok-4.7-{eff}")
    }
}

pub fn strip_ansi(text: &str) -> String {
    ansi_re().replace_all(text, "").into_owned()
}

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

pub fn load_effective_grok_env(env_file: Option<&Path>) -> Vec<(String, String)> {
    let ef = env_file
        .map(Path::to_path_buf)
        .or_else(|| env::var_os("ATOOLS_ENV_FILE").map(PathBuf::from))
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
                let Some((k, v)) = line.split_once('=') else { continue };
                let key = k.trim();
                let val = v.trim().trim_matches('"').trim_matches('\'');
                if !key.is_empty() && !val.is_empty() {
                    merged.push((key.to_string(), val.to_string()));
                }
            }
        }
    }
    for (k, v) in env::vars() {
        if !v.is_empty() {
            if let Some(slot) = merged.iter_mut().find(|(ek, _)| ek == &k) {
                slot.1 = v;
            } else {
                merged.push((k, v));
            }
        }
    }
    merged
}

fn is_executable_file(path: &Path) -> bool {
    let Ok(meta) = fs::metadata(path) else { return false };
    meta.is_file() && unix_executable(path)
}

fn unix_executable(path: &Path) -> bool {
    use std::os::unix::fs::PermissionsExt;
    fs::metadata(path).map(|m| m.permissions().mode() & 0o111 != 0).unwrap_or(false)
}

fn which_bin(name: &str) -> Option<String> {
    let out = Command::new("which").arg(name).output().ok()?;
    if !out.status.success() {
        return None;
    }
    let path = String::from_utf8_lossy(&out.stdout).trim().to_string();
    if path.is_empty() { None } else { Some(path) }
}

/// Resolve the Grok CLI binary. An explicit override that is missing fails closed.
pub fn resolve_grok_binary(preferred: Option<&str>) -> Result<String, String> {
    let explicit = preferred
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string)
        .or_else(|| env::var("ATOOLS_GROK_BIN").ok().map(|s| s.trim().to_string()).filter(|s| !s.is_empty()));
    if let Some(explicit) = explicit {
        let exp_path = PathBuf::from(&explicit);
        if explicit.contains('/') || explicit.starts_with('.') {
            let expanded = if let Some(rest) = explicit.strip_prefix("~/") {
                let mut home = env::var_os("HOME").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("."));
                home.push(rest);
                home
            } else {
                exp_path
            };
            if is_executable_file(&expanded) {
                return Ok(expanded.display().to_string());
            }
            return Err(format!("Explicit Grok CLI binary not found or not executable: {explicit}"));
        }
        if let Some(found) = which_bin(&explicit) {
            return Ok(found);
        }
        return Err(format!("Explicit Grok CLI binary not found on PATH: {explicit}"));
    }
    let host_bin = if let Ok(grok_home) = env::var("GROK_HOME") {
        if !grok_home.trim().is_empty() {
            PathBuf::from(grok_home.trim()).join("bin/agent-host")
        } else {
            home_agent_host()
        }
    } else {
        home_agent_host()
    };
    if is_executable_file(&host_bin) {
        return Ok(host_bin.display().to_string());
    }
    if let Some(found) = which_bin("grok") {
        return Ok(found);
    }
    Err("Grok CLI not found (checked ATOOLS_GROK_BIN, ~/.grok/bin/agent-host, and `grok` on PATH).".into())
}

fn home_agent_host() -> PathBuf {
    let mut home = env::var_os("HOME").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("."));
    home.push(".grok/bin/agent-host");
    home
}

pub fn check_grok_auth(binary: &str) -> Result<String, String> {
    if env::var("ATOOLS_SKIP_GROK_AUTH_PREFLIGHT").ok().as_deref() == Some("1") {
        return Ok("preflight skipped (ATOOLS_SKIP_GROK_AUTH_PREFLIGHT=1)".into());
    }
    if env::var("XAI_API_KEY").ok().is_some_and(|v| !v.is_empty()) {
        return Ok("authenticated via XAI_API_KEY".into());
    }
    let mut cmd = Command::new(binary);
    cmd.arg("whoami").stdout(Stdio::piped()).stderr(Stdio::piped());
    let mut child = cmd.spawn().map_err(|e| format!("Failed to execute Grok CLI (`{binary}`): {e}"))?;
    let finished = wait_timeout(&mut child, Duration::from_secs(2));
    let Some(out) = finished else {
        let _ = child.kill();
        let _ = child.wait();
        return Err(format!("Grok CLI auth preflight timed out after 2.0s (`{binary} whoami`)."));
    };
    let combined = strip_ansi(&format!("{}\n{}", String::from_utf8_lossy(&out.stdout), String::from_utf8_lossy(&out.stderr)));
    let combined = combined.trim().to_string();
    let low = combined.to_ascii_lowercase();
    if !out.status.success() {
        let detail = combined.lines().next().filter(|s| !s.is_empty()).unwrap_or("rc!=0");
        return Err(format!("Grok CLI auth preflight failed ({detail}). Run `grok login --device-code` or set XAI_API_KEY."));
    }
    if combined.is_empty() || UNAUTH_MARKERS.iter().any(|m| low.contains(m)) {
        let detail = combined.lines().next().filter(|s| !s.is_empty()).unwrap_or("empty whoami output");
        return Err(format!("Grok CLI not authenticated ({detail}). Run `grok login --device-code` or set XAI_API_KEY."));
    }
    Ok(combined.lines().next().unwrap_or("").to_string())
}

fn wait_timeout(child: &mut std::process::Child, limit: Duration) -> Option<std::process::Output> {
    let start = std::time::Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(_)) => {
                let mut stdout = Vec::new();
                let mut stderr = Vec::new();
                if let Some(mut out) = child.stdout.take() {
                    let _ = std::io::Read::read_to_end(&mut out, &mut stdout);
                }
                if let Some(mut err) = child.stderr.take() {
                    let _ = std::io::Read::read_to_end(&mut err, &mut stderr);
                }
                let status = child.wait().ok()?;
                return Some(std::process::Output { status, stdout, stderr });
            }
            Ok(None) if start.elapsed() >= limit => return None,
            Ok(None) => std::thread::sleep(Duration::from_millis(20)),
            Err(_) => return None,
        }
    }
}

pub fn parse_grok_models_output(raw_stdout: &str, raw_stderr: &str) -> Vec<String> {
    let combined = strip_ansi(&format!("{raw_stdout}\n{raw_stderr}"));
    let low = combined.to_ascii_lowercase();
    if UNAUTH_MARKERS.iter().any(|m| low.contains(m)) {
        return Vec::new();
    }
    let mut models = BTreeSet::new();
    for raw_line in strip_ansi(raw_stdout).lines() {
        let mut line = raw_line.trim().to_string();
        if line.is_empty() {
            continue;
        }
        let line_low = line.to_ascii_lowercase();
        if line_low.starts_with("available")
            || line_low.starts_with("default model:")
            || line_low.starts_with("models")
            || line_low.starts_with("tip:")
            || line_low.starts_with("usage:")
            || line_low.starts_with("you are ")
            || line_low.starts_with("logged in")
            || line_low.starts_with("signed in")
            || line_low.starts_with("warning:")
            || line_low.starts_with("note:")
        {
            continue;
        }
        let has_bullet = line.starts_with(['*', '-', '•']);
        if has_bullet {
            line = line[line.chars().next().map(|c| c.len_utf8()).unwrap_or(0)..].trim().to_string();
        }
        if line.is_empty() {
            continue;
        }
        let parts: Vec<&str> = line.split_whitespace().collect();
        if !has_bullet && parts.len() > 2 && line.ends_with('.') {
            continue;
        }
        let token = parts.first().copied().unwrap_or("").trim_matches([',', ':']);
        if model_token_re().is_match(token) {
            models.insert(token.to_string());
        }
    }
    models.into_iter().collect()
}

pub fn discover_grok_cli_models() -> Vec<String> {
    let Ok(binary) = resolve_grok_binary(None) else {
        return Vec::new();
    };
    let out = Command::new("timeout")
        .args(["2", &binary, "models"])
        .output();
    let Ok(out) = out else {
        return Vec::new();
    };
    expand_grok_discovered_models(&parse_grok_models_output(
        &String::from_utf8_lossy(&out.stdout),
        &String::from_utf8_lossy(&out.stderr),
    ))
}
