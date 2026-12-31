//! Canonical OS sandbox path validation and `systemd-run` argv construction.

use std::env;
use std::fs;
use std::path::{Component, Path, PathBuf};

use crate::io_util::{shell_quote, writeln_stderr, writeln_stdout};

const SANDBOX_USER: &str = "atools_worker";
const RAW_LLM_KEYS: &[&str] = &["OPENAI_API_KEY", "GOOGLE_API_KEY", "XAI_API_KEY", "ANTHROPIC_API_KEY"];
const HARDENING: &[&str] = &[
    "NoNewPrivileges=yes", "RestrictNamespaces=yes", "SystemCallFilter=~@mount", "CapabilityBoundingSet=",
    "AmbientCapabilities=", "RestrictSUIDSGID=yes", "ProtectKernelTunables=yes", "ProtectControlGroups=yes",
    "ProtectProc=invisible", "PrivateTmp=yes", "PrivateDevices=yes", "SystemCallArchitectures=native",
    "KillMode=control-group", "TimeoutStopSec=5s", "SendSIGKILL=yes", "MemoryHigh=1800M", "MemoryMax=2200M",
    "TasksMax=192", "OOMScoreAdjust=200",
];

#[derive(Debug, Clone, Default)]
pub struct SandboxSpec {
    pub session: String,
    pub timeout: String,
    pub cwd: PathBuf,
    pub deny: Vec<PathBuf>,
    pub ro: Vec<PathBuf>,
    pub rw: Vec<PathBuf>,
    pub profile_home: Option<PathBuf>,
}

#[derive(Debug)]
pub struct SandboxError {
    pub message: String,
}

impl SandboxError {
    fn new(message: impl Into<String>) -> Self {
        Self { message: message.into() }
    }
}

impl std::fmt::Display for SandboxError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}", self.message)
    }
}

pub fn sandbox_requested() -> bool {
    env_paths("ATOOLS_SANDBOX_DENY").next().is_some()
        || env_paths("ATOOLS_SANDBOX_RO").next().is_some()
        || env_paths("ATOOLS_SANDBOX_RW").next().is_some()
        || env::var("ATOOLS_PROFILE_HOME").ok().filter(|s| !s.trim().is_empty()).is_some()
}

fn env_paths(key: &str) -> impl Iterator<Item = PathBuf> {
    env::var(key).unwrap_or_default().lines().map(str::trim).filter(|s| !s.is_empty()).map(PathBuf::from).collect::<Vec<_>>().into_iter()
}

pub fn spec_from_env(session: &str, timeout: &str, cwd: Option<&Path>) -> SandboxSpec {
    let cwd = cwd.map(Path::to_path_buf).or_else(|| env::current_dir().ok()).unwrap_or_else(|| PathBuf::from("."));
    SandboxSpec {
        session: session.to_string(),
        timeout: timeout.to_string(),
        cwd,
        deny: env_paths("ATOOLS_SANDBOX_DENY").collect(),
        ro: env_paths("ATOOLS_SANDBOX_RO").collect(),
        rw: env_paths("ATOOLS_SANDBOX_RW").collect(),
        profile_home: env::var("ATOOLS_PROFILE_HOME").ok().filter(|s| !s.trim().is_empty()).map(PathBuf::from),
    }
}

fn fail(msg: impl Into<String>) -> SandboxError {
    SandboxError::new(msg)
}

