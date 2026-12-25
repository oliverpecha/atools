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

from sessions.storage.primitives import (
    AmbiguousSessionError,
    SCHEMA_VERSION,
    StorageContractError,
    VALID_STATUSES,
    atomic_write_json,
    atomic_write_text,
    epoch_to_utc_iso,
    generate_canonical_id,
    get_sessions_root,
    is_legacy_flat_test_mode,
    parse_utc_to_epoch,
    resolve_canonical_dir,
    utc_now_iso,
    validate_identifier,
    validate_label,
)

def _storage_facade():
    mod = sys.modules.get("sessions.storage")
    if mod is None:
        import sessions.storage as mod
    return mod


def execution_class_for_label(label: str, engine: str = "", parent_id: Optional[str] = None) -> str:
    """Isolation class from the -L{n} suffix only.

    ``parent_id`` is provenance (who spawned this session). It must not force L2
    pod/class: Goose systemd isolation keys off ``*-L2`` in ``engines/goose.sh``.
    Telegram still suppresses extra Forum Topics for children via ``parent_id``
    in ``telegram_transmit_allowed``.
    """
    _ = (engine, parent_id)
    from core.labels import label_depth_level

    level = label_depth_level(label)
    if level is not None and level >= 2:
        return "L2"
    return "L1"

def status_from_exit_code(exit_code: Optional[int], current_status: str = "running") -> str:
    if exit_code is None:
        return current_status if current_status in VALID_STATUSES else "running"
    code = int(exit_code)
    if code == 0:
        return "completed"
    if code in (124, 137):
        return "timed_out"
    if code in (129, 130, 143):
        return "interrupted"
    return "failed"

def build_canonical_metadata(
    canonical_id: str,
    label: str,
    engine: str,
    tier: str,
    model: str,
    cwd: str,
    *,
    parent_id: Optional[str] = None,
    engine_session_id: Optional[str] = None,
    status: str = "running",
    exit_code: Optional[int] = None,
    created_at: Optional[str] = None,
    updated_at: Optional[str] = None,
    existing: Optional[Dict[str, Any]] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    cid = validate_identifier(canonical_id, "canonical_id")
    lbl = validate_label(label or cid)
    base = dict(existing or {})
    extra = dict(extra or {})

    now_iso = utc_now_iso()
    c_iso = created_at or base.get("created_at") or (
        epoch_to_utc_iso(base["start_time"]) if base.get("start_time") else now_iso
    )
    u_iso = updated_at or now_iso
    start_epoch = parse_utc_to_epoch(base.get("start_time")) or parse_utc_to_epoch(c_iso) or time.time()

    eff_parent = parent_id or extra.get("parent_id") or base.get("parent_id")
    exec_class = str(
        extra.pop("execution_class", None)
        or base.get("execution_class")
        or execution_class_for_label(lbl, engine, parent_id=eff_parent)
    )

    eng_norm = str(engine or base.get("engine") or "grok").strip().lower()
    native_id = (
        engine_session_id
        or extra.get("engine_session_id")
        or extra.get("chat_id")
        or base.get("engine_session_id")
        or base.get("chat_id")
        or None
    )
    if native_id == cid and not extra.get("engine_session_id"):
        native_id = None

    final_exit = exit_code if exit_code is not None else base.get("exit_code")
    if status == "running":
        final_exit = None
    norm_status = status if (status in VALID_STATUSES and status != "running") else status_from_exit_code(final_exit, status)

    sdir = _storage_facade().get_sessions_root() / cid
    artifacts = dict(base.get("artifacts") or {})
    artifacts.update({
        "execution_class": exec_class,
        "meta_json": str(sdir / "meta.json"),
        "console_log": str(sdir / "console.log"),
        "exit_code_file": str(sdir / "exit.code"),
        "transcript_jsonl": str(sdir / "transcript.jsonl"),
        "transcript_state": artifacts.get("transcript_state") or "pending",
        "transcript_source": artifacts.get("transcript_source") or None,
    })
    if exec_class == "L2":
        artifacts["authoritative_log"] = str(sdir / "authoritative.log")
        artifacts["digest_txt"] = str(sdir / "digest.txt")
        pod_root = os.environ.get("ATOOLS_PODS_ROOT", "/var/lib/atools/pods")
        pod_db = f"{pod_root}/{lbl}/home/.local/share/goose/sessions/sessions.db"
        artifacts.setdefault("pod_db", pod_db)

    if "artifacts" in extra and isinstance(extra["artifacts"], dict):
        artifacts.update(extra.pop("artifacts"))

    meta: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "id": cid,
        "label": lbl,
        "session": lbl,
        "name": str(extra.get("name") or base.get("name") or lbl),
        "parent_id": parent_id if parent_id is not None else base.get("parent_id"),
        "engine": eng_norm,
        "provider": (
            str(extra.get("provider") or base.get("provider") or "").strip()
            or (
                str(model or base.get("model") or "").split(":", 1)[0].strip().lower()
                if ":" in str(model or base.get("model") or "")
                and str(model or base.get("model") or "").split(":", 1)[0].strip().lower()
                in ("nvidia", "google", "openrouter", "anthropic", "openai", "native")
                else ("native" if eng_norm in ("grok", "cursor", "claude", "codex", "agy") else "")
            )
        ),
        "engine_session_id": native_id,
        "chat_id": native_id or "",
        "session_id": native_id or cid,
        "execution_class": exec_class,
        "tier": str(tier or base.get("tier") or "auto"),
        "model": str(model or base.get("model") or "auto"),
        "status": norm_status,
        "created_at": c_iso,
        "updated_at": u_iso,
        "start_time": start_epoch,
        "cwd": str(cwd or base.get("cwd") or os.getcwd()),
        "exit_code": final_exit,
        "log_file": str(sdir / "console.log"),
        "artifacts": artifacts,
    }
    for k, v in base.items():
        if k not in meta:
            meta[k] = v
    for k, v in extra.items():
        if k not in ("id", "schema_version"):
            meta[k] = v
    if meta.get("engine_session_id"):
        meta["chat_id"] = meta["engine_session_id"]
        meta["session_id"] = meta["engine_session_id"]
    return meta

