#!/usr/bin/env python3
"""Lease-based qctl hold, scoped ref admin, and deferred commands.

tick_maintenance() is invoked from scheduler.run_tick while ctx.lock_path is
already held. It must never flock that same path (self-deadlock).
"""
from __future__ import annotations

import contextlib
import copy
import fcntl
import json
import os
import pathlib
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Set

from pre_actl import scheduler

_TLS = threading.local()
_GIT_WT_LOCK = "/tmp/atools-git-wt.lock"
_MAX_TTL = 900
_FORCE_TTL_CAP = 1800
_DEFAULT_TTL = 300
_ORIG_LOCK_FREE = scheduler.is_campaign_lock_free


class HoldWaitAborted(BaseException):
    def __init__(self, signum: int):
        self.signum = signum


def _owner() -> str:
    return os.environ.get("USER") or os.environ.get("LOGNAME") or "owner"


def _canonical(repo: str) -> str:
    try:
        return str(pathlib.Path(repo).resolve())
    except OSError:
        return str(repo)


def parse_ttl(text: str) -> int:
    raw = str(text).strip().lower()
    if not raw:
        raise ValueError("empty ttl")
    mult = 1
    if raw.endswith("m") and not raw.endswith("ms"):
        mult = 60
        raw = raw[:-1]
    elif raw.endswith("s"):
        raw = raw[:-1]
    if not raw.isdigit():
        raise ValueError(f"bad ttl {text!r}")
    return int(raw) * mult


def clamp_ttl(seconds: int, force: bool) -> int:
    seconds = max(1, int(seconds))
    if force:
        return min(seconds, _FORCE_TTL_CAP)
    return min(seconds, _MAX_TTL)


def effective_timeout(args: Any) -> int:
    wait = getattr(args, "wait_timeout", None)
    if wait is not None:
        return max(1, int(wait))
    return max(1, int(getattr(args, "timeout", 600) or 600))


def effective_ttl(args: Any) -> int:
    raw = getattr(args, "ttl", None)
    if raw is None or str(raw).strip() == "":
        seconds = _DEFAULT_TTL
    else:
        seconds = parse_ttl(str(raw))
    return clamp_ttl(seconds, bool(getattr(args, "force_ttl", False)))


def _state_path(ctx: Any) -> pathlib.Path:
    return ctx.state_dir / "state.json"


def _load_state(ctx: Any) -> Dict[str, Any]:
    data = scheduler.load_queue_state(ctx)
    return data if isinstance(data, dict) else {}


def _save_state(ctx: Any, state: Dict[str, Any]) -> None:
    scheduler._write_json(_state_path(ctx), state)


def _pause_text(ctx: Any) -> str:
    if not ctx.pause_path.is_file():
        return ""
    try:
        return ctx.pause_path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _hold_reason(reason: str) -> str:
    text = (reason or "").strip() or "owner merge window"
    if text.startswith("HOLD:"):
        return text
    return f"HOLD: {text}"


def _iter_task_rows(ctx: Any) -> Iterator[Dict[str, Any]]:
    try:
        pool = ctx.load_pool()
    except Exception:
        pool = []
    for row in pool:
        if isinstance(row, dict):
            yield row
    state = _load_state(ctx)
    for key in ("tasks", "running", "pool"):
        raw = state.get(key)
        if isinstance(raw, list):
            rows = raw
        elif isinstance(raw, dict):
            rows = list(raw.values())
        else:
            continue
        for row in rows:
            if isinstance(row, dict):
                yield row


def _running_on_repo(ctx: Any, canon: str) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []
    for row in _iter_task_rows(ctx):
        if row.get("state") != "running":
            continue
        if _canonical(str(row.get("repo") or "")) != canon:
            continue
        found.append(row)
    return found


def _wip_branch(row: Dict[str, Any]) -> str:
    tid = str(row.get("id") or "").strip()
    if not tid:
        return ""
    slug = str(row.get("slug") or "task").strip() or "task"
    return f"wip/qctl-{tid}-{slug}"


