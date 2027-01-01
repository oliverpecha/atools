#!/usr/bin/env python3
"""qctl v3.1 — Priority Task Scheduler facade & CLI entrypoint."""
#!/usr/bin/env python3
import argparse
import datetime as dt
import fcntl
import fnmatch
import glob
import hashlib
import hmac
import json
import os
import pathlib
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple
from qctl.scheduler.core import *  # noqa: F401,F403
from qctl.scheduler.state import *  # noqa: F401,F403
from qctl.scheduler.status import *  # noqa: F401,F403
from qctl.scheduler.admit import *  # noqa: F401,F403
from qctl.scheduler.reconcile import *  # noqa: F401,F403
from qctl.scheduler.dispatch import *  # noqa: F401,F403
from qctl.scheduler.selftest import *  # noqa: F401,F403
from qctl.scheduler.outbox_telemetry import (
    maybe_publish_status_snapshot,
    load_status_snapshot,
    render_status_from_outbox_snapshot,
    use_lockless_status,
)

_OrigQueueContext = QueueContext


class _FallbackPath:
    def __init__(self, real: Any, loader: Any, kind: str):
        self._real, self._loader, self._kind = pathlib.Path(real), loader, kind

    def is_file(self) -> bool:
        try:
            return self._real.is_file()
        except OSError:
            snap = self._loader()
            return bool(snap.get("paused")) if self._kind == "pause" and snap else bool(snap)

    def read_text(self, encoding: str = "utf-8", errors: Optional[str] = None) -> str:
        try:
            return self._real.read_text(encoding=encoding, errors=errors)
        except OSError:
            snap = self._loader() or {}
            if self._kind == "pause":
                return str(snap.get("pause_reason") or "manual") + "\n"
            rows = []
            for ev in snap.get("recent_waves") or []:
                rec = dict(ev)
                rec.setdefault("event", "WAVE_COMPLETED")
                rows.append(json.dumps(rec))
            for ev in snap.get("recent_rejections") or []:
                rec = dict(ev)
                rec.setdefault("event", "REJECTED")
                rows.append(json.dumps(rec))
            return ("\n".join(rows) + "\n") if rows else ""

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def __fspath__(self) -> str:
        return os.fspath(self._real)

    def __str__(self) -> str:
        return str(self._real)


def attach_outbox_fallback(ctx: QueueContext) -> None:
    loader = lambda: load_status_snapshot(ctx)
    ctx.pause_path = _FallbackPath(ctx.pause_path, loader, "pause")
    ctx.history_path = _FallbackPath(ctx.history_path, loader, "history")


class QueueContext(_OrigQueueContext):
    def __init__(self, root=None, code_root=None, var_dir=None, sync_dir=None, init_dirs: bool = True):
        try:
            super().__init__(root, code_root, var_dir, sync_dir, init_dirs)
        except OSError:
            super().__init__(root, code_root, var_dir, sync_dir, False)
        attach_outbox_fallback(self)

    def load_limits(self) -> Dict[str, Any]:
        try:
            return super().load_limits()
        except OSError:
            snap = load_status_snapshot(self) or {}
            limits = dict(snap.get("limits") or {})
            limits.setdefault("max_slots", (snap.get("slots") or {}).get("max", 1))
            limits.setdefault("max_batch_size", (snap.get("slots") or {}).get("batch_cap", 1))
            limits.setdefault("allowed_repos", limits.get("allowed_repos") or ["/root/atools"])
            limits.setdefault("allowed_profiles", limits.get("allowed_profiles") or ["python-actl", "rust-w7"])
            return limits

    def load_pool(self) -> List[Dict[str, Any]]:
        try:
            return super().load_pool()
        except OSError:
            snap = load_status_snapshot(self) or {}
            pool: List[Dict[str, Any]] = []
            for key in ("running", "awaiting_ok", "queued", "blocked_dependency"):
                pool.extend(list(snap.get(key) or []))
            return pool

    def load_history(self) -> List[Dict[str, Any]]:
        try:
            return super().load_history()
        except OSError:
            snap = load_status_snapshot(self) or {}
            hist: List[Dict[str, Any]] = []
            for ev in snap.get("recent_waves") or []:
                rec = dict(ev)
                rec.setdefault("event", "WAVE_COMPLETED")
                hist.append(rec)
            for ev in snap.get("recent_rejections") or []:
                rec = dict(ev)
                rec.setdefault("event", "REJECTED")
                hist.append(rec)
            return hist


_orig_cmd_live = cmd_live


