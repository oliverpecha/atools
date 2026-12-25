"""Native Grok CLI 2.0+ session storage helpers (~/.grok/sessions/<encoded-cwd>/<session-id>/).

Kept strictly separate from historical Cursor Agent storage (~/.cursor/).
Canonical session metadata and exported transcripts still live under
/var/log/atools/sessions/<canonical_id>/.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional


def resolve_grok_home() -> Path:
    """HOME-aware Grok root; honors ATOOLS_GROK_HOME and GROK_HOME."""
    override = (os.environ.get("ATOOLS_GROK_HOME") or os.environ.get("GROK_HOME") or "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".grok"


def get_grok_sessions_root() -> Path:
    return resolve_grok_home() / "sessions"


def get_grok_agent_host_sessions_root() -> Path:
    return resolve_grok_home() / "agent-host" / "sessions"


def get_grok_session_dirs() -> List[Path]:
    dirs: List[Path] = []
    seen: set[Path] = set()
    ah_root = get_grok_agent_host_sessions_root()
    try:
        ah_ok = ah_root.is_dir()
    except OSError:
        ah_ok = False
    if ah_ok:
        try:
            for sess_dir in ah_root.iterdir():
                if sess_dir.is_dir() and sess_dir not in seen:
                    dirs.append(sess_dir)
                    seen.add(sess_dir)
        except OSError:
            pass
    root = get_grok_sessions_root()
    try:
        root_ok = root.is_dir()
    except OSError:
        root_ok = False
    if root_ok:
        try:
            for cwd_dir in root.iterdir():
                if not cwd_dir.is_dir():
                    continue
                for sess_dir in cwd_dir.iterdir():
                    if sess_dir.is_dir() and sess_dir not in seen:
                        dirs.append(sess_dir)
                        seen.add(sess_dir)
        except OSError:
            pass
    dirs.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0.0, reverse=True)
    return dirs


def find_grok_session_dir(session_id: str) -> Optional[Path]:
    sid = str(session_id or "").strip()
    if not sid:
        return None
    dirs = get_grok_session_dirs()
    for sdir in dirs:
        if sdir.name == sid:
            return sdir
    prefix_matches = [sdir for sdir in dirs if sdir.name.startswith(sid)]
    if len(prefix_matches) == 1:
        return prefix_matches[0]
    if len(prefix_matches) > 1:
        from sessions.storage.primitives import AmbiguousSessionError
        raise AmbiguousSessionError(
            f"Ambiguous Grok session ID prefix '{sid}' matches {len(prefix_matches)} sessions."
        )
    return None


def find_grok_transcript_file(session_id: str) -> Optional[Path]:
    sdir = find_grok_session_dir(session_id)
    if not sdir:
        return None
    for fname in ("updates.jsonl", "chat_history.jsonl", "transcript.jsonl", "session.sqlite"):
        cand = sdir / fname
        if cand.is_file():
            return cand
    return None


_USER_QUERY_TAG_RE = re.compile(r"<user_query>\s*(.*?)\s*</user_query>", re.S)


def read_grok_sqlite_messages(sqlite_path: Path) -> List[Dict[str, Any]]:
    """Read UTF-8 JSON user/assistant messages from Grok 2.0.15 session.sqlite (WAL-safe RO)."""
    if not sqlite_path.is_file():
        return []
    conn = None
    out: List[Dict[str, Any]] = []
    try:
        conn = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True, timeout=1.0)
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA busy_timeout = 500")
        rows = conn.execute("SELECT rowid, value FROM cursorDiskKV ORDER BY rowid ASC").fetchall()
    except Exception:
        return []
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    for _rowid, val in rows:
        if not isinstance(val, (bytes, bytearray)):
            continue
        try:
            obj = json.loads(val.decode("utf-8"))
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        role = str(obj.get("role") or "").strip().lower()
        if role not in ("user", "assistant"):
            continue
        content = obj.get("content")
        if role == "user":
            # Skip synthetic <user_info> environment preamble
            if isinstance(content, str):
                if content.lstrip().startswith(("<user_info>", "<system_reminder>")):
                    continue
                m = _USER_QUERY_TAG_RE.search(content)
                clean_u = m.group(1).strip() if m else content.strip()
                if not clean_u:
                    continue
                out.append({"role": "user", "message": {"content": [{"type": "text", "text": clean_u}]}})
            elif isinstance(content, list):
                texts: List[str] = []
                for blk in content:
                    if isinstance(blk, dict) and blk.get("type") == "text" and blk.get("text"):
                        raw_t = str(blk["text"])
                        if raw_t.lstrip().startswith(("<user_info>", "<system_reminder>")):
                            continue
                        m = _USER_QUERY_TAG_RE.search(raw_t)
                        t = m.group(1).strip() if m else raw_t.strip()
                        if t:
                            texts.append(t)
                if texts:
                    out.append({"role": "user", "message": {"content": [{"type": "text", "text": "\n".join(texts)}]}})
        else:
            if isinstance(content, str):
                if content.strip():
                    out.append({"role": "assistant", "message": {"content": [{"type": "text", "text": content.strip()}]}})
            elif isinstance(content, list):
                norm_blocks = [b for b in content if isinstance(b, dict)]
                if norm_blocks:
                    out.append({"role": "assistant", "message": {"content": norm_blocks}})
    return out


def export_grok_sqlite_to_jsonl(sqlite_path: Path) -> str:
    """Serialize Grok 2.0.15 session.sqlite JSON messages into NDJSON lines."""
    msgs = read_grok_sqlite_messages(sqlite_path)
    if not msgs:
        return ""
    return "\n".join(json.dumps(m, ensure_ascii=False) for m in msgs) + "\n"


def _parse_iso_ms(raw: Any) -> Optional[int]:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return int(raw if raw > 1e12 else raw * 1000)
    s = str(raw).strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return int(dt.timestamp() * 1000)
    except Exception:
        return None


def load_grok_summary_meta(session_id: str) -> Optional[Dict[str, Any]]:
    """Read Grok's native summary.json or agent-host meta.json/usage.json metadata."""
    sdir = find_grok_session_dir(session_id)
    if not sdir:
        return None
    data: Dict[str, Any] = {}
    for fname in ("summary.json", "meta.json"):
        cand = sdir / fname
        if cand.is_file():
            try:
                loaded = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
                    break
            except Exception:
                pass
    if not data:
        return None

    created_ms = _parse_iso_ms(data.get("created_at") or data.get("createdAt") or data.get("createdAtMs") or data.get("created_ms"))
    updated_ms = _parse_iso_ms(data.get("updated_at") or data.get("updatedAt") or data.get("updatedAtMs") or data.get("updated_ms"))
    title = str(data.get("title") or data.get("summary") or data.get("name") or "").strip()
    model = str(data.get("model") or data.get("model_id") or data.get("modelId") or "").strip()
    if not model:
        mp = sdir / "grok-session-model"
        if mp.is_file():
            try:
                model = mp.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                pass
    if not model:
        up = sdir / "usage.json"
        if up.is_file():
            try:
                uobj = json.loads(up.read_text(encoding="utf-8"))
                model = str((uobj.get("session") or {}).get("primaryModelId") or "").strip()
            except Exception:
                pass
    cwd = str(data.get("cwd") or data.get("working_directory") or "").strip()
    if not cwd and isinstance(data.get("workspacePaths"), list) and data["workspacePaths"]:
        cwd = str(data["workspacePaths"][0] or "").strip()

    out: Dict[str, Any] = {}
    if model:
        out["model"] = model
    if title:
        out["title"] = title
    if cwd:
        out["cwd"] = cwd
    if created_ms is not None:
        out["created_ms"] = created_ms
        dt = datetime.datetime.fromtimestamp(created_ms / 1000.0, tz=datetime.timezone.utc)
        out["created_utc"] = dt.strftime("%a, %b %d, %Y · %H:%M UTC")
    if updated_ms is not None:
        out["updated_ms"] = updated_ms
        dt = datetime.datetime.fromtimestamp(updated_ms / 1000.0, tz=datetime.timezone.utc)
        out["updated_utc"] = dt.strftime("%a, %b %d, %Y · %H:%M UTC")
    if created_ms is not None and updated_ms is not None and updated_ms >= created_ms:
        from core.duration import format_compact_duration
        out["duration"] = format_compact_duration(int((updated_ms - created_ms) / 1000))
    return out