def _git_env() -> Dict[str, str]:
    env = dict(os.environ)
    env.pop("ATOOLS_ALLOW_PUSH", None)
    env.pop("ATOOLS_ALLOW_MAIN", None)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    return env


def _git(repo: str, *args: str) -> subprocess.CompletedProcess:
    cmd = [
        "git", "-C", repo,
        "-c", "core.hooksPath=/dev/null",
        "-c", "commit.gpgsign=false",
        *args,
    ]
    return subprocess.run(cmd, capture_output=True, text=True, env=_git_env())


def _worktrees(repo: str) -> List[Dict[str, str]]:
    proc = _git(repo, "worktree", "list", "--porcelain")
    if proc.returncode != 0:
        return []
    entries: List[Dict[str, str]] = []
    cur: Dict[str, str] = {}
    for line in (proc.stdout or "").splitlines():
        if not line.strip():
            if cur:
                entries.append(cur)
                cur = {}
            continue
        if line.startswith("worktree "):
            if cur:
                entries.append(cur)
            cur = {"path": line.split(" ", 1)[1]}
        elif line.startswith("HEAD "):
            cur["head"] = line.split(" ", 1)[1]
        elif line.startswith("branch "):
            ref = line.split(" ", 1)[1]
            if ref.startswith("refs/heads/"):
                ref = ref[len("refs/heads/"):]
            cur["branch"] = ref
        elif line == "detached":
            cur["detached"] = "1"
    if cur:
        entries.append(cur)
    return entries


def _dirty(path: str) -> bool:
    proc = _git(path, "status", "--porcelain=v1", "--untracked-files=normal")
    if proc.returncode != 0:
        return True
    return bool((proc.stdout or "").strip())


def active_repo_refs(ctx: Any, repo: str) -> Set[str]:
    """Active base refs and qctl wip branches for a canonical repo."""
    canon = _canonical(repo)
    refs: Set[str] = set()
    for row in _running_on_repo(ctx, canon):
        base = str(row.get("base_ref") or "").strip()
        if base:
            refs.add(base)
        wip = _wip_branch(row)
        if wip:
            refs.add(wip)
    for entry in _worktrees(canon):
        branch = entry.get("branch") or ""
        path = entry.get("path") or ""
        if not branch:
            continue
        if (
            branch.startswith("wip/qctl-")
            or branch.startswith("wip/s3-")
            or "wt-qctl-" in path
            or "wt-s3-" in path
        ):
            refs.add(branch)
    return refs


def _running_wave_ids(ctx: Any) -> Set[str]:
    ids: Set[str] = set()
    for row in _iter_task_rows(ctx):
        if row.get("state") == "running" and row.get("wave_id"):
            ids.add(str(row["wave_id"]))
    state = _load_state(ctx)
    raw = state.get("running_wave_ids")
    if raw is None:
        raw = state.get("running_waves") or []
    if isinstance(raw, dict):
        ids.update(str(key) for key in raw.keys())
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, str):
                ids.add(item)
            elif isinstance(item, dict) and item.get("wave_id"):
                ids.add(str(item["wave_id"]))
    return ids


def _collides(ctx: Any, canon: str, ref: str) -> bool:
    for row in _running_on_repo(ctx, canon):
        base = str(row.get("base_ref") or "")
        wip = _wip_branch(row)
        if ref == "*" or ref == base or (wip and ref == wip):
            return True
    return False


def _scoped_lock_free(ctx: Any, canon: str, ref: str) -> bool:
    if _collides(ctx, canon, ref):
        return False
    if ref == "*":
        return bool(_ORIG_LOCK_FREE(ctx, canon, None))
    return bool(_ORIG_LOCK_FREE(ctx, canon, ref))


def _emit(ctx: Any, event: str, payload: Dict[str, Any]) -> None:
    try:
        ctx.emit_event(event, payload)
    except Exception as exc:
        print(f"WARN: history event {event} failed: {exc}", file=sys.stderr)


def _notify_expired() -> None:
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1" or os.environ.get("QCTL_ROOT"):
        return
    try:
        scheduler._send_bench_alert("HOLD expired -> auto-resumed")
    except Exception:
        return


