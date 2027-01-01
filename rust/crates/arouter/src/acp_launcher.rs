//! Headless arouter -> acp-exec spawner with per-Run sentinel and 3-root sandbox wiring.

use std::env;
use std::fs::{self, File};
use std::io::{self, Read};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use crate::cli::ExecutionMode;
use crate::llm_proxy::sentinel::{global_registry, SentinelRegistry};
use crate::process::sandbox::atools_three_root_props;

const RAW_LLM_KEYS: &[&str] = &["OPENAI_API_KEY", "GOOGLE_API_KEY", "XAI_API_KEY", "ANTHROPIC_API_KEY"];
const BASE_URL_KEYS: &[&str] = &[
    "OPENAI_BASE_URL",
    "OPENAI_API_BASE",
    "ANTHROPIC_BASE_URL",
    "XAI_BASE_URL",
    "GROK_BASE_URL",
];
const SENTINEL_TTL: Duration = Duration::from_secs(3600);

#[derive(Debug)]
pub struct AcpLaunchError {
    pub message: String,
}

impl AcpLaunchError {
    fn new(message: impl Into<String>) -> Self {
        Self { message: message.into() }
    }
}

impl std::fmt::Display for AcpLaunchError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}", self.message)
    }
}

impl std::error::Error for AcpLaunchError {}

impl From<io::Error> for AcpLaunchError {
    fn from(value: io::Error) -> Self {
        Self::new(value.to_string())
    }
}

#[derive(Clone, Debug)]
pub struct AcpLaunchRequest {
    pub mode: ExecutionMode,
    pub engine: String,
    pub engine_argv: Vec<String>,
    pub provider: String,
    pub prompt: String,
    pub idle_timeout: Duration,
    pub wall_timeout: Duration,
}

impl AcpLaunchRequest {
    pub fn new(mode: ExecutionMode, engine: impl Into<String>, prompt: impl Into<String>) -> Self {
        Self {
            mode,
            engine: engine.into(),
            engine_argv: Vec::new(),
            provider: String::new(),
            prompt: prompt.into(),
            idle_timeout: Duration::from_secs(300),
            wall_timeout: Duration::from_secs(3600),
        }
    }
}

#[derive(Clone, Debug)]
pub struct AcpRunOutcome {
    pub run_id: String,
    pub run_dir: PathBuf,
    pub exit_code: i32,
    pub sentinel: String,
    pub acp_exec_argv: Vec<String>,
    pub engine_argv: Vec<String>,
}

pub struct AcpRunLauncher {
    request: AcpLaunchRequest,
}

impl AcpRunLauncher {
    pub fn new(request: AcpLaunchRequest) -> Self {
        Self { request }
    }

