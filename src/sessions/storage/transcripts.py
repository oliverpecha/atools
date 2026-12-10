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

from sessions.storage.canonical import (
    execution_class_for_label,
    read_canonical_metadata,
    write_canonical_metadata,
)
from sessions.storage.primitives import (
    _UUID_RE,
    _scrub_sensitive_text,
    atomic_write_text,
    resolve_canonical_dir,
    utc_now_iso,
)

def _storage_facade():
    mod = sys.modules.get("sessions.storage")
    if mod is None:
        import sessions.storage as mod
    return mod


def export_goose_sqlite_to_transcript_jsonl(
    db_path: Path,
    engine_session_id: str,
    dest_jsonl: Path,
    *,
    canonical_id: str,
    provenance_source: str,
) -> bool:
    if not db_path.is_file() or db_path.is_symlink() or not engine_session_id:
        return False
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        srow = conn.execute(
            "SELECT id, name, working_dir, created_at, updated_at FROM sessions WHERE id = ? LIMIT 1",
            (engine_session_id,),
        ).fetchone()
        if not srow:
            conn.close()
            return False
        mrows = conn.execute(
            "SELECT id, role, content_json, metadata_json, created_timestamp FROM messages WHERE session_id = ? ORDER BY id ASC",
            (engine_session_id,),
        ).fetchall()
        conn.close()
    except Exception:
        return False

    lines: List[str] = []
    for mr in mrows:
        meta_j = {}
        if mr["metadata_json"]:
            try:
                meta_j = json.loads(mr["metadata_json"])
            except Exception:
                meta_j = {}
        if meta_j.get("turnContext") or meta_j.get("userVisible") is False:
            continue
        role = str(mr["role"] or "").lower()
        try:
            blocks = json.loads(mr["content_json"] or "[]")
        except Exception:
            blocks = []
        norm_blocks = []
        for b in (blocks if isinstance(blocks, list) else []):
            if not isinstance(b, dict):
                continue
            btype = str(b.get("type") or "")
            if btype == "text" and str(b.get("text") or "").strip():
                norm_blocks.append({"type": "text", "text": str(b["text"])})
            elif btype in ("thinking", "reasoning", "thought"):
                raw_th = str(b.get("thinking") or b.get("text") or b.get("content") or "").strip()
                if raw_th:
                    norm_blocks.append({"type": "thinking", "thinking": raw_th})
            elif btype in ("toolRequest", "tool_use", "tool_call"):
                tc = b.get("toolCall", b)
                if isinstance(tc, dict) and "value" in tc:
                    tc = tc["value"]
                t_name = tc.get("name", "Tool") if isinstance(tc, dict) else "Tool"
                t_in = tc.get("arguments", tc.get("input", {})) if isinstance(tc, dict) else {}
                norm_blocks.append({"type": "tool_use", "name": t_name, "input": t_in})
        if not norm_blocks:
            continue
        entry = {
            "role": "user" if role in ("user", "human") else "assistant",
            "message": {"content": norm_blocks},
            "provenance": {
                "canonical_id": canonical_id,
                "engine": "goose",
                "engine_session_id": engine_session_id,
                "source_db": provenance_source,
                "message_id": mr["id"],
            },
        }
        lines.append(json.dumps(entry, ensure_ascii=False))

    atomic_write_text(dest_jsonl, _scrub_sensitive_text(("\n".join(lines) + "\n") if lines else ""), mode=0o600)
    return True