def _clear_pause_if_hold(ctx: Any, reason: str) -> None:
    current = _pause_text(ctx).strip()
    if not current:
        return
    if current == reason.strip() or current.startswith("HOLD:"):
        scheduler._unlink_quiet(ctx.pause_path)
        scheduler._clear_stale_pause_artifacts(ctx)


def _pop_lease(state: Dict[str, Any]) -> None:
    for key in ("pause_reason", "hold_expires_at", "hold_owner", "pause_owner"):
        state.pop(key, None)


@contextlib.contextmanager
def _queue_lock(ctx: Any):
    with scheduler.QueueLock(ctx):
        yield


@contextlib.contextmanager
def _git_wt_lock(timeout: float = 30.0):
    fd = os.open(_GIT_WT_LOCK, os.O_CREAT | os.O_RDWR, 0o644)
    acquired = False
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("flock -w 30 /tmp/atools-git-wt.lock timed out")
                time.sleep(0.05)
        yield
    finally:
        if acquired:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _place_global(ctx: Any, reason: str, ttl: int, owner: str) -> Dict[str, Any]:
    our_reason = _hold_reason(reason)
    expires = time.time() + ttl
    with _queue_lock(ctx):
        state = _load_state(ctx)
        prev_text = _pause_text(ctx)
        was_paused = bool(state.get("paused")) or bool(prev_text.strip())
        placement = {
            "kind": "global",
            "was_paused": was_paused,
            "prev_reason": state.get("pause_reason"),
            "prev_expires": state.get("hold_expires_at"),
            "prev_owner": state.get("hold_owner"),
            "prev_pause_owner": state.get("pause_owner"),
            "prev_paused": bool(state.get("paused")),
            "our_reason": our_reason,
            "our_expires": expires,
            "acquired": True,
        }
        state["paused"] = True
        state["hold_expires_at"] = expires
        state["hold_owner"] = owner
        state["pause_owner"] = owner
        if not was_paused:
            state["pause_reason"] = our_reason
            scheduler.atomic_write(ctx.pause_path, our_reason + "\n", 0o644)
        elif not state.get("pause_reason"):
            state["pause_reason"] = prev_text.strip() or our_reason
        _save_state(ctx, state)
    return placement


def _place_scoped(ctx: Any, repo: str, ref: str, reason: str, ttl: int, owner: str) -> Dict[str, Any]:
    canon = _canonical(repo)
    key = f"{canon}::{ref}"
    now = time.time()
    created = scheduler.utc_iso()
    entry = {
        "repo": canon,
        "ref": ref,
        "expires_at": now + ttl,
        "created_at": created,
        "reason": (reason or "").strip() or "owner merge window",
        "owner": owner,
    }
    with _queue_lock(ctx):
        state = _load_state(ctx)
        holds = state.get("scoped_holds")
        if not isinstance(holds, dict):
            holds = {}
        holds[key] = entry
        state["scoped_holds"] = holds
        _save_state(ctx, state)
    return {
        "kind": "scoped",
        "key": key,
        "created_at": created,
        "repo": canon,
        "ref": ref,
        "acquired": True,
    }


def _rollback(ctx: Any, placement: Dict[str, Any], why: str) -> None:
    if not placement.get("acquired"):
        return
    with _queue_lock(ctx):
        state = _load_state(ctx)
        if placement.get("kind") == "scoped":
            holds = state.get("scoped_holds")
            if isinstance(holds, dict):
                rec = holds.get(placement.get("key"))
                if isinstance(rec, dict) and rec.get("created_at") == placement.get("created_at"):
                    holds.pop(placement.get("key"), None)
                    state["scoped_holds"] = holds
                    _save_state(ctx, state)
        else:
            if not placement.get("was_paused"):
                state["paused"] = False
                _pop_lease(state)
                if _pause_text(ctx).strip() == str(placement.get("our_reason") or "").strip():
                    scheduler._unlink_quiet(ctx.pause_path)
                    scheduler._clear_stale_pause_artifacts(ctx)
                _save_state(ctx, state)
            else:
                state["paused"] = True
                if placement.get("prev_reason") is None:
                    state.pop("pause_reason", None)
                else:
                    state["pause_reason"] = placement["prev_reason"]
                if placement.get("prev_expires") is None:
                    state.pop("hold_expires_at", None)
                else:
                    state["hold_expires_at"] = placement["prev_expires"]
                if placement.get("prev_owner") is None:
                    state.pop("hold_owner", None)
                else:
                    state["hold_owner"] = placement["prev_owner"]
                if placement.get("prev_pause_owner") is None:
                    state.pop("pause_owner", None)
                else:
                    state["pause_owner"] = placement["prev_pause_owner"]
                _save_state(ctx, state)
        _emit(ctx, "HOLD_ABORTED", {"why": why, "kind": placement.get("kind"), "key": placement.get("key")})
    placement["acquired"] = False


