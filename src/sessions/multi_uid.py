"""Cross-UID session discovery and PermissionError-safe filesystem probes."""
from __future__ import annotations
import json, os, pwd
from pathlib import Path
from typing import Any, Dict, List, Tuple

def _safe(fn, default):
    try:
        return fn()
    except OSError:
        return default


def safe_is_file(path: Any) -> bool:
    return bool(_safe(lambda: Path(path).is_file(), False))


def safe_is_dir(path: Any) -> bool:
    return bool(_safe(lambda: Path(path).is_dir(), False))


def safe_iterdir(path: Any) -> List[Path]:
    return list(_safe(lambda: list(Path(path).iterdir()), []))


def safe_stat(path: Any):
    return _safe(lambda: Path(path).stat(), None)


def pid_alive(pid: Any) -> bool:
    try:
        n = int(pid)
    except (TypeError, ValueError):
        return False
    if n <= 0:
        return False
    try:
        os.kill(n, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        try:
            return Path(f"/proc/{n}").exists()
        except OSError:
            return False


def extra_homes_hook() -> List[str]:
    raw = (os.environ.get("ATOOLS_EXTRA_HOMES") or "").strip()
    return [p for p in raw.split(os.pathsep) if p.strip()] if raw else []

def multi_uid_enabled() -> bool:
    return os.geteuid() == 0 or bool(extra_homes_hook())


def owner_user_for_uid(uid: Any) -> str:
    try:
        n = int(uid)
    except (TypeError, ValueError):
        return ""
    try:
        return pwd.getpwuid(n).pw_name
    except KeyError:
        return str(n)


def owner_user_for_path(path: Any) -> str:
    st = safe_stat(path)
    return owner_user_for_uid(st.st_uid) if st is not None else ""


def caller_user() -> str:
    try:
        return pwd.getpwuid(os.geteuid()).pw_name
    except KeyError:
        return str(os.geteuid())


def should_show_owner(owner_user: str) -> bool:
    owner = (owner_user or "").strip()
    return bool(owner) and (os.geteuid() == 0 or owner != caller_user())


def discover_user_homes() -> List[Tuple[str, Path, int]]:
    found: List[Tuple[str, Path, int]] = []
    seen = set()

    def _add(user: str, home: str, uid: int) -> None:
        if not home or home in ("/", "/nonexistent", "/usr/sbin", "/bin", "/dev"):
            return
        key = os.path.normpath(home)
        if key in seen:
            return
        if not extra_homes_hook() and not safe_is_dir(key):
            return
        seen.add(key)
        found.append((user or Path(key).name, Path(key), uid))

    for hook in extra_homes_hook():
        st = safe_stat(hook)
        uid = int(st.st_uid) if st is not None else -1
        _add(owner_user_for_uid(uid) or Path(hook).name, hook, uid)

    if os.geteuid() != 0 and not extra_homes_hook():
        _add(caller_user(), os.environ.get("HOME") or str(Path.home()), os.geteuid())
        return found

    try:
        for ent in pwd.getpwall():
            _add(ent.pw_name, ent.pw_dir, int(ent.pw_uid))
    except Exception:
        pass
    for base in ("/home", "/var/lib"):
        for child in safe_iterdir(base):
            if safe_is_dir(child):
                st = safe_stat(child)
                _add(child.name, str(child), int(st.st_uid) if st is not None else -1)
    return found


def session_meta_dirs() -> List[Tuple[Path, str]]:
    dirs: List[Tuple[Path, str]] = []
    seen = set()

    def _add(path: Path, owner: str) -> None:
        key = os.path.normpath(str(path))
        if key not in seen:
            seen.add(key)
            dirs.append((path, owner))

    env_dir = (os.environ.get("ATOOLS_SESSION_DIR") or "").strip()
    if env_dir:
        _add(Path(env_dir), caller_user())
    if multi_uid_enabled() or not env_dir:
        for user, home, _uid in discover_user_homes():
            _add(home / ".atools" / "arouter" / "sessions", user)
            _add(home / ".atools" / "sessions", user)
        _add(Path("/var/log/atools/sessions"), "root")
        actl = Path(os.environ.get("ACTL_ROOT") or "/var/lib/actl")
        for sprint in safe_iterdir(actl / "sprints"):
            for stage in safe_iterdir(sprint):
                for run in safe_iterdir(stage / "runs-sessions"):
                    _add(run, owner_user_for_path(run) or "root")
    return dirs


def goose_db_paths() -> List[Tuple[Path, str]]:
    out: List[Tuple[Path, str]] = []
    seen = set()
    custom = (os.environ.get("GOOSE_SESSIONS_DB") or "").strip()
    if custom:
        out.append((Path(custom), caller_user()))
        seen.add(os.path.normpath(custom))
    for user, home, _uid in discover_user_homes():
        path = home / ".local" / "share" / "goose" / "sessions" / "sessions.db"
        key = os.path.normpath(str(path))
        if key not in seen:
            seen.add(key)
            out.append((path, user))
    pods = Path(os.environ.get("ATOOLS_PODS_ROOT") or "/var/lib/atools/pods")
    for pod in safe_iterdir(pods):
        path = pod / "home" / ".local" / "share" / "goose" / "sessions" / "sessions.db"
        out.append((path, owner_user_for_path(pod) or "root"))
    return out


def grok_session_roots() -> List[Tuple[Path, str]]:
    return [(home / rel, user) for user, home, _uid in discover_user_homes() for rel in (".grok/sessions", ".grok/agent-host/sessions")]


def load_json_records(directory: Path, owner: str) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    if not safe_is_dir(directory):
        return records
    skip = {"topics.json", "arouter-fleet.topics.json", "tg_ephemeral.json"}
    for entry in safe_iterdir(directory):
        try:
            if entry.name in skip:
                continue
            path = entry / "meta.json" if safe_is_dir(entry) else entry
            if not safe_is_file(path) or not path.name.endswith(".json"):
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and (data.get("session") or data.get("label") or data.get("id")):
                data.setdefault("owner_user", owner or owner_user_for_path(path))
                data.setdefault("_meta_path", str(path))
                records.append(data)
        except (OSError, ValueError, TypeError):
            continue
    return records


def tag_owner(record: Dict[str, Any], path: Any = None) -> Dict[str, Any]:
    if record.get("owner_user"):
        return record
    if record.get("owner_uid") not in (None, ""):
        record["owner_user"] = owner_user_for_uid(record.get("owner_uid"))
    elif path is not None:
        record["owner_user"] = owner_user_for_path(path) or caller_user()
    else:
        record["owner_user"] = caller_user()
    return record


def foreground_session_dirs() -> List[Path]:
    dirs: List[Path] = []
    seen = set()
    env_dir = (os.environ.get("ATOOLS_SESSION_DIR") or "").strip()
    candidates = [Path(env_dir)] if env_dir else []
    home = Path(os.environ.get("HOME") or Path.home())
    candidates.extend([home / ".atools" / "arouter" / "sessions", Path("/var/log/atools/sessions")])
    if multi_uid_enabled():
        candidates.extend(h / ".atools" / "arouter" / "sessions" for _u, h, _i in discover_user_homes())
    for d in candidates:
        key = os.path.normpath(str(d))
        if key not in seen:
            seen.add(key)
            dirs.append(d)
    return dirs


def list_live_foreground_sessions() -> List[Dict[str, Any]]:
    live: List[Dict[str, Any]] = []
    seen = set()
    for directory in foreground_session_dirs():
        for rec in load_json_records(directory, caller_user()):
            name = str(rec.get("session") or rec.get("label") or rec.get("id") or "")
            if not name or name in seen:
                continue
            stem = Path(str(rec.get("_meta_path") or name)).stem
            if safe_is_file(directory / f"{stem}.exit") or safe_is_file(directory / f"{name}.exit"):
                continue
            mode = str(rec.get("mode") or "")
            pid = rec.get("pid")
            try:
                pid_n = int(pid)
            except (TypeError, ValueError):
                pid_n = 0
            if mode != "foreground" and pid_n <= 0:
                continue
            if not pid_alive(pid_n):
                continue
            seen.add(name)
            rec["_session_name"] = name
            live.append(rec)
    return live
