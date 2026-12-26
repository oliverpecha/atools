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


def _default_sessions_dir() -> str:
    try:
        return str(get_sessions_root())
    except Exception:
        return "/var/log/atools/sessions"


LOG_DIR = Path(os.environ["ATOOLS_LOG_DIR"]) if os.environ.get("ATOOLS_LOG_DIR") else Path(_default_sessions_dir())

METADATA_DIR = Path(os.environ["ATOOLS_SESSION_DIR"]) if os.environ.get("ATOOLS_SESSION_DIR") else Path(_default_sessions_dir())

_SESSION_CANONICAL_MAP: Dict[str, str] = {}

def _resolve_metadata_dir() -> Path:
    if _process_facade().is_legacy_flat_test_mode():
        return Path(_process_facade().os.environ["ATOOLS_SESSION_DIR"])
    return _process_facade().get_sessions_root()

def _resolve_log_dir() -> Path:
    if _process_facade().is_legacy_flat_test_mode():
        env_log = _process_facade().os.environ.get("ATOOLS_LOG_DIR")
        if env_log:
            return Path(env_log)
        return Path(_process_facade().os.environ["ATOOLS_SESSION_DIR"])
    return _process_facade().get_sessions_root()

def _canonical_dir_for(session_name: str, create: bool = False) -> Optional[Path]:
    if _process_facade().is_legacy_flat_test_mode():
        return None
    clean = (session_name or "").strip()
    if not clean:
        return None
    mapped_id = _process_facade()._SESSION_CANONICAL_MAP.get(clean)
    if mapped_id:
        cand_dir = _process_facade().get_sessions_root() / mapped_id
        if cand_dir.is_dir() or create:
            return _process_facade().resolve_canonical_dir(mapped_id, create=create)
        _process_facade()._SESSION_CANONICAL_MAP.pop(clean, None)

    root = _process_facade().get_sessions_root()
    direct = root / clean
    if direct.is_dir() and not direct.is_symlink() and (direct / "meta.json").is_file():
        _process_facade()._SESSION_CANONICAL_MAP[clean] = clean
        return direct.resolve()

    found = _process_facade().find_canonical_session(clean, allow_latest_for_label=False)
    if found:
        cid = str(found["id"])
        _process_facade()._SESSION_CANONICAL_MAP[clean] = cid
        return Path(found["_canonical_dir"])

    if create:
        cid = _process_facade().validate_identifier(clean, "session_id") if _process_facade().re.fullmatch(r"[0-9a-f]{32}", clean) else None
        if not cid:
            from sessions.storage import generate_canonical_id
            cid = generate_canonical_id()
        _process_facade()._SESSION_CANONICAL_MAP[clean] = cid
        return _process_facade().resolve_canonical_dir(cid, create=True)
    return None

def _stdout_text(res: Any) -> str:
    raw = getattr(res, "stdout", None)
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", "replace")
    return str(raw)

def _dir_if_session_json(session_name: str, directory: Path) -> Optional[Path]:
    try:
        if (directory / f"{session_name}.json").is_file():
            return directory
    except Exception:
        return None
    return None

def _tmux_session_dir_for(session_name: str) -> Optional[Path]:
    """Resolve actl session dir from a live tmux session when caller env is unset."""
    clean = (session_name or "").strip()
    if not clean:
        return None
    try:
        env_res = _process_facade().subprocess.run(
            ["tmux", "show-environment", "-t", clean, "ATOOLS_SESSION_DIR"],
            capture_output=True,
            text=True,
            check=False,
        )
        env_out = _stdout_text(env_res).strip()
        if env_out.startswith("ATOOLS_SESSION_DIR="):
            raw_dir = env_out.split("=", 1)[1].strip().strip("'\"")
            if raw_dir:
                found = _dir_if_session_json(clean, Path(raw_dir))
                if found is not None:
                    return found
    except Exception:
        pass
    try:
        pane_res = _process_facade().subprocess.run(
            ["tmux", "list-panes", "-t", clean, "-F", "#{pane_start_command}"],
            capture_output=True,
            text=True,
            check=False,
        )
        pane_out = _stdout_text(pane_res)
        markers = (f"{clean}.boot.sh", f"{clean}.run.sh")
        if not any(marker in pane_out for marker in markers):
            return None
        for line in pane_out.splitlines() or [pane_out]:
            if not any(marker in line for marker in markers):
                continue
            try:
                tokens = _process_facade().shlex.split(line)
            except Exception:
                tokens = line.replace("'", " ").replace('"', " ").split()
            for tok in tokens:
                for marker in markers:
                    if tok.endswith(marker):
                        found = _dir_if_session_json(clean, Path(tok).parent)
                        if found is not None:
                            return found
    except Exception:
        pass
    return None