def _wait_ready(predicate: Callable[[], bool], timeout: int) -> bool:
    deadline = time.monotonic() + max(1, int(timeout))
    previous = []

    def _on_signal(signum, _frame):
        raise HoldWaitAborted(signum)

    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous.append((sig, signal.signal(sig, _on_signal)))
        while True:
            if predicate():
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)
    finally:
        for sig, old in previous:
            signal.signal(sig, old)


def cmd_hold(ctx: Any, args: Any) -> int:
    """Acquire a global or scoped hold. Roll back unless the lock is free."""
    try:
        ttl = effective_ttl(args)
    except ValueError as exc:
        print(f"FATAL: {exc}", file=sys.stderr)
        return 2
    timeout = effective_timeout(args)
    reason = str(getattr(args, "reason", "") or "").strip()
    owner = _owner()
    repo = getattr(args, "repo", None)
    ref = str(getattr(args, "ref", None) or "*")
    if repo:
        placement = _place_scoped(ctx, str(repo), ref, reason, ttl, owner)
        canon = placement["repo"]

        def ready() -> bool:
            return _scoped_lock_free(ctx, canon, ref)
    else:
        placement = _place_global(ctx, reason, ttl, owner)

        def ready() -> bool:
            return bool(_ORIG_LOCK_FREE(ctx))

    setattr(args, "hold_placement", placement)
    try:
        ok = _wait_ready(ready, timeout)
    except HoldWaitAborted as exc:
        _rollback(ctx, placement, f"signal {exc.signum}")
        print(f"HOLD_ABORTED signal {exc.signum}", file=sys.stderr)
        return 1
    except BaseException:
        _rollback(ctx, placement, "error")
        print("HOLD_ABORTED", file=sys.stderr)
        raise
    if not ok:
        _rollback(ctx, placement, "timeout")
        print("TIMEOUT waiting for active campaign lock to release.", file=sys.stderr)
        return 1
    if repo:
        print(f"HOLD READY: scoped hold {placement['repo']}::{ref}; campaign lock is free.")
    else:
        print(
            "HOLD READY: queue paused and campaign lock is free. "
            "Safe to run MERGE_PLAN.sh; run 'qctl resume' when done."
        )
    return 0


def _release(ctx: Any, placement: Optional[Dict[str, Any]]) -> None:
    if not placement or not placement.get("acquired"):
        return
    with _queue_lock(ctx):
        state = _load_state(ctx)
        if placement.get("kind") == "scoped":
            holds = state.get("scoped_holds")
            if isinstance(holds, dict):
                rec = holds.get(placement.get("key"))
                if isinstance(rec, dict) and rec.get("created_at") == placement.get("created_at"):
                    holds.pop(placement.get("key"), None)
                    state["scoped_holds"] = holds
                    _save_state(ctx, state)
        elif not placement.get("was_paused"):
            current = _pause_text(ctx).strip()
            ours = str(placement.get("our_reason") or "").strip()
            if current == ours or not current:
                if current:
                    scheduler._unlink_quiet(ctx.pause_path)
                    scheduler._clear_stale_pause_artifacts(ctx)
                state["paused"] = False
                _pop_lease(state)
                _save_state(ctx, state)
            else:
                state["paused"] = True
                state["pause_reason"] = current
                if state.get("hold_expires_at") == placement.get("our_expires"):
                    state.pop("hold_expires_at", None)
                    state.pop("hold_owner", None)
                _save_state(ctx, state)
        else:
            state["paused"] = True
            if placement.get("prev_expires") is None:
                state.pop("hold_expires_at", None)
            else:
                state["hold_expires_at"] = placement["prev_expires"]
            if placement.get("prev_owner") is None:
                state.pop("hold_owner", None)
            else:
                state["hold_owner"] = placement["prev_owner"]
            _save_state(ctx, state)
    placement["acquired"] = False


