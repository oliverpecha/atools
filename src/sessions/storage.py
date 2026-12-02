"""
Canonical Session Storage Authority (Phase A–D).
Single source of truth for canonical session paths, metadata schema validation,
atomic writes, provenance tracking, discovery, and deterministic lookup.
"""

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


def get_sessions_root() -> Path:
    raw = (os.environ.get("ATOOLS_SESSIONS_ROOT") or "").strip()
    if not raw:
        raw = DEFAULT_SESSIONS_ROOT
    p = Path(raw)
    if p.exists() and p.is_symlink():
        raise StorageContractError(f"Sessions root must not be a symlink: {p}")
    return p


def ensure_sessions_root() -> Path:
    root = get_sessions_root()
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
    root = ensure_sessions_root() if create else get_sessions_root()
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

    eng_norm = str(engine or base.get("engine") or "cursor").strip().lower()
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

    sdir = get_sessions_root() / cid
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
                else ("native" if eng_norm in ("cursor", "claude", "codex", "agy") else "")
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
        sdir = resolve_canonical_dir(str(session_dir_or_id), create=False)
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
    sdir = resolve_canonical_dir(canonical_id, create=True)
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
    sdir = resolve_canonical_dir(canonical_id, create=True)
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
        meta = read_canonical_metadata(sdir, strict=False)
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
            engine=str(meta.get("engine") or "cursor"),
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
    if is_legacy_flat_test_mode():
        return []
    root = get_sessions_root()
    if not root.exists():
        return []
    if root.is_symlink():
        raise StorageContractError(f"Sessions root is a symlink: {root}")
    root_res = root.resolve()
    items: List[Tuple[float, Dict[str, Any]]] = []
    for entry in sorted(root.iterdir()):
        try:
            st = os.lstat(entry)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                continue
            if entry.resolve().parent != root_res:
                continue
            mfile = entry / "meta.json"
            if not mfile.is_file() or mfile.is_symlink():
                continue
            meta = read_canonical_metadata(entry, strict=False)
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
    sessions = list_canonical_sessions()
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
        sdir = resolve_canonical_dir(cid, create=True)
        if (sdir / "meta.json").is_file():
            cand_meta = read_canonical_metadata(sdir, strict=False)
            cand_label = str(cand_meta.get("label") or cand_meta.get("session") or "").strip()
            if cand_label and session_name and cand_label != session_name and not (keep_log or extra.get("resumed_from")):
                # Inherited ATOOLS_CANONICAL_ID from parent L1 session while spawning a distinct child L2 session
                extra.setdefault("parent_id", cid)
                explicit_cid = ""
                existing_prev = find_canonical_session(session_name, allow_latest_for_label=False)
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
            find_canonical_session(resumed_target, allow_latest_for_label=False)
            or find_canonical_session(session_name, allow_latest_for_label=False)
        )
        if existing_meta:
            cid = str(existing_meta["id"])
        else:
            cid = generate_canonical_id()
    else:
        cid = generate_canonical_id()

    sdir = resolve_canonical_dir(cid, create=True)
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
    write_canonical_metadata(cid, meta)
    return cid, sdir, meta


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
    if not session_label or not shutil.which("tmux"):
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
    sdir = resolve_canonical_dir(canonical_id, create=False)
    if not (sdir / "meta.json").is_file():
        return None
    meta = read_canonical_metadata(sdir, strict=False)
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
            if export_goose_sqlite_to_transcript_jsonl(
                db_path, native_id, tpath, canonical_id=canonical_id, provenance_source=str(db_path)
            ):
                artifacts["transcript_state"] = "exported"
                artifacts["transcript_source"] = f"sqlite://{db_path}#session_id={native_id}"
                artifacts["transcript_jsonl"] = str(tpath)
                meta["artifacts"] = artifacts
                meta["updated_at"] = utc_now_iso()
                write_canonical_metadata(canonical_id, meta)
                return tpath

        artifacts["transcript_state"] = "unavailable_in_sqlite" if not native_id else "sqlite_source_only"
        artifacts["transcript_source"] = str(db_path)
        meta["artifacts"] = artifacts
        write_canonical_metadata(canonical_id, meta)
        return tpath if tpath.is_file() else None

    if engine in ("cursor", "cursor-agent"):
        if not native_id:
            proven_uid = discover_proven_cursor_native_id_from_proc(label)
            if proven_uid:
                native_id = proven_uid
                meta["engine_session_id"] = native_id
                meta["chat_id"] = native_id
                meta["session_id"] = native_id

        if native_id:
            for cf in get_unique_session_files():
                if Path(cf).parent.name.lower() == native_id.lower():
                    shutil.copy2(cf, tpath)
                    os.chmod(tpath, 0o600)
                    artifacts["transcript_state"] = "exported"
                    artifacts["transcript_source"] = str(cf)
                    artifacts["transcript_jsonl"] = str(tpath)
                    meta["artifacts"] = artifacts
                    meta["updated_at"] = utc_now_iso()
                    write_canonical_metadata(canonical_id, meta)
                    return tpath

        artifacts["transcript_state"] = "exported" if tpath.is_file() else "unavailable_unverified_native_id"
        artifacts["transcript_source"] = artifacts.get("transcript_source") or "cursor_agent_store"
        meta["artifacts"] = artifacts
        write_canonical_metadata(canonical_id, meta)
        return tpath if tpath.is_file() else None

    artifacts["transcript_state"] = "exported" if tpath.is_file() else "unavailable_engine_unsupported"
    artifacts["transcript_source"] = f"engine:{engine}:console_only"
    meta["artifacts"] = artifacts
    write_canonical_metadata(canonical_id, meta)
    return tpath if tpath.is_file() else None


