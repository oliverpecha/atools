"""qctl.scheduler.reconcile."""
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
from qctl.scheduler.admit import *  # noqa: F401,F403


def pid_is_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _git_mutate(repo: str, args: List[str]) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.pop("ATOOLS_ALLOW_PUSH", None)
    env.pop("ATOOLS_ALLOW_MAIN", None)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, env=env)


def cleanup_scratch_task_artifacts(repo: str, tid: str) -> None:
    """Drop leftover scratch worktrees and branches for one task id.

    Only `wip/(qctl|s3)-{tid}-*` and `{repo}-wt-(qctl|s3)-{tid}` are touched.
    """
    if not isinstance(tid, str) or not TAG_RE.match(tid):
        return
    if not isinstance(repo, str) or not repo or repo.startswith("-"):
        return
    repo_path = pathlib.Path(repo)
    if not repo_path.is_dir():
        return
    for kind in ("qctl", "s3"):
        wt = pathlib.Path(f"{repo}-wt-{kind}-{tid}")
        if wt.name != f"{repo_path.name}-wt-{kind}-{tid}":
            continue
        if wt.exists() or wt.is_symlink():
            try:
                _git_mutate(repo, ["worktree", "remove", "--force", str(wt)])
            except Exception:
                pass
            if wt.is_symlink() or wt.exists():
                try:
                    if wt.is_symlink() or not wt.is_dir():
                        wt.unlink()
                    else:
                        shutil.rmtree(wt)
                except OSError:
                    pass
            try:
                _git_mutate(repo, ["worktree", "prune"])
            except Exception:
                pass
        try:
            listed = _git_mutate(repo, ["branch", "--list", f"wip/{kind}-{tid}-*"])
        except Exception:
            continue
        for ln in (listed.stdout or "").splitlines():
            name = ln.strip().lstrip("*+").strip()
            if not re.fullmatch(rf"wip/{kind}-{re.escape(tid)}-.+", name):
                continue
            try:
                _git_mutate(repo, ["branch", "-D", name])
            except Exception:
                pass


def gc_var_tmp_orphans(ctx: QueueContext, max_age_sec: int = 2700, root_dir: str = "/var/tmp") -> int:
    """Remove stale campaign scratch dirs under root_dir that no running wave owns."""
    root = pathlib.Path(root_dir)
    if not root.is_dir():
        return 0
    owned: set = set()
    running_ids: List[str] = []
    try:
        pool = ctx.load_pool()
    except Exception:
        pool = []
    for task in pool:
        if task.get("state") != "running":
            continue
        wave_id = str(task.get("wave_id") or "")
        if wave_id:
            running_ids.append(wave_id)
        for key in ("wave_camp_dir", "out_dir"):
            raw = task.get(key)
            if not raw:
                continue
            try:
                owned.add(str(pathlib.Path(str(raw)).resolve()))
            except OSError:
                owned.add(str(raw))
    now = time.time()
    removed = 0
    try:
        children = list(root.iterdir())
    except OSError:
        return 0
    for child in children:
        try:
            if child.is_symlink() or not child.is_dir():
                continue
            if not any(child.name.startswith(prefix) for prefix in _VAR_TMP_ORPHAN_PREFIXES):
                continue
            if (now - child.stat().st_mtime) <= max_age_sec:
                continue
            resolved = str(child.resolve())
        except OSError:
            continue
        if any(wave_id and wave_id in child.name for wave_id in running_ids):
            continue
        if any(resolved == own or resolved.startswith(own + os.sep) or own.startswith(resolved + os.sep) for own in owned):
            continue
        try:
            shutil.rmtree(child)
            removed += 1
        except OSError:
            pass
    return removed


def _infra_failure(exit_code: int, reason: str, report_txt: str = "", has_row: bool = True) -> bool:
    if exit_code in (13, 130):
        return False
    if exit_code == 137:
        return True
    blob = (reason or "") if has_row else f"{reason or ''}\n{report_txt or ''}"
    if "/var/lib/qctl-worker/" in blob and "Permission denied" in blob:
        return True
    return any(marker in blob for marker in _INFRA_MARKERS if marker != "/var/lib/qctl-worker/")


