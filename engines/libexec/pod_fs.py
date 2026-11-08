#!/usr/bin/env python3
import argparse, hashlib, json, os, pathlib, shutil, stat, sys, tempfile

def fail(msg, code=2):
    print(f"pod_fs: {msg}", file=sys.stderr)
    raise SystemExit(code)

def parse_request(prompt):
    files_line = verify_line = None
    for line in prompt.splitlines():
        s = line.strip()
        if files_line is None and s.startswith("FILES:"):
            files_line = s.split(":", 1)[1].strip()
        elif verify_line is None and s.startswith("VERIFY:"):
            verify_line = s.split(":", 1)[1].strip()
    if not files_line:
        fail("an explicit non-empty FILES: line is mandatory", 64)
    if not verify_line:
        fail("an explicit one-line VERIFY: command is mandatory", 64)
    if len(verify_line.encode("utf-8")) > 4096:
        fail("VERIFY command exceeds 4096 bytes", 64)
    items = [x.strip().rstrip(";") for x in files_line.split(",") if x.strip()]
    if not items:
        fail("FILES: contains no paths", 64)
    out = []
    for item in items:
        raw_parts = item.split("/")
        p = pathlib.PurePosixPath(item)
        if p.is_absolute() or any(x in ("", ".", "..") for x in raw_parts):
            fail(f"unsafe relative path: {item!r}", 64)
        if any(ch in item for ch in "*?[]"):
            fail(f"globs are forbidden in FILES: {item!r}", 64)
        if item.startswith("~") or ".git" in raw_parts:
            fail(f"protected path is forbidden: {item!r}", 64)
        if item not in out:
            out.append(item)
    return out, verify_line

def reject_symlink_components(root, rel, allow_missing=True):
    cur = pathlib.Path(root)
    for i, part in enumerate(pathlib.PurePosixPath(rel).parts):
        cur = cur / part
        try: st = os.lstat(cur)
        except FileNotFoundError:
            if allow_missing: return
            raise
        if stat.S_ISLNK(st.st_mode): fail(f"symlink component rejected: {cur}")
        if i < len(pathlib.PurePosixPath(rel).parts)-1 and not stat.S_ISDIR(st.st_mode):
            fail(f"non-directory path component: {cur}")

def clear_dir(path):
    p = pathlib.Path(path)
    p.mkdir(parents=True, exist_ok=True)
    for entry in p.iterdir():
        if entry.is_dir() and not entry.is_symlink(): shutil.rmtree(entry)
        else: entry.unlink()

def copy_tree_no_links(src, dst):
    src, dst = pathlib.Path(src), pathlib.Path(dst)
    st = os.lstat(src)
    if stat.S_ISLNK(st.st_mode): fail(f"source symlink rejected: {src}")
    if stat.S_ISREG(st.st_mode):
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst, follow_symlinks=False)
        return
    if not stat.S_ISDIR(st.st_mode): fail(f"source must be a regular file or directory: {src}")
    dst.mkdir(parents=True, exist_ok=True)
    for base, dirs, files in os.walk(src, topdown=True, followlinks=False):
        bp = pathlib.Path(base); rel = bp.relative_to(src)
        for name in list(dirs):
            q = bp / name
            if q.is_symlink(): fail(f"directory symlink rejected: {q}")
        dirs[:] = [d for d in dirs if d != ".git"]
        target = dst / rel; target.mkdir(parents=True, exist_ok=True)
        for name in files:
            q = bp / name
            if q.is_symlink() or not stat.S_ISREG(os.lstat(q).st_mode):
                fail(f"symlink/special file rejected: {q}")
            shutil.copy2(q, target / name, follow_symlinks=False)

def secure_owner_modes(root, uid, gid):
    root = pathlib.Path(root)
    for base, dirs, files in os.walk(root, topdown=True, followlinks=False):
        bp = pathlib.Path(base)
        os.chown(bp, uid, gid, follow_symlinks=False); os.chmod(bp, 0o700)
        for name in list(dirs):
            p = bp / name
            if p.is_symlink() or not stat.S_ISDIR(os.lstat(p).st_mode): fail(f"unsafe workspace directory: {p}")
            os.chown(p, uid, gid, follow_symlinks=False); os.chmod(p, 0o700)
        for name in files:
            p = bp / name; st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode): fail(f"unsafe workspace file: {p}")
            os.chown(p, uid, gid, follow_symlinks=False)
            os.chmod(p, 0o700 if (st.st_mode & 0o111) else 0o600)