/// Inspect every prefix with `lstat` before canonicalize. Fail closed on
/// relative paths, `..`, missing components, or any symlink.
pub fn inspect_and_canonicalize(raw: &Path) -> Result<PathBuf, SandboxError> {
    if raw.as_os_str().is_empty() {
        return Err(fail("sandbox path is empty"));
    }
    if !raw.is_absolute() {
        return Err(fail(format!("sandbox path must be absolute: {}", raw.display())));
    }
    let mut cursor = PathBuf::from("/");
    for comp in raw.components() {
        match comp {
            Component::Prefix(_) | Component::RootDir => {}
            Component::CurDir => return Err(fail(format!("sandbox path contains '.': {}", raw.display()))),
            Component::ParentDir => return Err(fail(format!("sandbox path contains '..': {}", raw.display()))),
            Component::Normal(name) => {
                cursor.push(name);
                let meta = fs::symlink_metadata(&cursor).map_err(|_| fail(format!("sandbox path does not exist: {}", cursor.display())))?;
                if meta.file_type().is_symlink() {
                    return Err(fail(format!("sandbox path contains a symlink: {}", cursor.display())));
                }
            }
        }
    }
    let canon = fs::canonicalize(&cursor).map_err(|_| fail(format!("cannot canonicalize {}", cursor.display())))?;
    if canon != cursor {
        return Err(fail(format!("sandbox path resolved unexpectedly: {}", raw.display())));
    }
    Ok(canon)
}

fn is_strict_descendant(child: &Path, parent: &Path) -> bool {
    child != parent && child.starts_with(parent)
}

fn paths_overlap(a: &Path, b: &Path) -> bool {
    a == b || a.starts_with(b) || b.starts_with(a)
}

fn reject_ro_rw_conflicts(ro: &[PathBuf], rw: &[PathBuf]) -> Result<(), SandboxError> {
    for r in ro {
        for w in rw {
            if paths_overlap(r, w) {
                return Err(fail(format!("conflicting --sandbox-ro and --sandbox-rw overlap: {} vs {}", r.display(), w.display())));
            }
        }
    }
    Ok(())
}

fn reject_same_path_deny_conflict(deny: &[PathBuf], others: &[PathBuf], kind: &str) -> Result<(), SandboxError> {
    for d in deny {
        for o in others {
            if d == o {
                return Err(fail(format!("conflicting --sandbox-deny and --sandbox-{kind} on the same path: {}", d.display())));
            }
        }
    }
    Ok(())
}

fn resolve_list(paths: &[PathBuf]) -> Result<Vec<PathBuf>, SandboxError> {
    paths.iter().map(|p| inspect_and_canonicalize(p)).collect()
}

pub fn resolve_atools_root() -> Result<PathBuf, SandboxError> {
    let raw = env::var("ATOOLS_ROOT").ok().filter(|s| !s.trim().is_empty()).unwrap_or_else(|| "/root/atools".into());
    inspect_and_canonicalize(Path::new(raw.trim()))
}

pub fn validate_spec(spec: &SandboxSpec) -> Result<ValidatedSandbox, SandboxError> {
    if spec.session.trim().is_empty() {
        return Err(fail("sandbox session name is empty"));
    }
    let cwd = inspect_and_canonicalize(&spec.cwd)?;
    let deny = resolve_list(&spec.deny)?;
    let ro = resolve_list(&spec.ro)?;
    let rw = resolve_list(&spec.rw)?;
    let profile = spec.profile_home.as_ref().map(|p| inspect_and_canonicalize(p)).transpose()?;
    reject_ro_rw_conflicts(&ro, &rw)?;
    reject_same_path_deny_conflict(&deny, &ro, "ro")?;
    reject_same_path_deny_conflict(&deny, &rw, "rw")?;
    if let Some(prof) = &profile {
        for r in &ro {
            if paths_overlap(prof, r) {
                return Err(fail(format!("conflicting --profile-home and --sandbox-ro overlap: {} vs {}", prof.display(), r.display())));
            }
        }
    }
    // Nested ro/rw under a deny parent is explicitly allowed.
    for child in ro.iter().chain(rw.iter()) {
        for parent in &deny {
            if child == parent {
                return Err(fail("deny/bind same path"));
            }
            let _ = is_strict_descendant(child, parent);
        }
    }
    let repo = resolve_atools_root()?;
    let session_dir = env::var("ATOOLS_SESSION_DIR")
        .ok()
        .filter(|s| !s.trim().is_empty())
        .map(|s| inspect_and_canonicalize(Path::new(s.trim())))
        .transpose()?;
    Ok(ValidatedSandbox {
        session: sanitize_unit_token(&spec.session),
        timeout: spec.timeout.clone(),
        cwd,
        deny,
        ro,
        rw,
        profile_home: profile,
        repo_root: repo,
        session_dir,
    })
}