    pub fn registry(&self) -> &'static SentinelRegistry {
        global_registry()
    }

    pub fn resolved_engine_argv(&self) -> Vec<String> {
        if !self.request.engine_argv.is_empty() {
            return self.request.engine_argv.clone();
        }
        default_engine_argv(&self.request.engine)
    }

    pub fn sandbox_engine_argv(&self, run_id: &str, sentinel: &str) -> Vec<String> {
        let engine = self.resolved_engine_argv();
        let mut argv = vec![
            "systemd-run".into(),
            "--wait".into(),
            "--pipe".into(),
            "--collect".into(),
            format!("--unit=arouter-acp-{run_id}"),
        ];
        let artifact = env::var("ATOOLS_ARTIFACT_ID")
            .ok()
            .filter(|s| !s.trim().is_empty())
            .or_else(|| env::var("ATOOLS_AID").ok())
            .unwrap_or_default();
        for prop in atools_three_root_props(&artifact) {
            argv.push("-p".into());
            argv.push(prop);
        }
        argv.push("-p".into());
        argv.push(format!("UnsetEnvironment={}", RAW_LLM_KEYS.join(" ")));
        for (key, value) in child_env_pairs(self.request.mode, sentinel, proxy_port()) {
            argv.push(format!("--setenv={key}={value}"));
        }
        argv.push("--".into());
        argv.extend(engine);
        argv
    }

    pub fn launch(&self) -> Result<AcpRunOutcome, AcpLaunchError> {
        let run_id = mint_run_id();
        let state = resolve_state_dir();
        let run_dir = state.join("runs").join(&run_id);
        fs::create_dir_all(&run_dir)?;
        fs::write(run_dir.join("prompt.txt"), self.request.prompt.as_bytes())?;

        let provider = resolved_provider(&self.request);
        let sentinel = self.registry().mint(&run_id, &provider, SENTINEL_TTL);
        let sandbox_argv = self.sandbox_engine_argv(&run_id, &sentinel);
        let engine_argv = if systemd_run_usable() { sandbox_argv } else { self.resolved_engine_argv() };

        let bin = resolve_acp_exec_bin()?;
        let mut acp_exec_argv = vec![
            bin.display().to_string(),
            "--run-dir".into(),
            run_dir.display().to_string(),
            "--run-id".into(),
            run_id.clone(),
            "--mode".into(),
            self.request.mode.as_str().into(),
            "--idle-timeout".into(),
            self.request.idle_timeout.as_secs().max(1).to_string(),
            "--wall-timeout".into(),
            self.request.wall_timeout.as_secs().max(1).to_string(),
            "--".into(),
        ];
        acp_exec_argv.extend(engine_argv.iter().cloned());

        let mut cmd = Command::new(&bin);
        cmd.args(&acp_exec_argv[1..]).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
        apply_child_env(&mut cmd, self.request.mode, &sentinel, proxy_port());

        let mut child = cmd.spawn().map_err(|e| AcpLaunchError::new(format!("spawn acp-exec: {e}")))?;
        let timeout = self.request.wall_timeout.saturating_add(Duration::from_secs(15));
        let status = wait_child(&mut child, timeout)?;
        let _ = self.registry().revoke(&sentinel);
        let exit_code = status.code().unwrap_or(1);
        if !run_dir.join("events.jsonl").is_file() {
            return Err(AcpLaunchError::new(format!("acp-exec exited {exit_code} without events.jsonl")));
        }
        Ok(AcpRunOutcome { run_id, run_dir, exit_code, sentinel, acp_exec_argv, engine_argv })
    }
}

fn default_engine_argv(engine: &str) -> Vec<String> {
    match engine.trim().to_ascii_lowercase().as_str() {
        "goose" => vec!["goose".into(), "acp".into()],
        "grok" | "grok-cli" => vec!["grok".into()],
        other if !other.is_empty() => vec![other.to_string()],
        _ => vec!["goose".into(), "acp".into()],
    }
}

fn resolved_provider(req: &AcpLaunchRequest) -> String {
    let raw = req.provider.trim();
    if !raw.is_empty() {
        return raw.to_ascii_lowercase();
    }
    match req.engine.trim().to_ascii_lowercase().as_str() {
        "grok" | "grok-cli" => "xai".into(),
        _ => "openai".into(),
    }
}

fn resolve_state_dir() -> PathBuf {
    env::var("ATOOLS_STATE_DIR")
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(atools_core::resolve_state_dir)
}

fn proxy_port() -> u16 {
    env::var("LLM_PROXY_PORT")
        .ok()
        .and_then(|s| s.parse().ok())
        .or_else(|| env::var("NIM_PROXY_PORT").ok().and_then(|s| s.parse().ok()))
        .unwrap_or(18432)
}

fn loopback_base(port: u16) -> String {
    format!("http://127.0.0.1:{port}")
}

