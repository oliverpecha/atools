//! Resume a tracked session by id or label.

use std::env;
use std::sync::OnceLock;

use regex::Regex;
use serde_json::{json, Value};

use super::spawn::{spawn_detached_session, SpawnRequest, RESUME_WATCHDOG_DEFAULT};
use super::store::{get_exit_path, is_legacy_flat_test_mode, list_active_tmux_sessions, load_session_metadata};
use crate::config::{load_tier_config, normalize_tier};
use crate::io_util::writeln_stderr;

fn goose_id_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^20\d{6}_\d+$").expect("goose id"))
}

fn any_day_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^\d{8}_\d+$").expect("day id"))
}

fn l2_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"-L([2-9]|[1-9][0-9]+)$").expect("l2"))
}

pub fn ids_match(left: &str, right: &str) -> bool {
    let a = left.trim().to_ascii_lowercase();
    let b = right.trim().to_ascii_lowercase();
    if a.is_empty() || b.is_empty() {
        return false;
    }
    if a == b {
        return true;
    }
    if goose_id_re().is_match(&a) || goose_id_re().is_match(&b) {
        return false;
    }
    a.len() >= 8 && b.len() >= 8 && (a.starts_with(&b) || b.starts_with(&a))
}

pub fn resolve_resume_session_name(full_uuid: &str, records: &[Value]) -> String {
    for rec in records {
        for key in ["id", "engine_session_id", "chat_id", "resumed_from"] {
            let val = rec.get(key).and_then(|v| v.as_str()).unwrap_or("");
            if ids_match(val, full_uuid) {
                let name = rec.get("label").or_else(|| rec.get("session")).and_then(|v| v.as_str()).unwrap_or("").trim();
                if !name.is_empty() {
                    return name.to_string();
                }
            }
        }
    }
    if any_day_re().is_match(full_uuid) || full_uuid.len() <= 16 {
        format!("none-{full_uuid}")
    } else {
        format!("none-{}", full_uuid.chars().take(8).collect::<String>())
    }
}

pub fn resume_tier_and_model(old: Option<&Value>) -> (String, String, bool) {
    let empty = json!({});
    let old = old.unwrap_or(&empty);
    let raw = old.get("tier").and_then(|v| v.as_str()).unwrap_or("").trim().to_ascii_lowercase();
    let mapped = normalize_tier(&raw);
    let prov = old.get("provider").and_then(|v| v.as_str()).unwrap_or("").trim().to_ascii_lowercase();
    let is_goose = old.get("engine").and_then(|v| v.as_str()).unwrap_or("").eq_ignore_ascii_case("goose");
    if mapped.is_some() || raw == "auto" {
        let tier = mapped.unwrap_or("auto").to_string();
        let mut model = old.get("model").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
        if model.is_empty() || model == "-" || model == "default" {
            let cfg = load_tier_config(None);
            model = cfg.get(&tier).cloned().unwrap_or_else(|| "auto".into());
        }
        if !model.is_empty() && !model.contains(':') && !prov.is_empty() && prov != "native" && is_goose {
            model = format!("{prov}:{model}");
        }
        return (tier, model, true);
    }
    let mut model = old.get("model").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
    if model == "-" || model == "default" {
        model.clear();
    }
    if !model.is_empty() && !model.contains(':') && !prov.is_empty() && prov != "native" && is_goose {
        model = format!("{prov}:{model}");
    }
    if raw == "direct" {
        ("direct".into(), model, false)
    } else {
        ("none".into(), model, false)
    }
}

