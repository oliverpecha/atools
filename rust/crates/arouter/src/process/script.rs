//! Detached runner and boot scripts.

use std::env;
use std::path::{Path, PathBuf};

use super::store::{atomic_write_text, get_exit_path, is_legacy_flat_test_mode, resolve_metadata_dir, ProcessError};
use crate::io_util::shell_quote;

fn validated_duration(raw: &str) -> String {
    atools_core::duration::parse_duration(raw).unwrap_or_else(|_| "off".into())
}

#[allow(clippy::too_many_arguments)]
pub fn create_runner_script(
    session_name: &str,
    engine_script: &str,
    dispatch_args: &[String],
    watchdog_timeout: &str,
    kill_grace: &str,
    tier: &str,
    model: &str,
    engine: &str,
    canonical_dir: Option<&Path>,
    canonical_id: Option<&str>,
) -> Result<PathBuf, ProcessError> {
    let (runner_path, boot_path, exit_path, exit_tmp, gate_path, preview_path, cid) = if is_legacy_flat_test_mode() {
        let meta = resolve_metadata_dir();
        let _ = std::fs::create_dir_all(&meta);
        (
            meta.join(format!("{session_name}.run.sh")),
            meta.join(format!("{session_name}.boot.sh")),
            get_exit_path(session_name),
            meta.join(format!("{session_name}.exit.tmp")),
            meta.join(format!("{session_name}.pipe_ready")),
            meta.join(format!("{session_name}.preview")),
            session_name.to_string(),
        )
    } else {
        let cdir = canonical_dir.map(Path::to_path_buf).or_else(|| super::store::canonical_dir_for(session_name, true)).ok_or_else(|| ProcessError::Contract(format!("Cannot resolve canonical directory for '{session_name}'")))?;
        let cid = canonical_id.map(|s| s.to_string()).unwrap_or_else(|| cdir.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_else(|| session_name.into()));
        (
            cdir.join(format!("{session_name}.run.sh")),
            cdir.join(format!("{session_name}.boot.sh")),
            cdir.join("exit.code"),
            cdir.join("exit.code.tmp"),
            cdir.join(".pipe_ready"),
            cdir.join("preview.txt"),
            cid,
        )
    };
    let boot_root = super::store::get_sessions_root();
    let boot_env = format!(
        "export ATOOLS_SESSIONS_ROOT={}\n",
        shell_quote(&boot_root.display().to_string())
    );
    let q = |p: &Path| shell_quote(&p.display().to_string());
    let boot = format!(
        r#"#!/usr/bin/env bash
{boot_env}for _ in $(seq 1 300); do
    [[ -f {gate} ]] && break
    sleep 0.01
done
if [[ ! -f {gate} ]]; then
    ec=78
    printf '%s\n' "$ec" > {exit_tmp} && mv -f {exit_tmp} {exit_path}
    rm -f {runner} {bootp} {exit_tmp} 2>/dev/null || true
    exit 78
fi
rm -f {gate} 2>/dev/null || true
exec bash {runner}
"#,
        gate = q(&gate_path),
        exit_tmp = q(&exit_tmp),
        exit_path = q(&exit_path),
        runner = q(&runner_path),
        bootp = q(&boot_path),
    );
    atomic_write_text(&boot_path, &boot, 0o755)?;

    let mut effective = dispatch_args.to_vec();
    if engine.trim().eq_ignore_ascii_case("goose") {
        if let Some((prov, model_only)) = model.split_once(':') {
            if !prov.trim().is_empty() && !model_only.trim().is_empty() {
                let raw = model.to_string();
                let clean = model_only.trim().to_string();
                effective = effective
                    .into_iter()
                    .map(|a| if a == raw { clean.clone() } else { a.replace(&format!("={raw}"), &format!("={clean}")) })
                    .collect();
            }
        }
    }
    let mut cmd_parts = vec![engine_script.to_string()];
    cmd_parts.extend(effective);
    let cmd_str = cmd_parts.iter().map(|a| shell_quote(a)).collect::<Vec<_>>().join(" ");
    let suppress = if env::var("ATOOLS_SUPPRESS_RUNNER_BANNER").ok().as_deref() == Some("1") { "1" } else { "0" };
    let watchdog_norm = validated_duration(watchdog_timeout);
    let grace_norm = validated_duration(kill_grace);
    let telemetry = if watchdog_norm == "off" {
        format!("ℹ️  [arouter] Engine: {engine} | Model: {model} (tier: {tier}) | Watchdog: off")
    } else {
        format!("ℹ️  [arouter] Engine: {engine} | Model: {model} (tier: {tier}) | Watchdog: {watchdog_norm} (kill grace: {grace_norm})")
    };
    let single = env::var("ATOOLS_SINGLE_SHOT").ok().as_deref() == Some("1");
    let threshold = super::spawn::resolve_goose_auto_compact_threshold(session_name, env::var("ATOOLS_EXECUTION_CLASS").ok().as_deref(), single, env::var("GOOSE_AUTO_COMPACT_THRESHOLD").ok().as_deref(), None);
    let mut env_exports = String::new();
    for key in [
        "ATOOLS_MAX_TURNS",
        "ATOOLS_MAX_ACTIONS",
        "ATOOLS_MAX_CONCURRENT_PODS",
        "ATOOLS_MODEL",
        "ATOOLS_SINGLE_SHOT",
        "ATOOLS_DETACHED",
        "ATOOLS_INSTRUCTIONS_FILE",
        "ATOOLS_SESSIONS_ROOT",
        "ATOOLS_NOTIFY_DISABLE",
        "ATOOLS_TEST_MODE",
        "ATOOLS_TEST_GOOSE_BIN",
        "ATOOLS_EXECUTION_CLASS",
        "PYTHONPATH",
        "ATOOLS_THINKING",
        "GOOSE_THINKING_EFFORT",
        "GOOSE_MODE",
        "ATOOLS_GROK_PERMISSION_MODE",
        "GOOSE_AUTO_COMPACT_TOKEN_LIMIT",
        "GOOSE_DISABLE_SESSION_NAMING",
        "ATOOLS_FORCE_SINGLE_SHOT_COMPACT",
        "ATOOLS_WORKTREE_MODE",
        "ATOOLS_SESSION_DIR",
        "ATOOLS_NOTIFY_POLICY",
        "ATOOLS_LOG_DIR",
        "ATOOLS_IN_SANDBOX_UNIT",
        "ATOOLS_WORKTREE_NO_SYSTEMD",
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_AUTHOR_DATE",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
        "GIT_COMMITTER_DATE",
        "ATOOLS_SANDBOX_DENY",
        "ATOOLS_SANDBOX_RO",
        "ATOOLS_SANDBOX_RW",
        "ATOOLS_PROFILE_HOME",
        "ATOOLS_ROOT",
    ] {
        if let Ok(val) = env::var(key) {
            if !val.trim().is_empty() {
                env_exports.push_str(&format!("export {key}={}\n", shell_quote(val.trim())));
            }
        }
    }
    if engine.trim().eq_ignore_ascii_case("goose") {
        env_exports.push_str(&format!("export GOOSE_AUTO_COMPACT_THRESHOLD={}\n", shell_quote(&threshold)));
        if single && env::var_os("GOOSE_DISABLE_SESSION_NAMING").is_none() {
            env_exports.push_str("export GOOSE_DISABLE_SESSION_NAMING=true\n");
        }
        if let Some((prov, model_only)) = model.split_once(':') {
            if !prov.trim().is_empty() && !model_only.trim().is_empty() {
                let prov_norm = if prov.trim().eq_ignore_ascii_case("gemini") { "google" } else { prov.trim() };
                env_exports.push_str(&format!("export GOOSE_PROVIDER={}\n", shell_quote(prov_norm)));
                env_exports.push_str(&format!("export GOOSE_MODEL={}\n", shell_quote(model_only.trim())));
            }
        }
    }
    let watchdog_q = shell_quote(&watchdog_norm);
    let grace_q = shell_quote(&grace_norm);
    let sandbox_prefix = if super::sandbox::sandbox_requested() {
        let spec = super::sandbox::spec_from_env(session_name, &watchdog_norm, env::current_dir().ok().as_deref());
        match super::sandbox::sandbox_shell_prefix(&spec) {
            Ok(prefix) => format!("{prefix} "),
            Err(err) => {
                return Err(ProcessError::Contract(format!("sandbox: {err}")));
            }
        }
    } else {
        String::new()
    };
    let bin = std::env::current_exe().map(|p| p.display().to_string()).unwrap_or_else(|_| "arouter".into());
    let bin_q = shell_quote(&bin);
    let session_q = shell_quote(session_name);
    let printing = PathBuf::from(format!("{}.printing", preview_path.display()));
    let legacy_exit = if exit_path.file_name().and_then(|s| s.to_str()) == Some("exit.code") {
        Some(exit_path.with_file_name(format!("{session_name}.exit")))
    } else {
        None
    };
    let legacy_block = if let Some(leg) = &legacy_exit {
        let leg_tmp = leg.with_extension("tmp");
        format!(
            "printf '%s\\n' \"$ec\" > {} && mv -f {} {}\n",
            q(&leg_tmp),
            q(&leg_tmp),
            q(leg)
        )
    } else {
        String::new()
    };
    let content = format!(
        r#"#!/usr/bin/env bash
set -uo pipefail
export ATOOLS_SESSION_LABEL={label}
export ATOOLS_SESSION_NAME={label}
export ATOOLS_CANONICAL_ID={cidq}
export ATOOLS_TIER={tierq}
export WATCHDOG_TIMEOUT={watchdog_q}
{env_exports}
GUARD_PID=""
cleanup() {{
    local ec=$?
    if [[ -n "$GUARD_PID" ]]; then kill "$GUARD_PID" 2>/dev/null || true; fi
    printf '%s\n' "$ec" > {exit_tmp} && mv -f {exit_tmp} {exit_path}
    {legacy_block}    {bin_q} record-exit --session {session_q} --exit-code "$ec" >/dev/null 2>&1 || true
    rm -f {runner} {bootp} {exit_tmp} {gate}
    if [[ "${{ATOOLS_NOTIFY_DISABLE:-0}}" != "1" ]]; then {bin_q} notify {session_q} "$ec" >/dev/null 2>&1 || true; fi
}}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 129' HUP
trap 'exit 130' INT
execute_work() {{
    if [[ -s {preview} ]]; then
        mv -f {preview} {printing} 2>/dev/null && {{
            cat {printing}
            rm -f {printing}
        }}
    fi
    export ATOOLS_SUPPRESS_RUNNER_BANNER="${{ATOOLS_SUPPRESS_RUNNER_BANNER:-{suppress}}}"
    if [[ "${{ATOOLS_SUPPRESS_RUNNER_BANNER:-0}}" != "1" ]]; then
        echo >&2 {telemetry}
    fi
    if [[ {engine_q} == "goose" && "${{ATOOLS_EMPTY_TURN_GUARD:-1}}" != "0" ]]; then
        {bin_q} empty-turn-guard {session_q} >/dev/null 2>&1 &
        GUARD_PID=$!
    fi
    local ec=0
    if [[ {watchdog_q} != "0" && {watchdog_q} != "off" && -x /usr/bin/timeout ]]; then
        {sandbox_prefix}/usr/bin/timeout --foreground -k {grace_q} {watchdog_q} {cmd_str}
        ec=$?
        if [[ $ec -eq 124 || $ec -eq 137 ]]; then
            echo >&2 ""
            echo >&2 "🚨 [TIMEOUT] Execution exceeded watchdog limit of {watchdog_q} (kill grace: {grace_q}) and was terminated (exit $ec)."
        fi
    else
        {sandbox_prefix}{cmd_str}
        ec=$?
    fi
    return $ec
}}
execute_work
exit $?
"#,
        label = shell_quote(session_name),
        cidq = shell_quote(&cid),
        tierq = shell_quote(tier),
        exit_tmp = q(&exit_tmp),
        exit_path = q(&exit_path),
        runner = q(&runner_path),
        bootp = q(&boot_path),
        gate = q(&gate_path),
        telemetry = shell_quote(&telemetry),
        preview = q(&preview_path),
        printing = q(&printing),
        legacy_block = legacy_block,
        bin_q = bin_q,
        session_q = session_q,
        engine_q = shell_quote(&engine.trim().to_ascii_lowercase()),
        watchdog_q = watchdog_q,
        grace_q = grace_q,
    );
    atomic_write_text(&runner_path, &content, 0o700)?;
    Ok(boot_path)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_lock::env_guard;
    use std::os::unix::fs::PermissionsExt;

    #[test]
    fn runner_quotes_and_strips_goose_provider() {
        let _g = env_guard();
        let dir = std::env::temp_dir().join(format!("proc-script-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        env::set_var("ATOOLS_SESSION_DIR", &dir);
        let boot = create_runner_script(
            "job a",
            "/bin/echo",
            &["google:gemini-3".into(), "say hi".into()],
            "30m",
            "3s",
            "smart",
            "google:gemini-3",
            "goose",
            None,
            None,
        )
        .unwrap();
        let runner = dir.join("job a.run.sh");
        let text = std::fs::read_to_string(&runner).unwrap();
        assert!(text.contains("gemini-3"));
        assert!(text.contains("GOOSE_PROVIDER=google"));
        assert!(text.contains("'say hi'") || text.contains("say hi"));
        assert!(boot.is_file());
        let mode = std::fs::metadata(&runner).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, 0o700);
        env::remove_var("ATOOLS_SESSION_DIR");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn runner_exports_worktree_mode_when_set() {
        let _g = env_guard();
        let dir = std::env::temp_dir().join(format!("proc-script-wt-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        env::set_var("ATOOLS_SESSION_DIR", &dir);
        env::set_var("ATOOLS_WORKTREE_MODE", "1");
        let _boot = create_runner_script(
            "job-wt",
            "/bin/echo",
            &["noop".into()],
            "30s",
            "3s",
            "cheap",
            "google:gemini-3",
            "goose",
            None,
            None,
        )
        .unwrap();
        let text = std::fs::read_to_string(dir.join("job-wt.run.sh")).unwrap();
        assert!(
            text.contains("export ATOOLS_WORKTREE_MODE=1") || text.contains("export ATOOLS_WORKTREE_MODE='1'"),
            "{text}"
        );
        env::remove_var("ATOOLS_WORKTREE_MODE");
        env::remove_var("ATOOLS_SESSION_DIR");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