def grok_session_id_from_fd_path(path: str) -> Optional[str]:
    """Extract Grok native session ID from an open /proc/<pid>/fd path under ~/.grok/."""
    if not path:
        return None
    norm = path.replace("\\", "/")
    # Grok 2.0.15 agent-host layout:
    #   ~/.grok/agent-host/sessions/<sid>/...
    #   ~/.grok/agent-host/session-writers/<sid>.lock
    #   ~/.grok/agent-host/session-leases/<sid>.lock
    for ah_marker in (
        "/.grok/agent-host/sessions/",
        str(get_grok_agent_host_sessions_root()).replace("\\", "/").rstrip("/") + "/",
    ):
        idx = norm.find(ah_marker)
        if idx != -1:
            rest = norm[idx + len(ah_marker):]
            parts = [p for p in rest.split("/") if p]
            if parts:
                return parts[0]
    for lock_marker in ("/agent-host/session-writers/", "/agent-host/session-leases/"):
        idx = norm.find(lock_marker)
        if idx != -1:
            fname = norm[idx + len(lock_marker):].split("/", 1)[0]
            if fname.endswith(".lock"):
                fname = fname[:-5]
            if fname:
                return fname
    marker = "/.grok/sessions/"
    idx = norm.find(marker)
    if idx == -1:
        custom_root = str(get_grok_sessions_root()).replace("\\", "/").rstrip("/") + "/"
        if norm.startswith(custom_root):
            rest = norm[len(custom_root):]
        else:
            return None
    else:
        rest = norm[idx + len(marker):]
    parts = [p for p in rest.split("/") if p]
    if len(parts) >= 2:
        return parts[1]
    return None