def cmd_live(ctx: QueueContext, args: argparse.Namespace) -> int:
    if use_lockless_status(ctx):
        text = render_status_from_outbox_snapshot(ctx)
        _emit_live(text, "")
        return 0
    try:
        return _orig_cmd_live(ctx, args)
    except (PermissionError, OSError):
        text = render_status_from_outbox_snapshot(ctx)
        _emit_live(text, "")
        return 0


def cmd_approve(ctx: QueueContext, args: argparse.Namespace) -> int:
    with QueueLock(ctx):
        pool = ctx.load_pool()
        limits = ctx.load_limits()
        approved = 0
        for t in pool:
            if t["state"] != "awaiting_ok":
                continue
            hit = (
                args.all
                or (args.p0 and int(t["priority"]) == 0)
                or (args.workload and t["workload_id"] == args.workload)
                or (args.task_ids and t["id"] in set(args.task_ids))
            )
            if not hit:
                continue
            src = pathlib.Path(t["source_dir"])
            pbytes = (src / t["prompt"]).resolve().read_bytes()
            cbytes = (src / t["check"]).resolve().read_bytes() if t.get("check") else None
            t["task_sha256"] = compute_task_sha256(t, pbytes, cbytes)
            atomic_write(ctx.owner_ok_dir / f"{t['id']}.sha256", ctx.sign_approval(t["id"], t["task_sha256"]), 0o600)
            t["state"] = "queued"
            t["last_note"] = ""
            approved += 1
            ctx.emit_event("APPROVED", {"task_id": t["id"], "workload_id": t["workload_id"], "task_sha256": t["task_sha256"]}, callback_path=t.get("callback_path"))
        ctx.save_pool(pool)
        render_status_md(ctx, pool, ctx.load_history(), limits)
    print(f"Approved {approved} task(s).")
    return 0


def cmd_cancel(ctx: QueueContext, args: argparse.Namespace) -> int:
    payload = {
        "workload_id": args.workload,
        "priorities": [args.priority] if args.priority is not None else [],
        "task_ids": args.task_ids or [],
        "reason": args.reason or "owner cancel",
    }
    with QueueLock(ctx):
        pool = ctx.load_pool()
        pool[:], n = process_cancel_payload(ctx, payload, pool, owner_override=True)
        ctx.save_pool(pool)
        render_status_md(ctx, pool, ctx.load_history(), ctx.load_limits())
    print(f"Cancelled {n} task(s).")
    return 0


def cmd_reprioritize(ctx: QueueContext, args: argparse.Namespace) -> int:
    if not (0 <= args.priority <= 3):
        print("FATAL: priority must be 0..3", file=sys.stderr)
        return 2
    with QueueLock(ctx):
        pool = ctx.load_pool()
        found = False
        for t in pool:
            if t["id"] == args.task_id:
                old = t["priority"]
                t["priority"] = args.priority
                found = True
                ctx.emit_event("REPRIORITIZED", {"task_id": t["id"], "old_priority": old, "new_priority": args.priority}, callback_path=t.get("callback_path"))
                break
        if not found:
            print(f"Task not found in active pool: {args.task_id}", file=sys.stderr)
            return 1
        ctx.save_pool(pool)
        render_status_md(ctx, pool, ctx.load_history(), ctx.load_limits())
    print(f"Reprioritized {args.task_id} -> P{args.priority} (approval preserved).")
    return 0


def cmd_pause(ctx: QueueContext, reason: str) -> int:
    with QueueLock(ctx):
        atomic_write(ctx.pause_path, (reason or "manual pause") + "\n", 0o644)
        render_status_md(ctx, ctx.load_pool(), ctx.load_history(), ctx.load_limits())
    print(f"Queue PAUSED: {reason or 'manual pause'}")
    return 0


def cmd_resume(ctx: QueueContext) -> int:
    with QueueLock(ctx):
        if ctx.pause_path.exists():
            ctx.pause_path.unlink()
        _clear_stale_pause_artifacts(ctx)
        render_status_md(ctx, ctx.load_pool(), ctx.load_history(), ctx.load_limits())
    print("Queue RESUMED.")
    return 0


def cmd_hold(ctx: QueueContext, args: argparse.Namespace) -> int:
    cmd_pause(ctx, f"HOLD: {args.reason or 'owner merge window'}")
    deadline = time.time() + max(1, int(args.timeout))
    while not is_campaign_lock_free(ctx):
        if time.time() >= deadline:
            print("TIMEOUT waiting for active campaign lock to release.", file=sys.stderr)
            return 1
        time.sleep(1)
    print("HOLD READY: queue paused and campaign lock is free. Safe to run MERGE_PLAN.sh; run 'qctl resume' when done.")
    return 0