def _forward_subprocess(cmd: List[str]) -> int:
    proc = subprocess.Popen(cmd, start_new_session=True)
    previous = []

    def _forward(signum, _frame):
        try:
            os.killpg(proc.pid, signum)
        except OSError:
            proc.terminate()

    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous.append((sig, signal.signal(sig, _forward)))
        return int(proc.wait())
    finally:
        for sig, old in previous:
            signal.signal(sig, old)


def cmd_with_hold(ctx: Any, args: Any, cmd: List[str]) -> int:
    if not cmd:
        print("FATAL: with-hold requires a command after --", file=sys.stderr)
        return 2
    rc = cmd_hold(ctx, args)
    placement = getattr(args, "hold_placement", None)
    if rc != 0:
        return rc
    try:
        return _forward_subprocess(cmd)
    finally:
        _release(ctx, placement)


def cmd_resume(ctx: Any, args: Any) -> int:
    repo = getattr(args, "repo", None)
    with _queue_lock(ctx):
        state = _load_state(ctx)
        if repo:
            ref = str(getattr(args, "ref", None) or "*")
            key = f"{_canonical(str(repo))}::{ref}"
            holds = state.get("scoped_holds")
            if not isinstance(holds, dict):
                holds = {}
            holds.pop(key, None)
            state["scoped_holds"] = holds
            _save_state(ctx, state)
            print(f"SCOPED HOLD RELEASED: {key}")
            return 0
        if ctx.pause_path.exists():
            ctx.pause_path.unlink()
        scheduler._clear_stale_pause_artifacts(ctx)
        state["paused"] = False
        _pop_lease(state)
        _save_state(ctx, state)
        scheduler.render_status_md(ctx, ctx.load_pool(), ctx.load_history(), ctx.load_limits())
    print("Queue RESUMED.")
    return 0


def _protected_ref(ref: str) -> bool:
    if os.environ.get("ATOOLS_ALLOW_MAIN") == "1":
        return False
    name = str(ref or "").strip()
    if name in ("main", "master"):
        return True
    return name.startswith("release")


def _ancestor(repo: str, older: str, newer: str) -> bool:
    proc = _git(repo, "merge-base", "--is-ancestor", older, newer)
    return proc.returncode == 0


def _suggest_defer(ctx: Any, repo: str, target: str, source: str) -> str:
    wave = ""
    canon = _canonical(repo)
    for row in _running_on_repo(ctx, canon):
        base = str(row.get("base_ref") or "")
        wip = _wip_branch(row)
        if target == base or target == wip:
            wave = str(row.get("wave_id") or "")
            break
    hint = f"qctl defer --after-wave {wave or '<wave_id>'} -- qctl ref-ff {repo} {target} {source}"
    return f"REJECT: {target} is in use by an active wave{(' ' + wave) if wave else ''}. Suggest: {hint}"


