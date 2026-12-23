"""Session deletion helpers for the asessions CLI (split out of sessions/cli.py)."""
import datetime
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.duration import (
    DURATION_CELL_W,
    duration_shows_seconds,
    duration_to_seconds,
    format_duration_cell,
)
from core.terminal import (
    C,
    clip_visible,
    get_wrap_width,
    pad_visible,
    physical_rows,
    visible_width,
    wrap_indent,
)
from sessions.storage import (
    AmbiguousSessionError,
    get_unique_session_files,
    get_all_engine_session_files,
    resolve_session_path,
    delete_sessions,
)
from sessions.reader import (
    get_session_meta,
    enrich_meta_from_transcript,
    format_pretty_utc,
    format_table_utc,
    format_table_clock,
    display_model,
    parse_embedded_timestamp,
    clean_text,
    load_all_session_names,
    find_session_name,
    pick_display_name,
)
from sessions.renderers import format_inline_md, render_markdown


class _CliProxy:
    """Resolve names through the sessions.cli module object at call time.

    The test-suite monkeypatches attributes on sessions.cli (e.g. show_session,
    load_all_session_names, resolve_session_path). Routing lookups through the
    cli module keeps those patches effective after cli.py was decomposed into
    focused submodules.
    """

    def __getattr__(self, name):
        import sessions.cli as _cli_mod

        return getattr(_cli_mod, name)


_cli = _CliProxy()

def _delete_goose_session_records(target_id: str) -> bool:
    """Deletes a Goose session from SQLite across known user locations."""
    import sqlite3, pathlib, os, re
    target = target_id.strip()
    if not target:
        return False
    candidates_id = [target]
    if re.fullmatch(r"\d{4}_\d+", target):
        candidates_id.append(f"2026{target}")
    elif re.fullmatch(r"20\d{6}_\d+", target):
        candidates_id.append(target[4:])

    custom_db = (os.environ.get("GOOSE_SESSIONS_DB") or "").strip()
    xdg_data = (os.environ.get("XDG_DATA_HOME") or "").strip()
    home_dir = pathlib.Path.home()
    if custom_db:
        db_paths = [pathlib.Path(custom_db)]
    else:
        db_paths = []
        if xdg_data:
            db_paths.extend([
                pathlib.Path(xdg_data) / "goose/sessions/sessions.db",
                pathlib.Path(xdg_data) / "goose/sessions.db",
            ])
        db_paths.extend([
            home_dir / ".local/share/goose/sessions/sessions.db",
            home_dir / ".local/share/goose/sessions.db",
        ])
        if not xdg_data and str(home_dir) == "/root":
            db_paths.extend([
                pathlib.Path("/home/atools_worker/.local/share/goose/sessions/sessions.db"),
                pathlib.Path("/home/atools_worker/.local/share/goose/sessions.db"),
            ])

    deleted = False
    seen_dbs = set()
    for db_file in db_paths:
        try:
            exists = db_file.is_file()
        except PermissionError:
            continue
        if db_file in seen_dbs or not exists:
            continue
        seen_dbs.add(db_file)
        try:
            conn = sqlite3.connect(str(db_file))
            cur = conn.cursor()
            tables = [t[0] for t in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
            for cid in candidates_id:
                if "sessions" in tables:
                    cur.execute("DELETE FROM sessions WHERE id = ? OR name = ?", (cid, cid))
                    if cur.rowcount > 0:
                        deleted = True
                if "messages" in tables:
                    cur.execute("DELETE FROM messages WHERE session_id = ?", (cid,))
                    if cur.rowcount > 0:
                        deleted = True
            conn.commit()
            conn.close()
        except Exception:
            pass
    return deleted


def _delete_confirm_message(session_id: str, query: str = "", active: bool = False) -> str:
    label = (session_id or "")[:8] or "session"
    q_disp = f' ("{query[:28]}...")' if query else ""
    if active:
        return (
            f"\r\033[2K\033[1;33m⚠️  Session '{label}' is still running. "
            f"Kill it and delete it{q_disp}? [y/N]: \033[0m"
        )
    return (
        f"\r\033[2K\033[1;33m⚠️  Are you sure you want to delete session '{label}'{q_disp}? [y/N]: \033[0m"
    )


def _delete_targets_for_item(item: Dict[str, Any]) -> List[str]:
    data = item.get("data") or {}
    targets: List[str] = []
    for key in ("chat_id", "full_id", "uuid"):
        val = str(data.get(key) or "").strip()
        if val and val not in targets:
            targets.append(val)
    sid = str(item.get("id") or data.get("session") or "").strip()
    if sid and sid not in targets:
        targets.append(sid)
    return targets


def kill_active_session_record(data: Dict[str, Any], kill_tmux=None) -> None:
    data = data or {}
    if data.get("source") == "agent" and data.get("pid"):
        try:
            os.kill(int(data["pid"]), 15)
        except ProcessLookupError:
            pass
        except Exception:
            pass
        return
    name = data.get("session")
    if not name:
        return
    if kill_tmux is None:
        from router.process import kill_session as kill_tmux
    kill_tmux(name)

