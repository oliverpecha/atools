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

from router.process.spawn import RESUME_WATCHDOG_DEFAULT

def _process_facade():
    mod = sys.modules.get("router.process")
    if mod is None:
        import router.process as mod
    return mod


def _ids_match(left: str, right: str) -> bool:
    a = (left or "").strip().lower()
    b = (right or "").strip().lower()
    if not a or not b:
        return False
    if a == b:
        return True
    # Goose session IDs (YYYYMMDD_N) must match exactly, never by date prefix
    if _process_facade().re.fullmatch(r"20\d{6}_\d+", a) or _process_facade().re.fullmatch(r"20\d{6}_\d+", b):
        return False
    if len(a) >= 8 and len(b) >= 8 and (a.startswith(b) or b.startswith(a)):
        return True
    return False

def resolve_resume_session_name(full_uuid: str, query: str = "") -> str:
    from sessions.reader import find_session_name, load_all_session_names

    records = load_all_session_names()
    for rec in records:
        for key in ("id", "engine_session_id", "chat_id", "resumed_from"):
            if _process_facade()._ids_match(str(rec.get(key) or ""), full_uuid):
                name = (rec.get("label") or rec.get("session") or "").strip()
                if name:
                    return name
    name = find_session_name({}, query, records)
    if name:
        return name
    if _process_facade().re.fullmatch(r"\d{8}_\d+", full_uuid) or len(full_uuid) <= 16:
        return f"none-{full_uuid}"
    return f"none-{full_uuid[:8]}"

def format_active_tier(tier: str, source: str = "") -> str:
    if (source or "") == "agent":
        return "agent"
    t = (tier or "").strip()
    if t.lower() in ("none", "resume", "agent-resumed"):
        return "none"
    return t or "-"

def resume_tier_and_model(old: Optional[Dict[str, Any]]) -> tuple:
    from router.config import TIER_MAP, load_tier_config

    old = old or {}
    raw = str(old.get("tier") or "").strip().lower()
    mapped = TIER_MAP.get(raw)
    prov = str(old.get("provider") or "").strip().lower()
    is_goose = str(old.get("engine") or "").strip().lower() == "goose"
    if mapped or raw == "auto":
        tier = mapped or "auto"
        model = str(old.get("model") or "").strip()
        if not model or model in ("-", "default"):
            cfg = load_tier_config()
            model = str(cfg.get(tier) or "auto")
        if model and ":" not in model and prov and prov != "native" and is_goose:
            model = f"{prov}:{model}"
        return tier, model, True
    model = str(old.get("model") or "").strip()
    if model in ("-", "default"):
        model = ""
    prov = str(old.get("provider") or "").strip().lower()
    if (
        model
        and ":" not in model
        and prov
        and prov != "native"
        and str(old.get("engine") or "").strip().lower() == "goose"
    ):
        model = f"{prov}:{model}"
    if raw == "direct":
        return "direct", model, False
    return "none", model, False