def validate_metadata_dict(data: Any, strict: bool = False, expected_dir_name: Optional[str] = None) -> Dict[str, Any]:
    if not isinstance(data, dict):
        raise StorageContractError("Metadata payload is not a JSON object")
    cid = str(data.get("id") or "").strip()
    if not cid:
        raise StorageContractError("Metadata missing required 'id'")
    validate_identifier(cid, "id")
    if expected_dir_name and cid != expected_dir_name:
        raise StorageContractError(
            f"Canonical directory name '{expected_dir_name}' does not match meta.json id '{cid}'"
        )
    if strict:
        required = (
            "schema_version", "id", "label", "parent_id", "engine",
            "engine_session_id", "tier", "model", "status",
            "created_at", "updated_at", "cwd", "exit_code", "artifacts",
        )
        missing = [k for k in required if k not in data]
        if missing:
            raise StorageContractError(f"Metadata missing required keys: {missing}")
        if data["status"] not in VALID_STATUSES:
            raise StorageContractError(f"Invalid metadata status: {data['status']!r}")
    return data

def read_canonical_metadata(session_dir_or_id: Path | str, strict: bool = False) -> Dict[str, Any]:
    if isinstance(session_dir_or_id, Path):
        sdir = session_dir_or_id
    else:
        sdir = _storage_facade().resolve_canonical_dir(str(session_dir_or_id), create=False)
    if sdir.is_symlink():
        raise StorageContractError(f"Symlink session directory rejected: {sdir}")
    mfile = sdir / "meta.json"
    if mfile.is_symlink():
        raise StorageContractError(f"Symlink meta.json rejected: {mfile}")
    if not mfile.is_file():
        raise StorageContractError(f"meta.json not found in {sdir}")
    try:
        raw = json.loads(mfile.read_text(encoding="utf-8"))
    except Exception as exc:
        raise StorageContractError(f"Corrupt meta.json in {sdir}: {exc}") from exc
    return validate_metadata_dict(raw, strict=strict, expected_dir_name=sdir.name)

def write_canonical_metadata(canonical_id: str, meta: Dict[str, Any]) -> Path:
    sdir = _storage_facade().resolve_canonical_dir(canonical_id, create=True)
    validate_metadata_dict(meta, strict=True, expected_dir_name=sdir.name)
    mfile = sdir / "meta.json"
    atomic_write_json(mfile, meta, mode=0o600)
    return mfile

