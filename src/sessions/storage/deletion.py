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

from sessions.storage.paths import (
    _first_user_query,
    _legacy_candidate_dirs,
    _session_meta_dir,
    get_unique_session_files,
)
from sessions.storage.primitives import (
    get_sessions_root,
    is_legacy_flat_test_mode,
)

def _storage_facade():
    mod = sys.modules.get("sessions.storage")
    if mod is None:
        import sessions.storage as mod
    return mod

def _storage_input(*args, **kwargs):
    fn = _storage_facade().__dict__.get("input")
    if fn is not None:
        return fn(*args, **kwargs)
    return input(*args, **kwargs)


def delete_sessions(targets: List[str], dry_run: bool = False, force: bool = False) -> int:
    try:
        from sessions.cli import _delete_goose_session_records
    except Exception:
        _delete_goose_session_records = lambda _x: False

    sess_root = _storage_facade().get_sessions_root()
    meta_dirs = _storage_facade()._legacy_candidate_dirs()
    log_dirs = [
        Path.home() / ".atools" / "logs",
        Path.home() / ".cursor" / "logs",
    ]

    matched_artifacts = []
    extra_labels = set()

    if not _storage_facade().is_legacy_flat_test_mode() and sess_root.is_dir() and not sess_root.is_symlink():
        for sdir in sorted(sess_root.iterdir()):
            if not sdir.is_dir() or sdir.is_symlink():
                continue
            mfile = sdir / "meta.json"
            mdata = {}
            if mfile.is_file():
                try:
                    mdata = json.loads(mfile.read_text(encoding="utf-8"))
                except Exception:
                    mdata = {}
            s_id = str(mdata.get("id") or sdir.name).strip()
            s_sid = str(mdata.get("engine_session_id") or mdata.get("session_id") or "").strip()
            s_cid = str(mdata.get("chat_id") or "").strip()
            s_lbl = str(mdata.get("label") or mdata.get("session") or "").strip()
            for t in targets:
                ct = str(t).strip()
                if not ct:
                    continue
                if (
                    ct in (sdir.name, s_id, s_sid, s_cid, s_lbl)
                    or sdir.name.startswith(ct)
                    or (s_id and s_id.startswith(ct))
                ):
                    if sdir not in matched_artifacts:
                        matched_artifacts.append(sdir)
                    for item_val in (s_lbl, s_sid, s_cid, s_id):
                        if item_val:
                            extra_labels.add(item_val)
                    break

    if not dry_run:
        for item in list(targets) + list(extra_labels):
            _delete_goose_session_records(str(item))

    for t in list(targets) + list(extra_labels):
        clean_t = str(t).strip()
        if not clean_t:
            continue
        for md in meta_dirs:
            if not md.is_dir() or md == sess_root:
                continue
            for f in md.glob(clean_t + "*"):
                if f.name not in ("topics.json", "arouter-fleet.topics.json", "tg_ephemeral.json") and f not in matched_artifacts:
                    matched_artifacts.append(f)
        for ld in log_dirs:
            if not ld.is_dir() or ld == sess_root:
                continue
            for f in ld.glob(clean_t + "*"):
                if f not in matched_artifacts:
                    matched_artifacts.append(f)

    if matched_artifacts:
        if not force:
            print("Artifacts to delete (" + str(len(matched_artifacts)) + "):")
            for a in matched_artifacts:
                print("  " + str(a))
            try:
                ans = _storage_input("Proceed? [y/N]: ").strip().lower()
                if ans not in ("y", "yes"):
                    print("Aborted.")
                    return 0
            except (KeyboardInterrupt, EOFError):
                print(chr(10) + "Aborted.")
                return 0
        deleted_cnt = 0
        for a in matched_artifacts:
            if dry_run:
                print("[DRY-RUN] Would remove: " + str(a))
                deleted_cnt += 1
            else:
                try:
                    if a.is_file() or a.is_symlink():
                        a.unlink()
                    elif a.is_dir():
                        _storage_facade().shutil.rmtree(a)
                    deleted_cnt += 1
                except Exception as e:
                    print("Error deleting " + str(a) + ": " + str(e))
        print("✅ Removed " + str(deleted_cnt) + " session artifact(s).")

    files = _storage_facade().get_unique_session_files()
    resolved_ids = set()

    for t in targets:
        clean = t.strip()
        if clean.isdigit():
            idx = int(clean)
            if 1 <= idx <= len(files):
                resolved_ids.add(Path(files[idx - 1]).parent.name)
                continue
        matches = [Path(f).parent.name for f in files if clean.lower() in Path(f).parent.name.lower()]
        if matches:
            resolved_ids.add(matches[0])
        else:
            resolved_ids.add(clean)

    all_target_dirs = []
    total_bytes = 0

    for uid in sorted(resolved_ids):
        short = uid[:8]
        _ch = (_storage_facade().os.environ.get("ATOOLS_CURSOR_HOME") or _storage_facade().os.path.join(_storage_facade().os.path.expanduser("~"), ".cursor")).rstrip("/")
        t_dirs = _storage_facade().glob.glob(_ch + "/projects/*/agent-transcripts/*" + short + "*")
        c_dirs = _storage_facade().glob.glob(_ch + "/chats/*/*" + short + "*")
        found = sorted(set(t_dirs + c_dirs))
        for d in found:
            size = sum(f.stat().st_size for f in Path(d).rglob("*") if f.is_file())
            total_bytes += size
            all_target_dirs.append((short, d, size))

    if not all_target_dirs:
        if not matched_artifacts:
            print("⚠️ No matching session directories found for the specified IDs.")
        return len(matched_artifacts)

    print(chr(10) + "Found " + str(len(all_target_dirs)) + " directories across " + str(len(resolved_ids)) + " session target(s):")
    for short, d, size in all_target_dirs:
        print("  [" + short + "] " + d + " (" + str(round(size / 1024, 1)) + " KB)")
    print(chr(10) + "Total reclaimable space: " + f"{total_bytes / (1024 * 1024):.2f}" + " MB")

    if dry_run:
        print(chr(10) + "[DRY RUN] No directories were deleted.")
        return 0

    if not force:
        try:
            confirm = _storage_input(chr(10) + "Permanently delete " + str(len(all_target_dirs)) + " session directories? [y/N]: ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            print(chr(10) + "Aborted.")
            return 0
        if confirm not in ("y", "yes"):
            print("Aborted.")
            return 0

    names_to_drop = _storage_facade()._arouter_names_for_uuids(resolved_ids)

    deleted = 0
    for short, d, _ in all_target_dirs:
        try:
            if os.path.isdir(d):
                _storage_facade().shutil.rmtree(d, ignore_errors=True)
                print("🗑️  Deleted: " + d)
                deleted += 1
        except Exception as e:
            print("⚠️ Error deleting " + d + ": " + str(e))

    meta_deleted = _storage_facade()._delete_arouter_metadata_names(names_to_drop)
    if meta_deleted:
        print("🗑️  Removed " + str(meta_deleted) + " arouter metadata artifact(s).")

    print(chr(10) + "✅ Cleaned " + str(deleted) + " directories (" + f"{total_bytes / (1024 * 1024):.2f}" + " MB freed).")
    return deleted + len(matched_artifacts)

def _arouter_names_for_uuids(resolved_ids: set) -> set:
    from sessions.reader import (
        load_all_session_names,
        find_session_name,
        get_session_meta,
        enrich_meta_from_transcript,
    )

    wanted = {uid.lower() for uid in resolved_ids}
    wanted_shorts = {uid[:8].lower() for uid in resolved_ids}
    names_to_drop = set()

    records = load_all_session_names()
    for p in _storage_facade().get_unique_session_files():
        full_id = Path(p).parent.name
        short = full_id[:8].lower()
        if short not in wanted_shorts and full_id.lower() not in wanted:
            continue
        meta = enrich_meta_from_transcript(get_session_meta(short), p)
        query = _storage_facade()._first_user_query(p)
        name = find_session_name(meta, query, records)
        if name:
            names_to_drop.add(name)

    for uid in resolved_ids:
        clean = uid.strip()
        if (Path(_storage_facade()._session_meta_dir()) / f"{clean}.json").is_file():
            names_to_drop.add(clean)

    return names_to_drop

def _delete_arouter_metadata_names(names_to_drop: set) -> int:
    removed = 0
    meta_dir = Path(_storage_facade()._session_meta_dir())
    for name in sorted(names_to_drop):
        for suffix in (".json", ".exit", ".exit.tmp", ".run.sh", ".boot.sh"):
            path = meta_dir / f"{name}{suffix}"
            try:
                if path.exists():
                    path.unlink()
                    removed += 1
                    print(f"🗑️  Deleted: {path}")
            except Exception as e:
                print(f"⚠️ Error deleting {path}: {e}")
    return removed
