"""Root-side ingest of agent bundles dropped into inbox/<workload_id>.bundle/.

An unprivileged agent writes workload.json, prompts/, checks/ (and optional ref/)
plus MANIFEST.sha256 (written last). Root snapshots the bundle into
<campaigns>/_bundles/<workload_id>.<manifest12>/ and emits <workload_id>.workload.json with
source_dir rewritten to that snapshot. Agent-supplied source_dir is ignored.
Standalone on purpose: admit.py can import it freely. Check scripts are linted
via qctl.foreman_lint at snapshot time.
"""
import hashlib
import json
import os
import pathlib
import re
import shutil
import stat
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

MAX_FILES = 1500
MAX_FILE_BYTES = 1 << 20
MAX_TOTAL_BYTES = 16 << 20
MAX_DEPTH = 4
MAX_BUNDLES_PER_TICK = 5
MAX_ENTRIES = 2500
MAX_STAGE_ROOT_BYTES = 256 << 20
CLASS_HEADER = "# abash-class: read-only"
CLASS_HEAD_LINES = 12
LINT_ALLOW_MARKER = "# lint-allow:"
READY_GRACE_SEC = 900
MANIFEST = "MANIFEST.sha256"
BUNDLE_RE = re.compile(r"^([A-Za-z0-9_.-]{3,128})\.bundle$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
LINE_RE = re.compile(r"^([0-9a-f]{64})  (\S+)$")
TOP_FILES = {"workload.json", MANIFEST}
TOP_DIRS = {"prompts", "checks", "ref"}


class BundleError(Exception):
    """Hard rejection: the bundle can never become valid."""


class NotReady(BundleError):
    """Possibly still syncing: defer until READY_GRACE_SEC passes."""


def _read_file(dfd: int, name: str, rel: str, state: Dict[str, Any]) -> bytes:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    with os.fdopen(fd, "rb") as fh:
        fst = os.fstat(fh.fileno())
        if not stat.S_ISREG(fst.st_mode):
            raise BundleError(f"not a regular file: {rel}")
        if fst.st_nlink != 1:
            raise BundleError(f"hardlinked file rejected: {rel}")
        if fst.st_size > MAX_FILE_BYTES:
            raise BundleError(f"file too large: {rel}")
        data = fh.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise BundleError(f"file too large: {rel}")
    state["newest"] = max(state["newest"], fst.st_mtime)
    state["bytes"] += len(data)
    if state["bytes"] > MAX_TOTAL_BYTES:
        raise BundleError("bundle too large")
    return data


def _walk(dfd: int, rel: str, depth: int, files: Dict[str, bytes], dirs: List[str], state: Dict[str, Any]) -> None:
    if depth > MAX_DEPTH:
        raise BundleError("bundle nested too deep")
    names: List[str] = []
    with os.scandir(dfd) as it:
        for entry in it:
            names.append(entry.name)
            if len(names) + state["entries"] > MAX_ENTRIES:
                raise BundleError("too many entries")
    state["entries"] += len(names)
    for name in sorted(names):
        r = rel + name
        if not NAME_RE.match(name):
            raise BundleError(f"illegal name: {r}")
        st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
        state["newest"] = max(state["newest"], st.st_mtime)
        if stat.S_ISDIR(st.st_mode):
            if depth == 0 and name not in TOP_DIRS:
                raise BundleError(f"unexpected top-level directory: {r}")
            dirs.append(r)
            cfd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dfd)
            try:
                _walk(cfd, r + "/", depth + 1, files, dirs, state)
            finally:
                os.close(cfd)
        elif stat.S_ISREG(st.st_mode):
            if depth == 0 and name not in TOP_FILES:
                raise BundleError(f"unexpected top-level file: {r}")
            if len(files) >= MAX_FILES:
                raise BundleError("too many files")
            files[r] = _read_file(dfd, name, r, state)
        else:
            raise BundleError(f"symlink or special file rejected: {r}")


