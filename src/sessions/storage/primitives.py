from __future__ import annotations

import argparse
import datetime
import glob
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import core.config as core_cfg

def _storage_facade():
    mod = sys.modules.get("sessions.storage")
    if mod is None:
        import sessions.storage as mod
    return mod


_INITIAL_TRANSCRIPTS_GLOB = core_cfg.TRANSCRIPTS_GLOB

TRANSCRIPTS_GLOB = _INITIAL_TRANSCRIPTS_GLOB

SCHEMA_VERSION = 1

DEFAULT_SESSIONS_ROOT = "/var/log/atools/sessions"

VALID_STATUSES = frozenset({
    "running",
    "completed",
    "failed",
    "timed_out",
    "interrupted",
})

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

_GOOSE_ID_RE = re.compile(r"^20\d{6}_\d+$")

_UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.I,
)

class StorageContractError(RuntimeError):
    """Raised when canonical session storage validation or integrity fails."""

class AmbiguousSessionError(StorageContractError):
    """Raised when a target prefix or label matches multiple distinct sessions."""

def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def epoch_to_utc_iso(ts: Any) -> str:
    if isinstance(ts, str) and ts.strip():
        s = ts.strip()
        try:
            f = float(s)
            return datetime.datetime.fromtimestamp(f, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            return s
    if isinstance(ts, (int, float)):
        return datetime.datetime.fromtimestamp(float(ts), tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return utc_now_iso()

def parse_utc_to_epoch(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return float(val) if val < 1e11 else float(val) / 1000.0
    s = str(val).strip()
    if not s:
        return None
    try:
        f = float(s)
        return f if f < 1e11 else f / 1000.0
    except ValueError:
        pass
    try:
        return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            dt = datetime.datetime.strptime(s[:19], fmt).replace(tzinfo=datetime.timezone.utc)
            return dt.timestamp()
        except Exception:
            pass
    return None

def is_legacy_flat_test_mode() -> bool:
    """True when unit tests explicitly set ATOOLS_SESSION_DIR."""
    return bool(os.environ.get("ATOOLS_SESSION_DIR"))

def _arouter_config_path() -> Path:
    raw = os.environ.get("ATOOLS_CONFIG") or os.environ.get("ATOOLS_ROUTER_CONFIG")
    if raw:
        return Path(os.path.expanduser(str(raw).strip()))
    home = (os.environ.get("HOME") or "").strip()
    if home:
        return Path(os.path.expanduser(home)) / ".atools" / "arouter" / "config.json"
    return Path.home() / ".atools" / "arouter" / "config.json"


def _config_sessions_root() -> Optional[str]:
    """Read ``sessions_root`` from the active arouter config, ignoring missing/malformed JSON."""
    path = _arouter_config_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    raw = data.get("sessions_root")
    if raw is None:
        return None
    val = os.path.expanduser(str(raw).strip())
    return val or None


def get_sessions_root() -> Path:
    raw = (os.environ.get("ATOOLS_SESSIONS_ROOT") or "").strip()
    if not raw:
        facade_default = _storage_facade().DEFAULT_SESSIONS_ROOT
        if facade_default != DEFAULT_SESSIONS_ROOT:
            raw = str(facade_default)
        else:
            cfg_root = _config_sessions_root()
            if cfg_root:
                raw = cfg_root
            else:
                home = (os.environ.get("HOME") or "").strip().rstrip("/")
                if home and home != "/root":
                    raw = str(Path(home) / ".atools" / "sessions")
                elif os.geteuid() != 0:
                    xdg = (os.environ.get("XDG_STATE_HOME") or "").strip()
                    if xdg:
                        raw = str(Path(xdg) / "atools" / "sessions")
                    else:
                        raw = f"/tmp/atools-sessions-{os.geteuid()}"
                else:
                    raw = DEFAULT_SESSIONS_ROOT
    p = Path(raw)
    if p.exists() and p.is_symlink():
        raise StorageContractError(f"Sessions root must not be a symlink: {p}")
    return p


def get_telegram_audit_log_path() -> Path:
    raw = (os.environ.get("ATOOLS_TELEGRAM_AUDIT_LOG") or "").strip()
    if raw:
        return Path(os.path.expanduser(raw))
    root = _storage_facade().get_sessions_root()
    if root == Path(DEFAULT_SESSIONS_ROOT):
        return Path("/var/log/atools/telegram_wiretap.jsonl")
    return root / "telegram_wiretap.jsonl"

def ensure_sessions_root() -> Path:
    root = _storage_facade().get_sessions_root()
    if root.exists() and root.is_symlink():
        raise StorageContractError(f"Sessions root symlink rejected: {root}")
    old_umask = os.umask(0o077)
    try:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(root, 0o700)
    except OSError as exc:
        raise StorageContractError(f"Failed to secure sessions root {root} with mode 0700: {exc}") from exc
    finally:
        os.umask(old_umask)
    st_mode = stat.S_IMODE(os.lstat(root).st_mode)
    if st_mode != 0o700:
        raise StorageContractError(f"Sessions root {root} mode is {oct(st_mode)}, expected 0o700")
    return root.resolve()

def validate_identifier(raw_id: str, kind: str = "id") -> str:
    val = (raw_id or "").strip()
    if not val:
        raise StorageContractError(f"Empty session {kind} rejected")
    if "/" in val or "\\" in val or ".." in val or val in (".", ".."):
        raise StorageContractError(f"Path traversal or separator in {kind} rejected: {val!r}")
    if not _SAFE_ID_RE.fullmatch(val):
        raise StorageContractError(f"Invalid characters in {kind}: {val!r}")
    return val

def validate_label(raw_label: str) -> str:
    return validate_identifier(raw_label, kind="label")

def generate_canonical_id() -> str:
    return uuid.uuid4().hex

def resolve_canonical_dir(canonical_id: str, create: bool = False) -> Path:
    cid = validate_identifier(canonical_id, kind="canonical_id")
    root = _storage_facade().ensure_sessions_root() if create else _storage_facade().get_sessions_root()
    if root.exists():
        if root.is_symlink():
            raise StorageContractError(f"Sessions root is a symlink: {root}")
        root_resolved = root.resolve()
    else:
        root_resolved = root.resolve(strict=False)

    candidate = root / cid
    if candidate.exists() or candidate.is_symlink():
        st = os.lstat(candidate)
        if stat.S_ISLNK(st.st_mode):
            raise StorageContractError(f"Symlink session directory rejected: {candidate}")
        if not stat.S_ISDIR(st.st_mode):
            raise StorageContractError(f"Session path is not a directory: {candidate}")
        resolved = candidate.resolve()
        if resolved.parent != root_resolved:
            raise StorageContractError(f"Session directory escaped sessions root: {resolved}")
        return resolved

    if create:
        old_umask = os.umask(0o077)
        try:
            candidate.mkdir(parents=False, exist_ok=True, mode=0o700)
            os.chmod(candidate, 0o700)
            fd = os.open(str(root_resolved), os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            os.umask(old_umask)
        resolved = candidate.resolve()
        if resolved.parent != root_resolved:
            raise StorageContractError(f"Created session directory escaped root: {resolved}")
        return resolved

    return candidate

def _scrub_sensitive_text(text: str) -> str:
    if not text:
        return text
    s = re.sub(r"AIza[0-9A-Za-z_-]{20,}", "[REDACTED_SECRET]", text)
    s = re.sub(r"sk-[0-9A-Za-z_-]{20,}", "[REDACTED_SECRET]", s)
    s = re.sub(
        r"(?i)(GOOGLE_API_KEY|GEMINI_API_KEY|TOKEN|SECRET|PASSWORD)(\s*=\s*)[^\s]+",
        r"\1\2[REDACTED_SECRET]",
        s,
    )
    s = re.sub(
        r"(?i)(authorization:\s*bearer\s+)[A-Za-z0-9._~+/-]+=*",
        r"\1[REDACTED_SECRET]",
        s,
    )
    return s

def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    total = 0
    length = len(view)
    while total < length:
        written = os.write(fd, view[total:])
        if written <= 0:
            raise OSError("short write to file descriptor")
        total += written

def atomic_write_text(path: Path, content: str, mode: int = 0o600) -> None:
    parent = path.parent
    if parent.is_symlink():
        raise StorageContractError(f"Refusing atomic write into symlink parent: {parent}")
    parent.mkdir(parents=True, exist_ok=True)
    if path.exists() or path.is_symlink():
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            raise StorageContractError(f"Refusing to overwrite symlink file: {path}")

    old_umask = os.umask(0o077)
    tmp_path: Optional[Path] = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(parent))
        tmp_path = Path(tmp_name)
        try:
            os.fchmod(fd, mode)
            data = content.encode("utf-8")
            _write_all(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(str(tmp_path), str(path))
        tmp_path = None
        try:
            dir_fd = os.open(str(parent), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    finally:
        os.umask(old_umask)
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

def atomic_write_json(path: Path, payload: Dict[str, Any], mode: int = 0o600) -> None:
    serialized = json.dumps(payload, indent=2, sort_keys=False) + "\n"
    atomic_write_text(path, serialized, mode=mode)