pub fn build_resume_dispatch(engine: &str, model: &str, full_id: &str, follow: &str, session_name: &str, pass_model: bool, detach: bool) -> Vec<String> {
    let follow = follow.trim();
    let is_l2 = l2_re().is_match(session_name);
    if engine == "goose" {
        let mut args = vec![if model.is_empty() { "gemini-3.8-flash".into() } else { model.into() }, "--resume".into()];
        if !(is_l2 || (detach && !follow.is_empty())) {
            args.push("--history".into());
        }
        args.push("--session-id".into());
        args.push(full_id.into());
        if !follow.is_empty() {
            args.push(follow.into());
        }
        return args;
    }
    if engine == "aider" {
        let mut args = vec!["--no-auto-commits".into(), "--yes-always".into()];
        if pass_model && !model.is_empty() {
            args.push("--model".into());
            args.push(model.into());
        }
        if !follow.is_empty() {
            args.push("--message".into());
            args.push(follow.into());
        }
        return args;
    }
    let mut args = vec!["--no-auto-update".into(), "--rules".into()];
    args.push(crate::grok_cli::load_grok_telegram_rules().unwrap_or_default());
    if env::var("ATOOLS_GROK_ALWAYS_APPROVE").ok().as_deref() == Some("1") {
        args.push("--always-approve".into());
    } else {
        args.push("--permission-mode".into());
        args.push("auto".into());
    }
    if pass_model && !model.is_empty() {
        args.push("--model".into());
        args.push(crate::grok_cli::normalize_grok_model(model));
    }
    args.push("--resume".into());
    args.push(full_id.into());
    if !follow.is_empty() {
        args.push(follow.into());
    }
    args
}

pub fn classify_resume_engine(recorded: &str, fpath: &str, full_id: &str, explicit: Option<&str>) -> Result<String, &'static str> {
    let recorded = recorded.trim().to_ascii_lowercase();
    let fpath_norm = fpath.replace('\\', "/");
    let default_engine = if fpath_norm.starts_with("goose:") || any_day_re().is_match(full_id) {
        "goose".to_string()
    } else if fpath_norm.contains("/.grok/sessions/") || fpath_norm.contains("/.grok/agent-host/sessions/") {
        if recorded.is_empty() { "grok".into() } else { recorded.clone() }
    } else if fpath_norm.contains("/.cursor/") {
        if recorded.is_empty() { "cursor".into() } else { recorded.clone() }
    } else if recorded.is_empty() {
        "grok".into()
    } else {
        recorded.clone()
    };
    let historical = recorded == "cursor"
        || recorded == "cursor-agent"
        || fpath_norm.contains("/.cursor/")
        || (recorded.is_empty() && (default_engine == "cursor" || default_engine == "cursor-agent"));
    if historical {
        return Err("Historical Cursor Agent session cannot be resumed under Grok CLI (incompatible native store and CLI flags).");
    }
    let resolved = explicit.map(|s| s.trim().to_ascii_lowercase()).filter(|s| !s.is_empty()).unwrap_or(default_engine);
    let resolved = if resolved == "grok-cli" { "grok".into() } else { resolved };
    if resolved == "cursor" || resolved == "cursor-agent" {
        return Err("Historical Cursor Agent session cannot be resumed under Grok CLI (incompatible native store and CLI flags).");
    }
    Ok(resolved)
}