def scan(root):
    result = {}; root = pathlib.Path(root)
    for base, dirs, files in os.walk(root, topdown=True, followlinks=False):
        bp = pathlib.Path(base)
        for name in list(dirs):
            p = bp / name
            if name == ".git": fail(f"worker-created .git path is forbidden: {p}")
            if p.is_symlink() or not stat.S_ISDIR(os.lstat(p).st_mode): fail(f"worker created unsafe directory: {p}")
        for name in files:
            p = bp / name; st = os.lstat(p)
            rel = p.relative_to(root).as_posix()
            if ".git" in pathlib.PurePosixPath(rel).parts: fail(f"worker-created .git path is forbidden: {p}")
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode): fail(f"worker created unsafe file: {p}")
            h = hashlib.sha256()
            with p.open("rb") as f:
                for chunk in iter(lambda: f.read(1024*1024), b""): h.update(chunk)
            result[rel] = {"sha256": h.hexdigest(), "executable": bool(st.st_mode & 0o111)}
    return result

def scan_allowed(root, allow):
    root = pathlib.Path(root)
    found = {}
    for rel, kind in allow.items():
        base = root / rel
        try:
            reject_symlink_components(root, rel, allow_missing=True)
        except Exception:
            raise
        if not base.exists():
            continue
        if base.is_symlink(): fail(f"source symlink rejected: {base}")
        if kind == "dir":
            for current, dirs, files in os.walk(base, topdown=True, followlinks=False):
                cur = pathlib.Path(current)
                for name in list(dirs):
                    q = cur / name
                    if q.is_symlink() or not stat.S_ISDIR(os.lstat(q).st_mode):
                        fail(f"source directory symlink/special file rejected: {q}")
                    if name == ".git": dirs.remove(name)
                for name in files:
                    q = cur / name
                    st = os.lstat(q)
                    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                        fail(f"source symlink/special file rejected: {q}")
                    h = hashlib.sha256()
                    with q.open("rb") as f:
                        for chunk in iter(lambda: f.read(1024*1024), b""): h.update(chunk)
                    found[q.relative_to(root).as_posix()] = {"sha256": h.hexdigest(), "executable": bool(st.st_mode & 0o111)}
        else:
            st = os.lstat(base)
            if not stat.S_ISREG(st.st_mode): fail(f"source target is not a regular file: {base}")
            h = hashlib.sha256()
            with base.open("rb") as f:
                for chunk in iter(lambda: f.read(1024*1024), b""): h.update(chunk)
            found[rel] = {"sha256": h.hexdigest(), "executable": bool(st.st_mode & 0o111)}
    return found

def fsync_parent(path):
    fd = os.open(str(pathlib.Path(path).parent), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try: os.fsync(fd)
    finally: os.close(fd)

def authorized(rel, allow):
    p = pathlib.PurePosixPath(rel)
    if ".git" in p.parts: return False
    for item, kind in allow.items():
        if rel == item: return True
        if kind == "dir" and rel.startswith(item.rstrip("/") + "/"): return True
    return False

def host_target(root, rel):
    p = pathlib.PurePosixPath(rel)
    if p.is_absolute() or ".." in p.parts: fail(f"unsafe publish path: {rel}")
    cur = pathlib.Path(root)
    for part in p.parts[:-1]:
        cur = cur / part
        if cur.exists() or cur.is_symlink():
            st = os.lstat(cur)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode): fail(f"unsafe host parent: {cur}")
        else:
            cur.mkdir(mode=0o755)
            root_st = os.stat(root)
            os.chown(cur, root_st.st_uid, root_st.st_gid)
            os.chmod(cur, 0o755)
    target = cur / p.parts[-1]
    if target.is_symlink(): fail(f"host destination symlink: {target}")
    return target