#[derive(Debug, Clone)]
pub struct ValidatedSandbox {
    pub session: String,
    pub timeout: String,
    pub cwd: PathBuf,
    pub deny: Vec<PathBuf>,
    pub ro: Vec<PathBuf>,
    pub rw: Vec<PathBuf>,
    pub profile_home: Option<PathBuf>,
    pub repo_root: PathBuf,
    pub session_dir: Option<PathBuf>,
}

pub fn sanitize_unit_token(raw: &str) -> String {
    let mut out = String::new();
    for c in raw.chars() {
        if c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.' | ':') {
            out.push(c);
        } else {
            out.push('-');
        }
    }
    if out.is_empty() { "session".into() } else { out }
}

fn runtime_max_sec(timeout: &str) -> String {
    let trimmed = timeout.trim();
    if trimmed.is_empty() || trimmed.eq_ignore_ascii_case("off") || trimmed == "0" {
        return "infinity".into();
    }
    match atools_core::duration::duration_to_seconds(trimmed) {
        Some(secs) if secs > 0 => secs.to_string(),
        _ => "1800".into(),
    }
}

fn push_prop(argv: &mut Vec<String>, prop: impl Into<String>) {
    argv.push("-p".into());
    argv.push(prop.into());
}

fn bind_pair(path: &Path) -> String {
    let s = path.display().to_string();
    format!("{s}:{s}")
}

fn clean_artifact_id(raw: &str) -> Option<String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return None;
    }
    trimmed.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_')).then(|| trimmed.to_string())
}

/// Mask `/var/lib/atools` with a read-only tmpfs and punch through this run's artifacts.
/// Never emit `InaccessiblePaths=/var/lib/atools` (that blocks child bind mounts).
pub fn atools_three_root_props(artifact_id: &str) -> Vec<String> {
    let mut props = vec!["TemporaryFileSystem=/var/lib/atools:ro,mode=0755".to_string()];
    if let Some(aid) = clean_artifact_id(artifact_id) {
        let path = format!("/var/lib/atools/artifacts/{aid}");
        props.push(format!("BindReadOnlyPaths={path}:{path}"));
    }
    props
}

pub fn atools_three_root_argv(artifact_id: &str) -> Vec<String> {
    let mut argv = Vec::new();
    for prop in atools_three_root_props(artifact_id) {
        push_prop(&mut argv, prop);
    }
    argv
}

fn artifact_id_from_env() -> String {
    env::var("ATOOLS_ARTIFACT_ID").ok().filter(|s| !s.trim().is_empty()).or_else(|| env::var("ATOOLS_AID").ok()).unwrap_or_default()
}

fn sentinel_token_from_env() -> Option<String> {
    env::var("ATOOLS_RUN_SENTINEL").ok().map(|s| s.trim().to_string()).filter(|s| !s.is_empty())
}

/// Drop inherited raw LLM keys when a per-Run sentinel is active.
pub fn scrub_raw_llm_keys(argv: &mut Vec<String>) {
    let Some(token) = sentinel_token_from_env() else {
        return;
    };
    push_prop(argv, format!("UnsetEnvironment={}", RAW_LLM_KEYS.join(" ")));
    let replacement = if token.starts_with("r_sent_") { token } else { String::new() };
    for key in RAW_LLM_KEYS {
        argv.push(format!("--setenv={key}={replacement}"));
    }
}