pub fn resume_tracked_session(target: &str, followup: &str, watchdog: &str, detach: bool, name_only: bool, engine: Option<&str>) -> i32 {
    let target = target.trim();
    if target.is_empty() {
        let _ = writeln_stderr("🚨 [ERROR] Cannot resume: missing session id or name.");
        return 1;
    }
    let meta = load_session_metadata(target);
    if meta.is_none() && !name_only && !is_legacy_flat_test_mode() {
        let _ = writeln_stderr(&format!("🚨 [ERROR] Session '{target}' not found or missing native engine_session_id."));
        return 1;
    }
    let old = meta.unwrap_or_else(|| json!({}));
    let full_id = old.get("engine_session_id").or_else(|| old.get("chat_id")).and_then(|v| v.as_str()).unwrap_or(target).to_string();
    if full_id.is_empty() && !old.get("engine").and_then(|v| v.as_str()).unwrap_or("").eq_ignore_ascii_case("aider") {
        let _ = writeln_stderr(&format!("🚨 [ERROR] Session '{target}' not found or missing native engine_session_id."));
        return 1;
    }
    let session_name = env::var("ATOOLS_RESUME_LABEL")
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .or_else(|| old.get("label").and_then(|v| v.as_str()).filter(|s| !s.is_empty()).map(|s| s.to_string()))
        .unwrap_or_else(|| target.to_string());
    if list_active_tmux_sessions().contains_key(&session_name) {
        let follow_live = followup.trim();
        if !follow_live.is_empty() {
            let flat = follow_live.split_whitespace().collect::<Vec<_>>().join(" ");
            let _ = std::process::Command::new("tmux").args(["send-keys", "-t", &session_name, "-l", &flat]).status();
            std::thread::sleep(std::time::Duration::from_millis(300));
            let _ = std::process::Command::new("tmux").args(["send-keys", "-t", &session_name, "C-m"]).status();
            let _ = writeln_stdout_msg(&format!("📨 [arouter] Sent follow-up to active session '{session_name}': {flat}"));
        } else {
            let _ = writeln_stdout_msg(&format!("ℹ️  [arouter] Session '{session_name}' is already running."));
        }
        if detach {
            let _ = writeln_stdout_msg(&format!("👉 [arouter] Attach with: arouter attach {session_name}"));
            return 0;
        }
        return super::stream::attach_session(&session_name, None, false, false);
    }
    let recorded = old.get("engine").and_then(|v| v.as_str()).unwrap_or("");
    let fpath = old.get("fpath").and_then(|v| v.as_str()).unwrap_or("");
    let resolved = match classify_resume_engine(recorded, fpath, &full_id, engine) {
        Ok(v) => v,
        Err(msg) => {
            let _ = writeln_stderr(&format!("🚨 [ERROR] {msg}"));
            return 1;
        }
    };
    let executable = match resolved.as_str() {
        "goose" => resolve_goose_script(),
        "aider" => which("aider"),
        "grok" => match crate::grok_cli::resolve_grok_binary(None) {
            Ok(bin) => match crate::grok_cli::check_grok_auth(&bin) {
                Ok(_) => Some(bin),
                Err(msg) => {
                    let _ = writeln_stderr(&format!("🚨 [ERROR] {msg}"));
                    return 1;
                }
            },
            Err(msg) => {
                let _ = writeln_stderr(&format!("🚨 [ERROR] {msg}"));
                return 1;
            }
        },
        _ => {
            let _ = writeln_stderr(&format!("🚨 [ERROR] Unsupported resume engine '{resolved}'."));
            return 1;
        }
    };
    let Some(executable) = executable else {
        let tool = if resolved == "goose" { "Goose CLI ('goose')" } else if resolved == "aider" { "Aider CLI ('aider')" } else { "Cursor Agent CLI ('agent')" };
        let _ = writeln_stderr(&format!("🚨 [ERROR] {tool} not found in PATH."));
        return 1;
    };
    let (tier, model, pass_model) = resume_tier_and_model(Some(&old));
    let notified = get_exit_path(&session_name).with_extension("notified");
    let _ = std::fs::remove_file(notified);
    let follow = followup.trim();
    let dispatch = build_resume_dispatch(&resolved, &model, &full_id, follow, &session_name, pass_model, detach);
    let work_dir = old.get("cwd").and_then(|v| v.as_str()).unwrap_or("");
    let mut extra = json!({
        "prompt": old.get("prompt").and_then(|v| v.as_str()).unwrap_or(""),
        "chat_id": full_id,
        "engine_session_id": full_id,
        "resumed_from": old.get("id").and_then(|v| v.as_str()).unwrap_or(&full_id),
        "cwd": if work_dir.is_empty() { env::current_dir().map(|p| p.display().to_string()).unwrap_or_else(|_| ".".into()) } else { work_dir.into() },
    });
    if !follow.is_empty() {
        extra["followup"] = json!(follow);
    }
    if env::var_os("ATOOLS_MAX_TURNS").is_none() {
        if let Some(turns) = old.get("max_turns").and_then(|v| v.as_i64()).filter(|n| *n > 0) {
            env::set_var("ATOOLS_MAX_TURNS", turns.to_string());
        }
    }
    if env::var("ATOOLS_THINKING").ok().is_none_or(|s| s.trim().is_empty()) {
        if let Some(thinking) = old.get("thinking").or_else(|| old.get("reasoning_effort")).and_then(|v| v.as_str()).filter(|s| !s.trim().is_empty()) {
            env::set_var("ATOOLS_THINKING", thinking.trim());
        }
    }
    let _ = writeln_stdout_msg(&format!("▶️  Resuming {full_id} as '{session_name}' (watchdog {watchdog}, engine {resolved})"));
    let rc = spawn_detached_session(SpawnRequest {
        session_name: &session_name,
        tier: &tier,
        model: &model,
        engine: &resolved,
        engine_script: &executable,
        dispatch_args: &dispatch,
        watchdog_timeout: watchdog,
        kill_grace: old.get("kill_grace").and_then(|v| v.as_str()).unwrap_or("3s"),
        cwd: extra.get("cwd").and_then(|v| v.as_str()).map(|s| s.to_string()),
        auto_stream: false,
        keep_log: true,
        extra: Some(extra),
    });
    if rc != 0 || detach {
        return rc;
    }
    if resolved != "aider" {
        let _ = super::stream_live::wait_for_followup_prompt(&session_name, super::stream_live::FOLLOWUP_WAIT_DEFAULT, None);
    }
    super::stream::attach_session(&session_name, Some(false), false, false)
}