def resume_tracked_session(
    target: str,
    followup: str = "",
    watchdog: str = RESUME_WATCHDOG_DEFAULT,
    detach: bool = False,
    name_only: bool = False,
    cwd: Optional[str] = None,
    skip_history_replay: bool = True,
    engine: Optional[str] = None,
    preview_banner: str = "",
    resume_label: str = "",
) -> int:
    from sessions.storage import _first_user_query, resolve_session_path

    target = (target or "").strip()
    if not target:
        _process_facade().sys.stderr.write("🚨 [ERROR] Cannot resume: missing session id or name.\n")
        return 1

    canonical_id: Optional[str] = None
    c_meta: Dict[str, Any] = {}
    fpath: Optional[str] = None
    full_id: Optional[str] = None

    import sessions.storage as _storage_mod
    resolver_patched = not getattr(_storage_mod.resolve_session_path, "__module__", "").startswith("sessions.storage")

    if not _process_facade().is_legacy_flat_test_mode() and not resolver_patched:
        try:
            res_info = _process_facade().resolve_for_resume(target, name_only=name_only)
            canonical_id = res_info.get("canonical_id")
            c_meta = res_info.get("meta") or {}
            fpath = res_info.get("fpath")
            full_id = str(res_info.get("engine_session_id") or "")
        except (_process_facade().StorageContractError, _process_facade().AmbiguousSessionError) as exc:
            _process_facade().sys.stderr.write(f"🚨 [ERROR] {exc}\n")
            return 1
    else:
        try:
            fpath, full_id = resolve_session_path(target, name_only=name_only)
        except (_process_facade().StorageContractError, _process_facade().AmbiguousSessionError, TypeError) as exc:
            if isinstance(exc, (_process_facade().StorageContractError, _process_facade().AmbiguousSessionError)):
                _process_facade().sys.stderr.write(f"🚨 [ERROR] {exc}\n")
                return 1
            fpath, full_id = resolve_session_path(target, name_only=name_only)

    if not full_id and not (c_meta and str(c_meta.get("engine") or "").lower() == "aider"):
        _process_facade().sys.stderr.write(f"🚨 [ERROR] Session '{target}' not found or missing native engine_session_id.\n")
        return 1

    query = _first_user_query(fpath) if fpath else ""
    env_resume_label = (resume_label or "").strip() or (_process_facade().os.environ.get("ATOOLS_RESUME_LABEL") or "").strip()
    if env_resume_label:
        session_name = env_resume_label
    elif c_meta.get("label"):
        session_name = str(c_meta["label"])
    else:
        session_name = _process_facade().resolve_resume_session_name(full_id or target, query)
        named_meta = _process_facade().load_session_metadata(target)
        if named_meta is not None and not _process_facade()._ids_match(target, full_id or ""):
            session_name = str(named_meta.get("label") or named_meta.get("session") or target)

    active = _process_facade().list_active_tmux_sessions()
    if session_name in active:
        follow_live = (followup or "").strip()
        if follow_live:
            flat = " ".join(follow_live.splitlines()).strip()
            _process_facade().subprocess.run(["tmux", "send-keys", "-t", session_name, "-l", flat], check=False)
            _process_facade().time.sleep(0.3)
            _process_facade().subprocess.run(["tmux", "send-keys", "-t", session_name, "C-m"], check=False)
            print(f"📨 [arouter] Sent follow-up to active session '{session_name}': {flat}")
        else:
            print(f"ℹ️  [arouter] Session '{session_name}' is already running.")
        if detach:
            print(f"👉 [arouter] Attach with: arouter attach {session_name}")
            return 0
        return _process_facade().attach_session(session_name, wait_followup=False)

    old = (
        c_meta
        or _process_facade().load_session_metadata(target)
        or (_process_facade().load_session_metadata(full_id) if full_id else None)
        or _process_facade().load_session_metadata(session_name)
        or {}
    )
    if not canonical_id and old.get("id"):
        canonical_id = str(old["id"])

    fpath_norm = str(fpath or "").replace("\\", "/")
    if (fpath and str(fpath).startswith("goose:")) or (full_id and _process_facade().re.fullmatch(r"\d{8}_\d+", full_id)):
        default_engine = "goose"
    elif fpath and ("/.grok/sessions/" in fpath_norm or "/.grok/agent-host/sessions/" in fpath_norm):
        default_engine = str(old.get("engine") or "grok")
    elif "/.cursor/" in fpath_norm:
        default_engine = str(old.get("engine") or "cursor")
    else:
        default_engine = str(old.get("engine") or "grok")
    recorded_engine = str(old.get("engine") or "").strip().lower()
    is_historical_cursor = (
        recorded_engine in ("cursor", "cursor-agent")
        or "/.cursor/" in fpath_norm
        or (not recorded_engine and default_engine in ("cursor", "cursor-agent"))
    )
    if is_historical_cursor:
        _process_facade().sys.stderr.write(
            "🚨 [ERROR] Historical Cursor Agent session cannot be resumed under Grok CLI (incompatible native store and CLI flags).\n"
        )
        return 1
    resolved_engine = (engine or default_engine).strip().lower()

    if resolved_engine == "goose":
        repo_engine = Path(__file__).resolve().parents[3] / "engines" / "goose.sh"
        executable = str(repo_engine) if repo_engine.exists() else "/root/atools/engines/goose.sh"
        if not Path(executable).exists():
            executable = _process_facade().shutil.which("goose")
        if not executable:
            _process_facade().sys.stderr.write("🚨 [ERROR] Goose CLI ('goose') not found in PATH.\n")
            return 1
    elif resolved_engine == "aider":
        executable = _process_facade().shutil.which("aider")
        if not executable:
            _process_facade().sys.stderr.write("🚨 [ERROR] Aider CLI ('aider') not found in PATH.\n")
            return 1
    elif resolved_engine in ("grok", "grok-cli"):
        from router.grok_cli import check_grok_auth, resolve_grok_binary
        resolved_engine = "grok"
        executable, bin_err = resolve_grok_binary(
            env=_process_facade().os.environ,
            which_fn=_process_facade().shutil.which,
        )
        if not executable:
            _process_facade().sys.stderr.write(f"🚨 [ERROR] {bin_err}\n")
            return 1
        auth_ok, auth_msg = check_grok_auth(
            executable,
            env=_process_facade().os.environ,
            run_fn=_process_facade().subprocess.run,
        )
        if not auth_ok:
            _process_facade().sys.stderr.write(f"🚨 [ERROR] {auth_msg}\n")
            return 1
    elif resolved_engine in ("cursor", "cursor-agent"):
        _process_facade().sys.stderr.write(
            "🚨 [ERROR] Historical Cursor Agent session cannot be resumed under Grok CLI (incompatible native store and CLI flags).\n"
        )
        return 1
    else:
        _process_facade().sys.stderr.write(f"🚨 [ERROR] Unsupported resume engine '{resolved_engine}'.\n")
        return 1

    tier, model, pass_model = _process_facade().resume_tier_and_model(old)
    if not model and resolved_engine == "goose" and full_id:
        try:
            from sessions.reader import match_goose_session_for_arouter
            gmeta = match_goose_session_for_arouter(full_id)
            if gmeta and gmeta.get("model"):
                model = gmeta["model"]
        except Exception:
            pass
    if not model and full_id:
        try:
            from sessions.reader import display_model, get_session_meta
            model = display_model(str((get_session_meta(full_id) or {}).get("model") or ""))
            if model in ("-", ""):
                model = ""
        except Exception:
            model = model
    orig_prompt = str(old.get("prompt") or query or "")
    orig_start = old.get("original_start_time") or old.get("start_time")
    work_dir = cwd or old.get("cwd")
    if not work_dir and resolved_engine == "goose" and full_id:
        try:
            from sessions.reader import match_goose_session_for_arouter
            gmeta = match_goose_session_for_arouter(full_id)
            if gmeta and gmeta.get("cwd"):
                work_dir = gmeta["cwd"]
        except Exception:
            pass
    if isinstance(work_dir, str):
        work_dir = work_dir.strip() or _process_facade().os.getcwd()
    else:
        work_dir = _process_facade().os.getcwd()

    notified = _process_facade().get_exit_path(session_name).with_suffix(".notified")
    try:
        if notified.exists():
            notified.unlink()
    except Exception:
        pass

    follow = (followup or "").strip()
    is_l2_subworker = bool(_process_facade().re.search(r"-L([2-9]|[1-9][0-9]+)$", session_name))
    if resolved_engine == "goose":
        if is_l2_subworker or (detach and follow):
            dispatch_args = [model or "gemini-3.8-flash", "--resume", "--session-id", full_id]
        else:
            dispatch_args = [model or "gemini-3.8-flash", "--resume", "--history", "--session-id", full_id]
        if follow:
            dispatch_args.append(follow)
    elif resolved_engine == "aider":
        dispatch_args = ["--no-auto-commits", "--yes-always"]
        if pass_model and model:
            dispatch_args += ["--model", model]
        if follow:
            dispatch_args += ["--message", follow]
    else:
        from router.grok_cli import load_grok_telegram_rules, normalize_grok_model
        dispatch_args = ["--no-auto-update", "--rules", load_grok_telegram_rules()]
        if _process_facade().os.environ.get("ATOOLS_GROK_ALWAYS_APPROVE") == "1":
            dispatch_args.append("--always-approve")
        else:
            dispatch_args += ["--permission-mode", "auto"]
        if pass_model and model:
            dispatch_args += ["--model", normalize_grok_model(model)]
        dispatch_args += ["--resume", full_id]
        if follow:
            dispatch_args.append(follow)

    extra: Dict[str, Any] = {
        "prompt": orig_prompt,
        "start_time": _process_facade().time.time(),
        "chat_id": full_id or "",
        "engine_session_id": full_id or None,
        "resumed_from": canonical_id or full_id,
        "cwd": work_dir,
    }
    if canonical_id:
        extra["canonical_id"] = canonical_id
    if orig_start is not None:
        extra["original_start_time"] = orig_start
    for _mk in ("provider", "vendor", "thinking", "reasoning_effort", "parent_id", "session_class"):
        if old.get(_mk) not in (None, ""):
            extra[_mk] = old[_mk]
    parsed_turns = _process_facade()._parse_max_turns_env()
    if parsed_turns is not None:
        extra["max_turns"] = parsed_turns
    elif old.get("max_turns"):
        try:
            saved_turns = int(old["max_turns"])
            if saved_turns > 0:
                extra["max_turns"] = saved_turns
                _process_facade().os.environ.setdefault("ATOOLS_MAX_TURNS", str(saved_turns))
        except (TypeError, ValueError):
            pass
    if follow:
        extra["followup"] = follow
    if preview_banner:
        extra["preview_banner"] = preview_banner
        if _process_facade().is_legacy_flat_test_mode():
            try:
                (_process_facade()._resolve_metadata_dir() / f"{session_name}.preview").write_text(preview_banner, encoding="utf-8")
            except Exception:
                pass

    saved_env_backup: Dict[str, Optional[str]] = {}
    stored_thinking = str(old.get("thinking") or old.get("reasoning_effort") or "").strip()
    if stored_thinking and model:
        try:
            from router.model_resolver import resolve_thinking
            _r_prov = str(old.get("provider") or "").strip().lower()
            _r_mod = model.split(":", 1)[1] if ":" in model else model
            if not _r_prov and ":" in model:
                _r_prov = model.split(":", 1)[0].strip().lower()
            _res_eff = resolve_thinking(
                _r_prov,
                _r_mod,
                requested=stored_thinking,
                engine=resolved_engine,
            )
            for _ek, _ev in (_res_eff.get("env") or {}).items():
                if _ev is not None:
                    saved_env_backup[_ek] = _process_facade().os.environ.get(_ek)
                    _process_facade().os.environ[_ek] = str(_ev)
        except Exception:
            saved_env_backup["ATOOLS_THINKING"] = _process_facade().os.environ.get("ATOOLS_THINKING")
            _process_facade().os.environ["ATOOLS_THINKING"] = stored_thinking

    print(f"▶️  Resuming {full_id or canonical_id} as '{session_name}' (watchdog {watchdog}, engine {resolved_engine})")
    try:
        rc = _process_facade().spawn_detached_session(
            session_name=session_name,
            tier=tier,
            model=model,
            engine=resolved_engine,
            engine_script=executable,
            dispatch_args=dispatch_args,
            watchdog_timeout=watchdog,
            kill_grace=str(old.get("kill_grace") or "3s"),
            cwd=work_dir,
            auto_stream=False,
            keep_log=True,
            extra=extra,
        )
    finally:
        for _ek, _prev in saved_env_backup.items():
            if _prev is None:
                _process_facade().os.environ.pop(_ek, None)
            else:
                _process_facade().os.environ[_ek] = _prev
    if rc != 0 or detach:
        return rc
    if skip_history_replay and resolved_engine != "aider":
        ready = _process_facade().wait_for_followup_prompt(session_name)
        if not ready and session_name not in _process_facade().list_active_tmux_sessions():
            _process_facade().sys.stderr.write(f"🚨 [ERROR] Session '{session_name}' exited unexpectedly.\n")
            log_path = _process_facade().get_log_path(session_name)
            if log_path.is_file():
                err_content = log_path.read_text(errors="replace").strip()
                if err_content:
                    last_lines = "\n".join(err_content.splitlines()[-10:])
                    _process_facade().sys.stderr.write(f"   Last log lines:\n{last_lines}\n")
            return 1
        return _process_facade().attach_session(session_name, wait_followup=False)
    return _process_facade().stream_session(session_name)
