//! Detached tmux session spawn and Goose compact thresholds.

use std::env;
use std::fs;
use std::path::Path;
use std::process::Command;
use std::sync::OnceLock;

use regex::Regex;
use serde_json::{json, Value};

use super::script::create_runner_script;
use super::store::{
    atomic_write_text, cleanup_session_metadata, ensure_environment, find_canonical_session, get_exit_path, get_log_path,
    is_legacy_flat_test_mode, list_active_tmux_sessions, record_exit, resolve_metadata_dir, save_session_metadata,
};
use crate::hooks::{emit_session_started, emit_user_turn};
use crate::io_util::{shell_quote, writeln_stderr, writeln_stdout};
use super::family::inject_d61_fields;

pub const RESUME_WATCHDOG_DEFAULT: &str = "8h";

fn provider_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^\s*active_provider\s*:\s*([A-Za-z0-9._-]+)").expect("provider"))
}

pub fn parse_max_turns_env() -> Option<i64> {
    let raw = env::var("ATOOLS_MAX_ACTIONS").ok().filter(|s| !s.is_empty()).or_else(|| env::var("ATOOLS_MAX_TURNS").ok());
    let clean = raw?.trim().to_ascii_lowercase();
    if clean.is_empty() {
        return None;
    }
    if clean == "0" || clean == "unlimited" {
        return Some(0);
    }
    clean.parse::<i64>().ok().filter(|_| clean.chars().all(|c| c.is_ascii_digit()))
}

pub use super::family::execution_class_for_session;

pub fn resolve_goose_auto_compact_threshold(
    session_name: &str,
    execution_class: Option<&str>,
    single_shot: bool,
    explicit_threshold: Option<&str>,
    subworker_active: Option<bool>,
) -> String {
    let override_v = explicit_threshold.unwrap_or("").trim().to_string();
    if single_shot {
        if !override_v.is_empty() && env::var("ATOOLS_FORCE_SINGLE_SHOT_COMPACT").ok().as_deref() == Some("1") {
            return override_v;
        }
        return "0.0".into();
    }
    if !override_v.is_empty() {
        return override_v;
    }
    let role = execution_class_for_session(session_name, execution_class, subworker_active);
    if role == "L1" { "0.50".into() } else { "0.80".into() }
}

pub fn goose_default_provider() -> String {
    let mut cfg = env::var_os("HOME").map(std::path::PathBuf::from).unwrap_or_else(|| ".".into());
    cfg.push(".config/goose/config.yaml");
    if let Ok(text) = fs::read_to_string(&cfg) {
        for line in text.lines() {
            if let Some(c) = provider_re().captures(line) {
                return c.get(1).map(|m| m.as_str().to_ascii_lowercase()).unwrap_or_else(|| "google".into());
            }
        }
    }
    let env_p = env::var("GOOSE_PROVIDER").unwrap_or_else(|_| "google".into());
    let t = env_p.trim().to_ascii_lowercase();
    if t.is_empty() { "google".into() } else { t }
}

pub fn prompt_from_dispatch(dispatch_args: &[String]) -> String {
    let mut parts = Vec::new();
    let mut skip = false;
    for arg in dispatch_args.iter().skip(1) {
        if skip {
            skip = false;
            continue;
        }
        if matches!(arg.as_str(), "--session-id" | "--provider" | "--model" | "--max-turns" | "--max-tool-repetitions" | "--system" | "--name" | "--resume") {
            if arg != "--resume" {
                skip = true;
            }
            continue;
        }
        if !arg.is_empty() && !arg.starts_with('-') {
            parts.push(arg.trim().to_string());
        }
    }
    parts.join(" ")
}

pub struct SpawnRequest<'a> {
    pub session_name: &'a str,
    pub tier: &'a str,
    pub model: &'a str,
    pub engine: &'a str,
    pub engine_script: &'a str,
    pub dispatch_args: &'a [String],
    pub watchdog_timeout: &'a str,
    pub kill_grace: &'a str,
    pub cwd: Option<String>,
    pub auto_stream: bool,
    pub keep_log: bool,
    pub extra: Option<Value>,
}

