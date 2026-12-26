"""Resolve foreground/multi-UID session metadata and log files."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def foreground_meta_dirs() -> List[Path]:
    dirs: List[Path] = []
    seen = set()

    def _add(path: Path) -> None:
        key = os.path.normpath(str(path))
        if key not in seen:
            seen.add(key)
            dirs.append(path)

    env_dir = (os.environ.get("ATOOLS_SESSION_DIR") or "").strip()
    if env_dir:
        _add(Path(env_dir))
    home = Path(os.environ.get("HOME") or Path.home())
    _add(home / ".atools" / "arouter" / "sessions")
    _add(Path("/var/log/atools/sessions"))
    extra = (os.environ.get("ATOOLS_EXTRA_HOMES") or "").strip()
    if extra:
        for raw in extra.split(os.pathsep):
            if raw.strip():
                _add(Path(raw.strip()) / ".atools" / "arouter" / "sessions")
    if os.geteuid() == 0:
        try:
            import pwd
            for ent in pwd.getpwall():
                if ent.pw_dir:
                    _add(Path(ent.pw_dir) / ".atools" / "arouter" / "sessions")
        except Exception:
            pass
    return dirs


def load_foreground_metadata(session_name: str) -> Optional[Dict[str, Any]]:
    clean = (session_name or "").strip()
    if not clean:
        return None
    for directory in foreground_meta_dirs():
        path = directory / f"{clean}.json"
        try:
            if not _is_file(path):
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(data, dict):
            data.setdefault("_meta_path", str(path))
            data.setdefault("_meta_dir", str(directory))
            return data
    return None


def resolve_session_log_path(session_name: str, fallback: Path) -> Path:
    meta = load_foreground_metadata(session_name)
    if meta:
        hinted = str(meta.get("log_file") or "").strip()
        if hinted:
            hinted_path = Path(hinted)
            if _is_file(hinted_path) or not _is_file(fallback):
                return hinted_path
        meta_dir = Path(str(meta.get("_meta_dir") or Path(str(meta.get("_meta_path") or "")).parent))
        for cand in (meta_dir / f"{session_name}.log", meta_dir / session_name / "console.log"):
            if _is_file(cand):
                return cand
    for directory in foreground_meta_dirs():
        for cand in (directory / f"{session_name}.log", directory / session_name / "console.log"):
            if _is_file(cand):
                return cand
    return fallback