def ensure_environment() -> None:
    if _process_facade().is_legacy_flat_test_mode():
        _process_facade()._resolve_log_dir().mkdir(parents=True, exist_ok=True)
        _process_facade()._resolve_metadata_dir().mkdir(parents=True, exist_ok=True)
    else:
        _process_facade().ensure_sessions_root()
    _process_facade().enable_linger()

def enable_linger() -> None:
    user = _process_facade().os.environ.get("USER", "root")
    try:
        _process_facade().subprocess.run(
            ["loginctl", "enable-linger", user],
            check=False,
            stdout=_process_facade().subprocess.DEVNULL,
            stderr=_process_facade().subprocess.DEVNULL,
        )
    except Exception:
        pass

def get_metadata_path(session_name: str) -> Path:
    if _process_facade().is_legacy_flat_test_mode():
        return _process_facade()._resolve_metadata_dir() / f"{session_name}.json"
    cdir = _process_facade()._canonical_dir_for(session_name, create=False)
    if cdir is not None:
        return cdir / "meta.json"
    return _process_facade().get_sessions_root() / session_name / "meta.json"

def get_log_path(session_name: str) -> Path:
    from router.process.log_paths import resolve_session_log_path
    if _process_facade().is_legacy_flat_test_mode():
        fallback = _process_facade()._resolve_log_dir() / f"{session_name}.log"
        return resolve_session_log_path(session_name, fallback)
    cdir = _process_facade()._canonical_dir_for(session_name, create=False)
    if cdir is not None:
        return resolve_session_log_path(session_name, cdir / "console.log")
    tdir = _tmux_session_dir_for(session_name)
    if tdir is not None:
        return resolve_session_log_path(session_name, tdir / f"{session_name}.log")
    for cand in (
        _process_facade().get_sessions_root() / session_name / "console.log",
        Path.home() / ".atools" / "logs" / f"{session_name}.log",
        Path.home() / ".cursor" / "logs" / f"{session_name}.log",
    ):
        if cand.is_file():
            return cand
    return resolve_session_log_path(session_name, _process_facade().get_sessions_root() / session_name / "console.log")

def get_exit_path(session_name: str) -> Path:
    if _process_facade().is_legacy_flat_test_mode():
        return _process_facade()._resolve_metadata_dir() / f"{session_name}.exit"
    cdir = _process_facade()._canonical_dir_for(session_name, create=False)
    if cdir is not None:
        return cdir / "exit.code"
    tdir = _tmux_session_dir_for(session_name)
    if tdir is not None:
        return tdir / f"{session_name}.exit"
    for cand in (
        _process_facade().get_sessions_root() / session_name / "exit.code",
        _process_facade().get_sessions_root() / f"{session_name}.exit",
    ):
        if cand.is_file():
            return cand
    return _process_facade().get_sessions_root() / session_name / "exit.code"

def read_exit_code(session_name: str) -> Optional[int]:
    path = _process_facade().get_exit_path(session_name)
    try:
        text = path.read_text(encoding="utf-8").strip()
    except Exception:
        return None
    if _process_facade().re.fullmatch(r"[0-9]+\Z", text):
        return int(text)
    return None