def cmd_abort(ctx: QueueContext, args: argparse.Namespace) -> int:
    with QueueLock(ctx):
        pool = ctx.load_pool()
        running = [t for t in pool if t["state"] == "running"]
        pids = sorted({t["runner_pid"] for t in running if isinstance(t.get("runner_pid"), int)})
    if not pids:
        print("No active running wave found.")
        return 0
    for pid in pids:
        try:
            os.killpg(pid, signal.SIGTERM)
            print(f"Sent SIGTERM to wave process group {pid}")
        except OSError:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
    for _ in range(10):
        if not any(pid_is_alive(p) for p in pids) and is_campaign_lock_free(ctx):
            break
        time.sleep(0.5)
    with QueueLock(ctx):
        pool = ctx.load_pool()
        notes = reconcile_running_waves_locked(ctx, pool, ctx.load_history())
        ctx.save_pool(pool)
        render_status_md(ctx, pool, ctx.load_history(), ctx.load_limits())
    for n in notes:
        print(n)
    if args.cleanup:
        for t in running:
            branches: List[str] = []
            for pattern in (f"wip/qctl-{t['id']}-*",):
                listed = ctx.git_ro(t["repo"], ["branch", "--list", pattern]).stdout.strip()
                if listed:
                    branches.extend(ln.strip() for ln in listed.splitlines() if ln.strip())
            worktrees = [
                path
                for path in (
                    pathlib.Path(f"{t['repo']}-wt-qctl-{t['id']}"),
                )
                if path.exists()
            ]
            if branches or worktrees:
                steps = [f"git -C {t['repo']} worktree remove --force {path}" for path in worktrees]
                steps.extend(f"git -C {t['repo']} branch -D {branch}" for branch in branches)
                print(f"OWNER CLEANUP NEEDED ({t['id']}): " + " ; ".join(steps))
    return 0