def discover_proven_grok_native_id_from_proc(session_label: str) -> Optional[str]:
    """Inspect tmux pane descendants' open FDs for a Grok session directory under ~/.grok/sessions/."""
    if not session_label or not shutil.which("tmux"):
        return None
    try:
        res = subprocess.run(
            ["tmux", "list-panes", "-t", session_label, "-F", "#{pane_pid}"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if res.returncode != 0:
            return None
        root_pids = {int(ln.strip()) for ln in res.stdout.splitlines() if ln.strip().isdigit()}
    except Exception:
        return None
    if not root_pids:
        return None

    children_map: Dict[int, List[int]] = {}
    try:
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            pid = int(name)
            try:
                stat_txt = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="ignore")
                rparen = stat_txt.rfind(")")
                if rparen != -1:
                    ppid = int(stat_txt[rparen + 2:].split()[1])
                    children_map.setdefault(ppid, []).append(pid)
            except Exception:
                continue
    except Exception:
        return None

    descendants = set(root_pids)
    queue = list(root_pids)
    while queue:
        cur = queue.pop()
        for ch in children_map.get(cur, ()):
            if ch not in descendants:
                descendants.add(ch)
                queue.append(ch)

    for pid in descendants:
        fd_dir = Path(f"/proc/{pid}/fd")
        try:
            fds = os.listdir(fd_dir)
        except Exception:
            continue
        for fd in fds:
            try:
                target = os.readlink(fd_dir / fd)
            except Exception:
                continue
            sid = grok_session_id_from_fd_path(target)
            if sid:
                return sid
    return None