def _record_exit(session_name: str, code: int, overwrite: bool = False) -> None:
    if not overwrite and _process_facade().read_exit_code(session_name) is not None:
        return
    if _process_facade().is_legacy_flat_test_mode():
        path = _process_facade().get_exit_path(session_name)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".exit.tmp")
        tmp.write_text(f"{code}\n", encoding="utf-8")
        _process_facade().os.replace(tmp, path)
        return

    cdir = _process_facade()._canonical_dir_for(session_name, create=True)
    if cdir is None:
        raise _process_facade().StorageContractError(f"Cannot resolve canonical directory to record exit for '{session_name}'")
    _process_facade().record_canonical_exit(cdir.name, code, overwrite=overwrite)

def _wait_pids_gone(pids: List[str], timeout: float = 2.0) -> bool:
    deadline = _process_facade().time.time() + timeout
    while _process_facade().time.time() < deadline:
        alive = False
        for p in pids:
            try:
                _process_facade().os.kill(int(p), 0)
                alive = True
            except (ProcessLookupError, ValueError):
                pass
            except PermissionError:
                alive = True
        if not alive:
            return True
        _process_facade().time.sleep(0.05)
    return False

_ROUTE_PREFIXES = (
    "openrouter:",
    "google_flex:",
    "gemini_flex:",
    "google:",
    "nvidia:",
    "anthropic:",
    "openai:",
    "native:",
)
_VENDOR_PREFIXES = (
    "anthropic/",
    "google/",
    "meta-llama/",
    "mistralai/",
    "deepseek/",
    "qwen/",
    "x-ai/",
)


def _strip_model_prefixes(model: str) -> str:
    s = str(model or "").strip()
    lower = s.lower()
    for prefix in _ROUTE_PREFIXES:
        if lower.startswith(prefix):
            s = s[len(prefix) :]
            break
    lower = s.lower()
    for prefix in _VENDOR_PREFIXES:
        if lower.startswith(prefix):
            s = s[len(prefix) :]
            break
    return s.strip()


def _family_from_prefix(bare: str) -> Optional[str]:
    if bare.startswith("claude"):
        return "anthropic"
    if bare.startswith("gemini") or bare.startswith("gemma"):
        return "google"
    if bare.startswith("grok"):
        return "xai"
    if (
        bare.startswith("gpt")
        or bare.startswith("o1")
        or bare.startswith("o3")
        or bare.startswith("o4")
        or bare.startswith("codex")
        or bare.startswith("chatgpt")
    ):
        return "openai"
    if (
        bare.startswith("mistral")
        or bare.startswith("codestral")
        or bare.startswith("ministral")
        or bare.startswith("pixtral")
    ):
        return "mistral"
    if bare.startswith("deepseek"):
        return "deepseek"
    if bare.startswith("qwen") or bare.startswith("qwq"):
        return "qwen"
    if bare.startswith("llama"):
        return "meta"
    return None


def _family_from_substring(bare: str) -> Optional[str]:
    if "claude" in bare:
        return "anthropic"
    if "gemini" in bare or "gemma" in bare:
        return "google"
    if "grok" in bare:
        return "xai"
    if "chatgpt" in bare or "codex" in bare or "gpt-" in bare:
        return "openai"
    if "mistral" in bare or "codestral" in bare or "ministral" in bare or "pixtral" in bare:
        return "mistral"
    if "deepseek" in bare:
        return "deepseek"
    if "qwen" in bare or "qwq" in bare:
        return "qwen"
    if "llama" in bare:
        return "meta"
    return None


def resolved_family(model: str, engine: str = "") -> str:
    """Q1 prefix then substring mapper. Fail-closed sentinel is ``unknown``."""
    bare = _strip_model_prefixes(model).lower()
    fam = _family_from_prefix(bare) or _family_from_substring(bare)
    if fam:
        return fam
    if bare in ("", "default", "auto"):
        eng = str(engine or "").strip().lower()
        if eng in ("grok", "cursor", "grok-cli", "cursor-agent"):
            return "xai"
        if eng in ("claude", "claude-code"):
            return "anthropic"
        if eng in ("codex", "openai-codex"):
            return "openai"
        if eng in ("vibe", "mistral-vibe"):
            return "mistral"
        if eng in ("agy", "google-agy"):
            return "google"
    return "unknown"