def cmd_ref_ff(ctx: Any, args: Any) -> int:
    repo = _canonical(str(args.repo))
    target = str(args.target_ref)
    source = str(args.source_ref)
    if _protected_ref(target):
        print(f"REJECT: protected ref {target}", file=sys.stderr)
        return 2
    if not pathlib.Path(repo).is_dir():
        print(f"REJECT: missing repo {repo}", file=sys.stderr)
        return 2
    active = active_repo_refs(ctx, repo)
    if target in active:
        print(_suggest_defer(ctx, repo, target, source), file=sys.stderr)
        return 2
    if not _ancestor(repo, target, source):
        print(f"REJECT: {target} is not an ancestor of {source}", file=sys.stderr)
        return 2
    repo_path = str(pathlib.Path(repo).resolve())
    checked = [wt for wt in _worktrees(repo) if wt.get("branch") == target]
    own = [wt for wt in checked if str(pathlib.Path(wt["path"]).resolve()) == repo_path]
    other = [wt for wt in checked if str(pathlib.Path(wt["path"]).resolve()) != repo_path]
    if other and not own:
        print(f"REJECT: {target} is checked out in worktree {other[0].get('path')}", file=sys.stderr)
        return 2
    try:
        with _git_wt_lock():
            if own:
                wt_path = str(pathlib.Path(own[0]["path"]).resolve())
                if wt_path != repo_path:
                    print(f"REJECT: {target} is checked out in worktree {wt_path}", file=sys.stderr)
                    return 2
                if _dirty(wt_path):
                    print(f"REJECT: {target} is checked out dirty in {wt_path}", file=sys.stderr)
                    return 2
                proc = _git(repo, "merge", "--ff-only", source)
            else:
                if any(_dirty(wt["path"]) for wt in checked):
                    print(f"REJECT: {target} is checked out dirty", file=sys.stderr)
                    return 2
                old = (_git(repo, "rev-parse", "--verify", f"{target}^{{commit}}").stdout or "").strip()
                new = (_git(repo, "rev-parse", "--verify", f"{source}^{{commit}}").stdout or "").strip()
                if not old or not new:
                    print("REJECT: cannot resolve refs", file=sys.stderr)
                    return 1
                proc = _git(repo, "update-ref", f"refs/heads/{target}", new, old)
    except TimeoutError as exc:
        print(f"REJECT: {exc}", file=sys.stderr)
        return 1
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        print(f"REJECT: fast-forward failed: {detail}", file=sys.stderr)
        return proc.returncode or 1
    print(f"FF {target} <- {source}")
    return 0


def _branch_of_target(repo: str, target: str) -> Optional[Dict[str, str]]:
    path = pathlib.Path(target)
    if path.exists():
        resolved = str(path.resolve())
        for entry in _worktrees(repo):
            if str(pathlib.Path(entry.get("path") or "").resolve()) == resolved:
                return entry
        return {"path": resolved, "branch": ""}
    for entry in _worktrees(repo):
        if entry.get("branch") == target:
            return entry
    return {"branch": target, "path": ""}


def cmd_wt_prune(ctx: Any, args: Any) -> int:
    repo = _canonical(str(args.repo))
    merged_into = str(getattr(args, "merged_into", None) or "HEAD")
    targets = list(getattr(args, "targets", None) or [])
    if not targets:
        print("FATAL: wt-prune requires a worktree path or branch", file=sys.stderr)
        return 2
    active = active_repo_refs(ctx, repo)
    plan: List[Dict[str, str]] = []
    for target in targets:
        info = _branch_of_target(repo, str(target)) or {}
        branch = info.get("branch") or ("" if pathlib.Path(str(target)).exists() else str(target))
        if not branch:
            print(f"REJECT: cannot resolve branch for {target}", file=sys.stderr)
            return 2
        if _protected_ref(branch):
            print(f"REJECT: protected ref {branch}", file=sys.stderr)
            return 2
        if branch in active:
            print(f"REJECT: {branch} is in use by an active wave", file=sys.stderr)
            return 2
        if not _ancestor(repo, branch, merged_into):
            print(f"REJECT: {branch} is not merged into {merged_into}", file=sys.stderr)
            return 2
        plan.append({"branch": branch, "path": info.get("path") or "", "target": str(target)})
    repo_path = str(pathlib.Path(repo).resolve())
    try:
        with _git_wt_lock():
            for item in plan:
                wt_path = item["path"]
                if wt_path and str(pathlib.Path(wt_path).resolve()) != repo_path and pathlib.Path(wt_path).exists():
                    proc = _git(repo, "worktree", "remove", wt_path)
                    if proc.returncode != 0:
                        detail = (proc.stderr or proc.stdout or "").strip()
                        print(f"REJECT: worktree remove failed: {detail}", file=sys.stderr)
                        return proc.returncode or 1
                proc = _git(repo, "branch", "-d", item["branch"])
                if proc.returncode != 0:
                    detail = (proc.stderr or proc.stdout or "").strip()
                    print(f"REJECT: branch -d failed: {detail}", file=sys.stderr)
                    return proc.returncode or 1
                print(f"PRUNED {item['branch']}")
    except TimeoutError as exc:
        print(f"REJECT: {exc}", file=sys.stderr)
        return 1
    return 0