pub fn write_foreground_session_audit(session_name: &str, tier: &str, model: &str, engine: &str) -> Result<std::path::PathBuf, super::store::ProcessError> {
    ensure_environment();
    let mut extra = json!({});
    inject_d61_fields(&mut extra, session_name, model, engine);
    save_session_metadata(session_name, tier, model, engine, Some(&extra))
}

pub fn spawn_detached_session(req: SpawnRequest<'_>) -> i32 {
    if list_active_tmux_sessions().contains_key(req.session_name) {
        let _ = writeln_stderr(&format!("🚨 [ERROR] Active tmux session already exists with label '{}'.", req.session_name));
        return 73;
    }
    if !req.keep_log && !is_legacy_flat_test_mode() && env::var_os("ATOOLS_CANONICAL_ID").is_none() {
        if let Some(existing) = find_canonical_session(req.session_name, true) {
            let id = existing.get("id").and_then(|v| v.as_str()).unwrap_or("");
            let _ = writeln_stderr(&format!(
                "🚨 [ERROR] Label '{}' already exists in canonical storage ({id}). Use 'arouter resume --label {}' to continue it, or choose a new unique label.",
                req.session_name, req.session_name
            ));
            return 73;
        }
    }
    ensure_environment();
    let work_dir = req.cwd.clone().unwrap_or_else(|| env::current_dir().map(|p| p.display().to_string()).unwrap_or_else(|_| ".".into()));
    let prompt_text = prompt_from_dispatch(req.dispatch_args);
    let mut meta_extra = json!({
        "prompt": prompt_text,
        "watchdog": req.watchdog_timeout,
        "kill_grace": req.kill_grace,
        "cwd": work_dir,
        "_keep_log": req.keep_log,
    });
    if let Some(turns) = parse_max_turns_env() {
        meta_extra["max_turns"] = json!(turns);
    }
    if env::var("ATOOLS_SINGLE_SHOT").ok().as_deref() == Some("1") {
        meta_extra["single_shot"] = json!(true);
    }
    if let Ok(instr) = env::var("ATOOLS_INSTRUCTIONS_FILE") {
        if !instr.trim().is_empty() {
            meta_extra["instructions_file"] = json!(instr.trim());
        }
    }
    if let Ok(thinking) = env::var("ATOOLS_THINKING") {
        if !thinking.trim().is_empty() {
            meta_extra["thinking"] = json!(thinking.trim());
        }
    }
    super::notify_meta::inject_env_notify_metadata(&mut meta_extra);
    if let Some(extra) = req.extra.as_ref().and_then(|v| v.as_object()) {
        if let Some(obj) = meta_extra.as_object_mut() {
            for (k, v) in extra {
                obj.insert(k.clone(), v.clone());
            }
        }
    }
    let mut resolved_model = req.model.to_string();
    let mut dispatch = req.dispatch_args.to_vec();
    if req.engine.trim().eq_ignore_ascii_case("goose") {
        let mut explicit = meta_extra.get("provider").and_then(|v| v.as_str()).unwrap_or("").trim().to_ascii_lowercase();
        if resolved_model.contains(':') {
            explicit = resolved_model.split(':').next().unwrap_or("").trim().to_ascii_lowercase();
        } else if explicit.is_empty() {
            explicit = goose_default_provider();
        }
        if !explicit.is_empty() {
            meta_extra["provider"] = json!(explicit);
            if !resolved_model.is_empty() && !resolved_model.contains(':') && !matches!(resolved_model.as_str(), "-" | "auto" | "default") && !is_legacy_flat_test_mode() {
                resolved_model = format!("{explicit}:{resolved_model}");
            }
            if dispatch.first().map(String::as_str) == Some(req.model) && !is_legacy_flat_test_mode() && !req.model.contains(':') && !matches!(req.model, "-" | "auto" | "default") {
                dispatch[0] = format!("{explicit}:{}", dispatch[0]);
            }
        }
    }
    let preview_banner = meta_extra.get("preview_banner").and_then(|v| v.as_str()).unwrap_or("").to_string();
    if let Some(obj) = meta_extra.as_object_mut() {
        obj.remove("preview_banner");
    }
    inject_d61_fields(&mut meta_extra, req.session_name, &resolved_model, req.engine);
    let Ok(mpath) = save_session_metadata(req.session_name, req.tier, &resolved_model, req.engine, Some(&meta_extra)) else {
        let _ = writeln_stderr("🚨 [ERROR] Failed to save session metadata.");
        return 1;
    };
    let cdir = if is_legacy_flat_test_mode() { None } else { Some(mpath.parent().unwrap_or(Path::new(".")).to_path_buf()) };
    let cid = cdir.as_ref().and_then(|p| p.file_name()).map(|s| s.to_string_lossy().to_string()).unwrap_or_else(|| req.session_name.to_string());
    let log_file = get_log_path(req.session_name);
    let exit_path = get_exit_path(req.session_name);
    let exit_tmp = if is_legacy_flat_test_mode() {
        resolve_metadata_dir().join(format!("{}.exit.tmp", req.session_name))
    } else {
        cdir.as_ref().map(|d| d.join("exit.code.tmp")).unwrap_or_else(|| exit_path.with_extension("tmp"))
    };
    let notified = exit_path.with_extension("notified");
    let gate = if is_legacy_flat_test_mode() {
        resolve_metadata_dir().join(format!("{}.pipe_ready", req.session_name))
    } else {
        cdir.as_ref().map(|d| d.join(".pipe_ready")).unwrap_or_else(|| resolve_metadata_dir().join(".pipe_ready"))
    };
    let preview = if is_legacy_flat_test_mode() {
        resolve_metadata_dir().join(format!("{}.preview", req.session_name))
    } else {
        cdir.as_ref().map(|d| d.join("preview.txt")).unwrap_or_else(|| resolve_metadata_dir().join("preview.txt"))
    };
    if !req.keep_log && log_file.exists() {
        let _ = fs::remove_file(&log_file);
    }
    let legacy_exit = cdir.as_ref().map(|d| d.join(format!("{}.exit", req.session_name)));
    let mut stale = vec![exit_path.clone(), exit_tmp.clone(), notified.clone(), gate.clone()];
    if let Some(leg) = &legacy_exit {
        stale.push(leg.clone());
        stale.push(Path::new(&format!("{}.tmp", leg.display())).to_path_buf());
    }
    for p in &stale {
        if p.exists() {
            let _ = fs::remove_file(p);
        }
    }
    if !log_file.exists() {
        let _ = atomic_write_text(&log_file, "", 0o600);
    }
    if !preview_banner.is_empty() {
        let _ = atomic_write_text(&preview, &preview_banner, 0o600);
    }
    if super::sandbox::sandbox_requested() {
        let spec = super::sandbox::spec_from_env(req.session_name, req.watchdog_timeout, Some(Path::new(&work_dir)));
        if let Err(err) = super::sandbox::validate_spec(&spec) {
            let _ = writeln_stderr(&format!("🚨 [ERROR] {err}"));
            return 2;
        }
    }
    let boot_result = with_runner_detached(req.auto_stream, || {
        create_runner_script(
            req.session_name,
            req.engine_script,
            &dispatch,
            req.watchdog_timeout,
            req.kill_grace,
            req.tier,
            &resolved_model,
            req.engine,
            cdir.as_deref(),
            Some(&cid),
        )
    });
    let Ok(boot) = boot_result else {
        if super::sandbox::sandbox_requested() {
            let _ = writeln_stderr("🚨 [ERROR] Failed to write sandboxed runner script.");
            return 2;
        }
        let _ = writeln_stderr("🚨 [ERROR] Failed to write runner script.");
        return 1;
    };
    let (cols, rows) = terminal_size();
    let cmd = [
        "tmux", "new-session", "-d", "-s", req.session_name, "-x", &cols.to_string(), "-y", &rows.to_string(), "-c", &work_dir,
        &format!("bash {}", shell_quote(&boot.display().to_string())),
    ];
    let res = Command::new(cmd[0]).args(&cmd[1..]).output();
    let Ok(res) = res else {
        let _ = writeln_stderr("🚨 [ERROR] Failed to start tmux session: tmux missing");
        let _ = record_exit(req.session_name, 78, true);
        cleanup_session_metadata(req.session_name);
        return 78;
    };
    if !res.status.success() {
        let err = String::from_utf8_lossy(&res.stderr);
        let _ = writeln_stderr(&format!("🚨 [ERROR] Failed to start tmux session: {err}"));
        let code = res.status.code().unwrap_or(78);
        let _ = record_exit(req.session_name, code, true);
        cleanup_session_metadata(req.session_name);
        return code;
    }
    let _ = Command::new("tmux").args(["set-option", "-t", req.session_name, "remain-on-exit", "off"]).status();
    if !verify_pipe_pane(req.session_name, &log_file) {
        let _ = writeln_stderr(&format!("🚨 [ERROR] Failed to establish verified console capture (pipe-pane) for '{}'. Failing closed.", req.session_name));
        let _ = Command::new("tmux").args(["kill-session", "-t", req.session_name]).status();
        let _ = record_exit(req.session_name, 78, true);
        cleanup_session_metadata(req.session_name);
        return 78;
    }
    if env::var("ATOOLS_NEVER_RELEASE_GATE").ok().as_deref() != Some("1") {
        let _ = atomic_write_text(&gate, "1\n", 0o600);
    }
    if super::notify_meta::notify_emit_allowed() {
        let origin = req.extra.as_ref().and_then(|v| v.get("origin")).and_then(|v| v.as_str()).unwrap_or("");
        let resumed = req.extra.as_ref().and_then(|v| v.get("resumed_from")).and_then(|v| v.as_str()).unwrap_or("");
        let prompt = req.extra.as_ref().and_then(|v| v.get("prompt")).and_then(|v| v.as_str()).unwrap_or(&prompt_text);
        emit_session_started(req.session_name, prompt, origin, resumed);
        let follow = req.extra.as_ref().and_then(|v| v.get("followup")).and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
        if !resumed.is_empty() && !follow.is_empty() && !origin.eq_ignore_ascii_case("telegram") {
            let sha = req.extra.as_ref().and_then(|v| v.get("chat_id")).and_then(|v| v.as_str()).unwrap_or(resumed);
            emit_user_turn(req.session_name, &follow, &sha.chars().take(8).collect::<String>(), false);
        }
    }
    super::stream_live::prepare_live_tmux(req.session_name);
    if req.auto_stream {
        if req.engine.trim().eq_ignore_ascii_case("goose") && !prompt_text.is_empty() {
            let _ = writeln_stdout(&format!("⏳ [arouter] Initializing Goose & delivering prompt to '{}'...", req.session_name));
            let head: String = prompt_text.chars().take(20).collect();
            for _ in 0..50 {
                std::thread::sleep(std::time::Duration::from_millis(200));
                let pane = super::stream::pane_snapshot_text(req.session_name);
                if pane.contains("extensions ready") || pane.contains("Ctrl+C to interrupt") || (!head.is_empty() && pane.contains(&head)) {
                    std::thread::sleep(std::time::Duration::from_millis(300));
                    break;
                }
            }
        }
        if atools_core::terminal::is_simple_tty() {
            return super::stream_live::stream_session(req.session_name, req.watchdog_timeout, req.kill_grace, false, false);
        }
        return super::stream::attach_session(req.session_name, Some(true), false, false);
    }
    let _ = writeln_stdout(&format!("🚀 [arouter] Detached session '{}' spawned (canonical ID: {cid}).", req.session_name));
    let _ = writeln_stdout(&format!("📄 [arouter] Logs: {}", log_file.display()));
    let _ = writeln_stdout(&format!("👉 [arouter] Attach with: arouter attach {}", req.session_name));
    if !prompt_text.is_empty() && env::var("ATOOLS_SUPPRESS_RUNNER_BANNER").ok().as_deref() != Some("1") {
        let flat = prompt_text.lines().map(str::trim).filter(|l| !l.is_empty()).collect::<Vec<_>>().join(" | ");
        let _ = writeln_stdout(&format!("📋 [arouter] Prompt: {flat}"));
    }
    0
}

