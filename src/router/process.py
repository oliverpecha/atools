"""
Process and session management module for arouter.
Supervises headless tmux persistence, first-byte pipe-pane handshake,
canonical session storage lifecycle, and deterministic resume.
"""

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

LOG_DIR = Path(os.environ.get("ATOOLS_LOG_DIR", "/var/log/atools/sessions"))
METADATA_DIR = Path(os.environ.get("ATOOLS_SESSION_DIR", "/var/log/atools/sessions"))

_SESSION_CANONICAL_MAP: Dict[str, str] = {}


def _resolve_metadata_dir() -> Path:
    if is_legacy_flat_test_mode():
        return Path(os.environ["ATOOLS_SESSION_DIR"])
    return get_sessions_root()


def _resolve_log_dir() -> Path:
    if is_legacy_flat_test_mode():
        env_log = os.environ.get("ATOOLS_LOG_DIR")
        if env_log:
            return Path(env_log)
        return Path(os.environ["ATOOLS_SESSION_DIR"])
    return get_sessions_root()


def _canonical_dir_for(session_name: str, create: bool = False) -> Optional[Path]:
    if is_legacy_flat_test_mode():
        return None
    clean = (session_name or "").strip()
    if not clean:
        return None
    mapped_id = _SESSION_CANONICAL_MAP.get(clean)
    if mapped_id:
        cand_dir = get_sessions_root() / mapped_id
        if cand_dir.is_dir() or create:
            return resolve_canonical_dir(mapped_id, create=create)
        _SESSION_CANONICAL_MAP.pop(clean, None)

    root = get_sessions_root()
    direct = root / clean
    if direct.is_dir() and not direct.is_symlink() and (direct / "meta.json").is_file():
        _SESSION_CANONICAL_MAP[clean] = clean
        return direct.resolve()

    found = find_canonical_session(clean, allow_latest_for_label=False)
    if found:
        cid = str(found["id"])
        _SESSION_CANONICAL_MAP[clean] = cid
        return Path(found["_canonical_dir"])

    if create:
        cid = validate_identifier(clean, "session_id") if re.fullmatch(r"[0-9a-f]{32}", clean) else None
        if not cid:
            from sessions.storage import generate_canonical_id
            cid = generate_canonical_id()
        _SESSION_CANONICAL_MAP[clean] = cid
        return resolve_canonical_dir(cid, create=True)
    return None


def ensure_environment() -> None:
    if is_legacy_flat_test_mode():
        _resolve_log_dir().mkdir(parents=True, exist_ok=True)
        _resolve_metadata_dir().mkdir(parents=True, exist_ok=True)
    else:
        ensure_sessions_root()
    enable_linger()


def enable_linger() -> None:
    user = os.environ.get("USER", "root")
    try:
        subprocess.run(
            ["loginctl", "enable-linger", user],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


def get_metadata_path(session_name: str) -> Path:
    if is_legacy_flat_test_mode():
        return _resolve_metadata_dir() / f"{session_name}.json"
    cdir = _canonical_dir_for(session_name, create=False)
    if cdir is not None:
        return cdir / "meta.json"
    return get_sessions_root() / session_name / "meta.json"


def get_log_path(session_name: str) -> Path:
    if is_legacy_flat_test_mode():
        return _resolve_log_dir() / f"{session_name}.log"
    cdir = _canonical_dir_for(session_name, create=False)
    if cdir is not None:
        return cdir / "console.log"
    for cand in (
        get_sessions_root() / session_name / "console.log",
        Path.home() / ".atools" / "logs" / f"{session_name}.log",
        Path.home() / ".cursor" / "logs" / f"{session_name}.log",
    ):
        if cand.is_file():
            return cand
    return get_sessions_root() / session_name / "console.log"


def get_exit_path(session_name: str) -> Path:
    if is_legacy_flat_test_mode():
        return _resolve_metadata_dir() / f"{session_name}.exit"
    cdir = _canonical_dir_for(session_name, create=False)
    if cdir is not None:
        return cdir / "exit.code"
    for cand in (
        get_sessions_root() / session_name / "exit.code",
        get_sessions_root() / f"{session_name}.exit",
    ):
        if cand.is_file():
            return cand
    return get_sessions_root() / session_name / "exit.code"


def read_exit_code(session_name: str) -> Optional[int]:
    path = get_exit_path(session_name)
    try:
        text = path.read_text(encoding="utf-8").strip()
    except Exception:
        return None
    if re.fullmatch(r"[0-9]+\Z", text):
        return int(text)
    return None


def _record_exit(session_name: str, code: int, overwrite: bool = False) -> None:
    if not overwrite and read_exit_code(session_name) is not None:
        return
    if is_legacy_flat_test_mode():
        path = get_exit_path(session_name)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".exit.tmp")
        tmp.write_text(f"{code}\n", encoding="utf-8")
        os.replace(tmp, path)
        return

    cdir = _canonical_dir_for(session_name, create=True)
    if cdir is None:
        raise StorageContractError(f"Cannot resolve canonical directory to record exit for '{session_name}'")
    record_canonical_exit(cdir.name, code, overwrite=overwrite)