def _deferred_path(ctx: Any) -> pathlib.Path:
    return pathlib.Path(ctx.root) / "deferred.json"


def _load_deferred(ctx: Any) -> Dict[str, Any]:
    path = _deferred_path(ctx)
    if not path.is_file() or path.is_symlink():
        return {"items": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"items": []}
    if isinstance(data, list):
        return {"items": [row for row in data if isinstance(row, dict)]}
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        return {"items": [row for row in data["items"] if isinstance(row, dict)]}
    if isinstance(data, dict) and isinstance(data.get("cmd"), list):
        return {"items": [data]}
    return {"items": []}


def _save_deferred(ctx: Any, doc: Dict[str, Any]) -> None:
    scheduler.atomic_write(_deferred_path(ctx), json.dumps(doc, sort_keys=True, indent=2) + "\n", 0o644)


def cmd_defer(ctx: Any, args: Any, cmd: List[str]) -> int:
    if getattr(args, "list", False):
        return cmd_defer_list(ctx)
    after = str(getattr(args, "after_wave", "") or "").strip()
    if not after:
        print("FATAL: defer requires --after-wave or --list", file=sys.stderr)
        return 2
    if not cmd:
        print("FATAL: defer rejects an empty command", file=sys.stderr)
        return 2
    label = str(getattr(args, "label", "") or "").strip()
    if not label:
        label = f"defer-{scheduler.utc_stamp()}-{os.getpid()}"
    entry = {
        "id": label,
        "after_wave": after,
        "cmd": list(cmd),
        "created_at": scheduler.utc_iso(),
        "status": "pending",
        "run_on_any_exit": bool(getattr(args, "run_on_any_exit", False)),
    }
    with _queue_lock(ctx):
        doc = _load_deferred(ctx)
        doc["items"] = [row for row in doc["items"] if row.get("id") != label]
        doc["items"].append(entry)
        _save_deferred(ctx, doc)
    print(f"DEFERRED {label} after {after}")
    return 0


def cmd_defer_list(ctx: Any) -> int:
    doc = _load_deferred(ctx)
    for row in doc["items"]:
        cmd = " ".join(str(part) for part in (row.get("cmd") or []))
        print(f"{row.get('id')}\t{row.get('status')}\t{row.get('after_wave')}\t{cmd}")
    return 0


def _clean_env() -> Dict[str, str]:
    env = dict(os.environ)
    env.pop("ATOOLS_ALLOW_PUSH", None)
    env.pop("ATOOLS_ALLOW_MAIN", None)
    return env


def _wave_finished(ctx: Any, wave_id: str, any_exit: bool) -> bool:
    if wave_id in _running_wave_ids(ctx):
        return False
    exits: List[Any] = []
    try:
        history = ctx.load_history()
    except Exception:
        history = []
    for rec in history:
        if not isinstance(rec, dict):
            continue
        if rec.get("event") != "WAVE_COMPLETED" or str(rec.get("wave_id") or "") != wave_id:
            continue
        if "exit_code" in rec:
            exits.append(rec.get("exit_code"))
    if not exits:
        return False
    if any_exit:
        return True
    for code in exits:
        try:
            if int(code) == 0:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _run_deferred_item(ctx: Any, item: Dict[str, Any]) -> None:
    cmd = list(item.get("cmd") or [])
    tail = ""
    code = 1
    try:
        proc = subprocess.run(
            cmd,
            shell=False,
            timeout=120,
            capture_output=True,
            text=True,
            env=_clean_env(),
        )
        code = int(proc.returncode)
        tail = ((proc.stdout or "") + (proc.stderr or ""))[-2000:]
    except subprocess.TimeoutExpired as exc:
        code = 124
        out = exc.stdout or ""
        err = exc.stderr or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        if isinstance(err, bytes):
            err = err.decode("utf-8", "replace")
        tail = (out + err)[-2000:]
    except Exception as exc:
        code = 1
        tail = str(exc)[-2000:]
    item["status"] = "done" if code == 0 else "failed"
    item["exit_code"] = code
    item["output_tail"] = tail
    _emit(ctx, "DEFERRED_EXECUTED", {
        "id": item.get("id"),
        "after_wave": item.get("after_wave"),
        "exit_code": code,
        "status": item["status"],
    })