def unblock_recovered_deps(
    ctx: QueueContext,
    pool: List[Dict[str, Any]],
    history: List[Dict[str, Any]],
) -> None:
    """Restore blocked_dependency tasks whose dependencies are runnable or done."""
    done_map = find_done_history(history)
    pool_by_id = {t["id"]: t for t in pool}
    changed = True
    while changed:
        changed = False
        for task in pool:
            if task.get("state") != "blocked_dependency":
                continue
            deps = task.get("depends_on") or []
            ready = True
            for dep_id in deps:
                if dep_id in pool_by_id:
                    if pool_by_id[dep_id].get("state") not in ("queued", "running", "awaiting_ok"):
                        ready = False
                        break
                elif dep_id not in done_map:
                    ready = False
                    break
            if not ready:
                continue
            if ctx.verify_approval_marker(task["id"], str(task.get("task_sha256") or "")):
                task["state"] = "queued"
            else:
                task["state"] = "awaiting_ok"
            task["last_note"] = ""
            changed = True


def _maybe_auto_merge_staging(
    ctx: QueueContext,
    wtasks: List[Dict[str, Any]],
    passed_tasks: List[str],
    res_rows: Dict[str, Dict[str, str]],
    exit_code: int,
    wave_id: str,
    integ_fail: bool = False,
    tamper_detected: bool = False,
) -> None:
    """Delegate staging merges, including headless wip/* refs and EXIT-10 survivors."""
    from qctl.trains import auto_merge_staging_wave

    auto_merge_staging_wave(
        ctx,
        wtasks,
        passed_tasks,
        res_rows,
        exit_code,
        wave_id,
        integ_fail=integ_fail,
        tamper_detected=tamper_detected,
    )