def resolve_for_resume(
    target: str,
    *,
    name_only: bool = False,
) -> Dict[str, Any]:
    clean = (target or "").strip()
    if not clean:
        raise StorageContractError("Cannot resume: missing session id or label.")
    if clean.lower() in ("latest", "last"):
        raise StorageContractError("Resume refuses 'latest'/'last' wildcard; specify an explicit canonical ID or label.")

    c_match = find_canonical_session(
        clean,
        name_only=name_only,
        allow_latest_for_label=False,
    )
    if c_match:
        cid = str(c_match["id"])
        label = str(c_match.get("label") or c_match.get("session") or cid)
        engine = str(c_match.get("engine") or "cursor").lower()
        native_id = str(c_match.get("engine_session_id") or "").strip()
        if native_id == cid:
            native_id = ""
        exec_class = str(c_match.get("execution_class") or execution_class_for_label(label, engine))
        sdir = Path(c_match["_canonical_dir"])

        if (c_match.get("artifacts") or {}).get("binding_state") == "failed_unverified":
            raise StorageContractError(
                f"Session '{cid}' (label '{label}') has unverified native ID binding and cannot be resumed."
            )

        if engine == "goose":
            if exec_class == "L2":
                pod_root = os.environ.get("ATOOLS_PODS_ROOT", "/var/lib/atools/pods")
                db_path = Path((c_match.get("artifacts") or {}).get("pod_db") or f"{pod_root}/{label}/home/.local/share/goose/sessions/sessions.db")
            else:
                custom_db = os.environ.get("GOOSE_SESSIONS_DB")
                db_path = Path(custom_db) if custom_db else (Path.home() / ".local" / "share" / "goose" / "sessions" / "sessions.db")

            if not native_id:
                raise StorageContractError(
                    f"Canonical Goose session '{cid}' (label '{label}') has no recorded engine_session_id; refusing to guess from SQLite."
                )
            if db_path.is_file() and os.access(db_path, os.R_OK):
                try:
                    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
                    row = conn.execute(
                        "SELECT id, name, working_dir FROM sessions WHERE id = ? LIMIT 1",
                        (native_id,),
                    ).fetchone()
                    conn.close()
                except Exception as exc:
                    raise StorageContractError(f"Unreadable Goose SQLite database {db_path}: {exc}") from exc
                if not row:
                    raise StorageContractError(
                        f"Stale or missing native Goose session '{native_id}' in {db_path} for canonical session '{cid}'."
                    )
            else:
                raise StorageContractError(
                    f"Required Goose SQLite database {db_path} not found or unreadable for canonical session '{cid}' ({exec_class})."
                )
            tfile = sdir / "transcript.jsonl"
            fpath = str(tfile) if tfile.is_file() else f"goose:{native_id}"
            return {
                "canonical_id": cid,
                "canonical_dir": str(sdir),
                "label": label,
                "engine": "goose",
                "engine_session_id": native_id,
                "execution_class": exec_class,
                "db_path": str(db_path),
                "fpath": fpath,
                "meta": c_match,
            }

        if engine in ("cursor", "cursor-agent"):
            if not native_id:
                raise StorageContractError(
                    f"Canonical Cursor session '{cid}' (label '{label}') has no bound native engine_session_id; refusing to pass canonical UUID to Cursor agent."
                )
            tfile = sdir / "transcript.jsonl"
            has_native_transcript = tfile.is_file() or any(
                Path(cf).parent.name.lower() == native_id.lower() for cf in get_unique_session_files()
            )
            if not has_native_transcript:
                raise StorageContractError(
                    f"Canonical Cursor session '{cid}' native transcript for '{native_id}' not found on disk."
                )

        tfile = sdir / "transcript.jsonl"
        cfile = sdir / "console.log"
        fpath = str(tfile if tfile.is_file() else cfile)
        return {
            "canonical_id": cid,
            "canonical_dir": str(sdir),
            "label": label,
            "engine": engine,
            "engine_session_id": native_id,
            "execution_class": exec_class,
            "db_path": None,
            "fpath": fpath,
            "meta": c_match,
        }

    fpath, full_id = resolve_session_path(clean, name_only=name_only, for_resume=True)
    if not full_id:
        raise StorageContractError(f"Session '{clean}' not found.")
    eng = "goose" if (fpath and str(fpath).startswith("goose:")) or _GOOSE_ID_RE.fullmatch(full_id) else "cursor"
    return {
        "canonical_id": None,
        "canonical_dir": None,
        "label": clean if name_only else "",
        "engine": eng,
        "engine_session_id": full_id,
        "execution_class": execution_class_for_label(clean, eng),
        "db_path": None,
        "fpath": fpath,
        "meta": {},
    }


def resolve_cursor_home() -> Path:
    """HOME-aware Cursor root; honors ATOOLS_CURSOR_HOME (S1-R10.4)."""
    return core_cfg.get_cursor_home()