pub fn build_systemd_run_argv(valid: &ValidatedSandbox) -> Vec<String> {
    let mut argv = vec![
        "systemd-run".into(),
        format!("--unit=arouter-sbx-{}", valid.session),
        "--wait".into(),
        "--pipe".into(),
        "--collect".into(),
    ];
    push_prop(&mut argv, "Type=exec");
    push_prop(&mut argv, format!("User={SANDBOX_USER}"));
    push_prop(&mut argv, format!("Group={SANDBOX_USER}"));
    push_prop(&mut argv, "SupplementaryGroups=");
    push_prop(&mut argv, "UMask=0027");
    push_prop(&mut argv, format!("WorkingDirectory={}", valid.cwd.display()));
    push_prop(&mut argv, "ProtectHome=tmpfs");
    push_prop(&mut argv, "ProtectSystem=strict");
    push_prop(&mut argv, format!("BindReadOnlyPaths={}", bind_pair(&valid.repo_root)));
    for prop in atools_three_root_props(&artifact_id_from_env()) {
        push_prop(&mut argv, prop);
    }
    for deny in &valid.deny {
        push_prop(&mut argv, format!("TemporaryFileSystem={}:ro", deny.display()));
    }
    for ro in &valid.ro {
        push_prop(&mut argv, format!("BindReadOnlyPaths={}", bind_pair(ro)));
    }
    for rw in &valid.rw {
        push_prop(&mut argv, format!("BindPaths={}", bind_pair(rw)));
    }
    if let Some(prof) = &valid.profile_home {
        push_prop(&mut argv, format!("BindPaths={}", bind_pair(prof)));
    }
    if let Some(sdir) = &valid.session_dir {
        let already = valid.rw.iter().any(|p| p == sdir) || valid.profile_home.as_ref() == Some(sdir);
        if !already {
            push_prop(&mut argv, format!("BindPaths={}", bind_pair(sdir)));
        }
    }
    for prop in HARDENING {
        push_prop(&mut argv, *prop);
    }
    push_prop(&mut argv, format!("RuntimeMaxSec={}", runtime_max_sec(&valid.timeout)));
    argv.push("--setenv=ATOOLS_IN_SANDBOX_UNIT=1".into());
    if let Some(prof) = &valid.profile_home {
        argv.push(format!("--setenv=HOME={}", prof.display()));
        argv.push(format!("--setenv=XDG_CONFIG_HOME={}/.config", prof.display()));
        argv.push(format!("--setenv=XDG_CACHE_HOME={}/.cache", prof.display()));
    }
    if let Some(sdir) = &valid.session_dir {
        argv.push(format!("--setenv=ATOOLS_SESSION_DIR={}", sdir.display()));
        argv.push(format!("--setenv=ATOOLS_LOG_DIR={}", sdir.display()));
    }
    scrub_raw_llm_keys(&mut argv);
    argv.push("--".into());
    argv
}

pub fn sandbox_argv_for(spec: &SandboxSpec) -> Result<Vec<String>, SandboxError> {
    Ok(build_systemd_run_argv(&validate_spec(spec)?))
}

pub fn sandbox_shell_prefix(spec: &SandboxSpec) -> Result<String, SandboxError> {
    Ok(sandbox_argv_for(spec)?.iter().map(|a| shell_quote(a)).collect::<Vec<_>>().join(" "))
}

fn take_flag(args: &[String], i: &mut usize, inline: Option<String>) -> Result<String, i32> {
    if let Some(v) = inline {
        *i += 1;
        return Ok(v);
    }
    let Some(v) = args.get(*i + 1) else {
        let _ = writeln_stderr("Usage: arouter sandbox-argv --session <name> [--timeout dur] [--cwd path] [--sandbox-deny path] [--sandbox-ro path] [--sandbox-rw path] [--profile-home path]");
        return Err(2);
    };
    *i += 2;
    Ok(v.clone())
}