def record_canonical_exit(
    canonical_id: str,
    exit_code: int,
    *,
    status: Optional[str] = None,
    overwrite: bool = True,
    extra_updates: Optional[Dict[str, Any]] = None,
) -> Path:
    sdir = _storage_facade().resolve_canonical_dir(canonical_id, create=True)
    exit_file = sdir / "exit.code"
    if not overwrite and exit_file.is_file():
        try:
            txt = exit_file.read_text(encoding="utf-8").strip()
            if re.fullmatch(r"[0-9]+\Z", txt):
                return exit_file
        except Exception:
            pass

    code_int = int(exit_code)
    atomic_write_text(exit_file, f"{code_int}\n", mode=0o600)

    mfile = sdir / "meta.json"
    if mfile.is_file():
        meta = _storage_facade().read_canonical_metadata(sdir, strict=False)
        norm_status = status if (status and status in VALID_STATUSES) else status_from_exit_code(code_int)
        meta["exit_code"] = code_int
        meta["status"] = norm_status
        meta["updated_at"] = utc_now_iso()
        if extra_updates:
            for k, v in extra_updates.items():
                if k == "artifacts" and isinstance(v, dict):
                    meta.setdefault("artifacts", {}).update(v)
                else:
                    meta[k] = v
        meta = build_canonical_metadata(
            canonical_id=str(meta.get("id") or canonical_id),
            label=str(meta.get("label") or meta.get("session") or canonical_id),
            engine=str(meta.get("engine") or "grok"),
            tier=str(meta.get("tier") or "auto"),
            model=str(meta.get("model") or "auto"),
            cwd=str(meta.get("cwd") or os.getcwd()),
            parent_id=meta.get("parent_id"),
            engine_session_id=meta.get("engine_session_id"),
            status=norm_status,
            exit_code=code_int,
            created_at=meta.get("created_at"),
            updated_at=meta["updated_at"],
            existing=meta,
        )
        atomic_write_json(mfile, meta, mode=0o600)
    return exit_file

def list_canonical_sessions(include_invalid: bool = False) -> List[Dict[str, Any]]:
    if _storage_facade().is_legacy_flat_test_mode():
        return []
    root = _storage_facade().get_sessions_root()
    try:
        if not root.exists():
            return []
        if root.is_symlink():
            raise StorageContractError(f"Sessions root is a symlink: {root}")
        root_res = root.resolve()
        entries = sorted(root.iterdir())
    except OSError:
        return []
    items: List[Tuple[float, Dict[str, Any]]] = []
    for entry in entries:
        try:
            st = os.lstat(entry)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                continue
            if entry.resolve().parent != root_res:
                continue
            mfile = entry / "meta.json"
            if not mfile.is_file() or mfile.is_symlink():
                continue
            meta = _storage_facade().read_canonical_metadata(entry, strict=False)
            meta["_canonical_dir"] = str(entry)
            ec_file = entry / "exit.code"
            if ec_file.is_file() and not ec_file.is_symlink():
                try:
                    ec_txt = ec_file.read_text(encoding="utf-8").strip()
                    if re.fullmatch(r"[0-9]+\Z", ec_txt):
                        ec_val = int(ec_txt)
                        if meta.get("exit_code") != ec_val or meta.get("status") in ("running", "finished"):
                            meta["exit_code"] = ec_val
                            if meta.get("status") != "failed":
                                meta["status"] = status_from_exit_code(ec_val)
                except Exception:
                    pass
            elif meta.get("status") == "finished":
                r_ec = meta.get("runner_exit", 0)
                meta["status"] = status_from_exit_code(r_ec)
            ts = (
                parse_utc_to_epoch(meta.get("updated_at"))
                or parse_utc_to_epoch(meta.get("created_at"))
                or parse_utc_to_epoch(meta.get("start_time"))
                or float(st.st_mtime)
            )
            items.append((float(ts or 0.0), meta))
        except Exception:
            if include_invalid:
                raise
            continue
    items.sort(key=lambda x: x[0], reverse=True)
    return [x[1] for x in items]