def get_unique_session_files() -> List[str]:
    override_glob = os.environ.get("ATOOLS_TRANSCRIPTS_GLOB")
    if override_glob:
        all_files = sorted(glob.glob(override_glob), key=os.path.getmtime, reverse=True)
    else:
        home = resolve_cursor_home()
        transcripts_glob = str(home / "projects" / "*" / "agent-transcripts" / "*" / "*.jsonl")
        all_files = sorted(glob.glob(transcripts_glob), key=os.path.getmtime, reverse=True)
        if not all_files:
            fallback_glob = TRANSCRIPTS_GLOB if TRANSCRIPTS_GLOB != _INITIAL_TRANSCRIPTS_GLOB else core_cfg.TRANSCRIPTS_GLOB
            all_files = sorted(glob.glob(fallback_glob), key=os.path.getmtime, reverse=True)
    seen = {}
    for f in all_files:
        uid = Path(f).parent.name
        if uid not in seen or Path(f).name == "transcript.jsonl":
            seen[uid] = f
    return list(seen.values())


def _session_meta_dir() -> str:
    return os.environ.get("ATOOLS_SESSION_DIR") or str(get_sessions_root())


def _first_user_query(fpath: str) -> str:
    from sessions.reader import clean_text
    if not fpath or str(fpath).startswith("goose:"):
        return ""
    try:
        with open(fpath, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                except Exception:
                    continue
                if entry.get("role") in ("user", "human"):
                    cleaned = clean_text(entry.get("message", entry.get("content", {})))
                    if cleaned:
                        return cleaned.replace("\n", " ").strip()
    except Exception:
        pass
    return ""


def _prompt_from_run_script(session_name: str) -> str:
    run_path = Path(_session_meta_dir()) / f"{session_name}.run.sh"
    if not run_path.is_file():
        return ""
    try:
        text = run_path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return ""
    patterns = (
        r"cursor-agent\.sh\s+\S+\s+'((?:\\'|[^'])*)'",
        r"cursor-agent\.sh\s+\S+\s+\"((?:\\\"|[^\"])*)\"",
        r"agent(?:\.sh)?\s+\S+\s+'((?:\\'|[^'])*)'",
    )
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            return m.group(1).replace("\\'", "'").replace('\\"', '"').strip()
    return ""


def _match_transcript_for_record(rec: Dict[str, Any], files: List[str], *, strict: bool = False) -> Tuple[Optional[str], Optional[str]]:
    from sessions.reader import get_session_meta, enrich_meta_from_transcript

    cid = str(rec.get("engine_session_id") or rec.get("chat_id") or "").strip()
    if cid:
        exact = [p for p in files if Path(p).parent.name == cid]
        if len(exact) == 1:
            return exact[0], Path(exact[0]).parent.name
        pref = [p for p in files if Path(p).parent.name.startswith(cid[:8])]
        if len(pref) == 1:
            return pref[0], Path(pref[0]).parent.name
        if strict and len(pref) > 1:
            raise AmbiguousSessionError(f"Ambiguous transcript prefix '{cid}' matches {len(pref)} transcripts")

    if strict:
        return None, None

    prompt = (rec.get("prompt") or "").strip()
    start_time = parse_utc_to_epoch(rec.get("start_time") or rec.get("created_at"))

    if prompt:
        for p in files:
            query = _first_user_query(p)
            if query and (prompt.startswith(query[:30]) or query.startswith(prompt[:30])):
                return p, Path(p).parent.name

    if start_time:
        best = None
        best_delta = 30.0
        for p in files:
            uid = Path(p).parent.name[:8]
            meta = enrich_meta_from_transcript(get_session_meta(uid), p)
            created_ms = meta.get("created_ms")
            if not created_ms:
                continue
            delta = abs((created_ms / 1000.0) - float(start_time))
            if delta < best_delta:
                best_delta = delta
                best = p
        if best:
            return best, Path(best).parent.name

    return None, None


def resolve_session_by_name(
    name: str,
    files: Optional[List[str]] = None,
    *,
    for_resume: bool = False,
) -> Tuple[Optional[str], Optional[str]]:
    from sessions.reader import load_all_session_names

    clean = (name or "").strip()
    if not clean:
        return None, None

    c_match = find_canonical_session(
        clean,
        name_only=True,
        allow_latest_for_label=False,
    )
    if c_match:
        sdir = Path(c_match["_canonical_dir"])
        for fname in ("transcript.jsonl", "authoritative.log", "console.log", "digest.txt", "meta.json"):
            cand = sdir / fname
            if cand.is_file():
                return str(cand), str(c_match["id"])

    files = files if files is not None else get_unique_session_files()
    if not files:
        return None, None

    records = load_all_session_names()
    exact = [r for r in records if (r.get("session") or r.get("label") or "") == clean]
    if len(exact) > 1:
        raise AmbiguousSessionError(f"Ambiguous legacy session label '{clean}' matches {len(exact)} records")
    if exact:
        return _match_transcript_for_record(exact[0], files, strict=True)

    if not for_resume:
        prefix = [r for r in records if (r.get("session") or r.get("label") or "").startswith(clean)]
        if len(prefix) > 1:
            raise AmbiguousSessionError(f"Ambiguous legacy session label prefix '{clean}' matches {len(prefix)} records")
        if len(prefix) == 1:
            return _match_transcript_for_record(prefix[0], files, strict=True)

        run_prompt = _prompt_from_run_script(clean)
        if run_prompt:
            return _match_transcript_for_record(
                {"session": clean, "prompt": run_prompt, "start_time": None},
                files,
                strict=True,
            )

    meta_path = Path(_session_meta_dir()) / f"{clean}.json"
    if meta_path.is_file():
        try:
            rec = json.loads(meta_path.read_text(encoding="utf-8"))
            return _match_transcript_for_record(rec, files, strict=True)
        except AmbiguousSessionError:
            raise
        except Exception:
            pass

    return None, None


def _base_resolve_session_path(
    target: str,
    name_only: bool = False,
    *,
    for_resume: bool = False,
) -> Tuple[Optional[str], Optional[str]]:
    files = get_unique_session_files()
    if not files:
        return None, None

    clean = target.strip()
    if name_only:
        return resolve_session_by_name(clean, files=files, for_resume=for_resume)

    if clean.isdigit() and not for_resume:
        idx = int(clean)
        if 1 <= idx <= len(files):
            fpath = files[idx - 1]
            return fpath, Path(fpath).parent.name

    if clean.lower() in ("latest", "last") and not for_resume:
        fpath = files[0]
        return fpath, Path(fpath).parent.name

    target_lower = clean.lower()
    exact_matches = [f for f in files if Path(f).parent.name.lower() == target_lower]
    if len(exact_matches) == 1:
        return exact_matches[0], Path(exact_matches[0]).parent.name

    prefix_matches = [f for f in files if Path(f).parent.name.lower().startswith(target_lower)]
    if len(prefix_matches) == 1:
        return prefix_matches[0], Path(prefix_matches[0]).parent.name
    if len(prefix_matches) > 1:
        raise AmbiguousSessionError(
            f"Ambiguous transcript prefix '{clean}' matches {len(prefix_matches)} transcripts"
        )
    if not for_resume:
        matches = [f for f in files if target_lower in Path(f).parent.name.lower()]
        if len(matches) == 1:
            return matches[0], Path(matches[0]).parent.name
        if len(matches) > 1:
            raise AmbiguousSessionError(
                f"Ambiguous transcript substring '{clean}' matches {len(matches)} transcripts"
            )

    return resolve_session_by_name(clean, files=files, for_resume=for_resume)


def _legacy_candidate_dirs() -> List[Path]:
    if is_legacy_flat_test_mode():
        return [Path(os.environ["ATOOLS_SESSION_DIR"])]
    custom = (os.environ.get("ATOOLS_LEGACY_META_DIRS") or "").strip()
    if custom:
        return [Path(p) for p in custom.split(os.pathsep) if p.strip()]
    return [get_sessions_root()]


def resolve_session_path(
    clean: str,
    name_only: bool = False,
    *,
    for_resume: bool = False,
) -> Tuple[Optional[str], Optional[str]]:
    from sessions.reader import match_goose_session_for_arouter

    target = (clean or "").strip()
    if not target:
        return None, None

    if not name_only and target.isdigit() and not for_resume:
        try:
            from sessions.cli import get_all_history_records
            recs = get_all_history_records()
            idx = int(target)
            if 1 <= idx <= len(recs):
                chosen_id = recs[idx - 1].get("full_id") or recs[idx - 1].get("uuid")
                if chosen_id and chosen_id != target:
                    return resolve_session_path(str(chosen_id), name_only=False)
        except Exception:
            pass

    c_match = find_canonical_session(
        target,
        name_only=name_only,
        allow_latest_for_label=False,
    )

    if c_match:
        sdir = Path(c_match["_canonical_dir"])
        cid = str(c_match["id"])
        eng = str(c_match.get("engine") or "").lower()
        native_id = str(c_match.get("engine_session_id") or "").strip()
        if (sdir / "transcript.jsonl").is_file():
            return str(sdir / "transcript.jsonl"), cid
        if eng == "goose" and native_id:
            exec_class = str(c_match.get("execution_class") or execution_class_for_label(str(c_match.get("label") or ""), eng))
            if exec_class == "L2":
                pod_root = os.environ.get("ATOOLS_PODS_ROOT", "/var/lib/atools/pods")
                pod_db = (c_match.get("artifacts") or {}).get("pod_db") or f"{pod_root}/{c_match.get('label')}/home/.local/share/goose/sessions/sessions.db"
                if Path(pod_db).is_file():
                    export_goose_sqlite_to_transcript_jsonl(
                        Path(pod_db), native_id, sdir / "transcript.jsonl", canonical_id=cid, provenance_source=str(pod_db)
                    )
                    if (sdir / "transcript.jsonl").is_file():
                        return str(sdir / "transcript.jsonl"), cid
            else:
                g_match = match_goose_session_for_arouter(native_id, strict=True)
                if g_match:
                    return f"goose:{native_id}", cid
        for fname in ("authoritative.log", "console.log", "digest.txt", "meta.json"):
            fpath = sdir / fname
            if fpath.is_file():
                return str(fpath), cid

    if not name_only:
        g_target = target
        if re.fullmatch(r"\d{4}_\d+", target):
            current_year = datetime.datetime.now(datetime.timezone.utc).strftime("%Y")
            g_target = f"{current_year}{target}"
        g_match = match_goose_session_for_arouter(g_target, strict=True) or match_goose_session_for_arouter(target, strict=True)
        if g_match:
            return f"goose:{g_match['id']}", g_match["id"]

    res = _base_resolve_session_path(target, name_only=name_only, for_resume=for_resume)
    if res and res[0] is not None:
        return res

    legacy_hits: List[Tuple[str, str]] = []
    seen_stems = set()
    for cd in _legacy_candidate_dirs():
        if not cd.is_dir():
            continue
        for jf in cd.glob("*.json"):
            if jf.name in ("topics.json", "arouter-fleet.topics.json", "tg_ephemeral.json"):
                continue
            stem = jf.stem
            if stem in seen_stems:
                continue
            matched = (stem == target) if for_resume else (stem == target or stem.startswith(target) or target.startswith(stem))
            if matched:
                try:
                    data = json.loads(jf.read_text(encoding="utf-8"))
                    cid = str(data.get("engine_session_id") or data.get("chat_id") or stem)
                    lpath = data.get("log_file") or str(cd.parent / "logs" / f"{stem}.log")
                    if Path(lpath).is_file():
                        legacy_hits.append((str(lpath), cid if for_resume else stem))
                        seen_stems.add(stem)
                        continue
                    alt = Path.home() / ".atools" / "logs" / f"{stem}.log"
                    if alt.is_file():
                        legacy_hits.append((str(alt), cid if for_resume else stem))
                        seen_stems.add(stem)
                        continue
                    if for_resume and cid:
                        legacy_hits.append((str(jf), cid))
                        seen_stems.add(stem)
                except Exception:
                    pass
        if not for_resume:
            log_file = cd.parent / "logs" / f"{target}.log"
            if log_file.is_file() and target not in seen_stems:
                legacy_hits.append((str(log_file), target))
                seen_stems.add(target)

    if len(legacy_hits) > 1:
        raise AmbiguousSessionError(f"Ambiguous legacy session '{target}' matches {len(legacy_hits)} records")
    if len(legacy_hits) == 1:
        return legacy_hits[0]

    return None, None


def get_all_engine_session_files() -> List[str]:
    from sessions.reader import get_goose_sessions

    items: List[Tuple[float, str]] = []
    seen_ids = set()
    seen_native = set()

    for cmeta in list_canonical_sessions():
        cid = str(cmeta.get("id") or "")
        native = str(cmeta.get("engine_session_id") or "")
        sdir = Path(cmeta["_canonical_dir"])
        ts = (
            parse_utc_to_epoch(cmeta.get("updated_at"))
            or parse_utc_to_epoch(cmeta.get("created_at"))
            or parse_utc_to_epoch(cmeta.get("start_time"))
            or 0.0
        )
        tfile = sdir / "transcript.jsonl"
        mfile = sdir / "meta.json"
        chosen = str(tfile if tfile.is_file() else mfile)
        items.append((float(ts), chosen))
        seen_ids.add(cid)
        if native:
            seen_native.add(native)

    for cf in get_unique_session_files():
        uid = Path(cf).parent.name
        if uid in seen_ids or uid in seen_native:
            continue
        try:
            items.append((os.path.getmtime(cf), cf))
            seen_ids.add(uid)
        except Exception:
            items.append((0.0, cf))

    for gs in get_goose_sessions():
        gid = gs["id"]
        if gid in seen_ids or gid in seen_native:
            continue
        ts = (gs.get("updated_ms") or gs.get("created_ms") or 0) / 1000.0
        items.append((ts, f"goose:{gid}"))
        seen_ids.add(gid)

    items.sort(key=lambda x: x[0], reverse=True)
    return [x[1] for x in items]


def delete_sessions(targets: List[str], dry_run: bool = False, force: bool = False) -> int:
    try:
        from sessions.cli import _delete_goose_session_records
    except Exception:
        _delete_goose_session_records = lambda _x: False

    sess_root = get_sessions_root()
    meta_dirs = _legacy_candidate_dirs()
    log_dirs = [
        Path.home() / ".atools" / "logs",
        Path.home() / ".cursor" / "logs",
    ]

    matched_artifacts = []
    extra_labels = set()

    if not is_legacy_flat_test_mode() and sess_root.is_dir() and not sess_root.is_symlink():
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
                ans = input("Proceed? [y/N]: ").strip().lower()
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
                        shutil.rmtree(a)
                    deleted_cnt += 1
                except Exception as e:
                    print("Error deleting " + str(a) + ": " + str(e))
        print("✅ Removed " + str(deleted_cnt) + " session artifact(s).")

    files = get_unique_session_files()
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
        t_dirs = glob.glob("/root/.cursor/projects/*/agent-transcripts/*" + short + "*")
        c_dirs = glob.glob("/root/.cursor/chats/*/*" + short + "*")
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
    print(chr(10) + "Total reclaimable space: " + str(round(total_bytes / (1024 * 1024), 2)) + " MB")

    if dry_run:
        print(chr(10) + "[DRY RUN] No directories were deleted.")
        return 0

    if not force:
        try:
            confirm = input(chr(10) + "Permanently delete " + str(len(all_target_dirs)) + " session directories? [y/N]: ").strip().lower()
        except (KeyboardInterrupt, EOFError):
            print(chr(10) + "Aborted.")
            return 0
        if confirm not in ("y", "yes"):
            print("Aborted.")
            return 0

    names_to_drop = _arouter_names_for_uuids(resolved_ids)

    deleted = 0
    for short, d, _ in all_target_dirs:
        try:
            if os.path.isdir(d):
                shutil.rmtree(d, ignore_errors=True)
                print("🗑️  Deleted: " + d)
                deleted += 1
        except Exception as e:
            print("⚠️ Error deleting " + d + ": " + str(e))

    meta_deleted = _delete_arouter_metadata_names(names_to_drop)
    if meta_deleted:
        print("🗑️  Removed " + str(meta_deleted) + " arouter metadata artifact(s).")

    print(chr(10) + "✅ Cleaned " + str(deleted) + " directories (" + str(round(total_bytes / (1024 * 1024), 2)) + " MB freed).")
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
    for p in get_unique_session_files():
        full_id = Path(p).parent.name
        short = full_id[:8].lower()
        if short not in wanted_shorts and full_id.lower() not in wanted:
            continue
        meta = enrich_meta_from_transcript(get_session_meta(short), p)
        query = _first_user_query(p)
        name = find_session_name(meta, query, records)
        if name:
            names_to_drop.add(name)

    for uid in resolved_ids:
        clean = uid.strip()
        if (Path(_session_meta_dir()) / f"{clean}.json").is_file():
            names_to_drop.add(clean)

    return names_to_drop


def _delete_arouter_metadata_names(names_to_drop: set) -> int:
    removed = 0
    meta_dir = Path(_session_meta_dir())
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


def _cli_main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m sessions.storage")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init-session")
    p_init.add_argument("--label", required=True)
    p_init.add_argument("--engine", default="goose")
    p_init.add_argument("--tier", default="")
    p_init.add_argument("--model", default="gemini-3.8-flash")
    p_init.add_argument("--cwd", default="")
    p_init.add_argument("--canonical-id", default="")
    p_init.add_argument("--parent-id", default="")
    p_init.add_argument("--engine-session-id", default="")
    p_init.add_argument("--resume", action="store_true")

    p_bind = sub.add_parser("bind-native-id")
    p_bind.add_argument("--canonical-id", required=True)
    p_bind.add_argument("--engine-session-id", required=True)
    p_bind.add_argument("--db-path", default="")

    p_poll = sub.add_parser("poll-l1-native-id")
    p_poll.add_argument("--canonical-id", required=True)
    p_poll.add_argument("--db-path", required=True)
    p_poll.add_argument("--cwd", required=True)
    p_poll.add_argument("--spawn-epoch", required=True, type=float)
    p_poll.add_argument("--explicit-sid", default="")

    p_vbound = sub.add_parser("verify-native-bound")
    p_vbound.add_argument("--canonical-id", required=True)

    p_bincomp = sub.add_parser("record-binding-incomplete")
    p_bincomp.add_argument("--canonical-id", required=True)
    p_bincomp.add_argument("--exit-code", type=int, default=78)

    p_pod = sub.add_parser("resolve-pod-sid")
    p_pod.add_argument("--db-path", required=True)
    p_pod.add_argument("--label", required=True)
    p_pod.add_argument("--explicit-sid", default="")
    p_pod.add_argument("--canonical-id", default="")

    p_l2 = sub.add_parser("publish-l2")
    p_l2.add_argument("--canonical-id", required=True)
    p_l2.add_argument("--label", required=True)
    p_l2.add_argument("--runner-exit", required=True, type=int)
    p_l2.add_argument("--verifier-exit", required=True, type=int)
    p_l2.add_argument("--final-exit", required=True, type=int)
    p_l2.add_argument("--digest-file", required=True)
    p_l2.add_argument("--runner-log", required=True)
    p_l2.add_argument("--verify-log", required=True)
    p_l2.add_argument("--pod-db", default="")
    p_l2.add_argument("--allow-mock-unmapped", action="store_true")

    p_exit = sub.add_parser("record-exit")
    p_exit.add_argument("--canonical-id", required=True)
    p_exit.add_argument("--exit-code", required=True, type=int)

    args = parser.parse_args(argv)

    if args.cmd == "init-session":
        cwd = args.cwd or os.getcwd()
        extra: Dict[str, Any] = {}
        if args.canonical_id:
            extra["canonical_id"] = args.canonical_id
        if args.parent_id:
            extra["parent_id"] = args.parent_id
        if args.engine_session_id:
            extra["engine_session_id"] = args.engine_session_id
        cid, sdir, _meta = get_or_create_canonical_session_for_spawn(
            session_name=args.label,
            tier=args.tier,
            model=args.model,
            engine=args.engine,
            cwd=cwd,
            keep_log=bool(args.resume),
            extra=extra,
        )
        clog = sdir / "console.log"
        if not clog.exists():
            atomic_write_text(clog, "", mode=0o600)
        print(cid)
        return 0

    if args.cmd == "bind-native-id":
        sdir = resolve_canonical_dir(args.canonical_id, create=False)
        meta = read_canonical_metadata(sdir, strict=False)
        meta["engine_session_id"] = args.engine_session_id
        meta["chat_id"] = args.engine_session_id
        meta["session_id"] = args.engine_session_id
        meta["updated_at"] = utc_now_iso()
        meta.setdefault("artifacts", {})["binding_state"] = "verified"
        if args.db_path and Path(args.db_path).is_file():
            export_goose_sqlite_to_transcript_jsonl(
                Path(args.db_path),
                args.engine_session_id,
                sdir / "transcript.jsonl",
                canonical_id=args.canonical_id,
                provenance_source=args.db_path,
            )
            meta["artifacts"]["transcript_state"] = "exported"
            meta["artifacts"]["transcript_source"] = f"sqlite://{args.db_path}#session_id={args.engine_session_id}"
        write_canonical_metadata(args.canonical_id, meta)
        return 0

    if args.cmd == "verify-native-bound":
        try:
            meta = read_canonical_metadata(args.canonical_id, strict=False)
        except Exception:
            return 1
        nid = str(meta.get("engine_session_id") or "").strip()
        if nid and nid != args.canonical_id:
            print(nid)
            return 0
        return 1

    if args.cmd == "record-binding-incomplete":
        record_canonical_exit(
            args.canonical_id,
            args.exit_code,
            status="failed",
            overwrite=True,
            extra_updates={
                "artifacts": {
                    "binding_state": "failed_unverified",
                    "transcript_state": "unavailable_unverified_binding",
                }
            },
        )
        return 0

    if args.cmd == "poll-l1-native-id":
        dbp = Path(args.db_path)
        if not dbp.is_file() or not os.access(dbp, os.R_OK):
            return 1
        try:
            conn = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=1.0)
            if args.explicit_sid:
                row = conn.execute("SELECT id FROM sessions WHERE id = ? LIMIT 1", (args.explicit_sid,)).fetchone()
                conn.close()
                if row and row[0]:
                    _cli_main([
                        "bind-native-id",
                        "--canonical-id", args.canonical_id,
                        "--engine-session-id", str(row[0]),
                        "--db-path", str(dbp),
                    ])
                    print(row[0])
                    return 0
                return 2
            exact_rows = conn.execute(
                "SELECT id FROM sessions WHERE name = ? OR id = ?",
                (args.canonical_id, args.canonical_id),
            ).fetchall()
            if len(exact_rows) == 1 and exact_rows[0][0]:
                conn.close()
                gid = str(exact_rows[0][0])
                _cli_main([
                    "bind-native-id",
                    "--canonical-id", args.canonical_id,
                    "--engine-session-id", gid,
                    "--db-path", str(dbp),
                ])
                print(gid)
                return 0
            other_sessions = [
                s for s in list_canonical_sessions()
                if s.get("id") != args.canonical_id
            ]
            already_bound = {
                str(s.get("engine_session_id") or "")
                for s in other_sessions
                if s.get("engine_session_id")
            }
            other_names = {
                str(s.get("id") or "") for s in other_sessions if s.get("id")
            } | {
                str(s.get("label") or "") for s in other_sessions if s.get("label")
            }
            rows = conn.execute(
                "SELECT id, name, created_at FROM sessions WHERE session_type = 'user' AND working_dir = ? ORDER BY created_at DESC LIMIT 10",
                (args.cwd,),
            ).fetchall()
            conn.close()
            candidates: List[str] = []
            for r_id, r_name, c_at in rows:
                sid_s = str(r_id or "")
                nm_s = str(r_name or "").strip()
                if not sid_s or sid_s in already_bound:
                    continue
                if nm_s and (nm_s in other_names or (re.fullmatch(r"[0-9a-f]{32}", nm_s) and nm_s != args.canonical_id)):
                    continue
                c_ts = parse_utc_to_epoch(c_at)
                if c_ts is not None and (args.spawn_epoch - 2.0) <= c_ts <= (args.spawn_epoch + 30.0):
                    candidates.append(sid_s)
            if len(candidates) == 1:
                _cli_main([
                    "bind-native-id",
                    "--canonical-id", args.canonical_id,
                    "--engine-session-id", candidates[0],
                    "--db-path", str(dbp),
                ])
                print(candidates[0])
                return 0
            if len(candidates) > 1:
                return 3
        except Exception:
            return 1
        return 1

    if args.cmd == "resolve-pod-sid":
        dbp = Path(args.db_path)
        if not dbp.is_file() or not os.access(dbp, os.R_OK):
            return 1
        explicit = (args.explicit_sid or "").strip()
        if not explicit and args.canonical_id:
            try:
                cmeta = read_canonical_metadata(args.canonical_id, strict=False)
                explicit = str(cmeta.get("engine_session_id") or "").strip()
                if explicit == args.canonical_id:
                    explicit = ""
            except Exception:
                explicit = ""
        try:
            conn = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=1.0)
            if explicit and explicit != args.label:
                row = conn.execute(
                    "SELECT id FROM sessions WHERE id = ? LIMIT 1",
                    (explicit,),
                ).fetchone()
                conn.close()
                if row and row[0]:
                    print(row[0])
                    return 0
                return 2
            if args.canonical_id:
                rows_cid = conn.execute(
                    "SELECT id FROM sessions WHERE id = ? OR name = ?",
                    (args.canonical_id, args.canonical_id),
                ).fetchall()
                if len(rows_cid) == 1 and rows_cid[0][0]:
                    conn.close()
                    print(rows_cid[0][0])
                    return 0
                if len(rows_cid) > 1:
                    conn.close()
                    return 3
            rows = conn.execute(
                "SELECT id FROM sessions WHERE id = ? OR name = ?",
                (args.label, args.label),
            ).fetchall()
            conn.close()
            if len(rows) == 1 and rows[0][0]:
                print(rows[0][0])
                return 0
            if len(rows) > 1:
                return 3
            return 1
        except Exception:
            return 1

    if args.cmd == "publish-l2":
        sdir = resolve_canonical_dir(args.canonical_id, create=True)
        dfile = Path(args.digest_file)
        rlog = Path(args.runner_log)
        vlog = Path(args.verify_log)

        missing_inputs: List[str] = []
        if not dfile.is_file() or dfile.is_symlink() or dfile.stat().st_size == 0:
            missing_inputs.append(f"digest_file:{dfile}")
        if not rlog.is_file() or rlog.is_symlink():
            missing_inputs.append(f"runner_log:{rlog}")

        if dfile.is_file() and not dfile.is_symlink():
            atomic_write_text(sdir / "digest.txt", _scrub_sensitive_text(dfile.read_text(encoding="utf-8", errors="replace")), mode=0o600)
        combined = ""
        if rlog.is_file() and not rlog.is_symlink():
            combined = _scrub_sensitive_text(rlog.read_text(encoding="utf-8", errors="replace"))
        if vlog.is_file() and not vlog.is_symlink() and vlog.stat().st_size > 0:
            combined += "\n--- VERIFIER LOG ---\n" + _scrub_sensitive_text(vlog.read_text(encoding="utf-8", errors="replace"))
        if combined or rlog.is_file():
            atomic_write_text(sdir / "authoritative.log", combined, mode=0o600)
        clog = sdir / "console.log"
        if not clog.exists():
            atomic_write_text(clog, combined, mode=0o600)

        existing = read_canonical_metadata(sdir, strict=False) if (sdir / "meta.json").is_file() else {}
        native_sid = str(existing.get("engine_session_id") or "").strip() or None
        if native_sid == args.canonical_id:
            native_sid = None

        tx_state = "unavailable_in_sqlite"
        tx_src = args.pod_db or None
        if args.pod_db and Path(args.pod_db).is_file():
            try:
                conn = sqlite3.connect(f"file:{args.pod_db}?mode=ro", uri=True, timeout=1.0)
                if native_sid:
                    row = conn.execute("SELECT id FROM sessions WHERE id = ? LIMIT 1", (native_sid,)).fetchone()
                    if not row:
                        native_sid = None
                if not native_sid:
                    rows = conn.execute(
                        "SELECT id FROM sessions WHERE name = ? OR id = ?",
                        (args.canonical_id, args.canonical_id),
                    ).fetchall()
                    if not rows:
                        rows_lbl = conn.execute(
                            "SELECT id FROM sessions WHERE name = ? OR id = ?",
                            (args.label, args.label),
                        ).fetchall()
                        if len(rows_lbl) == 1:
                            rows = rows_lbl
                    if len(rows) == 1 and rows[0][0]:
                        native_sid = str(rows[0][0])
                conn.close()
                if native_sid:
                    if export_goose_sqlite_to_transcript_jsonl(
                        Path(args.pod_db),
                        native_sid,
                        sdir / "transcript.jsonl",
                        canonical_id=args.canonical_id,
                        provenance_source=args.pod_db,
                    ):
                        tx_state = "exported"
                        tx_src = f"sqlite://{args.pod_db}#session_id={native_sid}"
            except Exception:
                pass

        pub_incomplete = bool(missing_inputs) or (args.runner_exit == 0 and not native_sid and not args.allow_mock_unmapped)
        pub_state = "incomplete_missing_evidence_or_native_id" if pub_incomplete else "verified"

        extra_updates: Dict[str, Any] = {
            "runner_exit": args.runner_exit,
            "verifier_exit": args.verifier_exit,
            "artifacts": {
                "authoritative_log": str(sdir / "authoritative.log"),
                "digest_txt": str(sdir / "digest.txt"),
                "pod_db": args.pod_db or None,
                "transcript_state": tx_state,
                "transcript_source": tx_src,
                "publication_state": pub_state,
            },
        }
        if missing_inputs:
            extra_updates["artifacts"]["missing_inputs"] = missing_inputs
        if native_sid:
            extra_updates["engine_session_id"] = native_sid
            extra_updates["chat_id"] = native_sid
            extra_updates["session_id"] = native_sid

        if pub_incomplete:
            fail_ec = args.final_exit if args.final_exit != 0 else 78
            record_canonical_exit(
                args.canonical_id,
                fail_ec,
                status="failed",
                overwrite=True,
                extra_updates=extra_updates,
            )
            return 78

        record_canonical_exit(
            args.canonical_id,
            args.final_exit,
            overwrite=True,
            extra_updates=extra_updates,
        )
        return 0

    if args.cmd == "record-exit":
        record_canonical_exit(args.canonical_id, args.exit_code, overwrite=True)
        sync_session_transcript_artifact(args.canonical_id)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(_cli_main(sys.argv[1:]))