pub fn cmd_sandbox_argv(args: &[String]) -> i32 {
    let mut spec = SandboxSpec { timeout: "30m".into(), cwd: env::current_dir().unwrap_or_else(|_| PathBuf::from("/")), ..SandboxSpec::default() };
    let mut i = 0;
    while i < args.len() {
        let tok = args[i].as_str();
        let (key, inline) = match tok.split_once('=') {
            Some((k, v)) if k.starts_with("--") => (k, Some(v.to_string())),
            _ => (tok, None),
        };
        match key {
            "--session" | "--label" => match take_flag(args, &mut i, inline) { Ok(v) => spec.session = v, Err(c) => return c },
            "--timeout" => match take_flag(args, &mut i, inline) { Ok(v) => spec.timeout = v, Err(c) => return c },
            "--cwd" => match take_flag(args, &mut i, inline) { Ok(v) => spec.cwd = PathBuf::from(v), Err(c) => return c },
            "--sandbox-deny" => match take_flag(args, &mut i, inline) { Ok(v) => spec.deny.push(PathBuf::from(v)), Err(c) => return c },
            "--sandbox-ro" => match take_flag(args, &mut i, inline) { Ok(v) => spec.ro.push(PathBuf::from(v)), Err(c) => return c },
            "--sandbox-rw" => match take_flag(args, &mut i, inline) { Ok(v) => spec.rw.push(PathBuf::from(v)), Err(c) => return c },
            "--profile-home" => match take_flag(args, &mut i, inline) { Ok(v) => spec.profile_home = Some(PathBuf::from(v)), Err(c) => return c },
            _ => { let _ = writeln_stderr(&format!("🚨 [ERROR] Unrecognized argument '{tok}'.")); return 2; }
        }
    }
    if spec.session.trim().is_empty() {
        let _ = writeln_stderr("🚨 [ERROR] sandbox-argv requires --session.");
        return 2;
    }
    match sandbox_argv_for(&spec) {
        Ok(argv) => { for item in argv { if writeln_stdout(&item) != 0 { return 1; } } 0 }
        Err(err) => { let _ = writeln_stderr(&format!("🚨 [ERROR] {err}")); 2 }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_lock::env_guard;
    use std::os::unix::fs::symlink;

    fn scratch() -> PathBuf {
        let dir = env::temp_dir().join(format!("sbx-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn rejects_relative_and_dotdot_and_symlinks() {
        let _g = env_guard();
        let dir = scratch();
        env::set_var("ATOOLS_ROOT", &dir);
        assert!(inspect_and_canonicalize(Path::new("relative")).is_err());
        let nested = dir.join("a");
        fs::create_dir_all(&nested).unwrap();
        assert!(inspect_and_canonicalize(&dir.join("a").join("..").join("a")).is_err());
        let leaf = dir.join("leaf");
        fs::write(&leaf, b"x").unwrap();
        let link = dir.join("link");
        symlink(&leaf, &link).unwrap();
        assert!(inspect_and_canonicalize(&link).is_err());
        let mid = dir.join("mid");
        symlink(&nested, &mid).unwrap();
        fs::create_dir_all(nested.join("child")).unwrap();
        assert!(inspect_and_canonicalize(&mid.join("child")).is_err());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn nested_ro_under_deny_ok_same_path_conflict_rejected() {
        let _g = env_guard();
        let dir = scratch();
        env::set_var("ATOOLS_ROOT", &dir);
        let deny = dir.join("actl");
        let inbox = deny.join("inbox");
        let outbox = deny.join("outbox");
        fs::create_dir_all(&inbox).unwrap();
        fs::create_dir_all(&outbox).unwrap();
        let spec = SandboxSpec { session: "job".into(), timeout: "15s".into(), cwd: dir.clone(), deny: vec![deny], ro: vec![inbox.clone()], rw: vec![outbox], profile_home: None };
        let joined = sandbox_argv_for(&spec).unwrap().join(" ");
        for needle in ["arouter-sbx-job", "ProtectHome=tmpfs", "TemporaryFileSystem=", "BindReadOnlyPaths=", "BindPaths=", "NoNewPrivileges=yes", "RestrictNamespaces=yes", "SystemCallFilter=~@mount", "RuntimeMaxSec=15", "ATOOLS_IN_SANDBOX_UNIT=1"] {
            assert!(joined.contains(needle), "{needle}");
        }
        let conflict = SandboxSpec { session: "job".into(), timeout: "15s".into(), cwd: dir.clone(), deny: vec![], ro: vec![inbox.clone()], rw: vec![inbox], profile_home: None };
        assert!(sandbox_argv_for(&conflict).is_err());
        let _ = fs::remove_dir_all(&dir);
        env::remove_var("ATOOLS_ROOT");
    }
}
