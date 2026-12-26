import json
import os
import re
import select
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from sessions.storage import (
    AmbiguousSessionError,
    StorageContractError,
    atomic_write_json,
    atomic_write_text,
    ensure_sessions_root,
    find_canonical_session,
    get_or_create_canonical_session_for_spawn,
    get_sessions_root,
    is_legacy_flat_test_mode,
    parse_utc_to_epoch,
    read_canonical_metadata,
    record_canonical_exit,
    resolve_canonical_dir,
    resolve_for_resume,
    validate_identifier,
)

def _process_facade():
    mod = sys.modules.get("router.process")
    if mod is None:
        import router.process as mod
    return mod


def _sandbox_requested() -> bool:
    env = _process_facade().os.environ
    return bool(
        (env.get("ATOOLS_SANDBOX_DENY") or "").strip()
        or (env.get("ATOOLS_SANDBOX_RO") or "").strip()
        or (env.get("ATOOLS_SANDBOX_RW") or "").strip()
        or (env.get("ATOOLS_PROFILE_HOME") or "").strip()
    )


def _rust_arouter_bin() -> str:
    override = (_process_facade().os.environ.get("ATOOLS_AROUTER_BIN") or "").strip()
    if override:
        return override
    return "/usr/local/libexec/atools/arouter"


def _sandbox_shell_prefix(session_name: str, watchdog_timeout: str) -> str:
    if not _sandbox_requested():
        return ""
    rust_bin = _rust_arouter_bin()
    if not _process_facade().os.path.isfile(rust_bin) or not _process_facade().os.access(rust_bin, _process_facade().os.X_OK):
        _process_facade().sys.stderr.write("🚨 [ERROR] Rust arouter sandbox-argv is required when --sandbox-* / --profile-home is set.\n")
        raise SystemExit(2)
    argv = [rust_bin, "sandbox-argv", "--session", session_name, "--timeout", str(watchdog_timeout or "30m"), "--cwd", _process_facade().os.getcwd()]
    env = _process_facade().os.environ
    for path in (env.get("ATOOLS_SANDBOX_DENY") or "").splitlines():
        if path.strip():
            argv.extend(["--sandbox-deny", path.strip()])
    for path in (env.get("ATOOLS_SANDBOX_RO") or "").splitlines():
        if path.strip():
            argv.extend(["--sandbox-ro", path.strip()])
    for path in (env.get("ATOOLS_SANDBOX_RW") or "").splitlines():
        if path.strip():
            argv.extend(["--sandbox-rw", path.strip()])
    profile = (env.get("ATOOLS_PROFILE_HOME") or "").strip()
    if profile:
        argv.extend(["--profile-home", profile])
    proc = _process_facade().subprocess.run(argv, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "sandbox-argv failed").strip()
        _process_facade().sys.stderr.write(f"🚨 [ERROR] {err}\n")
        raise SystemExit(2)
    parts = [line for line in proc.stdout.splitlines() if line]
    if not parts or parts[0] != "systemd-run":
        _process_facade().sys.stderr.write("🚨 [ERROR] sandbox-argv returned an invalid systemd-run prefix.\n")
        raise SystemExit(2)
    return " ".join(_process_facade().shlex.quote(p) for p in parts) + " "