def cmd_prepare(a):
    source = pathlib.Path(a.source).resolve(strict=True)
    ws, meta = pathlib.Path(a.workspace), pathlib.Path(a.meta)
    items, verify = parse_request(a.prompt)
    previous = None
    snapshot_path = meta / "snapshot.json"
    if a.resume:
        if not snapshot_path.is_file():
            fail("resume requested but no trusted prior workspace snapshot exists", 64)
        previous = json.loads(snapshot_path.read_text(encoding="utf-8"))
        if previous.get("source") != str(source):
            fail("resume source directory differs from the original pod source; start a new label", 64)
    else:
        clear_dir(ws)
    ws.mkdir(parents=True, exist_ok=True)
    allow = {}
    for rel in items:
        reject_symlink_components(source, rel)
        src = source / rel
        try: st = os.lstat(src); exists = True
        except FileNotFoundError: st = None; exists = False
        if a.resume:
            # Scope types are immutable across resume. The host source may now
            # lack an allowlisted target because an earlier wave intentionally
            # deleted it (including an entire allowed directory).
            prior_allow = previous.get("allow", {})
            if rel not in prior_allow or prior_allow[rel] not in ("file", "dir"):
                fail(f"resume snapshot has no valid scope entry for {rel!r}", 64)
            allow[rel] = prior_allow[rel]
        else:
            allow[rel] = "dir" if exists and stat.S_ISDIR(st.st_mode) else "file"
        dst = ws / rel
        if a.resume:
            if dst.is_symlink(): fail(f"resume workspace symlink rejected: {dst}")
            # The workspace is the durable in-flight state. An absent target
            # may be an intentional deletion from the previous wave; never
            # silently resurrect it from the host source on resume.
            continue
        if exists: copy_tree_no_links(src, dst)
        else: dst.parent.mkdir(parents=True, exist_ok=True)
    secure_owner_modes(ws, a.uid, a.gid)
    meta.mkdir(parents=True, exist_ok=True); os.chown(meta, 0, 0); os.chmod(meta, 0o700)
    workspace_before = scan(ws)
    # Never let stale/unlisted files from a crashed prior wave enter a resumed
    # Runner or its host verifier, even if they are not eventually publishable.
    unlisted = sorted(rel for rel in workspace_before if not authorized(rel, allow))
    if unlisted:
        fail("workspace contains files outside the immutable FILES allowlist: " + ", ".join(unlisted[:40]), 2)
    source_before = scan_allowed(source, allow)
    if not a.resume and source_before != workspace_before:
        fail("source changed while the isolated workspace was being staged; retry the pod", 3)
    baseline_before = workspace_before
    if a.resume:
        if previous.get("allow") != allow:
            fail("warm resume must use exactly the original FILES allowlist; start a new label to change scope", 64)
        if previous.get("source_before", {}) != source_before:
            fail("host source changed since the previous wave; refusing stale-workspace overwrite", 3)
        # Keep the last host-published baseline, not the current workspace state.
        # Otherwise edits made by a Runner that crashed before publication would
        # silently become the baseline and disappear from the next host publish.
        baseline_before = previous.get("before")
        if not isinstance(baseline_before, dict):
            fail("trusted resume snapshot has no valid publication baseline", 64)
    rec = {"source": str(source), "allow": allow, "verify": verify, "before": baseline_before,
           "source_before": source_before,
           "source_root_owner": [os.stat(source).st_uid, os.stat(source).st_gid]}
    fd, tmp = tempfile.mkstemp(prefix="snapshot.", dir=meta)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(rec, f, sort_keys=True); f.flush(); os.fsync(f.fileno())
    os.chown(tmp, 0, 0); os.chmod(tmp, 0o600); os.replace(tmp, meta / "snapshot.json")
    print(",".join(items))

def cmd_verify(a):
    rec = json.loads((pathlib.Path(a.meta) / "snapshot.json").read_text(encoding="utf-8"))
    print(rec["verify"])

def cmd_publish(a):
    meta = pathlib.Path(a.meta); rec = json.loads((meta / "snapshot.json").read_text(encoding="utf-8"))
    source, allow, before = pathlib.Path(rec["source"]), rec["allow"], rec["before"]
    after = scan(a.workspace)
    changed = sorted(k for k,v in after.items() if before.get(k) != v)
    deleted = sorted(k for k in before if k not in after)
    bad = [p for p in changed + deleted if not authorized(p, allow)]
    if bad: fail("unlisted workspace changes rejected: " + ", ".join(bad), 2)

    # Optimistic concurrency check: never overwrite a host-side edit made after staging.
    source_now = scan_allowed(source, allow)
    source_before = rec.get("source_before", {})
    if source_before != source_now:
        drift = sorted(set(source_before) | set(source_now))
        conflicts = [p for p in drift if source_before.get(p) != source_now.get(p)]
        fail("allowlisted host source changed while pod was running: " + ", ".join(conflicts[:40]), 3)

    root_uid, root_gid = rec.get("source_root_owner", [0, 0])
    backup = meta / f"backup.{os.getpid()}"; shutil.rmtree(backup, ignore_errors=True); backup.mkdir(mode=0o700)
    actions = []
    for op, paths in (("write", changed), ("delete", deleted)):
        for rel in paths:
            target = host_target(source, rel); old = None
            workspace_mode = stat.S_IMODE(os.lstat(pathlib.Path(a.workspace)/rel).st_mode) if op == "write" else 0
            if target.exists():
                st = os.lstat(target)
                if not stat.S_ISREG(st.st_mode): fail(f"host target is not regular: {target}")
                old = backup / rel; old.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, old, follow_symlinks=False)
                old_mode, old_uid, old_gid = stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid
                # Workspace staging preserves only the executable bit. Retain
                # host read/write permissions while applying an intentional chmod.
                publish_mode = (old_mode & ~0o111) | (workspace_mode & 0o111)
            else:
                old_mode = 0o644
                old_uid, old_gid = root_uid, root_gid
                publish_mode = 0o755 if (workspace_mode & 0o111) else 0o644
            actions.append((op, rel, old, old_mode, old_uid, old_gid, publish_mode))
    applied = []
    try:
        for op, rel, old, old_mode, old_uid, old_gid, publish_mode in actions:
            target = host_target(source, rel)
            if op == "delete":
                if target.exists():
                    target.unlink(); fsync_parent(target)
            else:
                fd, tmp = tempfile.mkstemp(prefix=".pacer-v4-", dir=str(target.parent))
                try:
                    with os.fdopen(fd, "wb") as out, (pathlib.Path(a.workspace)/rel).open("rb") as inp:
                        shutil.copyfileobj(inp, out); out.flush(); os.fsync(out.fileno())
                    os.chown(tmp, old_uid, old_gid)
                    os.chmod(tmp, publish_mode)
                    os.replace(tmp, target); fsync_parent(target)
                finally:
                    if os.path.exists(tmp): os.unlink(tmp)
            applied.append((op, rel, old, old_mode, old_uid, old_gid))
    except Exception:
        for op, rel, old, old_mode, old_uid, old_gid in reversed(applied):
            target = host_target(source, rel)
            if old is None:
                if target.exists(): target.unlink(); fsync_parent(target)
            else:
                fd, tmp = tempfile.mkstemp(prefix=".pacer-v4-undo-", dir=str(target.parent))
                with os.fdopen(fd, "wb") as out, old.open("rb") as inp:
                    shutil.copyfileobj(inp, out); out.flush(); os.fsync(out.fileno())
                os.chown(tmp, old_uid, old_gid); os.chmod(tmp, old_mode)
                os.replace(tmp, target); fsync_parent(target)
        raise
    finally: shutil.rmtree(backup, ignore_errors=True)
    rec["before"] = scan(a.workspace)
    rec["source_before"] = scan_allowed(source, allow)
    fd, snap_tmp = tempfile.mkstemp(prefix="snapshot.", dir=str(meta))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(rec, f, sort_keys=True); f.flush(); os.fsync(f.fileno())
    os.chown(snap_tmp, 0, 0); os.chmod(snap_tmp, 0o600)
    os.replace(snap_tmp, meta / "snapshot.json"); fsync_parent(meta / "snapshot.json")
    print(",".join(changed + deleted) if changed or deleted else "none")