def execution_class_for_audit(session_name: str) -> str:
    raw = str(_process_facade().os.environ.get("ATOOLS_EXECUTION_CLASS") or "").strip().upper()
    if raw in ("L0", "L1", "L2"):
        return raw
    sub = (
        _process_facade().os.environ.get("ATOOLS_SUBWORKER_ACTIVE") == "1"
        or str(_process_facade().os.environ.get("ATOOLS_ROLE") or "").strip().lower() == "subworker"
    )
    from core.labels import label_depth_level

    level = label_depth_level(session_name)
    if sub or (level is not None and level >= 2):
        return "L2"
    if level == 0:
        return "L0"
    return "L1"


def d61_audit_fields(session_name: str, model: str, engine: str) -> Dict[str, Any]:
    return {
        "resolved_engine": engine,
        "resolved_model": model,
        "resolved_family": resolved_family(model, engine),
        "execution_class": execution_class_for_audit(session_name),
    }


def _inject_d61_fields(data: Dict[str, Any], session_name: str, model: str, engine: str) -> None:
    for key, value in d61_audit_fields(session_name, model, engine).items():
        data.setdefault(key, value)


def write_foreground_session_audit(session_name: str, tier: str, model: str, engine: str) -> Path:
    extra = d61_audit_fields(session_name, model, engine)
    return save_session_metadata(session_name, tier, model, engine, extra=extra)


def _inject_env_notify_metadata(target: Dict[str, Any]) -> None:
    env = _process_facade().os.environ
    pol = (env.get("ATOOLS_NOTIFY_POLICY") or "").strip().lower()
    if env.get("ATOOLS_NOTIFY_DISABLE") == "1":
        target.setdefault("notify_disabled", True)
        target.setdefault("notify_policy", pol if pol in ("silent", "rollup", "escalate_only") else "silent")
    elif pol in ("topic", "rollup", "silent", "escalate_only"):
        target.setdefault("notify_policy", pol)
        if pol in ("silent", "rollup", "escalate_only"):
            target.setdefault("notify_disabled", True)
    gid = (env.get("ATOOLS_GROUP_ID") or "").strip()
    if gid:
        target.setdefault("group_id", gid)
    role = (env.get("ATOOLS_ROLE") or "").strip()
    if role:
        target.setdefault("role", role)

def save_session_metadata(
    session_name: str,
    tier: str,
    model: str,
    engine: str = "grok",
    extra: Optional[Dict[str, Any]] = None,
) -> Path:
    _process_facade().ensure_environment()
    merged_extra = dict(extra or {})
    _inject_env_notify_metadata(merged_extra)
    extra = merged_extra
    if _process_facade().is_legacy_flat_test_mode():
        data: Dict[str, Any] = {
            "session": session_name,
            "label": session_name,
            "tier": tier,
            "model": model,
            "engine": engine,
            "start_time": _process_facade().time.time(),
            "log_file": str(_process_facade().get_log_path(session_name)),
        }
        if extra:
            clean_extra = {k: v for k, v in extra.items() if k != "_keep_log"}
            data.update(clean_extra)
            if not str(data.get("label") or "").strip():
                data["label"] = session_name
        _inject_d61_fields(data, session_name, model, engine)
        mpath = _process_facade().get_metadata_path(session_name)
        _process_facade().atomic_write_json(mpath, data, mode=0o600)
        return mpath

    extra_dict = dict(extra or {})
    _inject_d61_fields(extra_dict, session_name, model, engine)
    cwd = str(extra_dict.get("cwd") or _process_facade().os.getcwd())
    keep_log = bool(extra_dict.pop("_keep_log", False))
    cid, sdir, _meta = _process_facade().get_or_create_canonical_session_for_spawn(
        session_name=session_name,
        tier=tier,
        model=model,
        engine=engine,
        cwd=cwd,
        keep_log=keep_log,
        extra=extra_dict,
    )
    _process_facade()._SESSION_CANONICAL_MAP[session_name] = cid
    _process_facade()._SESSION_CANONICAL_MAP[cid] = cid
    return sdir / "meta.json"

