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

def is_grok_agent_argv(argv: List[str]) -> bool:
    if not argv:
        return False
    exe = str(argv[0] or "")
    norm_exe = exe.replace("\\", "/")
    base = _process_facade().os.path.basename(norm_exe)
    if base in ("agent-host", "grok") or base.startswith("agent-host-"):
        return True
    if "/.grok/bin/agent-host" in norm_exe or "/.grok/downloads/agent-host" in norm_exe:
        return True
    return False


def is_cursor_agent_argv(argv: List[str]) -> bool:
    if not argv:
        return False
    joined = " ".join(argv)
    if "cursor-agent" in joined and "index.js" in joined:
        return True
    base = _process_facade().os.path.basename(argv[0])
    return base == "agent" and any("index.js" in a or a.endswith("/agent") for a in argv)

def chat_id_from_agent_argv(argv: List[str]) -> Optional[str]:
    for i, arg in enumerate(argv):
        if arg == "--resume" and i + 1 < len(argv):
            m = _process_facade()._UUID_RE.search(argv[i + 1])
            if m:
                return m.group(0)
    return None

def chat_id_from_fd_path(path: str) -> Optional[str]:
    if not path:
        return None
    try:
        from sessions.storage.grok import grok_session_id_from_fd_path
        gsid = grok_session_id_from_fd_path(path)
        if gsid:
            return gsid
    except Exception:
        pass
    if "agent-transcripts" not in path and "/chats/" not in path:
        return None
    m = _process_facade()._UUID_RE.search(path)
    return m.group(0) if m else None

def _proc_ppid(pid: int) -> Optional[int]:
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
        rest = text[text.rfind(")") + 2 :].split()
        return int(rest[1])
    except Exception:
        return None

def _tmux_pane_pids() -> set:
    if not _process_facade().shutil.which("tmux"):
        return set()
    try:
        res = _process_facade().subprocess.run(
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
        argv = _process_facade()._proc_cmdline(cur)
        if argv:
            raw = str(argv[0] or "").replace("\\", "/")
            name = _process_facade().os.path.basename(raw)
            if name == "tmux" or name.startswith("tmux"):
                return True
        seen.add(cur)
        cur = _process_facade()._proc_ppid(cur)
    return False

def _agent_fd_chat_id(pid: int) -> Optional[str]:
    fd_dir = Path(f"/proc/{pid}/fd")
    try:
        names = _process_facade().os.listdir(fd_dir)
    except Exception:
        return None
    for name in names:
        try:
            target = _process_facade().os.readlink(str(fd_dir / name))
        except Exception:
            continue
        found = _process_facade().chat_id_from_fd_path(target)
        if found:
            return found
    return None

def _agent_tty(pid: int) -> str:
    try:
        target = _process_facade().os.readlink(f"/proc/{pid}/fd/0")
    except Exception:
        return ""
    return target if target.startswith("/dev/") else ""

def _float_ts(value: Any, fallback: float) -> float:
    parsed = _process_facade().parse_utc_to_epoch(value)
    if parsed is not None:
        return parsed
    try:
        if value is None or value == "":
            return float(fallback)
        return float(value)
    except (TypeError, ValueError):
        return float(fallback)

def tick_session_clocks(sessions: List[Dict[str, Any]], now: Optional[float] = None) -> List[Dict[str, Any]]:
    current = _process_facade().time.time() if now is None else float(now)
    from core.duration import format_until_clock
    for rec in sessions or []:
        start = rec.get("started")
        if start is None:
            continue
        start_ts = _process_facade()._float_ts(start, current)
        rec["elapsed"] = _process_facade().format_duration(current - start_ts)
        watchdog = str(rec.get("watchdog") or "")
        if watchdog:
            rec["until"] = format_until_clock(start_ts, watchdog, current)
        elif rec.get("source") == "agent":
            rec["until"] = ""
    return sessions

def list_live_agent_sessions(exclude_tmux: bool = True, now: Optional[float] = None) -> List[Dict[str, Any]]:
    pane_pids = _process_facade()._tmux_pane_pids() if exclude_tmux else set()
    now = _process_facade().time.time() if now is None else float(now)
    results: List[Dict[str, Any]] = []
    try:
        pids = [int(p) for p in _process_facade().os.listdir("/proc") if p.isdigit()]
    except Exception:
        return []
    for pid in pids:
        argv = _process_facade()._proc_cmdline(pid)
        is_grok = _process_facade().is_grok_agent_argv(argv)
        is_cursor = _process_facade().is_cursor_agent_argv(argv)
        if not (is_grok or is_cursor):
            continue
        if exclude_tmux and _process_facade()._pid_under_tmux(pid, pane_pids):
            continue
        chat_id = _process_facade().chat_id_from_agent_argv(argv) or _process_facade()._agent_fd_chat_id(pid)
        if not chat_id:
            continue
        try:
            start_ts = _process_facade()._float_ts(Path(f"/proc/{pid}").stat().st_ctime, now)
        except Exception:
            start_ts = now
        try:
            session_name = _process_facade().resolve_resume_session_name(chat_id)
        except Exception:
            session_name = chat_id[:8]
        if session_name.startswith(("resume-", "agent-resumed-", "none-")):
            session_name = chat_id[:8]
        arouter_meta = _process_facade().load_session_metadata(session_name) or {}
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
            "tier": _process_facade().format_active_tier(arouter_meta.get("tier") or "agent", source="agent"),
            "model": str(arouter_meta.get("model") or chat_meta.get("model") or "-"),
            "engine": str(arouter_meta.get("engine") or ("grok" if is_grok else "cursor")),
            "elapsed": _process_facade().format_duration(now - start_ts),
            "log_file": str(_process_facade().get_log_path(session_name)),
            "prompt": prompt,
            "chat_id": chat_id,
            "source": "agent",
            "pid": pid,
            "tty": _process_facade()._agent_tty(pid),
            "started": start_ts,
            "watchdog": "",
            "until": "",
        })
    return results