def _verify_manifest(files: Dict[str, bytes]) -> None:
    raw = files.get(MANIFEST)
    if raw is None:
        raise NotReady("MANIFEST.sha256 missing (bundle not ready)")
    listed: Dict[str, str] = {}
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        raise BundleError("MANIFEST.sha256 is not UTF-8")
    for ln in lines:
        if not ln.strip():
            continue
        m = LINE_RE.match(ln)
        if not m or m.group(2) in listed:
            raise BundleError(f"bad MANIFEST line: {ln[:80]}")
        listed[m.group(2)] = m.group(1)
    if set(listed) != set(files) - {MANIFEST}:
        raise NotReady("MANIFEST does not match files (missing or extra)")
    for rel, dig in listed.items():
        if hashlib.sha256(files[rel]).hexdigest() != dig:
            raise NotReady(f"sha256 mismatch: {rel}")


def _tree_bytes(root: pathlib.Path) -> int:
    total = 0
    for dp, _dn, fn in os.walk(root):
        for n in fn:
            try:
                total += os.lstat(os.path.join(dp, n)).st_size
            except OSError:
                pass
    return total


def _lint_check_bytes(rel: str, data: bytes) -> None:
    from qctl.foreman_lint import lint as foreman_lint_lint

    fd, tmp_name = tempfile.mkstemp(prefix="qctl-bundle-check-", suffix=".sh")
    try:
        os.write(fd, data)
        os.close(fd)
        fd = -1
        bad = foreman_lint_lint(tmp_name, force="read-only")
    finally:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
    if bad:
        detail = "; ".join(f"line {num}: {msg}" for num, msg in bad[:4])
        raise BundleError(f"foreman_lint failed for {rel}: {detail}")


def _require_check_class(files: Dict[str, bytes]) -> None:
    for rel, data in files.items():
        if not rel.startswith("checks/"):
            continue
        text = data.decode("utf-8", "replace")
        lines = text.splitlines()
        head = lines[:CLASS_HEAD_LINES]
        if not any(ln.strip() == CLASS_HEADER for ln in head):
            raise BundleError(
                f"check script needs exact '{CLASS_HEADER}' header (mandatory lint): {rel}"
            )
        if any(LINT_ALLOW_MARKER in ln for ln in lines):
            raise BundleError(f"check script must contain zero '{LINT_ALLOW_MARKER}' lines: {rel}")
        _lint_check_bytes(rel, data)


