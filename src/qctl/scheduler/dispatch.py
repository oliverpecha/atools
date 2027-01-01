"""qctl.scheduler.dispatch."""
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


def verify_source_toctou(ctx: QueueContext, task: Dict[str, Any]) -> Tuple[bool, str, bytes, Optional[bytes]]:
    src = pathlib.Path(task["source_dir"])
    pp = src / task["prompt"]
    if pp.is_symlink() or not pp.resolve().is_file() or not str(pp.resolve()).startswith(str(src.resolve()) + "/"):
        try:
            from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
            maybe_publish_status_snapshot(ctx)
        except Exception:
            pass
        return False, "prompt missing or symlink", b"", None
    pbytes = pp.resolve().read_bytes()
    cbytes: Optional[bytes] = None
    if task.get("check"):
        cp = src / task["check"]
        if cp.is_symlink() or not cp.resolve().is_file() or not str(cp.resolve()).startswith(str(src.resolve()) + "/"):
            try:
                from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
                maybe_publish_status_snapshot(ctx)
            except Exception:
                pass
            return False, "check missing or symlink", b"", None
        cbytes = cp.resolve().read_bytes()
    if task.get("pin_base_sha"):
        rev = ctx.git_ro(task["repo"], ["rev-parse", "--verify", f"{task['base_ref']}^{{commit}}"])
        if rev.returncode != 0 or rev.stdout.strip() != task.get("pinned_base_sha"):
            try:
                from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
                maybe_publish_status_snapshot(ctx)
            except Exception:
                pass
            return False, "pinned base_sha moved", b"", None
    recalc = compute_task_sha256(task, pbytes, cbytes)
    if recalc != task.get("task_sha256") or not ctx.verify_approval_marker(task["id"], recalc):
        try:
            from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
            maybe_publish_status_snapshot(ctx)
        except Exception:
            pass
        return False, "APPROVAL_INVALIDATED_CONTENT_CHANGED", b"", None
    try:
        from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
        maybe_publish_status_snapshot(ctx)
    except Exception:
        pass
    return True, "OK", pbytes, cbytes


