"""flock-serialized RFC-7396 CAS state engine for artifact envelopes."""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Union

from .protocol import EXIT_CAS_CONFLICT

_AID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


class CasConflictError(Exception):
    exit_code = EXIT_CAS_CONFLICT

    def __init__(self, message: str):
        super().__init__(message)
        self.exit_code = EXIT_CAS_CONFLICT


def validate_aid(aid: str) -> str:
    if not _AID_RE.match(aid or ""):
        raise ValueError(f"invalid artifact id: {aid!r}")
    return aid


def artifacts_root(root: Optional[Union[str, Path]] = None) -> Path:
    if root is not None:
        return Path(root)
    env = os.environ.get("TCTL_ROOT")
    return Path(env) if env else Path.cwd()


def artifact_dir(aid: str, root: Optional[Union[str, Path]] = None) -> Path:
    return artifacts_root(root) / "artifacts" / validate_aid(aid)


def _lock_path(aid: str, root: Optional[Union[str, Path]] = None) -> Path:
    return artifact_dir(aid, root) / ".cas.lock"


@contextlib.contextmanager
def artifact_lock(aid: str, root: Optional[Union[str, Path]] = None) -> Iterator[Path]:
    directory = artifact_dir(aid, root)
    directory.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(_lock_path(aid, root)), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield directory
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    blob = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    atomic_write_bytes(path, blob.encode("utf-8"))


def _read_json(path: Path, default: Dict[str, Any]) -> Dict[str, Any]:
    if not path.is_file():
        return dict(default)
    return json.loads(path.read_text(encoding="utf-8"))


def default_state(schema_ver: int = 1) -> Dict[str, Any]:
    return {"rev": 0, "schema_ver": int(schema_ver), "data": {}}


def default_meta() -> Dict[str, Any]:
    return {"schema_ver": 0, "dist_hash": None}


def read_state(aid: str, root: Optional[Union[str, Path]] = None) -> Dict[str, Any]:
    path = artifact_dir(aid, root) / "state.json"
    state = _read_json(path, default_state())
    state.setdefault("rev", 0)
    state.setdefault("schema_ver", 1)
    state.setdefault("data", {})
    return state


def read_meta(aid: str, root: Optional[Union[str, Path]] = None) -> Dict[str, Any]:
    path = artifact_dir(aid, root) / "meta.json"
    meta = _read_json(path, default_meta())
    meta.setdefault("schema_ver", 0)
    meta.setdefault("dist_hash", None)
    return meta


def merge_patch(target: Any, patch: Any) -> Any:
    """RFC 7396 JSON Merge Patch."""
    if not isinstance(patch, dict):
        return patch
    base: Dict[str, Any] = dict(target) if isinstance(target, dict) else {}
    for key, value in patch.items():
        if value is None:
            base.pop(key, None)
        elif isinstance(value, dict):
            base[key] = merge_patch(base.get(key), value)
        else:
            base[key] = value
    return base


def _history_path(directory: Path) -> Path:
    return directory / ".cas_keys.json"


def _load_history(directory: Path) -> Dict[str, List[str]]:
    raw = _read_json(_history_path(directory), {})
    out: Dict[str, List[str]] = {}
    for key, value in raw.items():
        if isinstance(value, list):
            out[str(key)] = [str(item) for item in value]
    return out


def _keys_modified_since(history: Mapping[str, List[str]], expect_rev: int, current_rev: int) -> set[str]:
    touched: set[str] = set()
    for rev in range(int(expect_rev) + 1, int(current_rev) + 1):
        touched.update(history.get(str(rev), []))
    return touched


def _check_schema(current: int, schema_ver: int) -> None:
    if int(current) != int(schema_ver):
        raise CasConflictError(
            f"schema_ver mismatch: expect {schema_ver}, current {current}"
        )


def patch_state(
    aid: str,
    patch: Mapping[str, Any],
    *,
    expect_rev: int,
    schema_ver: int,
    root: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    if not isinstance(patch, dict):
        raise ValueError("state patch must be a JSON object")
    with artifact_lock(aid, root) as directory:
        state_path = directory / "state.json"
        meta_path = directory / "meta.json"
        state = _read_json(state_path, default_state(schema_ver))
        if not state_path.is_file():
            state = default_state(schema_ver)
        current_rev = int(state.get("rev", 0))
        _check_schema(int(state.get("schema_ver", schema_ver)), schema_ver)
        history = _load_history(directory)
        patch_keys = set(patch.keys())
        if int(expect_rev) == current_rev:
            pass
        elif int(expect_rev) < current_rev:
            modified = _keys_modified_since(history, int(expect_rev), current_rev)
            collision = patch_keys & modified
            if collision:
                raise CasConflictError(
                    "same-key CAS collision on " + ",".join(sorted(collision))
                )
        else:
            raise CasConflictError(
                f"expect_rev {expect_rev} is ahead of current rev {current_rev}"
            )
        new_data = merge_patch(state.get("data") or {}, dict(patch))
        new_rev = current_rev + 1
        new_state = {
            "rev": new_rev,
            "schema_ver": int(schema_ver),
            "data": new_data,
        }
        history[str(new_rev)] = sorted(patch_keys)
        atomic_write_json(state_path, new_state)
        atomic_write_json(_history_path(directory), history)
        if not meta_path.is_file():
            atomic_write_json(meta_path, default_meta())
        return new_state


def patch_meta(
    aid: str,
    patch: Mapping[str, Any],
    *,
    schema_ver: Optional[int] = None,
    expect_dist_hash: Optional[str] = None,
    check_dist_hash: bool = False,
    root: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    if not isinstance(patch, dict):
        raise ValueError("meta patch must be a JSON object")
    with artifact_lock(aid, root) as directory:
        meta_path = directory / "meta.json"
        meta = _read_json(meta_path, default_meta())
        if schema_ver is not None:
            _check_schema(int(meta.get("schema_ver", 0)), schema_ver)
        if check_dist_hash and meta.get("dist_hash") != expect_dist_hash:
            raise CasConflictError(
                "expect_dist_hash mismatch: "
                f"expect {expect_dist_hash!r}, current {meta.get('dist_hash')!r}"
            )
        new_meta = merge_patch(meta, dict(patch))
        atomic_write_json(meta_path, new_meta)
        return new_meta


def publish_meta(
    aid: str,
    dist_hash: str,
    *,
    expect_dist_hash: Optional[str] = None,
    require_expect: bool = False,
    root: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    with artifact_lock(aid, root) as directory:
        meta_path = directory / "meta.json"
        meta = _read_json(meta_path, default_meta())
        current_hash = meta.get("dist_hash")
        if require_expect or expect_dist_hash is not None:
            if current_hash != expect_dist_hash:
                raise CasConflictError(
                    "expect_dist_hash mismatch: "
                    f"expect {expect_dist_hash!r}, current {current_hash!r}"
                )
        new_meta = {
            "schema_ver": int(meta.get("schema_ver", 0)) + 1,
            "dist_hash": dist_hash,
        }
        atomic_write_json(meta_path, new_meta)
        state_path = directory / "state.json"
        if not state_path.is_file():
            atomic_write_json(state_path, default_state())
        return new_meta