def reconcile_running_waves_locked(
    ctx: QueueContext,
    pool: List[Dict[str, Any]],
    history: List[Dict[str, Any]],
    force_wave_id: Optional[str] = None,
) -> List[str]:
    notes: List[str] = []
    running = [t for t in pool if t["state"] == "running"]
    if not running:
        unblock_recovered_deps(ctx, pool, history)
        return notes
    by_wave: Dict[str, List[Dict[str, Any]]] = {}
    for t in running:
        by_wave.setdefault(t.get("wave_id", "unknown"), []).append(t)

    remove_ids: set = set()
    failed_ids: set = set()

    for wid, wtasks in by_wave.items():
        out_dir = pathlib.Path(wtasks[0].get("out_dir") or "")
        camp_dir = pathlib.Path(wtasks[0].get("wave_camp_dir") or "")
        exit_file = out_dir / "EXIT_CODE"
        alive = pid_is_alive(wtasks[0].get("runner_pid"))
        started_ts = parse_iso(wtasks[0].get("started_at") or utc_iso())
        wave_repo = wtasks[0].get("repo")
        wave_base = wtasks[0].get("base_ref")
        if wave_repo and wave_base:
            lock_free = is_campaign_lock_free(ctx, repo=wave_repo, base_ref=wave_base)
        else:
            lock_free = is_campaign_lock_free(ctx)

        if wid != force_wave_id:
            if alive or not lock_free:
                continue
            if not exit_file.is_file() and (time.time() - started_ts) < 5.0:
                continue

        if exit_file.is_file():
            try:
                exit_code = int(exit_file.read_text(encoding="utf-8").strip())
            except Exception:
                exit_code = 11
        else:
            exit_code = 2

        res_rows: Dict[str, Dict[str, str]] = {}
        res_tsv = out_dir / "RESULT.tsv"
        if res_tsv.is_file():
            for ln in res_tsv.read_text(encoding="utf-8", errors="replace").splitlines()[1:]:
                parts = ln.split("\t")
                if len(parts) >= 5:
                    res_rows[parts[0]] = {
                        "fanout": parts[1],
                        "gate": parts[2],
                        "branch": parts[3],
                        "sha": parts[4],
                        "reason": parts[5] if len(parts) > 5 else "",
                    }
        report_txt = (out_dir / "REPORT.txt").read_text(encoding="utf-8", errors="replace") if (out_dir / "REPORT.txt").is_file() else ""
        integ_fail = ("integration: FAIL" in report_txt) or ("== INTEGRATION => FAIL" in report_txt)
        bundles_glob = sorted(glob.glob(str(camp_dir / "bundles" / "*_BUNDLE.md"))) if camp_dir.is_dir() else []
        bundle_path = bundles_glob[-1] if bundles_glob else ""
        merge_plan = str(out_dir / "MERGE_PLAN.sh") if (out_dir / "MERGE_PLAN.sh").is_file() else ""
        elapsed_sec = max(1, int(time.time() - started_ts))

        passed_tasks: List[str] = []
        failed_tasks: List[str] = []
        requeued_tasks: List[str] = []

        if exit_code == 13:
            atomic_write(ctx.pause_path, f"TAMPER_DETECTED in {wid} at {utc_iso()}\n", 0o644)
            ctx.emit_event("TAMPER_PAUSED", {"wave_id": wid, "exit_code": 13})
            for t in wtasks:
                remove_ids.add(t["id"])
                failed_ids.add(t["id"])
                failed_tasks.append(t["id"])
                ctx.remove_marker(t["id"])
                ctx.emit_event("FAILED", {"task_id": t["id"], "workload_id": t["workload_id"], "wave_id": wid, "state": "failed", "reason": "tamper detected (exit 13)"}, callback_path=t.get("callback_path"))
            notes.append(f"RECONCILE {wid}: TAMPER exit 13 -> PAUSED")
        elif exit_code == 2:
            for t in wtasks:
                retries = int(t.get("preflight_retries", 0)) + 1
                t["preflight_retries"] = retries
                for fld in ("wave_id", "wave_camp_dir", "out_dir", "started_at", "runner_pid"):
                    t.pop(fld, None)
                if retries >= 3:
                    remove_ids.add(t["id"])
                    failed_ids.add(t["id"])
                    failed_tasks.append(t["id"])
                    ctx.remove_marker(t["id"])
                    ctx.emit_event("FAILED", {"task_id": t["id"], "workload_id": t["workload_id"], "wave_id": wid, "state": "failed", "reason": "PREFLIGHT_RETRIES_EXCEEDED"}, callback_path=t.get("callback_path"))
                else:
                    t["state"] = "queued"
                    t["last_note"] = f"preflight retry {retries}/3"
                    requeued_tasks.append(t["id"])
                    ctx.emit_event("REQUEUED_PREFLIGHT", {"task_id": t["id"], "workload_id": t["workload_id"], "wave_id": wid, "retries": retries}, callback_path=t.get("callback_path"))
            notes.append(f"RECONCILE {wid}: exit 2 -> requeued={len(requeued_tasks)} failed={len(failed_tasks)}")
        else:
            max_infra = int(ctx.load_limits().get("max_infra_retries", 2))
            for t in wtasks:
                row = res_rows.get(t["id"], {})
                item_ok = (row.get("fanout") == "APPROVE" and row.get("gate") == "PASS")
                if exit_code == 12 and integ_fail and item_ok:
                    from qctl.recover import archive_integ_fail_requeue
                    archive_integ_fail_requeue(ctx, t, passed_tasks, res_rows)
                    for fld in ("wave_id", "wave_camp_dir", "out_dir", "started_at", "runner_pid"):
                        t.pop(fld, None)
                    t["state"] = "queued"
                    t["singleton_only"] = True
                    t["last_note"] = "requeued singleton after INTEG=FAIL"
                    requeued_tasks.append(t["id"])
                    ctx.emit_event("REQUEUED_SINGLETON", {"task_id": t["id"], "workload_id": t["workload_id"], "wave_id": wid, "reason": "INTEG=FAIL"}, callback_path=t.get("callback_path"))
                elif exit_code != 130 and item_ok:
                    remove_ids.add(t["id"])
                    passed_tasks.append(t["id"])
                    ctx.remove_marker(t["id"])
                    ctx.emit_event("FINISHED", {"task_id": t["id"], "workload_id": t["workload_id"], "wave_id": wid, "state": "done", "branch": row.get("branch", "-"), "commit_sha": row.get("sha", "-"), "bundle_path": bundle_path, "merge_plan": merge_plan, "bundle_missing": (not bool(bundle_path))}, callback_path=t.get("callback_path"))
                elif _infra_failure(exit_code, str(row.get("reason") or ""), report_txt, has_row=bool(row)) and int(t.get("infra_retries", 0)) < max_infra:
                    t["infra_retries"] = int(t.get("infra_retries", 0)) + 1
                    try:
                        cleanup_scratch_task_artifacts(str(t.get("repo") or ""), t["id"])
                    except Exception:
                        pass
                    for fld in ("wave_id", "wave_camp_dir", "out_dir", "started_at", "runner_pid"):
                        t.pop(fld, None)
                    t["state"] = "queued"
                    t["last_note"] = f"oom/infra self-heal retry {t['infra_retries']}/2"
                    requeued_tasks.append(t["id"])
                    ctx.emit_event(
                        "REQUEUED_INFRA",
                        {
                            "task_id": t["id"],
                            "workload_id": t["workload_id"],
                            "wave_id": wid,
                            "infra_retries": t["infra_retries"],
                            "exit_code": exit_code,
                            "state": "queued",
                        },
                        callback_path=t.get("callback_path"),
                    )
                else:
                    remove_ids.add(t["id"])
                    failed_ids.add(t["id"])
                    failed_tasks.append(t["id"])
                    ctx.remove_marker(t["id"])
                    why = row.get("reason") or ("aborted (exit 130)" if exit_code == 130 else f"wave exit {exit_code}")
                    ctx.emit_event("FAILED", {"task_id": t["id"], "workload_id": t["workload_id"], "wave_id": wid, "state": "failed", "reason": why, "bundle_path": bundle_path}, callback_path=t.get("callback_path"))
            notes.append(f"RECONCILE {wid}: exit {exit_code} -> passed={len(passed_tasks)} requeued={len(requeued_tasks)} failed={len(failed_tasks)}")

        _maybe_auto_merge_staging(
            ctx, wtasks, passed_tasks, res_rows, exit_code, wid,
            integ_fail=integ_fail, tamper_detected=(exit_code == 13),
        )

        from qctl.scheduler.outbox_telemetry import publish_wave_outbox_artifacts
        outbox_bundle, outbox_merge_plan = publish_wave_outbox_artifacts(ctx, wid, bundle_path, merge_plan, exit_code)

        if exit_code == 13:
            alert_body = (
                f"# TAMPER ALERT: {wid}\n\n"
                f"- Time: {utc_iso()}\n"
                f"- Action: Queue auto-paused (`TAMPER_DETECTED`)\n"
                f"- Tasks: {', '.join(t['id'] for t in wtasks)}\n"
                f"- Bundle: {outbox_bundle or bundle_path or '(none)'}\n"
            )
            atomic_write(ctx.alerts_dir / f"{utc_stamp()}_{wid}_TAMPER.md", alert_body, 0o644)

        wave_event = {
            "wave_id": wid,
            "profile": wtasks[0]["profile"],
            "repo": wtasks[0]["repo"],
            "base_ref": wtasks[0]["base_ref"],
            "base_sha": wtasks[0].get("dispatched_base_sha", ""),
            "exit_code": exit_code,
            "integ_fail": integ_fail,
            "tasks": [t["id"] for t in wtasks],
            "passed_tasks": passed_tasks,
            "failed_tasks": failed_tasks,
            "requeued_tasks": requeued_tasks,
            "bundle_path": outbox_bundle or bundle_path,
            "storage_bundle_path": bundle_path,
            "merge_plan": outbox_merge_plan or merge_plan,
            "gate_sec": min(elapsed_sec, 900),
        }
        ctx.emit_event("WAVE_COMPLETED", wave_event)
        waves = [r for r in ctx.load_history() if r.get("event") == "WAVE_COMPLETED"][-3:]
        if len(waves) == 3 and all(len(w.get("passed_tasks") or []) == 0 and len(w.get("requeued_tasks") or []) > 0 for w in waves):
            atomic_write(ctx.pause_path, f"INFRA_CIRCUIT_BREAKER at {utc_iso()} (last wave {wid})\n", 0o644)
            ctx.emit_event("INFRA_PAUSED", {"wave_id": wid, "consecutive_waves": 3})
        try:
            from qctl import lessons
            lessons.harvest_wave(ctx, wave_event)
        except ImportError:
            pass

    if remove_ids:
        pool[:] = [t for t in pool if t["id"] not in remove_ids]
    propagate_blocked_deps(ctx, pool, failed_ids, "failed")
    unblock_recovered_deps(ctx, pool, ctx.load_history())
    return notes

__all__ = ['pid_is_alive', '_git_mutate', 'cleanup_scratch_task_artifacts', 'gc_var_tmp_orphans', '_infra_failure', 'unblock_recovered_deps', '_maybe_auto_merge_staging', 'reconcile_running_waves_locked']