def select_and_stage_wave_locked(
    ctx: QueueContext,
    pool: List[Dict[str, Any]],
    history: List[Dict[str, Any]],
    limits: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    try:
        gc_var_tmp_orphans(ctx)
    except Exception:
        pass
    if ctx.pause_path.is_file():
        try:
            from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
            maybe_publish_status_snapshot(ctx)
        except Exception:
            pass
        return None
    running_tasks = [t for t in pool if t["state"] == "running"]
    used_slots = sum(int(t.get("slots", 1)) for t in running_tasks)
    free_slots = max(0, int(limits.get("max_slots", 1)) - used_slots)
    if free_slots <= 0:
        try:
            from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
            maybe_publish_status_snapshot(ctx)
        except Exception:
            pass
        return None
    busy_targets = {(t["repo"], t["base_ref"]) for t in running_tasks}
    busy_repos = {t["repo"] for t in running_tasks}
    kit_ok, kit_msg = verify_kit_integrity(ctx, limits)
    latch_path = ctx.state_dir / "kit_pin_latch.txt"
    if not kit_ok:
        prev = latch_path.read_text(encoding="utf-8").strip() if latch_path.is_file() else ""
        if prev != kit_msg:
            atomic_write(latch_path, kit_msg + "\n", 0o600)
            ctx.emit_event("INTERLOCK_FAIL", {"reason": kit_msg})
        try:
            from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
            maybe_publish_status_snapshot(ctx)
        except Exception:
            pass
        return None
    if latch_path.is_file():
        latch_path.unlink(missing_ok=True)
        ctx.emit_event("INTERLOCK_CLEARED", {"check": "kit_pin"})
    mem_mb, disk_mb = host_telemetry_mb("/var/tmp")
    min_mem = int(limits.get("min_mem_mb", 1000))
    extra_mem = int(limits.get("min_mem_per_extra_slot_mb", 1200))
    min_disk = int(limits.get("min_disk_var_tmp_mb", 3000))
    if mem_mb < min_mem or disk_mb < min_disk:
        try:
            from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
            maybe_publish_status_snapshot(ctx)
        except Exception:
            pass
        return None

    now_ts = time.time()
    aging_sec = int(limits.get("aging_sec_per_tier", 14400))
    queued = [t for t in pool if t["state"] == "queued"]
    queued.sort(key=lambda x: sort_key_for_task(x, now_ts, aging_sec))
    pool_by_id = {t["id"]: t for t in pool}
    done_map = find_done_history(history)

    selected: List[Dict[str, Any]] = []
    cap = min(free_slots, int(limits.get("max_batch_size", 1)))
    if cap <= 0:
        try:
            from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
            maybe_publish_status_snapshot(ctx)
        except Exception:
            pass
        return None

    for cand in queued:
        if (cand["repo"], cand["base_ref"]) in busy_targets or cand["repo"] in busy_repos:
            continue
        if _scoped_hold_active(ctx, cand["repo"], cand["base_ref"]):
            continue
        if not is_campaign_lock_free(ctx, repo=cand["repo"], base_ref=cand["base_ref"]):
            continue
        dep_st, _ = dependency_status(ctx, cand, pool_by_id, done_map)
        if dep_st != "READY":
            continue
        clean, _ = repo_is_clean(ctx, cand["repo"])
        if not clean:
            continue
        ok, why, _, _ = verify_source_toctou(ctx, cand)
        if not ok:
            cand["state"] = "awaiting_ok"
            cand["last_note"] = why
            ctx.remove_marker(cand["id"])
            ctx.emit_event("APPROVAL_INVALIDATED", {"task_id": cand["id"], "workload_id": cand["workload_id"], "reason": why}, callback_path=cand.get("callback_path"))
            continue
        if not selected:
            selected.append(cand)
            if cand.get("singleton_only") or cap == 1:
                break
            continue
        if len(selected) >= cap:
            break
        if cand.get("singleton_only"):
            continue
        lead = selected[0]
        cand_key = (cand["repo"], cand["base_ref"], cand["profile"], cand.get("env_overrides") or {}, cand.get("lane", "standard"))
        lead_key = (lead["repo"], lead["base_ref"], lead["profile"], lead.get("env_overrides") or {}, lead.get("lane", "standard"))
        if cand_key != lead_key:
            continue
        if mem_mb < min_mem + len(selected) * extra_mem:
            break
        if all(scopes_disjoint(cand["allowed_paths"], s["allowed_paths"]) for s in selected):
            selected.append(cand)

    if not selected:
        try:
            from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
            maybe_publish_status_snapshot(ctx)
        except Exception:
            pass
        return None

    lead = selected[0]
    from qctl.trains import ensure_wip_base_ref
    boot_ok, boot_msg = ensure_wip_base_ref(ctx, str(lead["repo"]), str(lead["base_ref"]))
    if not boot_ok:
        ctx.emit_event("INTERLOCK_FAIL", {"reason": boot_msg, "task_id": lead["id"], "base_ref": lead["base_ref"]})
        try:
            from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
            maybe_publish_status_snapshot(ctx)
        except Exception:
            pass
        return None
    rev = ctx.git_ro(lead["repo"], ["rev-parse", "--verify", f"{lead['base_ref']}^{{commit}}"])
    if rev.returncode != 0:
        try:
            from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
            maybe_publish_status_snapshot(ctx)
        except Exception:
            pass
        return None
    base_sha = rev.stdout.strip()

    wave_id = f"wave-{utc_stamp()}-{secrets.token_hex(2)}"
    wave_camp_dir = ctx.campaigns_dir / "_waves" / wave_id
    out_dir = wave_camp_dir / "output" / wave_id
    (wave_camp_dir / "prompts").mkdir(parents=True, exist_ok=True)
    (wave_camp_dir / "checks").mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    manifest_lines: List[str] = []
    verified_tasks: List[Dict[str, Any]] = []
    for t in selected:
        src = pathlib.Path(t["source_dir"])
        dst_prompt = wave_camp_dir / "prompts" / f"{t['id']}.md"
        shutil.copyfile(src / t["prompt"], dst_prompt)
        os.chmod(dst_prompt, 0o444)
        copied_p = dst_prompt.read_bytes()

        copied_c: Optional[bytes] = None
        if t.get("check"):
            dst_chk = wave_camp_dir / "checks" / f"{t['id']}.sh"
            shutil.copyfile(src / t["check"], dst_chk)
            os.chmod(dst_chk, 0o555)
            copied_c = dst_chk.read_bytes()

        recalc = compute_task_sha256(t, copied_p, copied_c)
        if recalc != t["task_sha256"] or not ctx.verify_approval_marker(t["id"], recalc):
            t["state"] = "awaiting_ok"
            t["last_note"] = "APPROVAL_INVALIDATED_POST_COPY"
            ctx.remove_marker(t["id"])
            ctx.emit_event("APPROVAL_INVALIDATED", {"task_id": t["id"], "workload_id": t["workload_id"], "reason": t["last_note"]}, callback_path=t.get("callback_path"))
            continue

        manifest_lines.append("\t".join([t["id"], t["slug"], t["allowed_paths"], f"prompts/{t['id']}.md", t["verify"], t["mode"]]))
        verified_tasks.append(t)

    if not verified_tasks:
        shutil.rmtree(wave_camp_dir, ignore_errors=True)
        try:
            from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
            maybe_publish_status_snapshot(ctx)
        except Exception:
            pass
        return None

    atomic_write(wave_camp_dir / "manifest.tsv", "\n".join(manifest_lines) + "\n", 0o444)
    started_at = utc_iso()
    for t in verified_tasks:
        t["state"] = "running"
        t["wave_id"] = wave_id
        t["wave_camp_dir"] = str(wave_camp_dir)
        t["out_dir"] = str(out_dir)
        t["started_at"] = started_at
        t["dispatched_base_sha"] = base_sha
        ctx.emit_event("STARTED", {"task_id": t["id"], "workload_id": t["workload_id"], "wave_id": wave_id, "base_sha": base_sha, "maxpar": len(verified_tasks)}, callback_path=t.get("callback_path"))

    wave_meta = {
        "wave_id": wave_id,
        "wave_camp_dir": str(wave_camp_dir),
        "out_dir": str(out_dir),
        "repo": lead["repo"],
        "base_ref": lead["base_ref"],
        "base_sha": base_sha,
        "profile": lead["profile"],
        "lane": lead.get("lane", "standard"),
        "maxpar": len(verified_tasks),
        "env_overrides": lead.get("env_overrides") or {},
        "task_ids": [t["id"] for t in verified_tasks],
        "campaign_lock": str(ctx.wave_lock_path_for(lead["repo"], lead["base_ref"])),
    }
    atomic_write(ctx.waves_dir / f"{wave_id}.json", json.dumps(wave_meta, indent=2) + "\n", 0o644)
    try:
        from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
        maybe_publish_status_snapshot(ctx)
    except Exception:
        pass
    return wave_meta


def execute_wave_subprocess(ctx: QueueContext, wave_id: str) -> int:
    meta_path = ctx.waves_dir / f"{wave_id}.json"
    if not meta_path.is_file():
        print(f"FATAL: missing wave metadata {meta_path}", file=sys.stderr)
        try:
            from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
            maybe_publish_status_snapshot(ctx)
        except Exception:
            pass
        return 2
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    limits = ctx.load_limits()
    env = dict(os.environ)
    env.pop("ATOOLS_ALLOW_PUSH", None)
    env.pop("ATOOLS_ALLOW_MAIN", None)
    env.update({
        "DETACH": "0",
        "GO": "1",
        "MAXPAR": str(meta["maxpar"]),
        "PROFILE": meta["profile"],
        "REPO": meta["repo"],
        "BASE_REF": meta["base_ref"],
        "BASE_SHA": meta["base_sha"],
        "WAVE_LANE": str(meta.get("lane", "standard")),
        "OUT_DIR": meta["out_dir"],
        "S3RUN": str(pathlib.Path(meta["wave_camp_dir"]) / "run"),
        "CAMPAIGN_LOCK": str(meta.get("campaign_lock") or ctx.wave_lock_path_for(meta["repo"], meta["base_ref"])),
        "CAMPAIGN_NOTIFY": str(limits.get("default_campaign_notify", "summary")),
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    from qctl.role_config import role_env_defaults
    env.update(role_env_defaults(limits))
    for k, v in (meta.get("env_overrides") or {}).items():
        if k in ("RUNNER_WAIT", "MAXRERUN", "RUNNER_MODEL", "RUNNER_THINKING"):
            env[k] = str(v)

    runner_sym, runner_glyph = _claim_wave_symbol(ctx, wave_id)
    if runner_sym and runner_glyph:
        meta["runner_symbol"] = runner_sym
        meta["runner_glyph"] = runner_glyph
        env["RUNNER_SYMBOL"] = runner_sym
        env["RUNNER_GLYPH"] = runner_glyph

    worker_user = str(limits.get("worker_user") or "").strip()
    allow_unsandboxed = bool(os.environ.get("QCTL_ROOT")) or os.environ.get("QCTL_ALLOW_UNSANDBOXED") == "1"
    try:
        if not worker_user and not allow_unsandboxed:
            ctx.emit_event("INTERLOCK_FAIL", {"reason": "missing limits.worker_user outside QCTL_ROOT sandbox", "wave_id": wave_id})
            rc = 2
        elif worker_user:
            from qctl.scheduler.sandbox_exec import run_sandboxed_wave
            rc = run_sandboxed_wave(ctx, wave_id, meta, limits)
        else:
            rc = subprocess.run(["bash", str(ctx.kit_dir / "campaign.sh"), meta["wave_camp_dir"]], env=env, stdin=subprocess.DEVNULL).returncode
    finally:
        if runner_sym:
            _release_wave_symbol(ctx, wave_id)
    with QueueLock(ctx):
        pool = ctx.load_pool()
        history = ctx.load_history()
        reconcile_running_waves_locked(ctx, pool, history, force_wave_id=wave_id)
        from qctl.scheduler.admit import _try_auto_approve_pool
        _try_auto_approve_pool(ctx, pool, ctx.load_history(), ctx.load_limits())
        ctx.save_pool(pool)
        render_status_md(ctx, pool, ctx.load_history(), ctx.load_limits())
    try:
        from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
        maybe_publish_status_snapshot(ctx)
    except Exception:
        pass
    return rc



def _registry_bin(ctx: QueueContext) -> Optional[str]:
    cand = ctx.code_root.parent.parent / "bin" / "abash-registry"
    if cand.is_file():
        try:
            from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
            maybe_publish_status_snapshot(ctx)
        except Exception:
            pass
        return str(cand)
    try:
        from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
        maybe_publish_status_snapshot(ctx)
    except Exception:
        pass
    return shutil.which("abash-registry")


def _claim_wave_symbol(ctx: QueueContext, wave_id: str) -> Tuple[str, str]:
    reg = _registry_bin(ctx)
    if not reg:
        try:
            from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
            maybe_publish_status_snapshot(ctx)
        except Exception:
            pass
        return ("", "")
    try:
        out = subprocess.check_output(
            [reg, "assign", "--provider", "qctl", "--session", wave_id, "--symbol", "tbd"],
            text=True,
            timeout=10,
            stderr=subprocess.DEVNULL,
        ).strip()
        parts = out.split("\t")
        if len(parts) >= 2 and parts[0] and parts[1]:
            try:
                from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
                maybe_publish_status_snapshot(ctx)
            except Exception:
                pass
            return (parts[0], parts[1])
    except Exception:
        pass
    try:
        from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
        maybe_publish_status_snapshot(ctx)
    except Exception:
        pass
    return ("", "")


def _release_wave_symbol(ctx: QueueContext, wave_id: str) -> None:
    reg = _registry_bin(ctx)
    if not reg:
        return
    try:
        subprocess.run(
            [reg, "close", wave_id],
            timeout=10,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except Exception:
        pass

def sync_dirty_alerts(ctx: QueueContext, limits: Dict[str, Any], pool: List[Dict[str, Any]]) -> None:
    """Keep one DIRTY_<repo>.md alert while queued ready work is blocked; drop it when CLEAN."""
    history = ctx.load_history()
    pool_by_id = {t["id"]: t for t in pool}
    done_map = find_done_history(history)
    seen: set = set()
    repos: List[str] = []
    for raw in list(limits.get("allowed_repos") or []) + [t.get("repo") for t in pool]:
        if not raw:
            continue
        try:
            key = str(pathlib.Path(str(raw)).resolve())
        except OSError:
            key = str(raw)
        if key in seen:
            continue
        seen.add(key)
        repos.append(key)
    for repo in repos:
        alert = ctx.alerts_dir / f"DIRTY_{pathlib.Path(repo).name}.md"
        if not pathlib.Path(repo).is_dir():
            continue
        clean, _status = repo_is_clean(ctx, repo)
        if clean:
            if alert.is_symlink() or alert.exists():
                try:
                    alert.unlink()
                except OSError:
                    pass
            continue
        blocked = False
        for task in pool:
            try:
                task_repo = str(pathlib.Path(str(task.get("repo") or "")).resolve())
            except OSError:
                task_repo = str(task.get("repo") or "")
            if task_repo != repo or task.get("state") != "queued":
                continue
            dep_state, _note = dependency_status(ctx, task, pool_by_id, done_map)
            if dep_state == "READY":
                blocked = True
                break
        if not blocked:
            if alert.is_symlink() or alert.exists():
                try:
                    alert.unlink()
                except OSError:
                    pass
            continue
        porcelain = ctx.git_ro(repo, ["status", "--porcelain=v1", "--untracked-files=normal"])
        raw_text = porcelain.stdout or ""
        digest = sha256_bytes(raw_text.encode("utf-8"))
        if alert.is_file() and not alert.is_symlink():
            previous = alert.read_text(encoding="utf-8", errors="replace")
            if f"porcelain_sha256: {digest}" in previous:
                continue
        entries = repo_dirty_entries(ctx, repo)
        body = "\n".join(
            [
                f"# DIRTY {pathlib.Path(repo).name}",
                "",
                f"- repo: {repo}",
                f"- porcelain_sha256: {digest}",
                "",
                *entries,
                "",
            ]
        )
        atomic_write(alert, body, 0o644)


def run_tick(ctx: QueueContext, sync_wave: bool = False) -> int:
    wave_meta: Optional[Dict[str, Any]] = None
    with QueueLock(ctx):
        limits = ctx.load_limits()
        pool = ctx.load_pool()
        history = ctx.load_history()
        msgs = ingest_inbox_locked(ctx, pool, history, limits)
        rec_notes = reconcile_running_waves_locked(ctx, pool, history)
        history = ctx.load_history()
        from qctl.scheduler.admit import _try_auto_approve_pool
        _try_auto_approve_pool(ctx, pool, history, limits)
        ctx.save_pool(pool)
        try:
            from qctl import hold_admin
            hold_admin.tick_maintenance(ctx)
            pool = ctx.load_pool()
            history = ctx.load_history()
        except ImportError:
            pass
        wave_meta = select_and_stage_wave_locked(ctx, pool, history, limits)
        sync_dirty_alerts(ctx, limits, pool)
        check_and_emit_stall_alert(ctx, pool, history, limits)
        ctx.save_pool(pool)
        render_status_md(ctx, pool, ctx.load_history(), limits)
    for m in msgs + rec_notes:
        print(m)
    if wave_meta:
        wid = wave_meta["wave_id"]
        print(f"DISPATCH {wid}: tasks={wave_meta['task_ids']} maxpar={wave_meta['maxpar']}")
        if sync_wave:
            return execute_wave_subprocess(ctx, wid)
        log_path = pathlib.Path(wave_meta["wave_camp_dir"]) / "qctl_runner.log"
        with open(log_path, "a", encoding="utf-8") as lfh:
            proc = subprocess.Popen(
                [sys.executable, "-u", "-m", "qctl.scheduler", "run-wave", wid],
                stdin=subprocess.DEVNULL,
                stdout=lfh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
            )
        with QueueLock(ctx):
            pool = ctx.load_pool()
            for t in pool:
                if t.get("wave_id") == wid:
                    t["runner_pid"] = proc.pid
            ctx.save_pool(pool)
    return 0

__all__ = ['verify_source_toctou', 'select_and_stage_wave_locked', 'execute_wave_subprocess', 'sync_dirty_alerts', 'run_tick']