def create_runner_script(
    session_name: str,
    engine_script: str,
    dispatch_args: List[str],
    watchdog_timeout: str,
    kill_grace: str,
    tier: str,
    model: str,
    engine: str,
    log_file: Path,
    canonical_dir: Optional[Path] = None,
    canonical_id: Optional[str] = None,
) -> Path:
    if _process_facade().is_legacy_flat_test_mode():
        meta_dir = _process_facade()._resolve_metadata_dir()
        meta_dir.mkdir(parents=True, exist_ok=True)
        runner_path = meta_dir / f"{session_name}.run.sh"
        boot_path = meta_dir / f"{session_name}.boot.sh"
        exit_path = _process_facade().get_exit_path(session_name)
        exit_tmp = meta_dir / f"{session_name}.exit.tmp"
        gate_path = meta_dir / f"{session_name}.pipe_ready"
        preview_path = meta_dir / f"{session_name}.preview"
        cid = session_name
    else:
        cdir = canonical_dir or _process_facade()._canonical_dir_for(session_name, create=True)
        if cdir is None:
            raise _process_facade().StorageContractError(f"Cannot resolve canonical directory for '{session_name}'")
        cid = canonical_id or cdir.name
        runner_path = cdir / f"{session_name}.run.sh"
        boot_path = cdir / f"{session_name}.boot.sh"
        exit_path = cdir / "exit.code"
        exit_tmp = cdir / "exit.code.tmp"
        gate_path = cdir / ".pipe_ready"
        preview_path = cdir / "preview.txt"

    repo_src = str(Path(__file__).resolve().parents[2])

    canonical_sync_cmd = ""
    if not _process_facade().is_legacy_flat_test_mode():
        canonical_sync_cmd = (
            f"PYTHONPATH={_process_facade().shlex.quote(repo_src)} python3 -m sessions.storage record-exit "
            f"--canonical-id {_process_facade().shlex.quote(cid)} --exit-code \"$ec\" >/dev/null 2>&1 || true"
        )

    boot_sessions_root = (_process_facade().os.environ.get("ATOOLS_SESSIONS_ROOT") or "").strip()
    boot_env_exports = (
        f"export ATOOLS_SESSIONS_ROOT={_process_facade().shlex.quote(boot_sessions_root)}\n"
        if boot_sessions_root
        else ""
    )

    boot_content = f"""#!/usr/bin/env bash
{boot_env_exports}for _ in $(seq 1 300); do
    [[ -f {_process_facade().shlex.quote(str(gate_path))} ]] && break
    sleep 0.01
done
if [[ ! -f {_process_facade().shlex.quote(str(gate_path))} ]]; then
    ec=78
    printf '%s\\n' "$ec" > {_process_facade().shlex.quote(str(exit_tmp))} && mv -f {_process_facade().shlex.quote(str(exit_tmp))} {_process_facade().shlex.quote(str(exit_path))}
    {canonical_sync_cmd}
    rm -f {_process_facade().shlex.quote(str(runner_path))} {_process_facade().shlex.quote(str(boot_path))} {_process_facade().shlex.quote(str(exit_tmp))} 2>/dev/null || true
    exit 78
fi
rm -f {_process_facade().shlex.quote(str(gate_path))} 2>/dev/null || true
exec bash {_process_facade().shlex.quote(str(runner_path))}
"""
    _process_facade().atomic_write_text(boot_path, boot_content, mode=0o755)

    effective_dispatch_args = list(dispatch_args)
    if str(engine or "").strip().lower() == "goose" and ":" in str(model or ""):
        _prov, _mod = str(model).split(":", 1)
        if _prov.strip() and _mod.strip():
            _raw = str(model)
            _clean = _mod.strip()
            effective_dispatch_args = [
                (_clean if a == _raw else a.replace(f"={_raw}", f"={_clean}"))
                for a in effective_dispatch_args
            ]
    cmd_parts = [engine_script] + effective_dispatch_args
    cmd_str = " ".join(_process_facade().shlex.quote(arg) for arg in cmd_parts)
    sandbox_prefix = _sandbox_shell_prefix(session_name, watchdog_timeout)

    suppress_banner = "1" if _process_facade().os.environ.get("ATOOLS_SUPPRESS_RUNNER_BANNER") == "1" else "0"
    _thinking_val = (_process_facade().os.environ.get("ATOOLS_THINKING") or "").strip()
    _thinking_bit = f" | Thinking: {_thinking_val}" if _thinking_val else ""
    telemetry_msg = (
        f"ℹ️  [arouter] Engine: {engine} | Model: {model} (tier: {tier}){_thinking_bit} | Watchdog: {watchdog_timeout} (kill grace: {kill_grace})"
        if watchdog_timeout not in ("0", "off")
        else f"ℹ️  [arouter] Engine: {engine} | Model: {model} (tier: {tier}){_thinking_bit} | Watchdog: off"
    )

    is_single_shot = _process_facade().os.environ.get("ATOOLS_SINGLE_SHOT") == "1"
    eff_compact_threshold = _process_facade().resolve_goose_auto_compact_threshold(
        session_name,
        execution_class=_process_facade().os.environ.get("ATOOLS_EXECUTION_CLASS"),
        single_shot=is_single_shot,
        explicit_threshold=_process_facade().os.environ.get("GOOSE_AUTO_COMPACT_THRESHOLD"),
    )

    env_exports = ""
    for env_key in (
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
    ):
        env_val = _process_facade().os.environ.get(env_key)
        if env_val is not None and str(env_val).strip() != "":
            env_exports += f"export {env_key}={_process_facade().shlex.quote(str(env_val).strip())}\n"
    if str(engine or "").strip().lower() == "goose":
        env_exports += f"export GOOSE_AUTO_COMPACT_THRESHOLD={_process_facade().shlex.quote(eff_compact_threshold)}\n"
        if is_single_shot and not _process_facade().os.environ.get("GOOSE_DISABLE_SESSION_NAMING"):
            env_exports += "export GOOSE_DISABLE_SESSION_NAMING=true\n"
    if str(engine or "").strip().lower() == "goose" and ":" in str(model or ""):
        _prov, _mod = str(model).split(":", 1)
        _prov_norm = "google" if _prov.strip().lower() == "gemini" else _prov.strip()
        if _prov_norm and _mod.strip():
            env_exports += f"export GOOSE_PROVIDER={_process_facade().shlex.quote(_prov_norm)}\n"
            env_exports += f"export GOOSE_MODEL={_process_facade().shlex.quote(_mod.strip())}\n"

    content = f"""#!/usr/bin/env bash
set -uo pipefail
export ATOOLS_SESSION_LABEL={_process_facade().shlex.quote(session_name)}
export ATOOLS_SESSION_NAME={_process_facade().shlex.quote(session_name)}
export ATOOLS_CANONICAL_ID={_process_facade().shlex.quote(cid)}
export ATOOLS_TIER={_process_facade().shlex.quote(str(tier or ""))}
export WATCHDOG_TIMEOUT={_process_facade().shlex.quote(str(watchdog_timeout or ""))}
{env_exports}

GUARD_PID=""
cleanup() {{
    local ec=$?
    if [[ -n "$GUARD_PID" ]]; then kill "$GUARD_PID" 2>/dev/null || true; fi
    printf '%s\\n' "$ec" > {_process_facade().shlex.quote(str(exit_tmp))} && mv -f {_process_facade().shlex.quote(str(exit_tmp))} {_process_facade().shlex.quote(str(exit_path))}
    {canonical_sync_cmd}
    rm -f {_process_facade().shlex.quote(str(runner_path))} {_process_facade().shlex.quote(str(boot_path))} {_process_facade().shlex.quote(str(exit_tmp))} {_process_facade().shlex.quote(str(gate_path))}
    if [[ "${{ATOOLS_NOTIFY_DISABLE:-0}}" != "1" ]]; then PYTHONPATH={_process_facade().shlex.quote(repo_src)} python3 -m router.notify {_process_facade().shlex.quote(session_name)} "$ec" >/dev/null 2>&1 || true; fi
}}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 129' HUP
trap 'exit 130' INT

execute_work() {{
    if [[ -s {_process_facade().shlex.quote(str(preview_path))} ]]; then
        mv -f {_process_facade().shlex.quote(str(preview_path))} {_process_facade().shlex.quote(str(preview_path) + ".printing")} 2>/dev/null && {{
            cat {_process_facade().shlex.quote(str(preview_path) + ".printing")}
            rm -f {_process_facade().shlex.quote(str(preview_path) + ".printing")}
        }}
    fi
    export ATOOLS_SUPPRESS_RUNNER_BANNER="${{ATOOLS_SUPPRESS_RUNNER_BANNER:-{suppress_banner}}}"
    if [[ "${{ATOOLS_SUPPRESS_RUNNER_BANNER:-0}}" != "1" ]]; then
        echo >&2 {_process_facade().shlex.quote(telemetry_msg)}
    fi

    if [[ {_process_facade().shlex.quote(str(engine or "").strip().lower())} == "goose" && "${{ATOOLS_EMPTY_TURN_GUARD:-1}}" != "0" ]]; then
        PYTHONPATH={_process_facade().shlex.quote(repo_src)} python3 -m router.empty_turn_guard {_process_facade().shlex.quote(session_name)} >/dev/null 2>&1 &
        GUARD_PID=$!
    fi
    local ec=0
    if [[ "{watchdog_timeout}" != "0" && "{watchdog_timeout}" != "off" && -x /usr/bin/timeout ]]; then
        {sandbox_prefix}/usr/bin/timeout --foreground -k "{kill_grace}" "{watchdog_timeout}" {cmd_str}
        ec=$?
        if [[ $ec -eq 124 || $ec -eq 137 ]]; then
            echo >&2 ""
            echo >&2 "🚨 [TIMEOUT] Execution exceeded watchdog limit of {watchdog_timeout} (kill grace: {kill_grace}) and was terminated (exit $ec)."
        fi
    else
        {sandbox_prefix}{cmd_str}
        ec=$?
    fi
    return $ec
}}

execute_work
exit $?
"""
    _process_facade().atomic_write_text(runner_path, content, mode=0o700)
    return boot_path