def get_running_sessions() -> List[Dict[str, Any]]:
    active_tmux = _process_facade().list_active_tmux_sessions()
    now = _process_facade().time.time()
    results = []

    if _process_facade().is_legacy_flat_test_mode():
        meta_dir = _process_facade()._resolve_metadata_dir()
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
        meta = _process_facade().load_session_metadata(sess_name)
        log_file = str(_process_facade().get_log_path(sess_name))

        if not meta and not Path(log_file).exists() and not sess_name.startswith("arun-"):
            continue

        if meta:
            tier = meta.get("tier", "-")
            model = meta.get("model", "-")
            engine = meta.get("engine", "-")
            start_ts = _process_facade()._float_ts(meta.get("start_time") or meta.get("created_at"), created_ts)
        else:
            tier = "-"
            model = "-"
            engine = "-"
            start_ts = _process_facade()._float_ts(created_ts, now)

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
            "tier": _process_facade().format_active_tier(tier, source="tmux"),
            "model": model,
            "engine": engine,
            "elapsed": _process_facade().format_duration(elapsed_sec),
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

    def _is_hex_uuidish(val: str) -> bool:
        clean = (val or "").replace("-", "")
        return len(clean) >= 16 and all(c in "0123456789abcdefABCDEF" for c in clean)

    seen_sessions = {str(r.get("session") or "").strip().lower() for r in results if r.get("session")}
    seen_cids = set()
    for r in results:
        for cand in (r.get("chat_id") or "", r.get("session") or ""):
            low = str(cand).strip().lower()
            if low and _is_hex_uuidish(low):
                seen_cids.add(low)
                seen_cids.add(low[:8])
            elif low and cand == r.get("chat_id"):
                seen_cids.add(low)
    try:
        from sessions.multi_uid import list_live_foreground_sessions, pid_alive, should_show_owner
        for fg in list_live_foreground_sessions():
            name = str(fg.get("_session_name") or fg.get("session") or fg.get("label") or "").strip()
            if not name or name.lower() in seen_sessions:
                continue
            seen_sessions.add(name.lower())
            start_ts = _process_facade()._float_ts(fg.get("started_at") or fg.get("start_time") or fg.get("created_at"), now)
            owner = str(fg.get("owner_user") or "")
            results.append({
                "session": name,
                "id": str(fg.get("id") or name),
                "label": str(fg.get("label") or name),
                "name": str(fg.get("name") or name),
                "tier": _process_facade().format_active_tier(fg.get("tier") or "-", source="tmux"),
                "model": str(fg.get("model") or fg.get("resolved_model") or "-"),
                "engine": str(fg.get("engine") or fg.get("resolved_engine") or "-"),
                "elapsed": _process_facade().format_duration(now - start_ts),
                "log_file": str(fg.get("log_file") or _process_facade().get_log_path(name)),
                "prompt": str(fg.get("prompt") or fg.get("query") or ""),
                "source": "foreground",
                "pid": fg.get("pid"),
                "started": start_ts,
                "watchdog": str(fg.get("watchdog") or ""),
                "until": "",
                "owner_user": owner,
                "mode": "foreground",
                "role": str(fg.get("role") or ""),
                "execution_class": str(fg.get("execution_class") or ""),
            })
    except Exception:
        pass
    for live in _process_facade().list_live_agent_sessions(exclude_tmux=True, now=now):
        cid = str(live.get("chat_id") or "").strip().lower()
        key = str(live.get("session") or "").strip().lower()
        is_short_hex = len(key) == 8 and all(c in "0123456789abcdef" for c in key)
        if (cid and (cid in seen_cids or (_is_hex_uuidish(cid) and cid[:8] in seen_cids))) or (
            key and (key in seen_sessions or (is_short_hex and key in seen_cids))
        ):
            continue
        if cid:
            seen_cids.add(cid)
            if _is_hex_uuidish(cid):
                seen_cids.add(cid[:8])
        if key:
            seen_sessions.add(key)
        results.append(live)
    return results

def print_sessions() -> int:
    sessions = _process_facade().get_running_sessions()
    if not sessions:
        print("No active arouter sessions.")
        return 0

    header = f"{'LABEL':<28} {'TIER':<10} {'MODEL':<20} {'ELAPSED':<12} {'LOG'}"
    print(header)
    print("-" * len(header))
    for s in sessions:
        label = s.get("label") or s.get("session") or ""
        owner = str(s.get("owner_user") or "")
        try:
            from sessions.multi_uid import should_show_owner
            if should_show_owner(owner):
                label = f"{label}@{owner}"
        except Exception:
            pass
        print(f"{label:<28} {s['tier']:<10} {s['model']:<20} {s['elapsed']:<12} {s['log_file']}")
    return 0