def cmd_verify_copy(a):
    src = pathlib.Path(a.source)
    dst = pathlib.Path(a.destination)
    meta = pathlib.Path(a.meta)
    rec = json.loads((meta / "snapshot.json").read_text(encoding="utf-8"))
    allow = rec.get("allow")
    if not isinstance(allow, dict) or not allow:
        fail("trusted snapshot has no valid FILES allowlist", 64)
    # Validate the entire Runner workspace before any host-controlled command
    # consumes it. Unlisted files are not merely withheld from publication:
    # they are excluded from the verifier's view and cause a fail-closed error.
    observed = scan(src)
    unlisted = sorted(rel for rel in observed if not authorized(rel, allow))
    if unlisted:
        fail("unlisted workspace files rejected before host VERIFY: " + ", ".join(unlisted[:40]), 2)
    if dst.is_symlink(): fail(f"verifier destination symlink rejected: {dst}")
    clear_dir(dst)
    for rel, kind in sorted(allow.items()):
        source_path = src / rel
        reject_symlink_components(src, rel, allow_missing=True)
        if not source_path.exists():
            continue  # allowed deletion remains absent in the verifier clone
        st = os.lstat(source_path)
        if kind == "dir":
            if not stat.S_ISDIR(st.st_mode): fail(f"allowed directory changed type: {rel}")
        elif not stat.S_ISREG(st.st_mode):
            fail(f"allowed file changed type: {rel}")
        copy_tree_no_links(source_path, dst / rel)
    secure_owner_modes(dst, a.uid, a.gid)
    scan(dst)


def main():
    p=argparse.ArgumentParser(); s=p.add_subparsers(dest="cmd", required=True)
    q=s.add_parser("prepare"); q.add_argument("--source",required=True); q.add_argument("--workspace",required=True); q.add_argument("--meta",required=True); q.add_argument("--prompt",required=True); q.add_argument("--uid",type=int,required=True); q.add_argument("--gid",type=int,required=True); q.add_argument("--resume",action="store_true"); q.set_defaults(fn=cmd_prepare)
    q=s.add_parser("verify"); q.add_argument("--meta",required=True); q.set_defaults(fn=cmd_verify)
    q=s.add_parser("publish"); q.add_argument("--workspace",required=True); q.add_argument("--meta",required=True); q.set_defaults(fn=cmd_publish)
    q=s.add_parser("verify-copy"); q.add_argument("--source",required=True); q.add_argument("--destination",required=True); q.add_argument("--meta",required=True); q.add_argument("--uid",type=int,required=True); q.add_argument("--gid",type=int,required=True); q.set_defaults(fn=cmd_verify_copy)
    a=p.parse_args(); a.fn(a)
if __name__ == "__main__": main()