def discover_proven_cursor_native_id_from_proc(session_label: str) -> Optional[str]:
    if not session_label or not _storage_facade().shutil.which("tmux"):
        return None
    try:
        import subprocess
        res = subprocess.run(
            ["tmux", "list-panes", "-t", session_label, "-F", "#{pane_pid}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=2,
        )
        if res.returncode != 0:
            return None
        root_pids = {int(x) for x in res.stdout.split() if x.isdigit()}
    except Exception:
        return None
    if not root_pids:
        return None

    found_uuids: set[str] = set()
    try:
        all_pids = [int(p) for p in os.listdir("/proc") if p.isdigit()]
    except Exception:
        return None

    parent_map: Dict[int, int] = {}
    for pid in all_pids:
        try:
            stat_txt = Path(f"/proc/{pid}/stat").read_text()
            rest = stat_txt[stat_txt.rfind(")") + 2 :].split()
            parent_map[pid] = int(rest[1])
        except Exception:
            continue

    def _under_pane(pid: int) -> bool:
        cur: Optional[int] = pid
        seen = set()
        for _ in range(40):
            if cur is None or cur in seen or cur <= 1:
                return False
            if cur in root_pids:
                return True
            seen.add(cur)
            cur = parent_map.get(cur)
        return False

    for pid in all_pids:
        if not _under_pane(pid):
            continue
        fd_dir = Path(f"/proc/{pid}/fd")
        try:
            for fd_name in os.listdir(fd_dir):
                try:
                    target = os.readlink(str(fd_dir / fd_name))
                except Exception:
                    continue
                if "agent-transcripts" in target or "/chats/" in target:
                    m = _UUID_RE.search(target)
                    if m:
                        found_uuids.add(m.group(0).lower())
        except Exception:
            pass
    if len(found_uuids) == 1:
        return next(iter(found_uuids))
    return None

def sync_session_transcript_artifact(canonical_id: str) -> Optional[Path]:
    sdir = _storage_facade().resolve_canonical_dir(canonical_id, create=False)
    if not (sdir / "meta.json").is_file():
        return None
    meta = _storage_facade().read_canonical_metadata(sdir, strict=False)
    engine = str(meta.get("engine") or "").lower()
    native_id = str(meta.get("engine_session_id") or "").strip()
    if native_id == canonical_id:
        native_id = ""
    label = str(meta.get("label") or meta.get("session") or "").strip()
    exec_class = str(meta.get("execution_class") or execution_class_for_label(label, engine))
    tpath = sdir / "transcript.jsonl"
    artifacts = dict(meta.get("artifacts") or {})

    if engine == "goose":
        if exec_class == "L2":
            pod_root = os.environ.get("ATOOLS_PODS_ROOT", "/var/lib/atools/pods")
            db_path = Path(artifacts.get("pod_db") or f"{pod_root}/{label}/home/.local/share/goose/sessions/sessions.db")
        else:
            custom_db = os.environ.get("GOOSE_SESSIONS_DB")
            db_path = Path(custom_db) if custom_db else (Path.home() / ".local" / "share" / "goose" / "sessions" / "sessions.db")

        if not native_id and db_path.is_file():
            try:
                conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.0)
                rows = conn.execute(
                    "SELECT id FROM sessions WHERE id = ? OR name = ?",
                    (canonical_id, canonical_id),
                ).fetchall()
                conn.close()
                if len(rows) == 1 and rows[0][0]:
                    native_id = str(rows[0][0])
                    meta["engine_session_id"] = native_id
                    meta["chat_id"] = native_id
                    meta["session_id"] = native_id
            except Exception:
                pass

        if native_id and db_path.is_file():
            if _storage_facade().export_goose_sqlite_to_transcript_jsonl(
                db_path, native_id, tpath, canonical_id=canonical_id, provenance_source=str(db_path)
            ):
                artifacts["transcript_state"] = "exported"
                artifacts["transcript_source"] = f"sqlite://{db_path}#session_id={native_id}"
                artifacts["transcript_jsonl"] = str(tpath)
                meta["artifacts"] = artifacts
                meta["updated_at"] = utc_now_iso()
                _storage_facade().write_canonical_metadata(canonical_id, meta)
                return tpath

        artifacts["transcript_state"] = "unavailable_in_sqlite" if not native_id else "sqlite_source_only"
        artifacts["transcript_source"] = str(db_path)
        meta["artifacts"] = artifacts
        _storage_facade().write_canonical_metadata(canonical_id, meta)
        return tpath if tpath.is_file() else None

    if engine in ("grok", "grok-cli"):
        from sessions.storage.grok import (
            discover_proven_grok_native_id_from_proc,
            find_grok_transcript_file,
        )
        if not native_id:
            proven_uid = discover_proven_grok_native_id_from_proc(label)
            if proven_uid:
                native_id = proven_uid
                meta["engine_session_id"] = native_id
                meta["chat_id"] = native_id
                meta["session_id"] = native_id

        if native_id:
            gf = find_grok_transcript_file(native_id)
            if gf is not None and gf.is_file():
                try:
                    if gf.suffix == ".sqlite":
                        from sessions.storage.grok import export_grok_sqlite_to_jsonl
                        raw_text = export_grok_sqlite_to_jsonl(gf)
                    else:
                        raw_text = gf.read_text(encoding="utf-8", errors="replace")
                    if not raw_text.strip():
                        raise OSError("empty grok transcript")
                    atomic_write_text(tpath, _scrub_sensitive_text(raw_text), mode=0o600)
                    artifacts["transcript_state"] = "exported"
                    artifacts["transcript_source"] = str(gf)
                    artifacts["transcript_jsonl"] = str(tpath)
                    meta["artifacts"] = artifacts
                    meta["updated_at"] = utc_now_iso()
                    _storage_facade().write_canonical_metadata(canonical_id, meta)
                    return tpath
                except OSError:
                    pass

        artifacts["transcript_state"] = "exported" if tpath.is_file() else "unavailable_unverified_native_id"
        artifacts["transcript_source"] = artifacts.get("transcript_source") or "grok_session_store"
        meta["artifacts"] = artifacts
        _storage_facade().write_canonical_metadata(canonical_id, meta)
        return tpath if tpath.is_file() else None

    if engine in ("cursor", "cursor-agent"):
        if not native_id:
            proven_uid = _storage_facade().discover_proven_cursor_native_id_from_proc(label)
            if proven_uid:
                native_id = proven_uid
                meta["engine_session_id"] = native_id
                meta["chat_id"] = native_id
                meta["session_id"] = native_id

        if native_id:
            for cf in _storage_facade().get_unique_session_files():
                if Path(cf).parent.name.lower() == native_id.lower():
                    _storage_facade().shutil.copy2(cf, tpath)
                    os.chmod(tpath, 0o600)
                    artifacts["transcript_state"] = "exported"
                    artifacts["transcript_source"] = str(cf)
                    artifacts["transcript_jsonl"] = str(tpath)
                    meta["artifacts"] = artifacts
                    meta["updated_at"] = utc_now_iso()
                    _storage_facade().write_canonical_metadata(canonical_id, meta)
                    return tpath

        artifacts["transcript_state"] = "exported" if tpath.is_file() else "unavailable_unverified_native_id"
        artifacts["transcript_source"] = artifacts.get("transcript_source") or "cursor_agent_store"
        meta["artifacts"] = artifacts
        _storage_facade().write_canonical_metadata(canonical_id, meta)
        return tpath if tpath.is_file() else None

    artifacts["transcript_state"] = "exported" if tpath.is_file() else "unavailable_engine_unsupported"
    artifacts["transcript_source"] = f"engine:{engine}:console_only"
    meta["artifacts"] = artifacts
    _storage_facade().write_canonical_metadata(canonical_id, meta)
    return tpath if tpath.is_file() else None