def _write_snapshot(tmp: pathlib.Path, files: Dict[str, bytes], dirs: List[str]) -> None:
    tmp.mkdir(mode=0o755)
    os.chmod(tmp, 0o755)
    for d in sorted(dirs):
        (tmp / d).mkdir(mode=0o755, exist_ok=True)
        os.chmod(tmp / d, 0o755)
    for rel, data in files.items():
        mode = 0o755 if rel.startswith("checks/") else 0o644
        fd = os.open(str(tmp / rel), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            os.fchmod(fh.fileno(), mode)


def _stage_one(ctx: Any, bdir: pathlib.Path, wid: str, now: float) -> Tuple[str, Optional[str]]:
    state: Dict[str, Any] = {"newest": 0.0, "bytes": 0, "entries": 0}
    files: Dict[str, bytes] = {}
    dirs: List[str] = []
    cb: Optional[str] = None
    dfd = os.open(str(bdir), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        state["newest"] = os.fstat(dfd).st_mtime
        try:
            _walk(dfd, "", 0, files, dirs, state)
        finally:
            os.close(dfd)
        raw = files.get("workload.json")
        if raw is None:
            raise NotReady("workload.json missing (bundle not ready)")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise BundleError(f"malformed workload.json: {exc}")
        if not isinstance(data, dict):
            raise BundleError("workload.json root must be an object")
        if isinstance(data.get("callback_path"), str):
            cb = data["callback_path"]
        raw_wid = data.get("workload_id")
        if raw_wid is None or raw_wid == "":
            data["workload_id"] = wid
        elif not isinstance(raw_wid, str) or not re.match(r"^[A-Za-z0-9_.-]{3,128}$", raw_wid):
            raise BundleError(f"invalid workload_id {raw_wid!r} (expected 3..128 [A-Za-z0-9_.-])")
        eff_wid = str(data["workload_id"])
        _verify_manifest(files)
        _require_check_class(files)
        inbox = pathlib.Path(ctx.inbox_dir)
        out_wl = inbox / f"{eff_wid}.workload.json"
        if out_wl.exists() or out_wl.is_symlink():
            raise BundleError("workload file already present in inbox")
        root = pathlib.Path(ctx.campaigns_dir) / "_bundles"
        root.mkdir(mode=0o755, parents=True, exist_ok=True)
        final = root / f"{eff_wid}.{hashlib.sha256(files[MANIFEST]).hexdigest()[:12]}"
        if final.is_symlink():
            raise BundleError("staging path is a symlink")
        if not final.is_dir():
            if _tree_bytes(root) + state["bytes"] > MAX_STAGE_ROOT_BYTES:
                raise BundleError("staging quota exceeded (owner must prune _bundles/)")
            tmp = root / f".{eff_wid}.tmp.{os.getpid()}"
            try:
                _write_snapshot(tmp, files, dirs)
                os.replace(tmp, final)
            finally:
                if tmp.exists():
                    shutil.rmtree(tmp, ignore_errors=True)
        data["source_dir"] = str(final)
        wl_tmp = inbox / f".{eff_wid}.workload.json.tmp"
        wl_tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.chmod(wl_tmp, 0o644)
        os.replace(wl_tmp, out_wl)
        ctx.emit_event(
            "BUNDLE_STAGED",
            {"workload_id": eff_wid, "files": len(files), "bytes": state["bytes"], "source_dir": str(final)},
            callback_path=cb,
        )
        shutil.rmtree(bdir, ignore_errors=True)
        return f"STAGE {bdir.name}: {len(files)} file(s), {state['bytes']} bytes -> {final}", cb
    except NotReady as exc:
        if now - state["newest"] < READY_GRACE_SEC:
            return "", cb
        raise BundleError(f"{exc}; incomplete after {READY_GRACE_SEC}s") from exc
    except BundleError as exc:
        exc.cb = cb  # type: ignore[attr-defined]
        raise


def stage_bundles(ctx: Any, now: Optional[float] = None) -> Tuple[List[str], List[Tuple[pathlib.Path, str, str, Optional[str]]]]:
    """Return (messages, failures). Each failure is (path, reason, workload_id, callback_path)."""
    msgs: List[str] = []
    fails: List[Tuple[pathlib.Path, str, str, Optional[str]]] = []
    now = time.time() if now is None else now
    handled = 0
    for p in sorted(pathlib.Path(ctx.inbox_dir).iterdir()):
        m = BUNDLE_RE.match(p.name)
        if not m or p.name.startswith("."):
            continue
        try:
            if not stat.S_ISDIR(os.lstat(p).st_mode):
                continue
        except OSError:
            continue
        if handled >= MAX_BUNDLES_PER_TICK:
            break
        handled += 1
        wid = m.group(1)
        try:
            msg, _cb = _stage_one(ctx, p, wid, now)
            if msg:
                msgs.append(msg)
        except BundleError as exc:
            fails.append((p, str(exc), wid, getattr(exc, "cb", None)))
        except Exception as exc:  # never let one agent bundle crash the queue tick
            fails.append((p, f"bundle error: {type(exc).__name__}: {exc}", wid, None))
    return msgs, fails


def reject_bundle(ctx: Any, path: pathlib.Path, reason: str, wid: str = "", cb: Optional[str] = None) -> None:
    """Move a rejected bundle dir aside (or delete it); never raises."""
    dst = pathlib.Path(ctx.rejected_dir) / f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}_{path.name}"
    try:
        os.replace(path, dst)
    except OSError:
        shutil.rmtree(path, ignore_errors=True)
    ctx.emit_event("REJECTED", {"file": path.name, "workload_id": wid, "reason": reason}, callback_path=cb)




def validate_bundle_dir(bdir: pathlib.Path, *, require_manifest: bool = True) -> Dict[str, Any]:
    """Read-only bundle structure, manifest, and check-script lint verification for CLI dry-run."""
    bdir = pathlib.Path(bdir)
    if bdir.is_symlink() or not bdir.is_dir():
        raise BundleError(f"bundle directory not found or symlink: {bdir}")
    m = BUNDLE_RE.match(bdir.name)
    default_wid = m.group(1) if m else bdir.stem
    state: Dict[str, Any] = {"newest": 0.0, "bytes": 0, "entries": 0}
    files: Dict[str, bytes] = {}
    dirs: List[str] = []
    dfd = os.open(str(bdir), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _walk(dfd, "", 0, files, dirs, state)
    finally:
        os.close(dfd)
    raw = files.get("workload.json")
    if raw is None:
        raise BundleError("workload.json missing from bundle")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise BundleError(f"malformed workload.json: {exc}") from exc
    if not isinstance(data, dict):
        raise BundleError("workload.json root must be an object")
    raw_wid = data.get("workload_id")
    if raw_wid is None or raw_wid == "":
        data["workload_id"] = default_wid
    elif not isinstance(raw_wid, str) or not re.match(r"^[A-Za-z0-9_.-]{3,128}$", raw_wid):
        raise BundleError(f"invalid workload_id {raw_wid!r} (expected 3..128 [A-Za-z0-9_.-])")
    if require_manifest or MANIFEST in files:
        _verify_manifest(files)
    _require_check_class(files)
    return data

__all__ = ["stage_bundles", "reject_bundle", "validate_bundle_dir", "BundleError", "NotReady", "MANIFEST"]


def write_bundle_manifest(bdir: pathlib.Path) -> int:
    """Compute and atomically write MANIFEST.sha256 strictly over all non-manifest files."""
    bdir = pathlib.Path(bdir)
    entries: List[Tuple[str, str]] = []

    def _collect(cur: pathlib.Path, prefix: str) -> None:
        with os.scandir(cur) as it:
            children = sorted(it, key=lambda e: e.name)
        for ent in children:
            rel = f"{prefix}{ent.name}"
            if ent.is_symlink():
                raise BundleError(f"symlink or special file rejected: {rel}")
            if ent.is_dir(follow_symlinks=False):
                _collect(pathlib.Path(ent.path), rel + "/")
            elif ent.is_file(follow_symlinks=False):
                if rel == MANIFEST:
                    continue
                h = hashlib.sha256()
                with open(ent.path, "rb") as fh:
                    for chunk in iter(lambda: fh.read(65536), b""):
                        h.update(chunk)
                entries.append((rel, h.hexdigest()))
            else:
                raise BundleError(f"symlink or special file rejected: {rel}")

    _collect(bdir, "")
    lines = [f"{digest}  {rel}" for rel, digest in sorted(entries)]
    manifest_path = bdir / MANIFEST
    tmp = bdir / f".{MANIFEST}.{os.getpid()}.tmp"
    try:
        tmp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        os.chmod(tmp, 0o644)
        os.replace(tmp, manifest_path)
    finally:
        if tmp.exists():
            tmp.unlink()
    return len(lines)


def _copy_file_with_mode(src_file: pathlib.Path, dst_file: pathlib.Path, mode: int) -> None:
    fd = os.open(str(dst_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as out_fh, open(src_file, "rb") as in_fh:
        shutil.copyfileobj(in_fh, out_fh)


def stage_bundle_to_inbox(src: pathlib.Path, inbox_dir: pathlib.Path, workload_id: str) -> pathlib.Path:
    """Copy a validated bundle dir into inbox/<wid>.bundle writing MANIFEST.sha256 strictly last."""
    src = pathlib.Path(src)
    inbox_dir = pathlib.Path(inbox_dir)
    inbox_dir.mkdir(parents=True, exist_ok=True)
    dest = inbox_dir / f"{workload_id}.bundle"
    if dest.exists() or dest.is_symlink():
        raise BundleError(f"bundle already exists in inbox: {dest}")
    tmp = inbox_dir / f".{workload_id}.{os.getpid()}.staging"
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    old_umask = os.umask(0o002)
    try:
        tmp.mkdir(mode=0o775)
        for p in sorted(src.rglob("*")):
            rel = p.relative_to(src)
            if rel.as_posix() == MANIFEST:
                continue
            target = tmp / rel
            if p.is_symlink():
                raise BundleError(f"symlink rejected: {rel.as_posix()}")
            if p.is_dir():
                target.mkdir(mode=0o775, parents=True, exist_ok=True)
            elif p.is_file():
                target.parent.mkdir(mode=0o775, parents=True, exist_ok=True)
                mode = 0o775 if rel.parts[0] == "checks" else 0o664
                _copy_file_with_mode(p, target, mode)
        _copy_file_with_mode(src / MANIFEST, tmp / MANIFEST, 0o664)
        os.rename(tmp, dest)
        return dest
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    finally:
        os.umask(old_umask)