def find_canonical_session(
    identifier: str,
    *,
    name_only: bool = False,
    allow_latest_for_label: bool = False,
) -> Optional[Dict[str, Any]]:
    target = (identifier or "").strip()
    if not target:
        return None
    sessions = _storage_facade().list_canonical_sessions()
    if not sessions:
        return None

    if not name_only:
        exact_id = [s for s in sessions if s.get("id") == target]
        if len(exact_id) == 1:
            return exact_id[0]

        exact_native = [
            s for s in sessions
            if str(s.get("engine_session_id") or "") == target
            or (str(s.get("chat_id") or "") == target and target != s.get("id"))
        ]
        if len(exact_native) == 1:
            return exact_native[0]
        if len(exact_native) > 1:
            if allow_latest_for_label:
                return exact_native[0]
            raise AmbiguousSessionError(
                f"Ambiguous engine_session_id '{target}' matches {len(exact_native)} canonical sessions"
            )

    exact_label = [
        s for s in sessions
        if str(s.get("label") or "") == target or str(s.get("session") or "") == target
    ]
    if len(exact_label) == 1:
        return exact_label[0]
    if len(exact_label) > 1:
        if allow_latest_for_label:
            return exact_label[0]
        raise AmbiguousSessionError(
            f"Ambiguous label '{target}' matches {len(exact_label)} canonical sessions: "
            + ", ".join(str(x.get("id"))[:12] for x in exact_label[:5])
        )

    if not name_only and len(target) >= 4:
        t_low = target.lower()
        prefix_matches = [
            s for s in sessions
            if str(s.get("id") or "").lower().startswith(t_low)
            or str(s.get("engine_session_id") or "").lower().startswith(t_low)
        ]
        if len(prefix_matches) == 1:
            return prefix_matches[0]
        if len(prefix_matches) > 1:
            raise AmbiguousSessionError(
                f"Ambiguous session prefix '{target}' matches {len(prefix_matches)} sessions"
            )

    return None

def get_or_create_canonical_session_for_spawn(
    session_name: str,
    tier: str,
    model: str,
    engine: str,
    cwd: str,
    *,
    keep_log: bool = False,
    extra: Optional[Dict[str, Any]] = None,
) -> Tuple[str, Path, Dict[str, Any]]:
    extra = dict(extra or {})
    explicit_cid = str(extra.pop("canonical_id", None) or os.environ.get("ATOOLS_CANONICAL_ID") or "").strip()
    existing_meta: Optional[Dict[str, Any]] = None

    if explicit_cid:
        cid = validate_identifier(explicit_cid, "canonical_id")
        sdir = _storage_facade().resolve_canonical_dir(cid, create=True)
        if (sdir / "meta.json").is_file():
            cand_meta = _storage_facade().read_canonical_metadata(sdir, strict=False)
            cand_label = str(cand_meta.get("label") or cand_meta.get("session") or "").strip()
            if cand_label and session_name and cand_label != session_name and not (keep_log or extra.get("resumed_from")):
                # Inherited ATOOLS_CANONICAL_ID from parent L1 session while spawning a distinct child L2 session
                extra.setdefault("parent_id", cid)
                explicit_cid = ""
                existing_prev = _storage_facade().find_canonical_session(session_name, allow_latest_for_label=False)
                if existing_prev and existing_prev.get("status") == "running" and existing_prev.get("exit_code") is None:
                    existing_meta = existing_prev
                    cid = str(existing_prev.get("id"))
                else:
                    cid = generate_canonical_id()
            else:
                existing_meta = cand_meta
    elif keep_log or extra.get("resumed_from"):
        resumed_target = str(extra.get("resumed_from") or session_name).strip()
        existing_meta = (
            _storage_facade().find_canonical_session(resumed_target, allow_latest_for_label=False)
            or _storage_facade().find_canonical_session(session_name, allow_latest_for_label=False)
        )
        if existing_meta:
            cid = str(existing_meta["id"])
        else:
            cid = generate_canonical_id()
    else:
        cid = generate_canonical_id()

    sdir = _storage_facade().resolve_canonical_dir(cid, create=True)
    meta = build_canonical_metadata(
        canonical_id=cid,
        label=session_name,
        engine=engine,
        tier=tier,
        model=model,
        cwd=cwd,
        status="running",
        exit_code=None,
        existing=existing_meta,
        extra=extra,
    )
    _storage_facade().write_canonical_metadata(cid, meta)
    return cid, sdir, meta