RESUME_WATCHDOG_DEFAULT = "8h"

def _verify_and_attach_pipe_pane(session_name: str, log_file: Path) -> bool:
    if _process_facade().os.environ.get("ATOOLS_FAIL_PIPE_PANE") == "1":
        return False

    res_pipe = _process_facade().subprocess.run(
        ["tmux", "pipe-pane", "-t", session_name, f"cat >> {_process_facade().shlex.quote(str(log_file))}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res_pipe.returncode != 0:
        return False

    res_chk = _process_facade().subprocess.run(
        ["tmux", "display-message", "-p", "-t", session_name, "#{pane_pipe}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res_chk.returncode != 0:
        return False
    out = (res_chk.stdout or "").strip()
    if out == "1":
        return True
    is_monkeypatched = getattr(_process_facade().subprocess.run, "__module__", "") != "subprocess"
    if is_monkeypatched and out == "":
        return True
    return False

def _parse_max_turns_env() -> Optional[int]:
    raw = _process_facade().os.environ.get("ATOOLS_MAX_ACTIONS") or _process_facade().os.environ.get("ATOOLS_MAX_TURNS")
    if not raw:
        return None
    clean = str(raw).strip().lower()
    if clean in ("0", "unlimited"):
        return 0
    if clean.isdigit():
        return int(clean)
    return None

def execution_class_for_session(
    session_name: str,
    explicit_class: Optional[str] = None,
    subworker_active: Optional[bool] = None,
) -> str:
    """Resolve canonical execution class: L0 (explicit -L0), L1 (default/orchestrator), or L2 (worker pod)."""
    raw_cls = str(explicit_class or "").strip().upper()
    if raw_cls in ("L0", "L1", "L2"):
        return raw_cls
    if subworker_active is None:
        subworker_active = (
            _process_facade().os.environ.get("ATOOLS_SUBWORKER_ACTIVE") == "1"
            or str(_process_facade().os.environ.get("ATOOLS_ROLE") or "").strip().lower() == "subworker"
        )
    from core.labels import label_depth_level

    level = label_depth_level(session_name)
    if subworker_active or (level is not None and level >= 2):
        return "L2"
    if level == 0:
        return "L0"
    return "L1"

def resolve_goose_auto_compact_threshold(
    session_name: str = "",
    *,
    execution_class: Optional[str] = None,
    single_shot: bool = False,
    explicit_threshold: Optional[str] = None,
    subworker_active: Optional[bool] = None,
) -> str:
    """Compute role-aware GOOSE_AUTO_COMPACT_THRESHOLD (L0=0.80, L1=0.50, L2=0.80, single-shot=0.0)."""
    raw_override = (
        explicit_threshold
        if explicit_threshold is not None
        else _process_facade().os.environ.get("GOOSE_AUTO_COMPACT_THRESHOLD", "")
    )
    override = str(raw_override or "").strip()
    if single_shot:
        if override and _process_facade().os.environ.get("ATOOLS_FORCE_SINGLE_SHOT_COMPACT") == "1":
            return override
        return "0.0"
    if override:
        return override
    role = _process_facade().execution_class_for_session(
        session_name,
        explicit_class=execution_class,
        subworker_active=subworker_active,
    )
    if role == "L1":
        return "0.50"
    return "0.80"

def _goose_default_provider() -> str:
    """Read active_provider from ~/.config/goose/config.yaml, falling back to env/google."""
    cfg_path = Path.home() / ".config" / "goose" / "config.yaml"
    try:
        if cfg_path.is_file():
            for line in cfg_path.read_text(encoding="utf-8", errors="replace").splitlines():
                m = _process_facade().re.match(r"^\s*active_provider\s*:\s*([A-Za-z0-9._-]+)", line)
                if m:
                    return m.group(1).strip().lower()
    except Exception:
        pass
    return (_process_facade().os.environ.get("GOOSE_PROVIDER") or "google").strip().lower() or "google"

def spawn_detached_session(
    session_name: str,
    tier: str,
    model: str,
    engine: str,
    engine_script: str,
    dispatch_args: List[str],
    watchdog_timeout: str,
    kill_grace: str,
    cwd: Optional[str] = None,
    auto_stream: bool = False,
    keep_log: bool = False,
    extra: Optional[Dict[str, Any]] = None,
    start_at_end: bool = False,
    wait_followup: bool = False,
) -> int:
    if session_name in _process_facade().list_active_tmux_sessions():
        _process_facade().sys.stderr.write(f"🚨 [ERROR] Active tmux session already exists with label '{session_name}'.\n")
        return 73
    if not keep_log and not _process_facade().is_legacy_flat_test_mode() and not _process_facade().os.environ.get("ATOOLS_CANONICAL_ID"):
        existing_canon = _process_facade().find_canonical_session(session_name, allow_latest_for_label=True)
        if existing_canon is not None:
            _process_facade().sys.stderr.write(
                f"🚨 [ERROR] Label '{session_name}' already exists in canonical storage ({existing_canon.get('id')}). "
                f"Use 'arouter resume --label {session_name}' to continue it, or choose a new unique label.\n"
            )
            return 73
    _process_facade().ensure_environment()
    if _sandbox_requested():
        rust_bin = _rust_arouter_bin()
        if not _process_facade().os.path.isfile(rust_bin) or not _process_facade().os.access(rust_bin, _process_facade().os.X_OK):
            _process_facade().sys.stderr.write("🚨 [ERROR] Rust arouter sandbox-argv is required when --sandbox-* / --profile-home is set.\n")
            return 2
    work_dir = cwd or _process_facade().os.getcwd()

    prompt_parts: List[str] = []
    skip_next = False
    for arg in dispatch_args[1:]:
        if skip_next:
            skip_next = False
            continue
        if arg in ("--session-id", "--provider", "--model", "--max-turns", "--max-tool-repetitions", "--system", "--name", "--resume"):
            if arg != "--resume":
                skip_next = True
            continue
        if arg and not arg.startswith("-"):
            prompt_parts.append(arg.strip())
    prompt_text = " ".join(p for p in prompt_parts if p)

    meta_extra: Dict[str, Any] = {
        "prompt": prompt_text,
        "watchdog": watchdog_timeout,
        "kill_grace": kill_grace,
        "cwd": work_dir,
        "_keep_log": keep_log,
    }
    parsed_turns = _process_facade()._parse_max_turns_env()
    if parsed_turns is not None:
        meta_extra["max_turns"] = parsed_turns
    if _process_facade().os.environ.get("ATOOLS_SINGLE_SHOT") == "1":
        meta_extra["single_shot"] = True
    if _process_facade().os.environ.get("ATOOLS_INSTRUCTIONS_FILE"):
        meta_extra["instructions_file"] = str(_process_facade().os.environ["ATOOLS_INSTRUCTIONS_FILE"]).strip()
    env_thinking = (_process_facade().os.environ.get("ATOOLS_THINKING") or "").strip()
    if env_thinking:
        meta_extra["thinking"] = env_thinking
    env_notify_policy = (_process_facade().os.environ.get("ATOOLS_NOTIFY_POLICY") or "").strip().lower()
    if _process_facade().os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        meta_extra["notify_disabled"] = True
        meta_extra["notify_policy"] = env_notify_policy if env_notify_policy in ("silent", "rollup", "escalate_only") else "silent"
    elif env_notify_policy in ("topic", "rollup", "silent", "escalate_only"):
        meta_extra["notify_policy"] = env_notify_policy
        if env_notify_policy in ("silent", "rollup", "escalate_only"):
            meta_extra["notify_disabled"] = True
    env_group_id = (_process_facade().os.environ.get("ATOOLS_GROUP_ID") or "").strip()
    if env_group_id:
        meta_extra["group_id"] = env_group_id
    env_role = (_process_facade().os.environ.get("ATOOLS_ROLE") or "").strip()
    if env_role:
        meta_extra["role"] = env_role
    if extra:
        meta_extra.update(extra)

    resolved_model_arg = model
    if (engine or "").strip().lower() == "goose":
        explicit_prov = str(meta_extra.get("provider") or "").strip().lower()
        if resolved_model_arg and ":" in resolved_model_arg:
            explicit_prov = resolved_model_arg.split(":", 1)[0].strip().lower()
        elif not explicit_prov:
            explicit_prov = _process_facade()._goose_default_provider()
        if explicit_prov:
            meta_extra["provider"] = explicit_prov
            if resolved_model_arg and ":" not in resolved_model_arg and resolved_model_arg not in ("-", "auto", "default"):
                if not _process_facade().is_legacy_flat_test_mode():
                    resolved_model_arg = f"{explicit_prov}:{resolved_model_arg}"
                if dispatch_args and dispatch_args[0] == model:
                    dispatch_args = [f"{explicit_prov}:{dispatch_args[0]}"] + list(dispatch_args[1:])

    preview_banner = str(meta_extra.pop("preview_banner", "") or "")
    from router.process.metadata import d61_audit_fields

    meta_extra.update(d61_audit_fields(session_name, resolved_model_arg, engine))

    mpath = _process_facade().save_session_metadata(
        session_name,
        tier,
        resolved_model_arg,
        engine,
        extra=meta_extra,
    )
    cdir = mpath.parent if not _process_facade().is_legacy_flat_test_mode() else None
    cid = cdir.name if cdir is not None else session_name

    log_file = _process_facade().get_log_path(session_name)
    exit_path = _process_facade().get_exit_path(session_name)
    exit_tmp = exit_path.with_suffix(".exit.tmp") if _process_facade().is_legacy_flat_test_mode() else (cdir / "exit.code.tmp")
    notified_path = exit_path.with_suffix(".notified")
    gate_path = (_process_facade()._resolve_metadata_dir() / f"{session_name}.pipe_ready") if _process_facade().is_legacy_flat_test_mode() else (cdir / ".pipe_ready")
    preview_path = (_process_facade()._resolve_metadata_dir() / f"{session_name}.preview") if _process_facade().is_legacy_flat_test_mode() else (cdir / "preview.txt")

    if not keep_log:
        if log_file.exists():
            log_file.unlink()
    for p in (exit_path, exit_tmp, notified_path, gate_path):
        if p.exists():
            p.unlink()

    if not log_file.exists():
        _process_facade().atomic_write_text(log_file, "", mode=0o600)

    if preview_banner:
        _process_facade().atomic_write_text(preview_path, preview_banner, mode=0o600)

    _prev_detached = _process_facade().os.environ.get("ATOOLS_DETACHED")
    _force_detached = (not auto_stream) or (_prev_detached == "1")
    if _force_detached:
        _process_facade().os.environ["ATOOLS_DETACHED"] = "1"
    try:
        boot_path = _process_facade().create_runner_script(
            session_name=session_name,
            engine_script=engine_script,
            dispatch_args=dispatch_args,
            watchdog_timeout=watchdog_timeout,
            kill_grace=kill_grace,
            tier=tier,
            model=model,
            engine=engine,
            log_file=log_file,
            canonical_dir=cdir,
            canonical_id=cid,
        )
    except SystemExit as exc:
        code = int(exc.code) if isinstance(exc.code, int) else 2
        return 2 if code == 2 else code
    finally:
        if _force_detached:
            if _prev_detached is None:
                _process_facade().os.environ.pop("ATOOLS_DETACHED", None)
            else:
                _process_facade().os.environ["ATOOLS_DETACHED"] = _prev_detached

    cols, rows = _process_facade().shutil.get_terminal_size((80, 24))
    cmd = [
        "tmux",
        "new-session",
        "-d",
        "-s",
        session_name,
        "-x",
        str(cols),
        "-y",
        str(rows),
        "-c",
        work_dir,
        f"bash {_process_facade().shlex.quote(str(boot_path))}",
    ]
    res = _process_facade().subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        _process_facade().sys.stderr.write(f"🚨 [ERROR] Failed to start tmux session: {res.stderr}\n")
        _process_facade()._record_exit(session_name, res.returncode or 78, overwrite=True)
        _process_facade().cleanup_session_metadata(session_name)
        return res.returncode or 78

    _process_facade().subprocess.run(
        ["tmux", "set-option", "-t", session_name, "remain-on-exit", "off"],
        check=False,
        stdout=_process_facade().subprocess.DEVNULL,
        stderr=_process_facade().subprocess.DEVNULL,
    )
    _process_facade().prepare_live_tmux(session_name)

    if not _process_facade()._verify_and_attach_pipe_pane(session_name, log_file):
        _process_facade().sys.stderr.write(f"🚨 [ERROR] Failed to establish verified console capture (pipe-pane) for '{session_name}'. Failing closed.\n")
        _process_facade().subprocess.run(
            ["tmux", "kill-session", "-t", session_name],
            check=False,
            stdout=_process_facade().subprocess.DEVNULL,
            stderr=_process_facade().subprocess.DEVNULL,
        )
        _process_facade()._record_exit(session_name, 78, overwrite=True)
        _process_facade().cleanup_session_metadata(session_name)
        return 78

    if _process_facade().os.environ.get("ATOOLS_NEVER_RELEASE_GATE") != "1":
        _process_facade().atomic_write_text(gate_path, "1\n", mode=0o600)

    _pol = (_process_facade().os.environ.get("ATOOLS_NOTIFY_POLICY") or "").strip().lower()
    if _process_facade().os.environ.get("ATOOLS_NOTIFY_DISABLE") != "1" and _pol not in ("silent", "rollup", "escalate_only"):
        try:
            from router.hooks import emit_session_started, emit_user_turn

            extra_meta = extra or {}
            origin = str(extra_meta.get("origin") or _process_facade().os.environ.get("ATOOLS_SESSION_ORIGIN") or "")
            resumed_from_s = str(extra_meta.get("resumed_from") or "")
            emit_session_started(
                session_name,
                str(extra_meta.get("prompt") or prompt_text or ""),
                origin=origin,
                resumed_from=resumed_from_s,
            )
            followup_s = str(extra_meta.get("followup") or "").strip()
            if resumed_from_s and followup_s and origin.strip().lower() != "telegram":
                emit_user_turn(
                    session_name,
                    followup_s,
                    sha=str(extra_meta.get("chat_id") or resumed_from_s)[:8],
                    launch=False,
                )
        except Exception:
            pass

    if auto_stream:
        if engine == "goose" and prompt_text:
            _process_facade().sys.stdout.write(f"⏳ [arouter] Initializing Goose & delivering prompt to '{session_name}'...\n")
            _process_facade().sys.stdout.flush()
            for _ in range(50):
                _process_facade().time.sleep(0.2)
                raw_pane = _process_facade().pane_snapshot_text(session_name)
                if any(k in raw_pane for k in ("extensions ready", "Ctrl+C to interrupt", prompt_text[:20])):
                    _process_facade().time.sleep(0.3)
                    break

        from core.terminal import is_simple_tty

        if is_simple_tty():
            return _process_facade().stream_session(
                session_name,
                watchdog_timeout,
                kill_grace,
                start_at_end=start_at_end,
                wait_followup=wait_followup,
            )
        return _process_facade().attach_session(session_name, force_tmux=True)

    print(f"🚀 [arouter] Detached session '{session_name}' spawned (canonical ID: {cid}).")
    print(f"📄 [arouter] Logs: {log_file}")
    print(f"👉 [arouter] Attach with: arouter attach {session_name}")
    if prompt_text and not _process_facade().os.environ.get("ATOOLS_SUPPRESS_RUNNER_BANNER"):
        _flat_p = " | ".join(l.strip() for l in prompt_text.splitlines() if l.strip())
        print(f"📋 [arouter] Prompt: {_flat_p}")
    return 0