/// `ATOOLS_DETACHED=1` when the launch is headless or the caller already detached.
pub fn runner_should_export_detached(auto_stream: bool) -> bool {
    !auto_stream || env::var("ATOOLS_DETACHED").ok().as_deref() == Some("1")
}

fn with_runner_detached<T>(auto_stream: bool, body: impl FnOnce() -> T) -> T {
    let prev = env::var("ATOOLS_DETACHED").ok();
    let force = runner_should_export_detached(auto_stream);
    if force {
        env::set_var("ATOOLS_DETACHED", "1");
    }
    let out = body();
    if force {
        match prev {
            Some(value) => env::set_var("ATOOLS_DETACHED", value),
            None => env::remove_var("ATOOLS_DETACHED"),
        }
    }
    out
}

fn terminal_size() -> (u16, u16) {
    let cols = env::var("COLUMNS").ok().and_then(|s| s.parse().ok()).unwrap_or(80);
    let rows = env::var("LINES").ok().and_then(|s| s.parse().ok()).unwrap_or(24);
    (cols, rows)
}

pub fn verify_pipe_pane(session_name: &str, log_file: &Path) -> bool {
    if env::var("ATOOLS_FAIL_PIPE_PANE").ok().as_deref() == Some("1") {
        return false;
    }
    let quoted = shell_quote(&log_file.display().to_string());
    let pipe = Command::new("tmux").args(["pipe-pane", "-t", session_name, &format!("cat >> {quoted}")]).output();
    let Ok(pipe) = pipe else { return false };
    if !pipe.status.success() {
        return false;
    }
    let chk = Command::new("tmux").args(["display-message", "-p", "-t", session_name, "#{pane_pipe}"]).output();
    let Ok(chk) = chk else { return false };
    chk.status.success() && String::from_utf8_lossy(&chk.stdout).trim() == "1"
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_lock::env_guard;

    #[test]
    fn class_compact_prompt_and_turns() {
        let _g = env_guard();
        env::remove_var("ATOOLS_SUBWORKER_ACTIVE");
        env::remove_var("ATOOLS_FORCE_SINGLE_SHOT_COMPACT");
        assert_eq!(execution_class_for_session("job-L2", None, None), "L2");
        assert_eq!(execution_class_for_session("job-L0", None, None), "L0");
        assert_eq!(execution_class_for_session("job", Some("L1"), None), "L1");
        assert_eq!(resolve_goose_auto_compact_threshold("job", None, false, None, None), "0.50");
        assert_eq!(resolve_goose_auto_compact_threshold("job-L2", None, false, None, None), "0.80");
        assert_eq!(resolve_goose_auto_compact_threshold("job", None, true, Some("0.2"), None), "0.0");
        env::set_var("ATOOLS_FORCE_SINGLE_SHOT_COMPACT", "1");
        assert_eq!(resolve_goose_auto_compact_threshold("job", None, true, Some("0.2"), None), "0.2");
        env::remove_var("ATOOLS_FORCE_SINGLE_SHOT_COMPACT");
        env::set_var("ATOOLS_MAX_TURNS", "unlimited");
        assert_eq!(parse_max_turns_env(), Some(0));
        env::set_var("ATOOLS_MAX_ACTIONS", "4");
        assert_eq!(parse_max_turns_env(), Some(4));
        env::remove_var("ATOOLS_MAX_ACTIONS");
        env::remove_var("ATOOLS_MAX_TURNS");
        let args = vec!["model".into(), "--session-id".into(), "abc".into(), "do the thing".into()];
        assert_eq!(prompt_from_dispatch(&args), "do the thing");
        assert!(!goose_default_provider().is_empty());
    }

    #[test]
    fn foreground_audit_writes_d61_fields() {
        let _g = env_guard();
        let dir = std::env::temp_dir().join(format!("fg-d61-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        env::set_var("ATOOLS_SESSION_DIR", &dir);
        env::set_var("ATOOLS_LOG_DIR", &dir);
        env::remove_var("ATOOLS_EXECUTION_CLASS");
        let path = write_foreground_session_audit("fg-job", "cheap", "google_flex:gemini-2.5-flash", "goose").unwrap();
        let data: Value = serde_json::from_str(&fs::read_to_string(&path).unwrap()).unwrap();
        assert_eq!(data["resolved_engine"], "goose");
        assert_eq!(data["resolved_model"], "google_flex:gemini-2.5-flash");
        assert_eq!(data["resolved_family"], "google");
        assert_eq!(data["execution_class"], "L1");
        let _ = fs::remove_dir_all(&dir);
    }
}