def load_session_metadata(session_name: str) -> Optional[Dict[str, Any]]:
    if not session_name:
        return None
    if _process_facade().is_legacy_flat_test_mode():
        meta_path = _process_facade().get_metadata_path(session_name)
        if meta_path.is_file():
            try:
                return _process_facade().json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                return None
        from router.process.log_paths import load_foreground_metadata
        return load_foreground_metadata(session_name)

    cdir = _process_facade()._canonical_dir_for(session_name, create=False)
    if cdir is not None and (cdir / "meta.json").is_file():
        try:
            return _process_facade().read_canonical_metadata(cdir, strict=False)
        except Exception:
            return None

    for cand in (
        _process_facade().get_sessions_root() / f"{session_name}.json",
    ):
        if cand.is_file():
            try:
                return _process_facade().json.loads(cand.read_text(encoding="utf-8"))
            except Exception:
                pass
    tdir = _tmux_session_dir_for(session_name)
    if tdir is not None:
        try:
            return _process_facade().json.loads((tdir / f"{session_name}.json").read_text(encoding="utf-8"))
        except Exception:
            return None
    from router.process.log_paths import load_foreground_metadata
    return load_foreground_metadata(session_name)

def cleanup_session_metadata(session_name: str) -> None:
    if _process_facade().is_legacy_flat_test_mode():
        meta_dir = _process_facade()._resolve_metadata_dir()
        for suffix in (".run.sh", ".boot.sh", ".exit.tmp", ".pipe_ready", ".preview"):
            path = meta_dir / f"{session_name}{suffix}"
            try:
                if path.exists():
                    path.unlink()
            except Exception:
                pass
        return

    cdir = _process_facade()._canonical_dir_for(session_name, create=False)
    if cdir is not None and cdir.is_dir():
        for fname in (
            "runner.sh",
            "boot.sh",
            f"{session_name}.run.sh",
            f"{session_name}.boot.sh",
            "exit.code.tmp",
            ".pipe_ready",
            "preview.txt",
            "preview.txt.printing",
        ):
            p = cdir / fname
            try:
                if p.exists():
                    p.unlink()
            except Exception:
                pass

def list_active_tmux_sessions() -> Dict[str, float]:
    sessions: Dict[str, float] = {}
    cmds = []
    if _process_facade().shutil.which("tmux"):
        cmds.append(["tmux", "list-sessions", "-F", "#{session_name}|#{session_created}"])
        try:
            from sessions.multi_uid import multi_uid_enabled, safe_iterdir
            if multi_uid_enabled():
                for sock_dir in safe_iterdir("/tmp"):
                    if str(sock_dir.name).startswith("tmux-"):
                        cmds.append(["tmux", "-S", str(sock_dir / "default"), "list-sessions", "-F", "#{session_name}|#{session_created}"])
        except Exception:
            pass
    for cmd in cmds:
        try:
            res = _process_facade().subprocess.run(cmd, capture_output=True, text=True, check=False)
        except Exception:
            continue
        if res.returncode != 0:
            continue
        for line in res.stdout.strip().splitlines():
            parts = line.strip().split("|", 1)
            if not parts or not parts[0]:
                continue
            try:
                created = float(parts[1]) if len(parts) > 1 else _process_facade().time.time()
            except (TypeError, ValueError):
                created = _process_facade().time.time()
            sessions[parts[0]] = created
    return sessions

def format_duration(seconds: float) -> str:
    from core.duration import format_two_col_duration
    return format_two_col_duration(seconds)