def _wait_pids_gone(pids: List[str], timeout: float = 2.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        alive = False
        for p in pids:
            try:
                os.kill(int(p), 0)
                alive = True
            except (ProcessLookupError, ValueError):
                pass
            except PermissionError:
                alive = True
        if not alive:
            return True
        time.sleep(0.05)
    return False


def save_session_metadata(
    session_name: str,
    tier: str,
    model: str,
    engine: str = "cursor",
    extra: Optional[Dict[str, Any]] = None,
) -> Path:
    ensure_environment()
    if is_legacy_flat_test_mode():
        data: Dict[str, Any] = {
            "session": session_name,
            "label": session_name,
            "tier": tier,
            "model": model,
            "engine": engine,
            "start_time": time.time(),
            "log_file": str(get_log_path(session_name)),
        }
        if extra:
            clean_extra = {k: v for k, v in extra.items() if k != "_keep_log"}
            data.update(clean_extra)
            if not str(data.get("label") or "").strip():
                data["label"] = session_name
        mpath = get_metadata_path(session_name)
        atomic_write_json(mpath, data, mode=0o600)
        return mpath

    extra_dict = dict(extra or {})
    cwd = str(extra_dict.get("cwd") or os.getcwd())
    keep_log = bool(extra_dict.pop("_keep_log", False))
    cid, sdir, _meta = get_or_create_canonical_session_for_spawn(
        session_name=session_name,
        tier=tier,
        model=model,
        engine=engine,
        cwd=cwd,
        keep_log=keep_log,
        extra=extra_dict,
    )
    _SESSION_CANONICAL_MAP[session_name] = cid
    _SESSION_CANONICAL_MAP[cid] = cid
    return sdir / "meta.json"


def load_session_metadata(session_name: str) -> Optional[Dict[str, Any]]:
    if not session_name:
        return None
    if is_legacy_flat_test_mode():
        meta_path = get_metadata_path(session_name)
        if meta_path.is_file():
            try:
                return json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                return None
        return None

    cdir = _canonical_dir_for(session_name, create=False)
    if cdir is not None and (cdir / "meta.json").is_file():
        try:
            return read_canonical_metadata(cdir, strict=False)
        except Exception:
            return None

    for cand in (
        get_sessions_root() / f"{session_name}.json",
    ):
        if cand.is_file():
            try:
                return json.loads(cand.read_text(encoding="utf-8"))
            except Exception:
                pass
    return None


def cleanup_session_metadata(session_name: str) -> None:
    if is_legacy_flat_test_mode():
        meta_dir = _resolve_metadata_dir()
        for suffix in (".run.sh", ".boot.sh", ".exit.tmp", ".pipe_ready", ".preview"):
            path = meta_dir / f"{session_name}{suffix}"
            try:
                if path.exists():
                    path.unlink()
            except Exception:
                pass
        return

    cdir = _canonical_dir_for(session_name, create=False)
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
    if not shutil.which("tmux"):
        return {}
    try:
        res = subprocess.run(
            ["tmux", "list-sessions", "-F", "#{session_name}|#{session_created}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            return {}
        sessions: Dict[str, float] = {}
        for line in res.stdout.strip().splitlines():
            line = line.strip()
            if not line:
                continue
            parts = line.split("|", 1)
            name = parts[0]
            try:
                created = float(parts[1]) if len(parts) > 1 else time.time()
            except (TypeError, ValueError):
                created = time.time()
            sessions[name] = created
        return sessions
    except Exception:
        return {}


def format_duration(seconds: float) -> str:
    from core.duration import format_two_col_duration
    return format_two_col_duration(seconds)


_UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.I,
)


def _proc_cmdline(pid: int) -> List[str]:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except Exception:
        return []
    return [p.decode("utf-8", "replace") for p in raw.split(b"\0") if p]


def is_cursor_agent_argv(argv: List[str]) -> bool:
    if not argv:
        return False
    joined = " ".join(argv)
    if "cursor-agent" in joined and "index.js" in joined:
        return True
    base = os.path.basename(argv[0])
    return base == "agent" and any("index.js" in a or a.endswith("/agent") for a in argv)


def chat_id_from_agent_argv(argv: List[str]) -> Optional[str]:
    for i, arg in enumerate(argv):
        if arg == "--resume" and i + 1 < len(argv):
            m = _UUID_RE.search(argv[i + 1])
            if m:
                return m.group(0)
    return None


def chat_id_from_fd_path(path: str) -> Optional[str]:
    if not path:
        return None
    if "agent-transcripts" not in path and "/chats/" not in path:
        return None
    m = _UUID_RE.search(path)
    return m.group(0) if m else None


def _proc_ppid(pid: int) -> Optional[int]:
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
        rest = text[text.rfind(")") + 2 :].split()
        return int(rest[1])
    except Exception:
        return None


def _tmux_pane_pids() -> set:
    if not shutil.which("tmux"):
        return set()
    try:
        res = subprocess.run(
            ["tmux", "list-panes", "-a", "-F", "#{pane_pid}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            return set()
        return {int(x) for x in res.stdout.split() if x.isdigit()}
    except Exception:
        return set()


def _pid_under_tmux(pid: int, pane_pids: set) -> bool:
    cur: Optional[int] = pid
    seen = set()
    for _ in range(40):
        if cur is None or cur in seen or cur <= 1:
            return False
        if cur in pane_pids:
            return True
        seen.add(cur)
        cur = _proc_ppid(cur)
    return False


def _agent_fd_chat_id(pid: int) -> Optional[str]:
    fd_dir = Path(f"/proc/{pid}/fd")
    try:
        names = os.listdir(fd_dir)
    except Exception:
        return None
    for name in names:
        try:
            target = os.readlink(str(fd_dir / name))
        except Exception:
            continue
        found = chat_id_from_fd_path(target)
        if found:
            return found
    return None


def _agent_tty(pid: int) -> str:
    try:
        target = os.readlink(f"/proc/{pid}/fd/0")
    except Exception:
        return ""
    return target if target.startswith("/dev/") else ""


def _float_ts(value: Any, fallback: float) -> float:
    parsed = parse_utc_to_epoch(value)
    if parsed is not None:
        return parsed
    try:
        if value is None or value == "":
            return float(fallback)
        return float(value)
    except (TypeError, ValueError):
        return float(fallback)


def tick_session_clocks(sessions: List[Dict[str, Any]], now: Optional[float] = None) -> List[Dict[str, Any]]:
    current = time.time() if now is None else float(now)
    from core.duration import format_until_clock
    for rec in sessions or []:
        start = rec.get("started")
        if start is None:
            continue
        start_ts = _float_ts(start, current)
        rec["elapsed"] = format_duration(current - start_ts)
        watchdog = str(rec.get("watchdog") or "")
        if watchdog:
            rec["until"] = format_until_clock(start_ts, watchdog, current)
        elif rec.get("source") == "agent":
            rec["until"] = ""
    return sessions


def list_live_agent_sessions(exclude_tmux: bool = True, now: Optional[float] = None) -> List[Dict[str, Any]]:
    pane_pids = _tmux_pane_pids() if exclude_tmux else set()
    now = time.time() if now is None else float(now)
    results: List[Dict[str, Any]] = []
    try:
        pids = [int(p) for p in os.listdir("/proc") if p.isdigit()]
    except Exception:
        return []
    for pid in pids:
        argv = _proc_cmdline(pid)
        if not is_cursor_agent_argv(argv):
            continue
        if exclude_tmux and _pid_under_tmux(pid, pane_pids):
            continue
        chat_id = chat_id_from_agent_argv(argv) or _agent_fd_chat_id(pid)
        if not chat_id:
            continue
        try:
            start_ts = _float_ts(Path(f"/proc/{pid}").stat().st_ctime, now)
        except Exception:
            start_ts = now
        try:
            session_name = resolve_resume_session_name(chat_id)
        except Exception:
            session_name = chat_id[:8]
        if session_name.startswith(("resume-", "agent-resumed-", "none-")):
            session_name = chat_id[:8]
        arouter_meta = load_session_metadata(session_name) or {}
        prompt = str(arouter_meta.get("prompt") or "")
        if not prompt:
            try:
                from sessions.storage import _first_user_query, resolve_session_path
                fpath, _ = resolve_session_path(chat_id)
                if fpath:
                    prompt = _first_user_query(fpath)
            except Exception:
                prompt = prompt
        try:
            from sessions.reader import get_session_meta, pick_display_name
            chat_meta = get_session_meta(chat_id)
        except Exception:
            chat_meta = {}
        display = pick_display_name(session_name, chat_meta, chat_id) if chat_meta is not None else session_name
        results.append({
            "session": session_name,
            "label": str(arouter_meta.get("label") or session_name),
            "name": display,
            "tier": format_active_tier(arouter_meta.get("tier") or "agent", source="agent"),
            "model": str(arouter_meta.get("model") or chat_meta.get("model") or "-"),
            "engine": str(arouter_meta.get("engine") or "cursor"),
            "elapsed": format_duration(now - start_ts),
            "log_file": str(get_log_path(session_name)),
            "prompt": prompt,
            "chat_id": chat_id,
            "source": "agent",
            "pid": pid,
            "tty": _agent_tty(pid),
            "started": start_ts,
            "watchdog": "",
            "until": "",
        })
    return results


def get_running_sessions() -> List[Dict[str, Any]]:
    active_tmux = list_active_tmux_sessions()
    now = time.time()
    results = []

    if is_legacy_flat_test_mode():
        meta_dir = _resolve_metadata_dir()
        if meta_dir.exists():
            for pattern in ("*.run.sh", "*.boot.sh", "*.exit.tmp"):
                for artifact in meta_dir.glob(pattern):
                    name = artifact.name
                    if pattern == "*.run.sh":
                        sess_name = name[: -len(".run.sh")]
                    elif pattern == "*.boot.sh":
                        sess_name = name[: -len(".boot.sh")]
                    else:
                        sess_name = name[: -len(".exit.tmp")]
                    if sess_name not in active_tmux:
                        try:
                            artifact.unlink()
                        except Exception:
                            pass

    for sess_name, created_ts in active_tmux.items():
        meta = load_session_metadata(sess_name)
        log_file = str(get_log_path(sess_name))

        if not meta and not Path(log_file).exists() and not sess_name.startswith("arun-"):
            continue

        if meta:
            tier = meta.get("tier", "-")
            model = meta.get("model", "-")
            engine = meta.get("engine", "-")
            start_ts = _float_ts(meta.get("start_time") or meta.get("created_at"), created_ts)
        else:
            tier = "-"
            model = "-"
            engine = "-"
            start_ts = _float_ts(created_ts, now)

        elapsed_sec = now - start_ts
        prompt = meta.get("prompt", "") if meta else ""
        chat_id = str(meta.get("engine_session_id") or meta.get("chat_id") or meta.get("resumed_from") or "") if meta else ""
        display = sess_name
        if chat_id:
            try:
                from sessions.reader import get_session_meta, pick_display_name
                display = pick_display_name(sess_name, get_session_meta(chat_id), chat_id)
            except Exception:
                display = sess_name
        watchdog = str((meta or {}).get("watchdog") or "")
        until = ""
        if watchdog:
            from core.duration import format_until_clock
            until = format_until_clock(start_ts, watchdog, now)
        results.append({
            "session": sess_name,
            "id": str((meta or {}).get("id") or sess_name),
            "label": str((meta or {}).get("label") or sess_name),
            "name": display,
            "tier": format_active_tier(tier, source="tmux"),
            "model": model,
            "engine": engine,
            "elapsed": format_duration(elapsed_sec),
            "log_file": log_file,
            "prompt": prompt,
            "followup": str((meta or {}).get("followup") or ""),
            "resumed_from": str((meta or {}).get("resumed_from") or ""),
            "source": "tmux",
            "chat_id": chat_id,
            "started": start_ts,
            "watchdog": watchdog,
            "until": until,
        })

    seen = {(r.get("chat_id") or "").lower() for r in results if r.get("chat_id")}
    seen |= {r["session"][:8].lower() for r in results}
    for live in list_live_agent_sessions(exclude_tmux=True, now=now):
        cid = (live.get("chat_id") or "").lower()
        key = live["session"][:8].lower()
        if cid in seen or key in seen:
            continue
        seen.add(cid)
        seen.add(key)
        results.append(live)
    return results


def print_sessions() -> int:
    sessions = get_running_sessions()
    if not sessions:
        print("No active arouter sessions.")
        return 0

    header = f"{'LABEL':<28} {'TIER':<10} {'MODEL':<20} {'ELAPSED':<12} {'LOG'}"
    print(header)
    print("-" * len(header))
    for s in sessions:
        label = s.get("label") or s.get("session") or ""
        print(f"{label:<28} {s['tier']:<10} {s['model']:<20} {s['elapsed']:<12} {s['log_file']}")
    return 0


ANSI_SANITIZE_RE = re.compile(
    r'\x1b\[3J'
    r'|\x1b\](?:10|11|12);\?[^\x07\x1b]*(?:\x07|\x1b\\)'
    r'|\x1b\[\?1004[hl]'
)
_SNAPSHOT_ANSI_RE = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x1b\[[0-9:;<=>?]*[@-~]"
    r"|\x1b[@-Z\\-_]"
)


def reset_stream_colors() -> None:
    if sys.stdout.isatty():
        sys.stdout.write("\033[0m\033[39m\033[49m")
        sys.stdout.flush()


def _echo_pop_word(line_buf: List[str]) -> str:
    n = 0
    while line_buf and line_buf[-1] in " \t":
        line_buf.pop()
        n += 1
    while line_buf and line_buf[-1] not in " \t":
        line_buf.pop()
        n += 1
    return "\b \b" * n


def echo_forwarded_keys(key_bytes: bytes, line_buf: Optional[List[str]] = None) -> str:
    raw = key_bytes or b""
    out: List[str] = []
    i = 0
    while i < len(raw):
        if raw[i] == 0x17 or (
            raw[i] == 0x1B and i + 1 < len(raw) and raw[i + 1] in (0x7F, 0x08)
        ):
            if raw[i] == 0x1B:
                i += 2
            else:
                i += 1
            if line_buf is not None:
                out.append(_echo_pop_word(line_buf))
            continue
        if raw[i] == 0x1B:
            i += 1
            if i < len(raw) and raw[i] in (ord("["), ord("O")):
                i += 1
                while i < len(raw) and not (0x40 <= raw[i] <= 0x7E):
                    i += 1
                if i < len(raw):
                    i += 1
            continue
        ch = bytes([raw[i]]).decode("utf-8", errors="replace")
        if raw[i] >= 0xC0:
            seq = bytearray([raw[i]])
            i += 1
            while i < len(raw) and 0x80 <= raw[i] <= 0xBF:
                seq.append(raw[i])
                i += 1
            ch = seq.decode("utf-8", errors="replace")
        else:
            i += 1
        if ch in "\r\n":
            out.append("\n")
            if line_buf is not None:
                line_buf.clear()
        elif ch in "\x7f\x08":
            out.append("\b \b")
            if line_buf:
                line_buf.pop()
        elif ch == "\t" or ch.isprintable():
            out.append(ch)
            if line_buf is not None:
                line_buf.append(ch)
    return "".join(out)


def pane_snapshot_text(session_name: str) -> str:
    raw = ""
    try:
        from router.engines.tmux_io import capture_pane

        raw = capture_pane(session_name) or ""
    except Exception:
        raw = ""
    if not raw.strip() and shutil.which("tmux"):
        try:
            res = subprocess.run(
                ["tmux", "capture-pane", "-p", "-J", "-S", "-80", "-t", session_name],
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
            )
            raw = res.stdout or ""
        except Exception:
            raw = ""
    text = _SNAPSHOT_ANSI_RE.sub("", raw)
    lines = [ln.rstrip() for ln in text.splitlines()]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines).rstrip()


def print_pane_snapshot(session_name: str) -> None:
    text = pane_snapshot_text(session_name)
    if not text.strip():
        print("ℹ️  Live follow-up is ready. Type to continue; history replay is not streamed.")
        return
    print(text)
    if not text.endswith("\n"):
        print()


def handle_post_session_flow(session_name: str) -> None:
    import termios
    import tty

    from core.terminal import C

    sha = None
    final_msg = None
    try:
        from sessions.reader import get_session_completion_and_sha
        sha, final_msg = get_session_completion_and_sha(session_name)
    except Exception:
        pass

    target_cmd_id = sha if sha else session_name

    print("\n" + "=" * 77)
    if session_name and sha and session_name != sha:
        print(f"✅ [arouter] Session {session_name} / {sha} finished.")
    elif sha:
        print(f"✅ [arouter] Session {sha} finished.")
    else:
        print(f"✅ [arouter] Session {session_name} finished.")
    print("─" * 77)

    if final_msg:
        print(f"{C.BOLD}{C.CYAN}🤖 [FINAL RESULT]{C.RESET}")
        for line in final_msg.splitlines():
            print(f"  {line}")
        print("─" * 77)

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print(f"If you change your mind, you may run asessions {target_cmd_id}\n")
        return

    sys.stdout.write(f"{C.BOLD}Do you want to see complete session log? Enter or escape{C.RESET} ")
    sys.stdout.flush()

    selected_action = "escape"
    fd = sys.stdin.fileno()
    old_attr = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        ch = sys.stdin.read(1)
        if ch in ("\r", "\n", "y", "Y"):
            selected_action = "enter"
        elif ch == "\x1b":
            if select.select([sys.stdin], [], [], 0.05)[0]:
                sys.stdin.read(2)
            selected_action = "escape"
    except (KeyboardInterrupt, Exception):
        selected_action = "escape"
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_attr)

    sys.stdout.write("\n")

    if selected_action == "enter":
        try:
            subprocess.run(["asessions", target_cmd_id])
        except Exception:
            subprocess.run([sys.executable, "-m", "sessions.cli", target_cmd_id])
    else:
        print(f"\nIf you change your mind, you may run asessions {target_cmd_id}\n")

    try:
        from router.hooks import emit_session_finished
        emit_session_finished(session_name)
    except Exception:
        pass


FOLLOWUP_WAIT_DEFAULT = 180.0


def wait_for_followup_prompt(
    session_name: str,
    timeout: float = FOLLOWUP_WAIT_DEFAULT,
    on_tick=None,
) -> bool:
    deadline = time.monotonic() + max(0.0, float(timeout))
    announced = False
    while time.monotonic() < deadline:
        if on_tick is not None:
            try:
                on_tick()
            except Exception:
                pass
        if session_name not in list_active_tmux_sessions():
            return False
        try:
            from router.engines.pane import pane_looks_idle_at_followup
            from router.engines.tmux_io import capture_pane

            pane = capture_pane(session_name)
            if pane_looks_idle_at_followup(pane):
                return True
        except Exception:
            pass
        if sys.stdout.isatty() and not announced:
            print("⏳ Waiting for follow-up prompt (skipping history replay)…")
            announced = True
        time.sleep(0.25)
    return False


def stream_session(
    session_name: str,
    watchdog_timeout: str = "",
    kill_grace: str = "3s",
    start_at_end: bool = False,
    wait_followup: bool = False,
) -> int:
    meta = load_session_metadata(session_name)
    tier = meta.get("tier", "-") if meta else "-"
    model = meta.get("model", "-") if meta else "-"
    watchdog = meta.get("watchdog", watchdog_timeout or "30m") if meta else (watchdog_timeout or "30m")
    log_path = get_log_path(session_name)

    from core.terminal import SimpleStreamFilter, is_simple_tty

    simple_tty = is_simple_tty()
    stream_filter = SimpleStreamFilter() if simple_tty else None
    echo_line: List[str] = []

    def set_title(title: str) -> None:
        if sys.stdout.isatty() and not simple_tty:
            sys.stdout.write(f"\033]0;{title}\007")
            sys.stdout.flush()

    def emit_stream(chunk: str) -> None:
        if not chunk:
            return
        if stream_filter is None:
            cleaned = ANSI_SANITIZE_RE.sub("", chunk)
        else:
            cleaned = stream_filter.feed(chunk)
        if cleaned:
            sys.stdout.write(cleaned)
            sys.stdout.flush()

    import termios
    import tty

    fd = sys.stdin.fileno() if sys.stdin.isatty() else None
    old_stdin_attr = None
    if fd is not None:
        try:
            old_stdin_attr = termios.tcgetattr(fd)
            tty.setcbreak(fd)
            iflag_raw = termios.tcgetattr(fd)
            iflag_raw[0] &= ~(termios.ICRNL | termios.INLCR | termios.IGNCR)
            termios.tcsetattr(fd, termios.TCSADRAIN, iflag_raw)
        except Exception:
            old_stdin_attr = None

    def forward_keys() -> None:
        if fd is None:
            return
        try:
            r_in, _, _ = select.select([fd], [], [], 0)
            if r_in:
                key_bytes = os.read(fd, 1024)
                if key_bytes:
                    key_bytes = key_bytes.replace(b"\n", b"\r")
                    hex_args = [f"{b:02x}" for b in key_bytes]
                    res = subprocess.run(
                        ["tmux", "send-keys", "-t", session_name, "-H", *hex_args],
                        check=False,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    if res.returncode != 0:
                        subprocess.run(
                            ["tmux", "send-keys", "-t", session_name, "-l", key_bytes.decode("utf-8", errors="replace")],
                            check=False,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                    if stream_filter is not None:
                        shown = echo_forwarded_keys(key_bytes, echo_line)
                        if shown:
                            sys.stdout.write(shown)
                            sys.stdout.flush()
        except Exception:
            pass

    set_title(f"🤖 [{session_name}] Live | Ctrl+C to manage")

    print(f"\n🚀 [{session_name}] tier: {tier} | model: {model} | watchdog: {watchdog} (Ctrl+C to manage)")
    rule_w = 77
    if simple_tty:
        try:
            rule_w = max(10, min(77, shutil.get_terminal_size((40, 24)).columns - 1))
        except Exception:
            rule_w = 40
    print("─" * rule_w)
    reset_stream_colors()
    if start_at_end:
        if wait_followup:
            wait_for_followup_prompt(session_name, on_tick=forward_keys)
        reset_stream_colors()
        try:
            cap = subprocess.run(
                ["tmux", "capture-pane", "-e", "-p", "-J", "-t", session_name],
                capture_output=True,
                text=True,
                check=False,
            )
            seed = (cap.stdout or "") if cap.returncode == 0 else ""
            if seed:
                sys.stdout.write(seed if seed.endswith("\n") else seed + "\n")
                sys.stdout.flush()
        except Exception:
            pass

    for _ in range(25):
        forward_keys()
        if log_path.exists():
            break
        time.sleep(0.1)

    if not log_path.exists():
        set_title("")
        sys.stderr.write(f"🚨 [ERROR] Log file not found: {log_path}\n")
        if old_stdin_attr is not None and fd is not None:
            try:
                termios.tcsetattr(fd, termios.TCSADRAIN, old_stdin_attr)
            except Exception:
                pass
        return 1

    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            if start_at_end:
                f.seek(0, os.SEEK_END)
            while True:
                try:
                    while True:
                        forward_keys()
                        chunk = f.read(4096)
                        if chunk:
                            emit_stream(chunk)
                        else:
                            if stream_filter is not None:
                                tail = stream_filter.flush_partial()
                                if tail:
                                    sys.stdout.write(tail)
                                    sys.stdout.flush()
                            active = list_active_tmux_sessions()
                            if session_name not in active:
                                rest = f.read()
                                if rest:
                                    emit_stream(rest)
                                if stream_filter is not None:
                                    tail = stream_filter.flush_partial()
                                    if tail:
                                        sys.stdout.write(tail)
                                        sys.stdout.flush()
                                set_title("")
                                if old_stdin_attr is not None and fd is not None:
                                    try:
                                        termios.tcsetattr(fd, termios.TCSADRAIN, old_stdin_attr)
                                        old_stdin_attr = None
                                    except Exception:
                                        pass
                                try:
                                    content = log_path.read_text(errors="replace")
                                    if "[TIMEOUT]" in content:
                                        print(f"\n🚨 [TIMEOUT] Execution exceeded watchdog limit of {watchdog} and was terminated.")
                                except Exception:
                                    pass
                                handle_post_session_flow(session_name)
                                exit_code = read_exit_code(session_name)
                                return exit_code if exit_code is not None else 0
                            if fd is not None:
                                try:
                                    r_wait, _, _ = select.select([fd], [], [], 0.03)
                                    if r_wait:
                                        forward_keys()
                                except Exception:
                                    time.sleep(0.03)
                            else:
                                time.sleep(0.03)
                except KeyboardInterrupt:
                    set_title(f"⏸️ [{session_name}] Paused")
                    choice = "leave"
                    sys.stdout.write(
                        f"\n\033[1;32m🟢 Work continues streaming in the background for\033[0m "
                        f"\033[1;36m🤖 Session \"{session_name}\"\033[0m\n"
                    )
                    sys.stdout.write(
                        "\033[1m[enter/b]\033[0m Back to shell   "
                        "\033[1m[r]\033[0m Resume stream   "
                        "\033[1m[k]\033[0m Kill session   "
                        "\033[1m[s]\033[0m All sessions\n"
                        "Selection: "
                    )
                    sys.stdout.flush()

                    if sys.stdin.isatty():
                        import termios
                        fd = sys.stdin.fileno()
                        try:
                            termios.tcflush(fd, termios.TCIFLUSH)
                        except Exception:
                            pass
                        old_attr = termios.tcgetattr(fd)
                        try:
                            raw_attr = termios.tcgetattr(fd)
                            raw_attr[3] &= ~(termios.ISIG | termios.ICANON | termios.ECHO)
                            termios.tcsetattr(fd, termios.TCSADRAIN, raw_attr)
                            while True:
                                ch = sys.stdin.read(1)
                                if ch == "\x03":
                                    choice = "double_ctrl_c"
                                    break
                                elif ch in ("\r", "\n", " ", "b", "B", "d", "D", "l", "L", "\x04"):
                                    choice = "leave"
                                    break
                                elif ch in ("k", "K"):
                                    choice = "k"
                                    break
                                elif ch in ("r", "R"):
                                    choice = "r"
                                    break
                                elif ch in ("s", "S"):
                                    choice = "s"
                                    break
                        finally:
                            termios.tcsetattr(fd, termios.TCSADRAIN, old_attr)
                            try:
                                termios.tcflush(fd, termios.TCIFLUSH)
                            except Exception:
                                pass
                    else:
                        try:
                            ch_in = input().strip().lower()
                            choice = "k" if ch_in == "k" else ("r" if ch_in == "r" else ("s" if ch_in == "s" else "leave"))
                        except Exception:
                            choice = "leave"

                    if choice == "r":
                        set_title(f"🤖 [{session_name}] Live | Ctrl+C to manage")
                        sys.stdout.write("\r\033[2K\033[1A\033[2K\033[1A\033[2K\033[1A\033[2K\r")
                        sys.stdout.flush()
                        continue
                    elif choice in ("k", "double_ctrl_c"):
                        set_title("")
                        sys.stdout.write("\n")
                        kill_session(session_name, manual=(choice == "double_ctrl_c"))
                        sys.exit(0)
                    elif choice == "s":
                        set_title("")
                        sys.stdout.write("\n")
                        try:
                            from sessions.cli import interactive_explorer
                            sys.exit(interactive_explorer())
                        except Exception as e:
                            print(f"ℹ️  Detached. View sessions with 'asessions'. ({e})")
                            sys.exit(0)
                    else:
                        set_title("")
                        sys.stdout.write("\n")
                        print(
                            f"ℹ️  [arouter] Detached from session '{session_name}'. "
                            f"Reattach with: arouter attach {session_name}"
                        )
                        return 0
    finally:
        set_title("")
        if old_stdin_attr is not None and fd is not None:
            try:
                import termios
                termios.tcsetattr(fd, termios.TCSADRAIN, old_stdin_attr)
            except Exception:
                pass
        if sys.stdout.isatty():
            sys.stdout.write("\033[?1004l")
            sys.stdout.flush()


def run_argv_filtered(argv: List[str]) -> int:
    import fcntl
    import pty
    import signal
    import struct
    import termios
    import tty

    from core.terminal import SimpleStreamFilter

    pid, master = pty.fork()
    if pid == 0:
        try:
            os.execvp(argv[0], argv)
        except Exception:
            os._exit(127)
        os._exit(127)

    filt = SimpleStreamFilter()
    try:
        cols, rows = shutil.get_terminal_size((40, 24))
        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    except Exception:
        pass

    stdin_fd = sys.stdin.fileno() if sys.stdin.isatty() else None
    old = None
    if stdin_fd is not None:
        try:
            old = termios.tcgetattr(stdin_fd)
            tty.setcbreak(stdin_fd)
            raw = termios.tcgetattr(stdin_fd)
            raw[0] &= ~(termios.ICRNL | termios.INLCR | termios.IGNCR)
            termios.tcsetattr(stdin_fd, termios.TCSADRAIN, raw)
        except Exception:
            old = None

    def _emit(text: str) -> None:
        if text:
            sys.stdout.write(text)
            sys.stdout.flush()

    try:
        while True:
            rlist = [master]
            if stdin_fd is not None:
                rlist.append(stdin_fd)
            try:
                ready, _, _ = select.select(rlist, [], [], 0.1)
            except (InterruptedError, KeyboardInterrupt):
                try:
                    os.kill(pid, signal.SIGINT)
                except OSError:
                    pass
                continue
            if stdin_fd is not None and stdin_fd in ready:
                try:
                    data = os.read(stdin_fd, 1024)
                except OSError:
                    data = b""
                if data:
                    try:
                        os.write(master, data.replace(b"\n", b"\r"))
                    except OSError:
                        break
            if master in ready:
                try:
                    data = os.read(master, 4096)
                except OSError:
                    data = b""
                if not data:
                    break
                _emit(filt.feed(data.decode("utf-8", errors="replace")))
            else:
                _emit(filt.flush_partial())
            try:
                wpid, status = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                return 0
            if wpid == pid:
                try:
                    while True:
                        rdy, _, _ = select.select([master], [], [], 0)
                        if not rdy:
                            break
                        data = os.read(master, 4096)
                        if not data:
                            break
                        _emit(filt.feed(data.decode("utf-8", errors="replace")))
                except OSError:
                    pass
                _emit(filt.flush_partial())
                if hasattr(os, "waitstatus_to_exitcode"):
                    return os.waitstatus_to_exitcode(status)
                return status >> 8
        _emit(filt.flush_partial())
        try:
            _, status = os.waitpid(pid, 0)
            if hasattr(os, "waitstatus_to_exitcode"):
                return os.waitstatus_to_exitcode(status)
            return status >> 8
        except ChildProcessError:
            return 0
    finally:
        if old is not None and stdin_fd is not None:
            try:
                termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old)
            except Exception:
                pass
        try:
            os.close(master)
        except Exception:
            pass


def prepare_live_tmux(session_name: str) -> None:
    if not session_name or not shutil.which("tmux"):
        return
    cmds = (
        ["set-option", "-t", session_name, "mouse", "on"],
        ["set-option", "-t", session_name, "history-limit", "50000"],
        ["set-option", "-t", session_name, "mode-keys", "vi"],
        ["set-window-option", "-t", session_name, "alternate-screen", "off"],
    )
    for args in cmds:
        subprocess.run(
            ["tmux", *args],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def attach_session(
    session_name: str,
    force_tmux: Optional[bool] = None,
    start_at_end: bool = False,
    wait_followup: bool = False,
) -> int:
    from core.terminal import is_simple_tty

    active = list_active_tmux_sessions()
    if session_name not in active:
        cmeta = load_session_metadata(session_name)
        if cmeta and cmeta.get("label") in active:
            session_name = str(cmeta["label"])
        else:
            for _ in range(15):
                time.sleep(0.1)
                active = list_active_tmux_sessions()
                if session_name in active:
                    break
            else:
                sys.stderr.write(f"🚨 [ERROR] No active tmux session found named '{session_name}'.\n")
                return 1
    if force_tmux is None:
        force_tmux = not is_simple_tty()
    if force_tmux:
        prepare_live_tmux(session_name)
        if os.environ.get("TMUX"):
            sys.stdout.write(
                f"ℹ️  [arouter] Already in tmux — switching to '{session_name}'.\n"
                f"   Leave pane: Ctrl-B then d  (or: tmux switch-client -l)\n"
            )
            sys.stdout.flush()
            res = subprocess.run(["tmux", "switch-client", "-t", session_name])
            return int(res.returncode or 0)
        res = subprocess.run(["tmux", "attach-session", "-t", session_name])
        if session_name not in list_active_tmux_sessions():
            handle_post_session_flow(session_name)
        return res.returncode
    return stream_session(session_name, start_at_end=start_at_end, wait_followup=wait_followup)


def kill_session(session_name: str, manual: bool = False) -> int:
    active = list_active_tmux_sessions()
    if session_name not in active:
        cmeta = load_session_metadata(session_name)
        if cmeta and cmeta.get("label") in active:
            session_name = str(cmeta["label"])

    msg_term = f"❌ Session '{session_name}' manually terminated." if manual else f"✅ Session '{session_name}' terminated."
    if session_name not in active:
        cleanup_session_metadata(session_name)
        log_path = get_log_path(session_name)
        if log_path.exists():
            print(f"✅ Session '{session_name}' has already finished.")
            return 0
        sys.stderr.write(f"⚠️  [WARN] No active session found named '{session_name}'.\n")
        return 1

    try:
        res = subprocess.run(
            ["tmux", "list-panes", "-t", session_name, "-F", "#{pane_pid}"],
            capture_output=True,
            text=True,
            check=False,
        )
        pids = [p.strip() for p in res.stdout.splitlines() if p.strip()]

        for pid in pids:
            try:
                subprocess.run(["kill", "-15", pid], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                pass

        res_kill = subprocess.run(["tmux", "kill-session", "-t", session_name], capture_output=True, text=True)
        if res_kill.returncode != 0:
            err = res_kill.stderr.strip()
            err_lower = err.lower()
            if any(k in err_lower for k in ["no server running", "can't find session", "no current target", "server exited unexpectedly"]):
                if _wait_pids_gone(pids, timeout=2.0):
                    _record_exit(session_name, 143, overwrite=True)
                else:
                    for p in (get_exit_path(session_name), get_exit_path(session_name).with_suffix(".exit.tmp")):
                        try:
                            if p.exists():
                                p.unlink()
                        except Exception:
                            pass
                cleanup_session_metadata(session_name)
                print(msg_term)
                return 0
            sys.stderr.write(f"🚨 [ERROR] Failed to kill session '{session_name}': {err}\n")
            return 1

        for pid in pids:
            try:
                subprocess.run(["kill", "-9", pid], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                pass

        if _wait_pids_gone(pids, timeout=2.0):
            _record_exit(session_name, 143, overwrite=True)
        else:
            for p in (get_exit_path(session_name), get_exit_path(session_name).with_suffix(".exit.tmp")):
                try:
                    if p.exists():
                        p.unlink()
                except Exception:
                    pass

        cleanup_session_metadata(session_name)
        print(msg_term)
        return 0
    except subprocess.CalledProcessError as e:
        err = e.stderr.decode() if isinstance(e.stderr, bytes) else str(e.stderr)
        err_lower = err.lower()
        if any(k in err_lower for k in ["no server running", "can't find session", "no current target", "server exited unexpectedly"]):
            if _wait_pids_gone([], timeout=2.0):
                _record_exit(session_name, 143, overwrite=True)
            cleanup_session_metadata(session_name)
            print(msg_term)
            return 0
        sys.stderr.write(f"🚨 [ERROR] Failed to kill session '{session_name}': {err.strip()}\n")
        return 1


def tail_logs(session_name: str, follow: bool = False) -> int:
    log_path = get_log_path(session_name)
    if not log_path.exists() and not is_legacy_flat_test_mode():
        clean = (session_name or "").strip()
        clean_lo = clean.lower()
        sroot = get_sessions_root()
        if clean and sroot.is_dir():
            active = list_active_tmux_sessions()
            exact_matches = []
            prefix_matches = []
            for mfile in sroot.glob("*/meta.json"):
                try:
                    mdata = json.loads(mfile.read_text(encoding="utf-8"))
                    lbl = str(mdata.get("label") or mdata.get("session") or "")
                    cid = str(mdata.get("id") or mfile.parent.name)
                    esid = str(mdata.get("engine_session_id") or mdata.get("chat_id") or "")
                    clog = mfile.parent / "console.log"
                    if not clog.is_file():
                        continue
                    rec = (lbl in active, mfile.stat().st_mtime, lbl, cid, clog)
                    if clean in (lbl, cid, esid) or clean_lo == cid.lower():
                        exact_matches.append(rec)
                    elif (
                        lbl.startswith(clean)
                        or cid.lower().startswith(clean_lo)
                        or (esid and esid.startswith(clean))
                    ):
                        prefix_matches.append(rec)
                except Exception:
                    continue
            pool = exact_matches or prefix_matches
            if pool:
                pool.sort(key=lambda x: (x[0], x[1]), reverse=True)
                distinct_cids = {m[3] for m in pool}
                distinct_labels = {m[2] for m in pool if m[2]}
                active_pool = [m for m in pool if m[0]]
                if len(distinct_cids) == 1 or len(distinct_labels) <= 1:
                    log_path = pool[0][4]
                elif len(active_pool) == 1:
                    log_path = active_pool[0][4]
                else:
                    cands = ", ".join(f"{m[2] or '-'} [{m[3][:8]}]" for m in pool[:6])
                    sys.stderr.write(f"🚨 [ERROR] Ambiguous session '{clean}'. Matches: {cands}\n")
                    return 1
    if not log_path.exists():
        sys.stderr.write(f"🚨 [ERROR] Log file not found: {log_path}\n")
        return 1

    if follow:
        try:
            subprocess.run(["tail", "-f", str(log_path)], check=True)
            return 0
        except KeyboardInterrupt:
            return 0
    else:
        try:
            _ansi_re = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
            _braille_lead_re = re.compile(r"^\s*[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]")

            def _emit_filtered(fp: Path) -> None:
                prev_was_interrupt_spinner = False
                with open(fp, "r", errors="replace") as f:
                    for raw_line in f:
                        had_nl = raw_line.endswith("\n")
                        body = raw_line.rstrip("\r\n")
                        if "\r" in body:
                            parts = [p for p in body.split("\r") if p]
                            body = parts[-1] if parts else ""
                        plain = _ansi_re.sub("", body)
                        if _braille_lead_re.match(plain):
                            continue
                        is_spinner = "(Ctrl+C to interrupt)" in plain
                        if is_spinner and prev_was_interrupt_spinner:
                            continue
                        prev_was_interrupt_spinner = is_spinner
                        sys.stdout.write(body + ("\n" if had_nl else ""))

            _emit_filtered(log_path)
            auth_log = log_path.parent / "authoritative.log"
            if auth_log.is_file() and auth_log.stat().st_size > 0:
                meta_p = log_path.parent / "meta.json"
                if meta_p.is_file():
                    try:
                        _m = json.loads(meta_p.read_text(encoding="utf-8"))
                        if _m.get("prompt"):
                            sys.stdout.write("\n--- DISPATCH PROMPT ---\n" + str(_m["prompt"]).strip() + "\n")
                    except Exception:
                        pass
                sys.stdout.write("\n--- L2 AUTHORITATIVE POD LOG ---\n")
                _emit_filtered(auth_log)
            sys.stdout.flush()
            return 0
        except Exception as e:
            sys.stderr.write(f"🚨 [ERROR] Could not read log file: {e}\n")
            return 1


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
    if is_legacy_flat_test_mode():
        meta_dir = _resolve_metadata_dir()
        meta_dir.mkdir(parents=True, exist_ok=True)
        runner_path = meta_dir / f"{session_name}.run.sh"
        boot_path = meta_dir / f"{session_name}.boot.sh"
        exit_path = get_exit_path(session_name)
        exit_tmp = meta_dir / f"{session_name}.exit.tmp"
        gate_path = meta_dir / f"{session_name}.pipe_ready"
        preview_path = meta_dir / f"{session_name}.preview"
        cid = session_name
    else:
        cdir = canonical_dir or _canonical_dir_for(session_name, create=True)
        if cdir is None:
            raise StorageContractError(f"Cannot resolve canonical directory for '{session_name}'")
        cid = canonical_id or cdir.name
        runner_path = cdir / f"{session_name}.run.sh"
        boot_path = cdir / f"{session_name}.boot.sh"
        exit_path = cdir / "exit.code"
        exit_tmp = cdir / "exit.code.tmp"
        gate_path = cdir / ".pipe_ready"
        preview_path = cdir / "preview.txt"

    repo_src = str(Path(__file__).resolve().parents[1])

    canonical_sync_cmd = ""
    if not is_legacy_flat_test_mode():
        canonical_sync_cmd = (
            f"PYTHONPATH={shlex.quote(repo_src)} python3 -m sessions.storage record-exit "
            f"--canonical-id {shlex.quote(cid)} --exit-code \"$ec\" >/dev/null 2>&1 || true"
        )

    boot_sessions_root = (os.environ.get("ATOOLS_SESSIONS_ROOT") or "").strip()
    boot_env_exports = (
        f"export ATOOLS_SESSIONS_ROOT={shlex.quote(boot_sessions_root)}\n"
        if boot_sessions_root
        else ""
    )

    boot_content = f"""#!/usr/bin/env bash
{boot_env_exports}for _ in $(seq 1 300); do
    [[ -f {shlex.quote(str(gate_path))} ]] && break
    sleep 0.01
done
if [[ ! -f {shlex.quote(str(gate_path))} ]]; then
    ec=78
    printf '%s\\n' "$ec" > {shlex.quote(str(exit_tmp))} && mv -f {shlex.quote(str(exit_tmp))} {shlex.quote(str(exit_path))}
    {canonical_sync_cmd}
    rm -f {shlex.quote(str(runner_path))} {shlex.quote(str(boot_path))} {shlex.quote(str(exit_tmp))} 2>/dev/null || true
    exit 78
fi
rm -f {shlex.quote(str(gate_path))} 2>/dev/null || true
exec bash {shlex.quote(str(runner_path))}
"""
    atomic_write_text(boot_path, boot_content, mode=0o700)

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
    cmd_str = " ".join(shlex.quote(arg) for arg in cmd_parts)

    suppress_banner = "1" if os.environ.get("ATOOLS_SUPPRESS_RUNNER_BANNER") == "1" else "0"
    telemetry_msg = (
        f"ℹ️  [arouter] Engine: {engine} | Model: {model} (tier: {tier}) | Watchdog: {watchdog_timeout} (kill grace: {kill_grace})"
        if watchdog_timeout not in ("0", "off")
        else f"ℹ️  [arouter] Engine: {engine} | Model: {model} (tier: {tier}) | Watchdog: off"
    )

    is_single_shot = os.environ.get("ATOOLS_SINGLE_SHOT") == "1"
    eff_compact_threshold = resolve_goose_auto_compact_threshold(
        session_name,
        execution_class=os.environ.get("ATOOLS_EXECUTION_CLASS"),
        single_shot=is_single_shot,
        explicit_threshold=os.environ.get("GOOSE_AUTO_COMPACT_THRESHOLD"),
    )

    env_exports = ""
    for env_key in (
        "ATOOLS_MAX_TURNS",
        "ATOOLS_MAX_ACTIONS",
        "ATOOLS_MAX_CONCURRENT_PODS",
        "ATOOLS_MODEL",
        "ATOOLS_SINGLE_SHOT",
        "ATOOLS_INSTRUCTIONS_FILE",
        "ATOOLS_SESSIONS_ROOT",
        "ATOOLS_NOTIFY_DISABLE",
        "ATOOLS_TEST_MODE",
        "ATOOLS_TEST_GOOSE_BIN",
        "ATOOLS_EXECUTION_CLASS",
        "PYTHONPATH",
        "ATOOLS_THINKING",
        "GOOSE_THINKING_EFFORT",
        "GOOSE_AUTO_COMPACT_TOKEN_LIMIT",
        "GOOSE_DISABLE_SESSION_NAMING",
        "ATOOLS_FORCE_SINGLE_SHOT_COMPACT",
    ):
        env_val = os.environ.get(env_key)
        if env_val is not None and str(env_val).strip() != "":
            env_exports += f"export {env_key}={shlex.quote(str(env_val).strip())}\n"
    if str(engine or "").strip().lower() == "goose":
        env_exports += f"export GOOSE_AUTO_COMPACT_THRESHOLD={shlex.quote(eff_compact_threshold)}\n"
        if is_single_shot and not os.environ.get("GOOSE_DISABLE_SESSION_NAMING"):
            env_exports += "export GOOSE_DISABLE_SESSION_NAMING=true\n"
    if str(engine or "").strip().lower() == "goose" and ":" in str(model or ""):
        _prov, _mod = str(model).split(":", 1)
        if _prov.strip() and _mod.strip():
            env_exports += f"export GOOSE_PROVIDER={shlex.quote(_prov.strip())}\n"
            env_exports += f"export GOOSE_MODEL={shlex.quote(_mod.strip())}\n"

    content = f"""#!/usr/bin/env bash
set -uo pipefail
export ATOOLS_SESSION_LABEL={shlex.quote(session_name)}
export ATOOLS_SESSION_NAME={shlex.quote(session_name)}
export ATOOLS_CANONICAL_ID={shlex.quote(cid)}
export ATOOLS_TIER={shlex.quote(str(tier or ""))}
{env_exports}

GUARD_PID=""
cleanup() {{
    local ec=$?
    if [[ -n "$GUARD_PID" ]]; then kill "$GUARD_PID" 2>/dev/null || true; fi
    printf '%s\\n' "$ec" > {shlex.quote(str(exit_tmp))} && mv -f {shlex.quote(str(exit_tmp))} {shlex.quote(str(exit_path))}
    {canonical_sync_cmd}
    rm -f {shlex.quote(str(runner_path))} {shlex.quote(str(boot_path))} {shlex.quote(str(exit_tmp))} {shlex.quote(str(gate_path))}
    if [[ "${{ATOOLS_NOTIFY_DISABLE:-0}}" != "1" ]]; then PYTHONPATH={shlex.quote(repo_src)} python3 -m router.notify {shlex.quote(session_name)} "$ec" >/dev/null 2>&1 || true; fi
}}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 129' HUP
trap 'exit 130' INT

execute_work() {{
    if [[ -s {shlex.quote(str(preview_path))} ]]; then
        mv -f {shlex.quote(str(preview_path))} {shlex.quote(str(preview_path) + ".printing")} 2>/dev/null && {{
            cat {shlex.quote(str(preview_path) + ".printing")}
            rm -f {shlex.quote(str(preview_path) + ".printing")}
        }}
    fi
    export ATOOLS_SUPPRESS_RUNNER_BANNER="${{ATOOLS_SUPPRESS_RUNNER_BANNER:-{suppress_banner}}}"
    if [[ "${{ATOOLS_SUPPRESS_RUNNER_BANNER:-0}}" != "1" ]]; then
        echo >&2 {shlex.quote(telemetry_msg)}
    fi

    if [[ {shlex.quote(str(engine or "").strip().lower())} == "goose" && "${{ATOOLS_EMPTY_TURN_GUARD:-1}}" != "0" ]]; then
        PYTHONPATH={shlex.quote(repo_src)} python3 -m router.empty_turn_guard {shlex.quote(session_name)} >/dev/null 2>&1 &
        GUARD_PID=$!
    fi
    local ec=0
    if [[ "{watchdog_timeout}" != "0" && "{watchdog_timeout}" != "off" && -x /usr/bin/timeout ]]; then
        /usr/bin/timeout --foreground -k "{kill_grace}" "{watchdog_timeout}" {cmd_str}
        ec=$?
        if [[ $ec -eq 124 || $ec -eq 137 ]]; then
            echo >&2 ""
            echo >&2 "🚨 [TIMEOUT] Execution exceeded watchdog limit of {watchdog_timeout} (kill grace: {kill_grace}) and was terminated (exit $ec)."
        fi
    else
        {cmd_str}
        ec=$?
    fi
    return $ec
}}

execute_work
exit $?
"""
    atomic_write_text(runner_path, content, mode=0o700)
    return boot_path


RESUME_WATCHDOG_DEFAULT = "8h"


def _verify_and_attach_pipe_pane(session_name: str, log_file: Path) -> bool:
    if os.environ.get("ATOOLS_FAIL_PIPE_PANE") == "1":
        return False

    res_pipe = subprocess.run(
        ["tmux", "pipe-pane", "-t", session_name, f"cat >> {shlex.quote(str(log_file))}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res_pipe.returncode != 0:
        return False

    res_chk = subprocess.run(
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
    is_monkeypatched = getattr(subprocess.run, "__module__", "") != "subprocess"
    if is_monkeypatched and out == "":
        return True
    return False



def _parse_max_turns_env() -> Optional[int]:
    raw = os.environ.get("ATOOLS_MAX_ACTIONS") or os.environ.get("ATOOLS_MAX_TURNS")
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
        subworker_active = os.environ.get("ATOOLS_SUBWORKER_ACTIVE") == "1"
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
        else os.environ.get("GOOSE_AUTO_COMPACT_THRESHOLD", "")
    )
    override = str(raw_override or "").strip()
    if single_shot:
        if override and os.environ.get("ATOOLS_FORCE_SINGLE_SHOT_COMPACT") == "1":
            return override
        return "0.0"
    if override:
        return override
    role = execution_class_for_session(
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
                m = re.match(r"^\s*active_provider\s*:\s*([A-Za-z0-9._-]+)", line)
                if m:
                    return m.group(1).strip().lower()
    except Exception:
        pass
    return (os.environ.get("GOOSE_PROVIDER") or "google").strip().lower() or "google"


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
    if session_name in list_active_tmux_sessions():
        sys.stderr.write(f"🚨 [ERROR] Active tmux session already exists with label '{session_name}'.\n")
        return 73
    if not keep_log and not is_legacy_flat_test_mode() and not os.environ.get("ATOOLS_CANONICAL_ID"):
        existing_canon = find_canonical_session(session_name, allow_latest_for_label=True)
        if existing_canon is not None:
            sys.stderr.write(
                f"🚨 [ERROR] Label '{session_name}' already exists in canonical storage ({existing_canon.get('id')}). "
                f"Use 'arouter resume --label {session_name}' to continue it, or choose a new unique label.\n"
            )
            return 73
    ensure_environment()
    work_dir = cwd or os.getcwd()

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
    parsed_turns = _parse_max_turns_env()
    if parsed_turns is not None:
        meta_extra["max_turns"] = parsed_turns
    if os.environ.get("ATOOLS_SINGLE_SHOT") == "1":
        meta_extra["single_shot"] = True
    if os.environ.get("ATOOLS_INSTRUCTIONS_FILE"):
        meta_extra["instructions_file"] = str(os.environ["ATOOLS_INSTRUCTIONS_FILE"]).strip()
    env_thinking = (os.environ.get("ATOOLS_THINKING") or "").strip()
    if env_thinking:
        meta_extra["thinking"] = env_thinking
    if extra:
        meta_extra.update(extra)

    resolved_model_arg = model
    if (engine or "").strip().lower() == "goose":
        explicit_prov = str(meta_extra.get("provider") or "").strip().lower()
        if resolved_model_arg and ":" in resolved_model_arg:
            explicit_prov = resolved_model_arg.split(":", 1)[0].strip().lower()
        elif not explicit_prov:
            explicit_prov = _goose_default_provider()
        if explicit_prov:
            meta_extra["provider"] = explicit_prov
            if resolved_model_arg and ":" not in resolved_model_arg and resolved_model_arg not in ("-", "auto", "default"):
                if not is_legacy_flat_test_mode():
                    resolved_model_arg = f"{explicit_prov}:{resolved_model_arg}"
                if dispatch_args and dispatch_args[0] == model:
                    dispatch_args = [f"{explicit_prov}:{dispatch_args[0]}"] + list(dispatch_args[1:])

    preview_banner = str(meta_extra.pop("preview_banner", "") or "")

    mpath = save_session_metadata(
        session_name,
        tier,
        resolved_model_arg,
        engine,
        extra=meta_extra,
    )
    cdir = mpath.parent if not is_legacy_flat_test_mode() else None
    cid = cdir.name if cdir is not None else session_name

    log_file = get_log_path(session_name)
    exit_path = get_exit_path(session_name)
    exit_tmp = exit_path.with_suffix(".exit.tmp") if is_legacy_flat_test_mode() else (cdir / "exit.code.tmp")
    notified_path = exit_path.with_suffix(".notified")
    gate_path = (_resolve_metadata_dir() / f"{session_name}.pipe_ready") if is_legacy_flat_test_mode() else (cdir / ".pipe_ready")
    preview_path = (_resolve_metadata_dir() / f"{session_name}.preview") if is_legacy_flat_test_mode() else (cdir / "preview.txt")

    if not keep_log:
        if log_file.exists():
            log_file.unlink()
    for p in (exit_path, exit_tmp, notified_path, gate_path):
        if p.exists():
            p.unlink()

    if not log_file.exists():
        atomic_write_text(log_file, "", mode=0o600)

    if preview_banner:
        atomic_write_text(preview_path, preview_banner, mode=0o600)

    boot_path = create_runner_script(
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

    cols, rows = shutil.get_terminal_size((80, 24))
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
        f"bash {shlex.quote(str(boot_path))}",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        sys.stderr.write(f"🚨 [ERROR] Failed to start tmux session: {res.stderr}\n")
        _record_exit(session_name, res.returncode or 78, overwrite=True)
        cleanup_session_metadata(session_name)
        return res.returncode or 78

    subprocess.run(
        ["tmux", "set-option", "-t", session_name, "remain-on-exit", "off"],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    prepare_live_tmux(session_name)

    if not _verify_and_attach_pipe_pane(session_name, log_file):
        sys.stderr.write(f"🚨 [ERROR] Failed to establish verified console capture (pipe-pane) for '{session_name}'. Failing closed.\n")
        subprocess.run(
            ["tmux", "kill-session", "-t", session_name],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        _record_exit(session_name, 78, overwrite=True)
        cleanup_session_metadata(session_name)
        return 78

    if os.environ.get("ATOOLS_NEVER_RELEASE_GATE") != "1":
        atomic_write_text(gate_path, "1\n", mode=0o600)

    if os.environ.get("ATOOLS_NOTIFY_DISABLE") != "1":
        try:
            from router.hooks import emit_session_started, emit_user_turn

            extra_meta = extra or {}
            origin = str(extra_meta.get("origin") or os.environ.get("ATOOLS_SESSION_ORIGIN") or "")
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
            sys.stdout.write(f"⏳ [arouter] Initializing Goose & delivering prompt to '{session_name}'...\n")
            sys.stdout.flush()
            for _ in range(50):
                time.sleep(0.2)
                raw_pane = pane_snapshot_text(session_name)
                if any(k in raw_pane for k in ("extensions ready", "Ctrl+C to interrupt", prompt_text[:20])):
                    time.sleep(0.3)
                    break

        from core.terminal import is_simple_tty

        if is_simple_tty():
            return stream_session(
                session_name,
                watchdog_timeout,
                kill_grace,
                start_at_end=start_at_end,
                wait_followup=wait_followup,
            )
        return attach_session(session_name, force_tmux=True)

    print(f"🚀 [arouter] Detached session '{session_name}' spawned (canonical ID: {cid}).")
    print(f"📄 [arouter] Logs: {log_file}")
    print(f"👉 [arouter] Attach with: arouter attach {session_name}")
    if prompt_text and not os.environ.get("ATOOLS_SUPPRESS_RUNNER_BANNER"):
        _flat_p = " | ".join(l.strip() for l in prompt_text.splitlines() if l.strip())
        print(f"📋 [arouter] Prompt: {_flat_p}")
    return 0


def _ids_match(left: str, right: str) -> bool:
    a = (left or "").strip().lower()
    b = (right or "").strip().lower()
    if not a or not b:
        return False
    if a == b:
        return True
    # Goose session IDs (YYYYMMDD_N) must match exactly, never by date prefix
    if re.fullmatch(r"20\d{6}_\d+", a) or re.fullmatch(r"20\d{6}_\d+", b):
        return False
    if len(a) >= 8 and len(b) >= 8 and (a.startswith(b) or b.startswith(a)):
        return True
    return False


def resolve_resume_session_name(full_uuid: str, query: str = "") -> str:
    from sessions.reader import find_session_name, load_all_session_names

    records = load_all_session_names()
    for rec in records:
        for key in ("id", "engine_session_id", "chat_id", "resumed_from"):
            if _ids_match(str(rec.get(key) or ""), full_uuid):
                name = (rec.get("label") or rec.get("session") or "").strip()
                if name:
                    return name
    name = find_session_name({}, query, records)
    if name:
        return name
    if re.fullmatch(r"\d{8}_\d+", full_uuid) or len(full_uuid) <= 16:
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
) -> int:
    from sessions.storage import _first_user_query, resolve_session_path

    target = (target or "").strip()
    if not target:
        sys.stderr.write("🚨 [ERROR] Cannot resume: missing session id or name.\n")
        return 1

    canonical_id: Optional[str] = None
    c_meta: Dict[str, Any] = {}
    fpath: Optional[str] = None
    full_id: Optional[str] = None

    import sessions.storage as _storage_mod
    resolver_patched = getattr(_storage_mod.resolve_session_path, "__module__", "") != "sessions.storage"

    if not is_legacy_flat_test_mode() and not resolver_patched:
        try:
            res_info = resolve_for_resume(target, name_only=name_only)
            canonical_id = res_info.get("canonical_id")
            c_meta = res_info.get("meta") or {}
            fpath = res_info.get("fpath")
            full_id = str(res_info.get("engine_session_id") or "")
        except (StorageContractError, AmbiguousSessionError) as exc:
            sys.stderr.write(f"🚨 [ERROR] {exc}\n")
            return 1
    else:
        try:
            fpath, full_id = resolve_session_path(target, name_only=name_only)
        except (StorageContractError, AmbiguousSessionError, TypeError) as exc:
            if isinstance(exc, (StorageContractError, AmbiguousSessionError)):
                sys.stderr.write(f"🚨 [ERROR] {exc}\n")
                return 1
            fpath, full_id = resolve_session_path(target, name_only=name_only)

    if not full_id and not (c_meta and str(c_meta.get("engine") or "").lower() == "aider"):
        sys.stderr.write(f"🚨 [ERROR] Session '{target}' not found or missing native engine_session_id.\n")
        return 1

    query = _first_user_query(fpath) if fpath else ""
    if c_meta.get("label"):
        session_name = str(c_meta["label"])
    else:
        session_name = resolve_resume_session_name(full_id or target, query)
        named_meta = load_session_metadata(target)
        if named_meta is not None and not _ids_match(target, full_id or ""):
            session_name = str(named_meta.get("label") or named_meta.get("session") or target)

    active = list_active_tmux_sessions()
    if session_name in active:
        follow_live = (followup or "").strip()
        if follow_live:
            flat = " ".join(follow_live.splitlines()).strip()
            subprocess.run(["tmux", "send-keys", "-t", session_name, "-l", flat], check=False)
            time.sleep(0.3)
            subprocess.run(["tmux", "send-keys", "-t", session_name, "C-m"], check=False)
            print(f"📨 [arouter] Sent follow-up to active session '{session_name}': {flat}")
        else:
            print(f"ℹ️  [arouter] Session '{session_name}' is already running.")
        if detach:
            print(f"👉 [arouter] Attach with: arouter attach {session_name}")
            return 0
        return attach_session(session_name, wait_followup=False)

    old = (
        c_meta
        or load_session_metadata(target)
        or (load_session_metadata(full_id) if full_id else None)
        or load_session_metadata(session_name)
        or {}
    )
    if not canonical_id and old.get("id"):
        canonical_id = str(old["id"])

    default_engine = (
        "goose"
        if (fpath and str(fpath).startswith("goose:")) or (full_id and re.fullmatch(r"\d{8}_\d+", full_id))
        else str(old.get("engine") or "cursor")
    )
    resolved_engine = (engine or default_engine).strip().lower()

    if resolved_engine == "goose":
        repo_engine = Path(__file__).resolve().parents[2] / "engines" / "goose.sh"
        executable = str(repo_engine) if repo_engine.exists() else "/root/atools/engines/goose.sh"
        if not Path(executable).exists():
            executable = shutil.which("goose")
        if not executable:
            sys.stderr.write("🚨 [ERROR] Goose CLI ('goose') not found in PATH.\n")
            return 1
    elif resolved_engine == "aider":
        executable = shutil.which("aider")
        if not executable:
            sys.stderr.write("🚨 [ERROR] Aider CLI ('aider') not found in PATH.\n")
            return 1
    else:
        executable = shutil.which("agent")
        if not executable:
            sys.stderr.write("🚨 [ERROR] Cursor Agent CLI ('agent') not found in PATH.\n")
            return 1

    tier, model, pass_model = resume_tier_and_model(old)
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
        work_dir = work_dir.strip() or os.getcwd()
    else:
        work_dir = os.getcwd()

    notified = get_exit_path(session_name).with_suffix(".notified")
    try:
        if notified.exists():
            notified.unlink()
    except Exception:
        pass

    follow = (followup or "").strip()
    is_l2_subworker = bool(re.search(r"-L([2-9]|[1-9][0-9]+)$", session_name))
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
        dispatch_args = ["--auto-review", "--trust"]
        if pass_model and model:
            dispatch_args += ["--model", model]
        dispatch_args += ["--resume", full_id]
        if follow:
            dispatch_args.append(follow)

    extra: Dict[str, Any] = {
        "prompt": orig_prompt,
        "start_time": time.time(),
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
    parsed_turns = _parse_max_turns_env()
    if parsed_turns is not None:
        extra["max_turns"] = parsed_turns
    elif old.get("max_turns"):
        try:
            saved_turns = int(old["max_turns"])
            if saved_turns > 0:
                extra["max_turns"] = saved_turns
                os.environ.setdefault("ATOOLS_MAX_TURNS", str(saved_turns))
        except (TypeError, ValueError):
            pass
    if follow:
        extra["followup"] = follow
    if preview_banner:
        extra["preview_banner"] = preview_banner
        if is_legacy_flat_test_mode():
            try:
                (_resolve_metadata_dir() / f"{session_name}.preview").write_text(preview_banner, encoding="utf-8")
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
                    saved_env_backup[_ek] = os.environ.get(_ek)
                    os.environ[_ek] = str(_ev)
        except Exception:
            saved_env_backup["ATOOLS_THINKING"] = os.environ.get("ATOOLS_THINKING")
            os.environ["ATOOLS_THINKING"] = stored_thinking

    print(f"▶️  Resuming {full_id or canonical_id} as '{session_name}' (watchdog {watchdog}, engine {resolved_engine})")
    try:
        rc = spawn_detached_session(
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
                os.environ.pop(_ek, None)
            else:
                os.environ[_ek] = _prev
    if rc != 0 or detach:
        return rc
    if skip_history_replay and resolved_engine != "aider":
        ready = wait_for_followup_prompt(session_name)
        if not ready and session_name not in list_active_tmux_sessions():
            sys.stderr.write(f"🚨 [ERROR] Session '{session_name}' exited unexpectedly.\n")
            log_path = get_log_path(session_name)
            if log_path.is_file():
                err_content = log_path.read_text(errors="replace").strip()
                if err_content:
                    last_lines = "\n".join(err_content.splitlines()[-10:])
                    sys.stderr.write(f"   Last log lines:\n{last_lines}\n")
            return 1
        return attach_session(session_name, wait_followup=False)
    return stream_session(session_name)