fn resolve_goose_script() -> Option<String> {
    let mut roots = Vec::new();
    if let Some(repo) = env::var_os("ATOOLS_REPO") {
        roots.push(std::path::PathBuf::from(repo));
    }
    if let Ok(cwd) = env::current_dir() {
        roots.push(cwd);
    }
    if let Ok(exe) = env::current_exe() {
        if let Some(parent) = exe.parent() {
            roots.push(parent.to_path_buf());
        }
    }
    for root in roots {
        let mut cur = root;
        for _ in 0..6 {
            let cand = cur.join("engines/goose.sh");
            if cand.is_file() {
                return Some(cand.display().to_string());
            }
            if !cur.pop() {
                break;
            }
        }
    }
    which("goose")
}

fn which(bin: &str) -> Option<String> {
    let out = std::process::Command::new("which").arg(bin).output().ok()?;
    if !out.status.success() {
        return None;
    }
    let path = String::from_utf8_lossy(&out.stdout).trim().to_string();
    if path.is_empty() { None } else { Some(path) }
}

fn writeln_stdout_msg(line: &str) -> i32 {
    crate::io_util::writeln_stdout(line)
}

pub fn resume_watchdog_default() -> &'static str {
    RESUME_WATCHDOG_DEFAULT
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ids_tiers_and_dispatch() {
        assert!(ids_match("abcdefgh", "abcdefghijkl"));
        assert!(!ids_match("20261119_6", "20261119_6x"));
        assert!(ids_match("20261119_6", "20261119_6"));
        let records = vec![json!({"id": "abcdef1234567890", "label": "my-job"})];
        assert_eq!(resolve_resume_session_name("abcdef1234567890", &records), "my-job");
        assert_eq!(resolve_resume_session_name("20260101_3", &[]), "none-20260101_3");
        let old = json!({"tier": "asmart", "model": "gemini-3", "provider": "google", "engine": "goose"});
        let (tier, model, pass) = resume_tier_and_model(Some(&old));
        assert_eq!(tier, "smart");
        assert_eq!(model, "google:gemini-3");
        assert!(pass);
        let (tier, model, pass) = resume_tier_and_model(Some(&json!({"tier": "direct", "model": "gpt-4o"})));
        assert_eq!(tier, "direct");
        assert_eq!(model, "gpt-4o");
        assert!(!pass);
        let args = build_resume_dispatch("goose", "google:gemini-3", "20260101_1", "continue", "pod-L2", true, false);
        assert!(!args.iter().any(|a| a == "--history"));
        assert!(args.iter().any(|a| a == "20260101_1"));
        let args = build_resume_dispatch("grok", "cursor-grok-4.6-medium", "uuid", "", "job", true, false);
        assert!(args.windows(2).any(|w| w[0] == "--model" && w[1] == "grok-4.7"));
        assert!(args.windows(2).any(|w| w[0] == "--permission-mode" && w[1] == "auto"));
        assert!(classify_resume_engine("cursor", "", "abc", Some("grok")).is_err());
        assert_eq!(classify_resume_engine("goose", "", "20260101_1", None).unwrap(), "goose");
        assert_eq!(classify_resume_engine("grok", "", "native", None).unwrap(), "grok");
    }
}