def cmd_validate(path: str) -> int:
    """Validate a workload.json file or *.bundle/ directory with no queue side effects."""
    ctx = QueueContext(init_dirs=False)
    fpath = pathlib.Path(path)
    is_bundle = (not fpath.is_symlink()) and fpath.is_dir()
    if is_bundle:
        from qctl.scheduler.bundle import BundleError, validate_bundle_dir
        try:
            in_inbox = fpath.resolve().is_relative_to(ctx.inbox_dir.resolve())
        except OSError:
            in_inbox = False
        try:
            data = validate_bundle_dir(fpath, require_manifest=in_inbox)
        except BundleError as exc:
            print(f"INVALID: {exc}")
            return 1
        data["source_dir"] = str(fpath.resolve())
        wfpath = fpath / "workload.json"
    else:
        if not fpath.is_file() or fpath.is_symlink():
            print(f"INVALID: workload not found: {path}")
            return 1
        try:
            data = json.loads(fpath.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON root must be object")
        except Exception as exc:
            print(f"INVALID: malformed workload.json: {exc}")
            return 1
        wfpath = fpath
    limits = ctx.load_limits()
    from qctl.scheduler.schema_lint import format_schema_errors, lint_workload_schema
    schema_errs = lint_workload_schema(data, limits, dry_run=True)
    if schema_errs:
        print(format_schema_errors(schema_errs))
        return 1
    staged: List[Dict[str, Any]] = []
    ok, info = validate_and_admit_workload(
        ctx,
        wfpath,
        data,
        ctx.load_pool(),
        ctx.load_history(),
        limits,
        dry_run=True,
        staged_out=staged,
        allow_external_source_dir=is_bundle,
    )
    if not ok:
        print(f"INVALID: {info}")
        return 1
    print(f"VALID {len(staged)} task(s)")
    for task in staged:
        note = task.get("lane_downgrade_reason") or ""
        extra = f" downgrade={note}" if note else ""
        print(
            f"{task['id']} priority={task['priority']} lane={task['lane']} "
            f"requested_lane={task['requested_lane']}{extra}"
        )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="qctl", description="qctl v3 (qctl) Control Plane")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_status = sub.add_parser("status", help="Print live queue status")
    p_status.add_argument("--md", action="store_true", help="Print Markdown status instead of interactive TUI")
    p_live = sub.add_parser("live", help="Live phase badges, status, and REPORT.txt tail")
    p_live.add_argument("wave_id", nargs="?", default=None)
    p_live.add_argument("--once", action="store_true", help="Print one snapshot and exit")
    p_val = sub.add_parser("validate", help="Validate workload.json or *.bundle/ directory with no queue side effects")
    p_val.add_argument("path")
    sub.add_parser("admit", help="Ingest queue/inbox/ without dispatching")
    p_tick = sub.add_parser("tick", help="Ingest, reconcile, and dispatch non-blocking")
    p_tick.add_argument("--sync", action="store_true", help="Run dispatched wave synchronously")
    sub.add_parser("dispatch", help="Ingest, reconcile, and run one wave synchronously")
    p_rw = sub.add_parser("run-wave", help="Internal: execute staged wave via launchkit/campaign.sh")
    p_rw.add_argument("wave_id")

    p_app = sub.add_parser("approve", help="Approve awaiting_ok tasks with Owner HMAC marker")
    p_app.add_argument("task_ids", nargs="*")
    p_app.add_argument("--workload", default=None)
    p_app.add_argument("--p0", action="store_true")
    p_app.add_argument("--all", action="store_true")

    p_can = sub.add_parser("cancel", help="Owner cancel pre-run tasks")
    p_can.add_argument("task_ids", nargs="*")
    p_can.add_argument("--workload", default=None)
    p_can.add_argument("--priority", type=int, default=None)
    p_can.add_argument("--reason", default="owner cancel")

    p_rep = sub.add_parser("reprioritize", help="Change task priority (0..3) without invalidating approval")
    p_rep.add_argument("task_id")
    p_rep.add_argument("priority", type=int)

    p_pau = sub.add_parser("pause", help="Pause wave dispatch")
    p_pau.add_argument("reason", nargs="*")
    sub.add_parser("resume", help="Resume wave dispatch")

    p_hld = sub.add_parser("hold", help="Pause and wait for active campaign lock (safe Owner merge window)")
    p_hld.add_argument("--timeout", type=int, default=600)
    p_hld.add_argument("reason", nargs="*")

    p_abt = sub.add_parser("abort", help="Abort active wave via SIGTERM to campaign process group")
    p_abt.add_argument("--cleanup", action="store_true")

    p_rec = sub.add_parser("recover", help="Read-only recovery scan; prune only with --wave")
    p_rec.add_argument("--prune", action="store_true")
    p_rec.add_argument("--wave", default=None)

    p_cut = sub.add_parser("cutover", help="Read-only preview of a wip/* train cutover")
    p_cut.add_argument("wip_branch")
    p_cut.add_argument("--repo", default=None)
    p_cut.add_argument("--target", default="main")

    sub.add_parser("selftest", help="Run 10-case isolated /tmp sandbox selftest")

    args = parser.parse_args()
    if args.cmd == "selftest":
        return run_selftest()
    if args.cmd == "validate":
        return cmd_validate(args.path)

    ctx = QueueContext()
    if args.cmd == "status":
        if use_lockless_status(ctx):
            print(render_status_from_outbox_snapshot(ctx), end="")
            return 0
        try:
            with QueueLock(ctx):
                text = render_status_md(ctx, ctx.load_pool(), ctx.load_history(), ctx.load_limits())
        except (PermissionError, OSError):
            print(render_status_from_outbox_snapshot(ctx), end="")
            return 0
        print(text, end="")
        return 0
    if args.cmd == "live":
        return cmd_live(ctx, args)
    if args.cmd == "admit":
        with QueueLock(ctx):
            limits = ctx.load_limits()
            pool = ctx.load_pool()
            msgs = ingest_inbox_locked(ctx, pool, ctx.load_history(), limits)
            ctx.save_pool(pool)
            render_status_md(ctx, pool, ctx.load_history(), limits)
        for m in msgs:
            print(m)
        return 0
    if args.cmd == "tick":
        return run_tick(ctx, sync_wave=bool(args.sync))
    if args.cmd == "dispatch":
        return run_tick(ctx, sync_wave=True)
    if args.cmd == "run-wave":
        return execute_wave_subprocess(ctx, args.wave_id)
    if args.cmd == "approve":
        _rc = cmd_approve(ctx, args)
        try:
            maybe_publish_status_snapshot(ctx)
        except Exception:
            pass
        return _rc
    if args.cmd == "cancel":
        _rc = cmd_cancel(ctx, args)
        try:
            maybe_publish_status_snapshot(ctx)
        except Exception:
            pass
        return _rc
    if args.cmd == "reprioritize":
        _rc = cmd_reprioritize(ctx, args)
        try:
            maybe_publish_status_snapshot(ctx)
        except Exception:
            pass
        return _rc
    if args.cmd == "pause":
        return cmd_pause(ctx, " ".join(args.reason))
    if args.cmd == "resume":
        return cmd_resume(ctx)
    if args.cmd == "hold":
        args.reason = " ".join(args.reason)
        return cmd_hold(ctx, args)
    if args.cmd == "abort":
        return cmd_abort(ctx, args)
    if args.cmd == "recover":
        from qctl.recover import cmd_recover
        return cmd_recover(ctx, args)
    if args.cmd == "cutover":
        from qctl.autopilot import cmd_cutover
        return cmd_cutover(ctx, args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
