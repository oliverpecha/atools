#!/usr/bin/env python3
"""Foreman autopilot: submit, wait, sync-pin, stage-stack, cutover, and lessons.

Does not modify scheduler or hold_admin. Merges never override core.hooksPath.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from qctl import hold_admin, scheduler

_DURATION_RE = re.compile(r"^(\d+(?:\.\d+)?)([smh]?)$")
_WIP_RE = re.compile(r"^wip/[A-Za-z0-9._][A-Za-z0-9._/-]*$")
_LESSON_LINES = 30
_LESSON_BYTES = 4096


def parse_duration(text: Optional[str], default: float) -> float:
    """Parse 20m, 90s, 600, or 0.1 into seconds."""
    if text is None or str(text).strip() == "":
        return default
    match = _DURATION_RE.fullmatch(str(text).strip())
    if not match:
        raise ValueError(f"invalid duration: {text}")
    value = float(match.group(1))
    unit = match.group(2)
    if unit == "m":
        value *= 60.0
    elif unit == "h":
        value *= 3600.0
    return value


def submit_parser(prog: str = "qctl submit") -> argparse.ArgumentParser:
    epilog = (
        "Non-root drop-in (bot):\n"
        "  qctl submit /tmp/<id>.bundle   # writes MANIFEST.sha256, validates, drops to inbox/\n"
        "Required workload.json keys:\n"
        "  top-level : schema_version (3), action ('submit'), workload_id, base_ref,\n"
        "              profile, submitted_by.session, tasks (repo defaults if 1 allowed_repos)\n"
        "  per-task  : id, slug, allowed_paths, verify, prompt (optional: check, depends_on)\n"
        "  checks/*  : must include '# abash-class: read-only' in first 12 lines\n"
    )
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Validate and submit a workload.json file or bundle directory.",
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("workload_json", metavar="path", help="Path to workload.json or bundle directory (/tmp/<id>.bundle)")
    parser.add_argument("--approve", action="store_true")
    parser.set_defaults(dispatch=True)
    parser.add_argument("--dispatch", dest="dispatch", action="store_true")
    parser.add_argument("--no-dispatch", dest="dispatch", action="store_false")
    parser.add_argument("--wait", action="store_true")
    parser.add_argument("--timeout", default=None)
    parser.add_argument("--inbox-only", action="store_true")
    return parser


def wait_parser(prog: str = "qctl wait") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog)
    parser.add_argument("wave_id", nargs="?", default=None)
    parser.add_argument("--workload", default=None)
    parser.add_argument("--timeout", default="45m")
    parser.add_argument("--poll", default="3")
    return parser


def sync_pin_parser(prog: str = "qctl sync-pin") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog)
    parser.add_argument("--repo", default=None)
    parser.add_argument("--allow-branch", action="store_true")
    return parser


def stage_stack_parser(prog: str = "qctl stage-stack") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog)
    parser.add_argument("--from-wave", dest="from_wave", required=True)
    parser.add_argument("--into", required=True)
    parser.add_argument("--repo", default=None)
    parser.add_argument("--base", default=None)
    return parser


def lessons_parser(prog: str = "qctl lessons") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog)
    parser.add_argument("--add", default=None)
    return parser


def cutover_parser(prog: str = "qctl cutover") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog)
    parser.add_argument("wip_branch")
    parser.add_argument("--repo", default=None)
    parser.add_argument("--target", default="main")
    return parser


def _git(repo: str, args: Sequence[str]) -> subprocess.CompletedProcess:
    """Mutating or read git without overriding core.hooksPath."""
    env = os.environ.copy()
    env.pop("ATOOLS_ALLOW_PUSH", None)
    env.pop("ATOOLS_ALLOW_MAIN", None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    cmd = ["git", "-C", repo, "-c", "commit.gpgsign=false", *list(args)]
    return subprocess.run(cmd, capture_output=True, text=True, env=env)


def _owner_key_readable(ctx: scheduler.QueueContext) -> Tuple[bool, str]:
    path = ctx.owner_key_path
    try:
        if path.is_symlink():
            return False, f"owner key is a symlink: {path}"
        if path.exists() and not path.is_file():
            return False, f"owner key is not a readable file: {path}"
        if path.is_file():
            blob = path.read_bytes()
            if not blob.strip():
                return False, f"owner key is empty: {path}"
            return True, ""
        return True, ""
    except OSError as exc:
        return False, f"owner key unreadable: {path} ({exc})"


def _atomic_copy(src: pathlib.Path, dest: pathlib.Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
    try:
        shutil.copyfile(src, tmp)
        os.chmod(tmp, 0o644)
        os.replace(tmp, dest)
    finally:
        if tmp.exists():
            tmp.unlink()


def _load_workload(path: pathlib.Path) -> Tuple[Optional[Dict[str, Any]], str]:
    if path.is_symlink() or not path.is_file():
        return None, f"workload not found: {path}"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, f"malformed workload.json: {exc}"
    if not isinstance(data, dict):
        return None, "JSON root must be object"
    return data, ""


def _admit_copied(ctx: scheduler.QueueContext, dest: pathlib.Path) -> Tuple[int, List[str]]:
    with scheduler.QueueLock(ctx):
        limits = ctx.load_limits()
        pool = ctx.load_pool()
        history = ctx.load_history()
        msgs = scheduler.ingest_inbox_locked(ctx, pool, history, limits)
        ctx.save_pool(pool)
        scheduler.render_status_md(ctx, pool, ctx.load_history(), limits)
    for msg in msgs:
        print(msg)
    if not any(str(msg).startswith("ADMIT ") and dest.name in str(msg) for msg in msgs):
        return 1, msgs
    return 0, msgs


def _dispatch_report(ctx: scheduler.QueueContext, workload_id: str, started_before: set) -> List[str]:
    waves: List[str] = []
    blockers: List[str] = []
    for task in ctx.load_pool():
        if task.get("workload_id") != workload_id:
            continue
        if task.get("state") == "running" and task.get("wave_id"):
            waves.append(str(task["wave_id"]))
        else:
            blockers.append(f"BLOCKED {task.get('id')}: {task.get('last_note') or task.get('state')}")
    for rec in ctx.load_history():
        if rec.get("event") != "STARTED" or rec.get("workload_id") != workload_id:
            continue
        wave_id = str(rec.get("wave_id") or "")
        if wave_id and wave_id not in started_before:
            waves.append(wave_id)
    ordered: List[str] = []
    for wave_id in waves:
        if wave_id not in ordered:
            ordered.append(wave_id)
    if ordered:
        print("DISPATCHED " + ",".join(ordered))
        return ordered
    for rec in reversed(ctx.load_history()):
        if rec.get("event") == "INTERLOCK_FAIL" and rec.get("reason"):
            print(f"BLOCKED {workload_id}: {rec['reason']}")
            return []
    for line in blockers:
        print(line)
    if not blockers:
        print(f"BLOCKED {workload_id}: not dispatched")
    return []


def _submit_bundle_dir(ctx: scheduler.QueueContext, src: pathlib.Path, args: argparse.Namespace) -> int:
    from qctl.scheduler.bundle import BundleError, stage_bundle_to_inbox, validate_bundle_dir, write_bundle_manifest
    try:
        write_bundle_manifest(src)
        data = validate_bundle_dir(src)
    except (BundleError, ValueError, OSError) as exc:
        print(f"INVALID: {exc}")
        return 1
    data["source_dir"] = str(src.resolve())
    limits = ctx.load_limits()
    from qctl.scheduler.schema_lint import format_schema_errors, lint_workload_schema
    schema_errs = lint_workload_schema(data, limits, dry_run=True)
    if schema_errs:
        print(format_schema_errors(schema_errs))
        return 1
    staged: List[Dict[str, Any]] = []
    valid, info = scheduler.validate_and_admit_workload(
        ctx,
        src / "workload.json",
        data,
        ctx.load_pool(),
        ctx.load_history(),
        limits,
        dry_run=True,
        staged_out=staged,
        allow_external_source_dir=True,
    )
    if not valid:
        print(f"INVALID: {info}")
        return 1
    workload_id = str(data.get("workload_id") or src.stem)
    inbox_only = (
        bool(getattr(args, "inbox_only", False))
        or (not os.access(ctx.var_dir, os.W_OK))
        or (os.geteuid() != 0 and not os.environ.get("QCTL_ROOT"))
    )
    if inbox_only and args.approve:
        print("REFUSED: --approve requires Owner (root)", file=sys.stderr)
        return 1
    if args.approve:
        ok_key, why = _owner_key_readable(ctx)
        if not ok_key:
            print(f"REFUSED: {why}", file=sys.stderr)
            return 1
    try:
        dest = stage_bundle_to_inbox(src, ctx.inbox_dir, workload_id)
    except (BundleError, FileExistsError, ValueError, OSError) as exc:
        print(f"INVALID: {exc}")
        return 1
    if inbox_only:
        print(f"SUBMITTED {dest} ({len(staged)} task(s), workload_id={workload_id})")
        if args.wait:
            timeout = args.timeout or "45m"
            return cmd_wait(ctx, argparse.Namespace(wave_id=None, workload=workload_id, timeout=timeout, poll="3"))
        return 0
    code, _msgs = _admit_copied(ctx, ctx.inbox_dir / f"{workload_id}.workload.json")
    if code != 0:
        return code
    if args.approve:
        approved = scheduler.cmd_approve(ctx, argparse.Namespace(all=False, p0=False, workload=workload_id, task_ids=[]))
        if approved != 0:
            return int(approved)
    wave_ids: List[str] = []
    if args.dispatch:
        started = {str(rec.get("wave_id")) for rec in ctx.load_history() if rec.get("event") == "STARTED" and rec.get("wave_id")}
        tick_rc = scheduler.run_tick(ctx, sync_wave=False)
        wave_ids = _dispatch_report(ctx, workload_id, started)
        if tick_rc != 0:
            return int(tick_rc)
    if args.wait:
        timeout = args.timeout or "45m"
        return cmd_wait(ctx, argparse.Namespace(wave_id=wave_ids[-1] if wave_ids else None, workload=workload_id, timeout=timeout, poll="3"))
    return 0


def cmd_submit(ctx: scheduler.QueueContext, args: argparse.Namespace) -> int:
    src = pathlib.Path(args.workload_json)
    if (not src.is_symlink()) and src.is_dir():
        return _submit_bundle_dir(ctx, src, args)
    data, err = _load_workload(src)
    if data is None:
        print(f"INVALID: {err}")
        return 1
    if args.approve:
        ok_key, why = _owner_key_readable(ctx)
        if not ok_key:
            print(f"REFUSED: {why}", file=sys.stderr)
            return 1
    limits = ctx.load_limits()
    from qctl.scheduler.schema_lint import format_schema_errors, lint_workload_schema
    schema_errs = lint_workload_schema(data, limits, dry_run=True)
    if schema_errs:
        print(format_schema_errors(schema_errs))
        return 1
    staged: List[Dict[str, Any]] = []
    valid, info = scheduler.validate_and_admit_workload(
        ctx,
        src,
        data,
        ctx.load_pool(),
        ctx.load_history(),
        limits,
        dry_run=True,
        staged_out=staged,
    )
    if not valid:
        print(f"INVALID: {info}")
        return 1
    workload_id = str(data.get("workload_id") or "")
    stem = src.name[:-len(".workload.json")] if src.name.endswith(".workload.json") else src.stem
    dest = ctx.inbox_dir / f"{scheduler.utc_stamp()}_{stem}.workload.json"
    if dest.exists():
        dest = ctx.inbox_dir / f"{scheduler.utc_stamp()}_{os.getpid()}_{stem}.workload.json"
    _atomic_copy(src, dest)
    code, _msgs = _admit_copied(ctx, dest)
    if code != 0:
        return code
    if args.approve:
        try:
            approved = scheduler.cmd_approve(
                ctx,
                argparse.Namespace(all=False, p0=False, workload=workload_id, task_ids=[]),
            )
        except (OSError, RuntimeError) as exc:
            print(f"REFUSED: approval failed closed: {exc}", file=sys.stderr)
            return 1
        if approved != 0:
            return int(approved)
        pending = [
            task for task in ctx.load_pool()
            if task.get("workload_id") == workload_id and task.get("state") == "awaiting_ok"
        ]
        if pending:
            print("REFUSED: approval did not queue every admitted task", file=sys.stderr)
            return 1
    wave_ids: List[str] = []
    if args.dispatch:
        started = {
            str(rec.get("wave_id"))
            for rec in ctx.load_history()
            if rec.get("event") == "STARTED" and rec.get("wave_id")
        }
        tick_rc = scheduler.run_tick(ctx, sync_wave=False)
        wave_ids = _dispatch_report(ctx, workload_id, started)
        if tick_rc != 0:
            return int(tick_rc)
    if args.wait:
        timeout = args.timeout or "45m"
        wave_id = wave_ids[-1] if wave_ids else None
        return cmd_wait(
            ctx,
            argparse.Namespace(wave_id=wave_id, workload=workload_id, timeout=timeout, poll="3"),
        )
    return 0


def _history_completed(ctx: scheduler.QueueContext, wave_id: str) -> Optional[Dict[str, Any]]:
    found: Optional[Dict[str, Any]] = None
    for rec in ctx.load_history():
        if rec.get("event") == "WAVE_COMPLETED" and str(rec.get("wave_id") or "") == wave_id:
            found = rec
    return found


def _resolve_wave_id(ctx: scheduler.QueueContext, wave_id: Optional[str], workload: Optional[str]) -> str:
    if wave_id:
        return str(wave_id)
    pool = ctx.load_pool()
    running = [task for task in pool if task.get("state") == "running" and task.get("wave_id")]
    if workload:
        matched = [task for task in running if task.get("workload_id") == workload]
        if matched:
            return str(matched[-1]["wave_id"])
        for rec in reversed(ctx.load_history()):
            if rec.get("workload_id") == workload and rec.get("wave_id"):
                return str(rec["wave_id"])
    if running:
        return str(running[-1]["wave_id"])
    state = scheduler.load_queue_state(ctx)
    raw = state.get("running_wave_ids")
    if raw is None:
        raw = state.get("running_waves") or []
    if isinstance(raw, dict) and raw:
        return str(list(raw.keys())[-1])
    if isinstance(raw, list):
        for item in reversed(raw):
            if isinstance(item, str) and item:
                return item
            if isinstance(item, dict) and item.get("wave_id"):
                return str(item["wave_id"])
    if ctx.waves_dir.is_dir():
        metas = sorted(path for path in ctx.waves_dir.glob("wave-*.json") if path.is_file())
        if metas:
            return metas[-1].name[: -len(".json")]
    return ""


def _wave_out_dir(ctx: scheduler.QueueContext, wave_id: str) -> pathlib.Path:
    meta = ctx.waves_dir / f"{wave_id}.json"
    if meta.is_file() and not meta.is_symlink():
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        if isinstance(data, dict) and data.get("out_dir"):
            return pathlib.Path(str(data["out_dir"]))
    for task in ctx.load_pool():
        if str(task.get("wave_id") or "") == wave_id and task.get("out_dir"):
            return pathlib.Path(str(task["out_dir"]))
    return ctx.campaigns_dir / "_waves" / wave_id / "output" / wave_id


def _item_phases(ctx: scheduler.QueueContext, wave_id: str, telemetry: Dict[str, Any]) -> Dict[str, str]:
    items: Dict[str, str] = {}
    for task in ctx.load_pool():
        if str(task.get("wave_id") or "") == wave_id:
            items[str(task.get("id"))] = str(task.get("state") or "")
    raw = telemetry.get("items") or {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            items[str(key)] = str(value)
    return items


def _format_transition(wave_id: str, phase: str, items: Dict[str, str]) -> str:
    if items:
        rendered = ",".join(f"{key}:{items[key]}" for key in sorted(items))
    else:
        rendered = "-"
    return f"[{scheduler.utc_iso()}] {wave_id} phase={phase} items={rendered}"


def _needs_reconcile(ctx: scheduler.QueueContext, wave_id: str) -> bool:
    tasks = [
        task for task in ctx.load_pool()
        if str(task.get("wave_id") or "") == wave_id and task.get("state") == "running"
    ]
    if not tasks:
        return False
    if scheduler.pid_is_alive(tasks[0].get("runner_pid")):
        return False
    repo = tasks[0].get("repo")
    base_ref = tasks[0].get("base_ref")
    if repo and base_ref:
        return scheduler.is_campaign_lock_free(ctx, repo=str(repo), base_ref=str(base_ref))
    return scheduler.is_campaign_lock_free(ctx)


def _finish_wait(ctx: scheduler.QueueContext, wave_id: str, event: Dict[str, Any]) -> int:
    try:
        record_lesson_if_needed(ctx, event)
    except Exception as exc:
        print(f"WARN: lesson not recorded: {exc}", file=sys.stderr)
    try:
        exit_code = int(event.get("exit_code"))
    except (TypeError, ValueError):
        exit_code = 1
    failed = list(event.get("failed_tasks") or [])
    passed = event.get("passed_tasks") or []
    if isinstance(passed, list):
        passed_text = ",".join(str(item) for item in passed)
    else:
        passed_text = str(passed)
    merge_plan = event.get("merge_plan") or ""
    print(
        f"WAVE_COMPLETED {wave_id} exit_code={exit_code} "
        f"passed={passed_text} merge_plan={merge_plan}"
    )
    if exit_code == 0 and not failed:
        return 0
    return exit_code or 1


def cmd_wait(ctx: scheduler.QueueContext, args: argparse.Namespace) -> int:
    try:
        timeout = parse_duration(getattr(args, "timeout", None), 2700.0)
        poll = parse_duration(getattr(args, "poll", None), 3.0)
    except ValueError as exc:
        print(f"FATAL: {exc}", file=sys.stderr)
        return 2
    if poll <= 0:
        print("FATAL: poll must be positive", file=sys.stderr)
        return 2
    wave_id = _resolve_wave_id(ctx, getattr(args, "wave_id", None), getattr(args, "workload", None))
    if not wave_id:
        print("FATAL: no wave_id to wait for", file=sys.stderr)
        return 2
    deadline = time.monotonic() + max(0.0, timeout)
    last_signature = ""
    while True:
        out_dir = _wave_out_dir(ctx, wave_id)
        telemetry = scheduler.read_wave_telemetry(out_dir)
        phase = str(telemetry.get("phase") or "?")
        items = _item_phases(ctx, wave_id, telemetry)
        signature = f"{wave_id} phase={phase} items=" + (
            ",".join(f"{key}:{items[key]}" for key in sorted(items)) if items else "-"
        )
        if signature != last_signature:
            print(_format_transition(wave_id, phase, items), flush=True)
            last_signature = signature
        completed = _history_completed(ctx, wave_id)
        if completed is not None:
            return _finish_wait(ctx, wave_id, completed)
        if _needs_reconcile(ctx, wave_id):
            scheduler.run_tick(ctx, sync_wave=False)
            completed = _history_completed(ctx, wave_id)
            if completed is not None:
                return _finish_wait(ctx, wave_id, completed)
            running_left = [
                task for task in ctx.load_pool()
                if str(task.get("wave_id") or "") == wave_id and task.get("state") == "running"
            ]
            if not running_left:
                completed = _history_completed(ctx, wave_id)
                if completed is not None:
                    return _finish_wait(ctx, wave_id, completed)
        if time.monotonic() >= deadline:
            print(f"TIMEOUT {wave_id}", file=sys.stderr)
            return 124
        remaining = deadline - time.monotonic()
        time.sleep(min(poll, max(0.0, remaining)))


def _kit_dir(repo: pathlib.Path) -> pathlib.Path:
    return repo / "src" / "qctl" / "launchkit"


def _repo_head_branch(repo: str) -> str:
    proc = _git(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
    if proc.returncode != 0:
        return ""
    return (proc.stdout or "").strip()


def cmd_sync_pin(ctx: scheduler.QueueContext, args: argparse.Namespace) -> int:
    default_repo = ctx.code_root.parents[1] if (ctx.code_root / 'launchkit').is_dir() else ctx.code_root
    repo = pathlib.Path(args.repo or str(default_repo)).resolve()
    if not repo.is_dir() or repo.is_symlink():
        print(f"REFUSED: repo not found: {repo}", file=sys.stderr)
        return 1
    branch = _repo_head_branch(str(repo))
    if not branch:
        print(f"REFUSED: {repo} is not a git checkout", file=sys.stderr)
        return 1
    if branch != "main" and not args.allow_branch:
        print(f"REFUSED: {repo} is on {branch}, not main", file=sys.stderr)
        return 1
    clean, why = scheduler.repo_is_clean(ctx, str(repo))
    if not clean:
        print(f"REFUSED: {repo} working tree is {why}", file=sys.stderr)
        return 1
    kit = _kit_dir(repo)
    sums = kit / "SHA256SUMS"
    if not sums.is_file() or sums.is_symlink() or sums.stat().st_size == 0:
        print(f"REFUSED: SHA256SUMS missing or empty: {sums}", file=sys.stderr)
        return 1
    checked = subprocess.run(
        ["sha256sum", "-c", "--quiet", "SHA256SUMS"],
        cwd=str(kit),
        capture_output=True,
        text=True,
    )
    if checked.returncode != 0:
        detail = (checked.stderr or checked.stdout or "sha256sum -c failed").strip()
        print(f"REFUSED: sha256sum -c failed: {detail[:200]}", file=sys.stderr)
        return 1
    new_pin = scheduler.sha256_file(sums)
    if ctx.limits_path.is_symlink():
        print(f"REFUSED: limits path is a symlink: {ctx.limits_path}", file=sys.stderr)
        return 1
    if ctx.limits_path.is_file():
        try:
            doc = json.loads(ctx.limits_path.read_text(encoding="utf-8"))
        except Exception:
            doc = {}
        if not isinstance(doc, dict):
            doc = {}
    else:
        doc = {}
    old_pin = str(doc.get("pinned_kit_sha256sums") or ctx.load_limits().get("pinned_kit_sha256sums") or "")
    doc["pinned_kit_sha256sums"] = new_pin
    scheduler.atomic_write(ctx.limits_path, json.dumps(doc, indent=2, sort_keys=True) + "\n")
    readme = repo / "src" / "qctl" / "README.md"
    if readme.is_file() and not readme.is_symlink():
        dest = ctx.sync_dir / "README.md"
        if not dest.is_symlink():
            scheduler.atomic_write(dest, readme.read_text(encoding="utf-8"))
    print(f"SYNC_PIN OK: {old_pin} -> {new_pin}")
    return 0


def _passing_branches(history: Sequence[Dict[str, Any]], wave_id: str, passed: Sequence[str]) -> Tuple[List[str], str]:
    finished: Dict[str, str] = {}
    for rec in history:
        if rec.get("event") != "FINISHED" or str(rec.get("wave_id") or "") != wave_id:
            continue
        if rec.get("state") != "done":
            continue
        branch = str(rec.get("branch") or "")
        task_id = str(rec.get("task_id") or "")
        if task_id and branch.startswith("wip/qctl-"):
            finished[task_id] = branch
    branches: List[str] = []
    for task_id in passed:
        branch = finished.get(str(task_id))
        if not branch:
            return [], f"missing passing branch for {task_id}"
        if branch not in branches:
            branches.append(branch)
    if not branches:
        return [], "wave has no passing wip/qctl branches"
    return branches, ""


def _merge_no_ff(worktree: str, branch: str, into: str) -> int:
    message = f"Merge branch '{branch}' into {into}"
    proc = _git(worktree, ["merge", "--no-ff", "-m", message, branch])
    if proc.returncode != 0:
        _git(worktree, ["merge", "--abort"])
        detail = (proc.stderr or proc.stdout or "merge failed").strip()
        print(f"REFUSED: merge {branch} failed: {detail[:300]}", file=sys.stderr)
        return proc.returncode or 1
    return 0


def cmd_stage_stack(ctx: scheduler.QueueContext, args: argparse.Namespace) -> int:
    into = str(args.into or "").strip()
    if not _WIP_RE.fullmatch(into) or ".." in into.split("/"):
        print(f"REFUSED: --into must match ^wip/: {into}", file=sys.stderr)
        return 1
    wave_id = str(args.from_wave)
    history = ctx.load_history()
    completed = [
        rec for rec in history
        if rec.get("event") == "WAVE_COMPLETED" and str(rec.get("wave_id") or "") == wave_id
    ]
    if not completed:
        print(f"REFUSED: no WAVE_COMPLETED for {wave_id}", file=sys.stderr)
        return 1
    event = completed[-1]
    try:
        exit_code = int(event.get("exit_code"))
    except (TypeError, ValueError):
        exit_code = 1
    integ_fail = bool(event.get("integ_fail"))
    passed = [str(item) for item in (event.get("passed_tasks") or [])]
    if exit_code not in (0, 10):
        print(f"REFUSED: {wave_id} exit_code={exit_code}", file=sys.stderr)
        return 1
    if integ_fail:
        print(f"REFUSED: {wave_id} integ_fail", file=sys.stderr)
        return 1
    if not passed:
        print(f"REFUSED: {wave_id} passed_tasks is empty", file=sys.stderr)
        return 1
    repo = str(args.repo or event.get("repo") or "")
    if not repo or not pathlib.Path(repo).is_dir():
        print(f"REFUSED: repo not found: {repo}", file=sys.stderr)
        return 1
    repo = str(pathlib.Path(repo).resolve())
    try:
        active = hold_admin.active_repo_refs(ctx, repo)
    except Exception as exc:
        print(f"REFUSED: active ref check failed: {exc}", file=sys.stderr)
        return 1
    if into in active:
        print(f"REFUSED: {into} is in use by an active wave", file=sys.stderr)
        return 1
    branches, err = _passing_branches(history, wave_id, passed)
    if err:
        print(f"REFUSED: {err}", file=sys.stderr)
        return 1
    start = str(args.base or event.get("base_sha") or "").strip()
    if not start:
        print("REFUSED: wave has no base_sha and --base was omitted", file=sys.stderr)
        return 1
    start_rev = _git(repo, ["rev-parse", "--verify", f"{start}^{{commit}}"])
    if start_rev.returncode != 0:
        print(f"REFUSED: base does not resolve: {start}", file=sys.stderr)
        return 1
    for branch in branches:
        seen = _git(repo, ["rev-parse", "--verify", f"{branch}^{{commit}}"])
        if seen.returncode != 0:
            print(f"REFUSED: missing branch {branch}", file=sys.stderr)
            return 1
    stack_root = pathlib.Path(f"/var/tmp/qctl-stack-{os.getpid()}")
    worktree = stack_root / "wt"
    if stack_root.exists():
        shutil.rmtree(stack_root, ignore_errors=True)
    stack_root.mkdir(parents=True, exist_ok=True)
    added = False
    try:
        exists = _git(repo, ["rev-parse", "--verify", f"refs/heads/{into}"])
        if exists.returncode == 0:
            added_proc = _git(repo, ["worktree", "add", "--detach", str(worktree), into])
            if added_proc.returncode != 0:
                detail = (added_proc.stderr or added_proc.stdout or "worktree add failed").strip()
                print(f"REFUSED: {detail[:300]}", file=sys.stderr)
                return 1
            added = True
            checkout = _git(str(worktree), ["checkout", into])
            # Detach-then-checkout keeps the primary worktree on its current branch
            # when `into` is not already checked out there. If it is, checkout fails closed.
            if checkout.returncode != 0:
                detail = (checkout.stderr or checkout.stdout or "checkout failed").strip()
                print(f"REFUSED: {detail[:300]}", file=sys.stderr)
                return 1
            if str(args.base or "").strip():
                fast = _git(str(worktree), ["merge", "--ff-only", start])
                if fast.returncode != 0:
                    _git(str(worktree), ["merge", "--abort"])
                    base_name = str(args.base)
                    base_rc = _merge_no_ff(str(worktree), base_name, into)
                    if base_rc != 0:
                        return base_rc
        else:
            added_proc = _git(repo, ["worktree", "add", "-b", into, str(worktree), start])
            if added_proc.returncode != 0:
                detail = (added_proc.stderr or added_proc.stdout or "worktree add failed").strip()
                print(f"REFUSED: {detail[:300]}", file=sys.stderr)
                return 1
            added = True
        for branch in branches:
            merged = _merge_no_ff(str(worktree), branch, into)
            if merged != 0:
                return merged
        head = _git(str(worktree), ["rev-parse", "HEAD"])
        if head.returncode != 0:
            print("REFUSED: stacked worktree has no HEAD", file=sys.stderr)
            return 1
        new_sha = (head.stdout or "").strip()
        print(
            f"STAGE_STACK OK: {repo}@{into} = {new_sha} "
            f"(merged {len(branches)} branch(es) from {wave_id})"
        )
        return 0
    finally:
        if added or worktree.exists():
            _git(repo, ["worktree", "remove", "--force", str(worktree)])
        shutil.rmtree(stack_root, ignore_errors=True)


def lessons_path(ctx: scheduler.QueueContext) -> pathlib.Path:
    override = os.environ.get("QCTL_LESSONS_FILE")
    if override:
        return pathlib.Path(override)
    return ctx.root / "lessons.md"


def _read_lesson_lines(path: pathlib.Path) -> List[str]:
    if not path.exists() or not path.is_file():
        return []
    lines: List[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        text = raw.strip()
        if text.startswith("- "):
            lines.append(text[2:].strip())
        elif text.startswith("-"):
            lines.append(text[1:].strip())
    return [line for line in lines if line]


def add_lesson_line(ctx: scheduler.QueueContext, line: str) -> int:
    path = lessons_path(ctx)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        print("REFUSED: lessons path is a symlink", file=sys.stderr)
        return 1
    text = " ".join(str(line).split())
    if not text:
        print("REFUSED: empty lesson", file=sys.stderr)
        return 1
    if len(f"- {text}\n".encode("utf-8")) > _LESSON_BYTES:
        print("REFUSED: lesson exceeds 4096 bytes", file=sys.stderr)
        return 1
    existing = [item for item in _read_lesson_lines(path) if item != text]
    existing.append(text)
    existing = existing[-_LESSON_LINES:]
    while existing and len("".join(f"- {item}\n" for item in existing).encode("utf-8")) > _LESSON_BYTES:
        existing.pop(0)
    body = "".join(f"- {item}\n" for item in existing)
    if len(body.encode("utf-8")) > _LESSON_BYTES:
        print("REFUSED: lessons.md exceeds 4096 bytes", file=sys.stderr)
        return 1
    scheduler.atomic_write(path, body)
    return 0


def record_lesson_if_needed(ctx: scheduler.QueueContext, wave_event: Dict[str, Any]) -> None:
    """Record a one-line pitfall when a completed wave failed."""
    if not isinstance(wave_event, dict):
        return
    explicit = wave_event.get("lesson")
    if isinstance(explicit, str) and explicit.strip():
        add_lesson_line(ctx, explicit)
        return
    failed = wave_event.get("failed_tasks") or []
    if not isinstance(failed, list):
        failed = [failed]
    try:
        exit_code = int(wave_event.get("exit_code"))
    except (TypeError, ValueError):
        exit_code = None
    if exit_code in (None, 0) and not failed:
        return
    failed_text = ",".join(str(item) for item in failed)
    add_lesson_line(ctx, f"{wave_event.get('wave_id')} exit={exit_code} failed={failed_text}")


def cmd_lessons(ctx: scheduler.QueueContext, args: argparse.Namespace) -> int:
    try:
        from qctl import lessons as lessons_mod
    except ImportError:
        lessons_mod = None
    delegated = getattr(lessons_mod, "cmd_lessons", None) if lessons_mod is not None else None
    if callable(delegated):
        return int(delegated(ctx, args))
    path = lessons_path(ctx)
    if path.is_symlink():
        print("REFUSED: lessons path is a symlink", file=sys.stderr)
        return 1
    if args.add is not None:
        code = add_lesson_line(ctx, args.add)
        if code == 0:
            print(f"LESSON {args.add}")
        return code
    if path.is_file():
        sys.stdout.write(path.read_text(encoding="utf-8"))
    return 0


def cmd_cutover(ctx: scheduler.QueueContext, argv: Any) -> int:
    """Read-only preview of commits ahead of target and the Owner cutover command.

    `argv` is either a list of arguments or an argparse.Namespace.
    """
    if isinstance(argv, argparse.Namespace):
        args = argv
    else:
        try:
            args = cutover_parser().parse_args(list(argv))
        except SystemExit as exc:
            code = exc.code
            return 0 if code is None else int(code)
    wip = str(getattr(args, "wip_branch", "") or "").strip()
    target = str(getattr(args, "target", None) or "main").strip()
    if not _WIP_RE.fullmatch(wip) or ".." in wip.split("/"):
        print(f"REFUSED: cutover ref must match ^wip/: {wip}", file=sys.stderr)
        return 1
    repo = str(getattr(args, "repo", None) or "").strip()
    if not repo:
        try:
            for item in ctx.load_limits().get("allowed_repos") or []:
                if pathlib.Path(str(item)).is_dir():
                    repo = str(item)
                    break
        except Exception:
            repo = ""
    if not repo or not pathlib.Path(repo).is_dir():
        print(f"REFUSED: repo not found: {repo}", file=sys.stderr)
        return 1
    repo = str(pathlib.Path(repo).resolve())
    for label, rev in ((target, target), (wip, wip)):
        seen = _git(repo, ["rev-parse", "--verify", f"{rev}^{{commit}}"])
        if seen.returncode != 0:
            print(f"REFUSED: {label} does not resolve in {repo}", file=sys.stderr)
            return 1
    log = _git(repo, ["log", "--oneline", f"{target}..{wip}"])
    stat = _git(repo, ["diff", "--stat", f"{target}..{wip}"])
    names = _git(repo, ["diff", "--name-only", f"{target}..{wip}"])
    if log.returncode != 0 or stat.returncode != 0 or names.returncode != 0:
        detail = (log.stderr or stat.stderr or names.stderr or "git diff failed").strip()
        print(f"REFUSED: {detail[:300]}", file=sys.stderr)
        return 1
    sums = "src/qctl/launchkit/SHA256SUMS"
    changed = sums in (names.stdout or "").splitlines()
    print(f"CUTOVER {wip} ahead of {target} ({repo})")
    print("ahead:")
    sys.stdout.write(log.stdout or "")
    if log.stdout and not log.stdout.endswith("\n"):
        print()
    print("diffstat:")
    sys.stdout.write(stat.stdout or "")
    if stat.stdout and not stat.stdout.endswith("\n"):
        print()
    print("SHA256SUMS: " + ("changed" if changed else "unchanged"))
    print("reminder: run pytest -q test/actl before cutting wip/train-* over to main")
    print(
        "owner: qctl with-hold --ttl 5m "
        f"--repo {repo} --ref {target} -- "
        f"env ATOOLS_ALLOW_MAIN=1 git -C {repo} merge --no-ff {wip} && qctl sync-pin"
    )
    return 0