fn child_env_pairs(mode: ExecutionMode, sentinel: &str, port: u16) -> Vec<(String, String)> {
    let mut pairs = vec![("ATOOLS_RUN_SENTINEL".into(), sentinel.to_string())];
    for key in RAW_LLM_KEYS {
        pairs.push(((*key).into(), sentinel.to_string()));
    }
    let base = loopback_base(port);
    for key in BASE_URL_KEYS {
        pairs.push(((*key).into(), base.clone()));
    }
    match mode {
        ExecutionMode::Batch => pairs.push(("GOOSE_MODE".into(), "auto".into())),
        ExecutionMode::Oneshot => pairs.push(("GOOSE_DISABLE_SESSION_NAMING".into(), "true".into())),
        ExecutionMode::Interactive => {}
    }
    pairs
}

fn apply_child_env(cmd: &mut Command, mode: ExecutionMode, sentinel: &str, port: u16) {
    for key in RAW_LLM_KEYS {
        cmd.env_remove(key);
    }
    for (key, value) in child_env_pairs(mode, sentinel, port) {
        cmd.env(key, value);
    }
}

fn systemd_run_usable() -> bool {
    Command::new("systemd-run")
        .args(["--quiet", "--wait", "--pipe", "--collect", "--", "/bin/true"])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

fn resolve_acp_exec_bin() -> Result<PathBuf, AcpLaunchError> {
    if let Some(explicit) = env_path("ATOOLS_ACP_EXEC") {
        if explicit.is_file() {
            return Ok(explicit);
        }
    }
    if let Some(target) = env_path("CARGO_TARGET_DIR") {
        for profile in ["debug", "release"] {
            let cand = target.join(profile).join("acp-exec");
            if cand.is_file() {
                return Ok(cand);
            }
        }
    }
    if let Ok(exe) = env::current_exe() {
        if let Some(dir) = exe.parent() {
            let sibling = dir.join("acp-exec");
            if sibling.is_file() {
                return Ok(sibling);
            }
            if let Some(up) = dir.parent() {
                let cand = up.join("acp-exec");
                if cand.is_file() {
                    return Ok(cand);
                }
            }
        }
    }
    if let Some(path) = env::var_os("PATH") {
        for dir in env::split_paths(&path) {
            let cand = dir.join("acp-exec");
            if cand.is_file() {
                return Ok(cand);
            }
        }
    }
    let libexec = PathBuf::from("/usr/local/libexec/atools/acp-exec");
    if libexec.is_file() {
        return Ok(libexec);
    }
    Err(AcpLaunchError::new("acp-exec binary not found"))
}

fn env_path(key: &str) -> Option<PathBuf> {
    env::var_os(key).filter(|v| !v.is_empty()).map(PathBuf::from)
}

fn wait_child(child: &mut std::process::Child, timeout: Duration) -> Result<std::process::ExitStatus, AcpLaunchError> {
    let start = Instant::now();
    loop {
        if let Some(status) = child.try_wait()? {
            return Ok(status);
        }
        if start.elapsed() > timeout {
            let _ = child.kill();
            let _ = child.wait();
            return Err(AcpLaunchError::new("acp-exec timed out"));
        }
        std::thread::sleep(Duration::from_millis(20));
    }
}

fn mint_run_id() -> String {
    static CTR: AtomicU64 = AtomicU64::new(1);
    let mut bytes = [0u8; 8];
    let filled = File::open("/dev/urandom").ok().and_then(|mut f| f.read_exact(&mut bytes).ok()).is_some();
    if !filled {
        let n = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_nanos() as u64).unwrap_or(1);
        bytes.copy_from_slice(&n.to_le_bytes());
        let c = CTR.fetch_add(1, Ordering::Relaxed);
        for (i, b) in c.to_le_bytes().iter().enumerate() {
            bytes[i] ^= b;
        }
    }
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::from("r_");
    for b in bytes {
        out.push(HEX[(b >> 4) as usize] as char);
        out.push(HEX[(b & 0x0f) as usize] as char);
    }
    out
}

/// Visible for tests that need to inspect rewritten child environment keys.
pub fn planned_child_env(mode: ExecutionMode, sentinel: &str) -> Vec<(String, String)> {
    child_env_pairs(mode, sentinel, proxy_port())
}