def _expire_and_defer(ctx: Any) -> None:
    state = _load_state(ctx)
    original = copy.deepcopy(state)
    now = time.time()
    if state.get("paused") and state.get("hold_expires_at") is not None:
        try:
            expired = now > float(state["hold_expires_at"])
        except (TypeError, ValueError):
            expired = False
        if expired:
            reason = str(state.get("pause_reason") or "")
            state["paused"] = False
            _pop_lease(state)
            _clear_pause_if_hold(ctx, reason)
            _emit(ctx, "HOLD_EXPIRED_AUTO_RESUMED", {"reason": reason})
            _notify_expired()
    holds = state.get("scoped_holds")
    if isinstance(holds, dict):
        kept: Dict[str, Any] = {}
        expired_rows = []
        for key, rec in holds.items():
            if not isinstance(rec, dict):
                continue
            try:
                exp = float(rec.get("expires_at"))
            except (TypeError, ValueError):
                kept[str(key)] = rec
                continue
            if now > exp:
                expired_rows.append((str(key), rec))
            else:
                kept[str(key)] = rec
        if expired_rows:
            state["scoped_holds"] = kept
            for key, rec in expired_rows:
                _emit(ctx, "SCOPED_HOLD_EXPIRED", {"key": key, "repo": rec.get("repo"), "ref": rec.get("ref")})
    if state != original:
        _save_state(ctx, state)

    doc = _load_deferred(ctx)
    changed = False
    for item in doc["items"]:
        if item.get("status") != "pending":
            continue
        wave_id = str(item.get("after_wave") or "")
        if not wave_id or not _wave_finished(ctx, wave_id, bool(item.get("run_on_any_exit"))):
            continue
        item["status"] = "running"
        changed = True
        _save_deferred(ctx, doc)
        _run_deferred_item(ctx, item)
        changed = True
    if changed:
        _save_deferred(ctx, doc)


def tick_maintenance(ctx: Any) -> None:
    """Idempotent lease expiry and deferred-command runner.

    Safe to call from scheduler.run_tick while the queue flock is held.
    Never acquires ctx.lock_path.
    """
    if getattr(_TLS, "busy", False):
        return
    _TLS.busy = True
    try:
        _expire_and_defer(ctx)
    finally:
        _TLS.busy = False


def cmd_daemon(ctx: Any) -> int:
    while True:
        try:
            scheduler.run_tick(ctx, sync_wave=False)
        except Exception as exc:
            print(f"WARN: qctl tick failed: {exc}", file=sys.stderr)
        try:
            poll = max(5, int(ctx.load_limits().get("poll_interval_sec", 15)))
        except Exception:
            poll = 15
        time.sleep(poll)


def _wrapped_is_campaign_lock_free(ctx: Any, repo: Optional[str] = None, base_ref: Optional[str] = None) -> bool:
    if repo is not None and base_ref is not None:
        try:
            if scheduler.matching_scoped_hold(scheduler.load_queue_state(ctx), str(repo), str(base_ref)):
                return False
        except Exception:
            pass
    return bool(_ORIG_LOCK_FREE(ctx, repo=repo, base_ref=base_ref))


def install_lock_wrapper() -> None:
    """Treat unexpired scoped holds as campaign-lock busy during dispatch."""
    if scheduler.is_campaign_lock_free is not _wrapped_is_campaign_lock_free:
        scheduler.is_campaign_lock_free = _wrapped_is_campaign_lock_free


install_lock_wrapper()
