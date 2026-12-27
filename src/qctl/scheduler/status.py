"""qctl.scheduler.status."""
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


def _call_stdout_tty() -> bool:
    _m = sys.modules.get("qctl.scheduler")
    _fn = getattr(_m, "_stdout_tty", _stdout_tty) if _m is not None else _stdout_tty
    return bool(_fn())


def task_interlock_blocker(
    ctx: QueueContext,
    task: Dict[str, Any],
    pool_by_id: Dict[str, Dict[str, Any]],
    done_map: Dict[str, Dict[str, Any]],
    limits: Dict[str, Any],
    mem_mb: int,
    disk_mb: int,
) -> str:
    """Inline runway suffix. Empty when the task is free to dispatch."""
    if ctx.pause_path.is_file():
        try:
            reason = ctx.pause_path.read_text(encoding="utf-8").strip() or "manual"
        except OSError:
            reason = "manual"
        return f" [BLOCKED: PAUSED ({reason})]"
    hold = matching_scoped_hold(load_queue_state(ctx), str(task.get("repo") or ""), str(task.get("base_ref") or ""))
    if hold is not None:
        reason = str(hold.get("reason") or "hold").strip() or "hold"
        rem = _hold_remaining_sec(hold)
        return f" [BLOCKED: SCOPED_HOLD ({reason}, {rem}s left)]"
    kit_ok, _kit_msg = verify_kit_integrity(ctx, limits)
    if not kit_ok:
        return " [BLOCKED: SHA256SUMS FAIL]"
    dep_state, dep_note = dependency_status(ctx, task, pool_by_id, done_map)
    if dep_state != "READY":
        return f" [BLOCKED: {dep_note or dep_state}]"
    repo = str(task.get("repo") or "")
    base_ref = str(task.get("base_ref") or "")
    name = pathlib.Path(repo).name or repo
    clean, status = repo_is_clean(ctx, repo) if repo else (False, "MISSING_REPO")
    if status == "DIRTY":
        brief = _porcelain_head(ctx, repo)
        detail = f" ({brief})" if brief else ""
        return f" [BLOCKED: {name} DIRTY{detail}]"
    if not clean:
        return f" [BLOCKED: {name} {status}]"
    running = [item for item in pool_by_id.values() if item.get("state") == "running"]
    if any(str(item.get("repo") or "") == repo for item in running):
        return f" [BLOCKED: {name} wave busy ({base_ref})]"
    min_mem = int(limits.get("min_mem_mb", 1000))
    min_disk = int(limits.get("min_disk_var_tmp_mb", 3000))
    if mem_mb < min_mem:
        return f" [BLOCKED: RAM {mem_mb}MB < {min_mem}MB]"
    if disk_mb < min_disk:
        return f" [BLOCKED: /var/tmp {disk_mb}MB < {min_disk}MB]"
    return ""


def _hard_interlock_label(
    ctx: QueueContext,
    task: Dict[str, Any],
    limits: Dict[str, Any],
    mem_mb: int,
    disk_mb: int,
    kit_ok: bool,
) -> str:
    """Hard stall reason. Empty when the task is waiting on a wave or a soft dependency."""
    if ctx.pause_path.is_file():
        try:
            reason = ctx.pause_path.read_text(encoding="utf-8").strip() or "manual"
        except OSError:
            reason = "manual"
        return f"PAUSED ({reason})"
    if not kit_ok:
        return "SHA256SUMS FAIL"
    repo = str(task.get("repo") or "")
    name = pathlib.Path(repo).name or repo
    clean, status = repo_is_clean(ctx, repo) if repo else (False, "MISSING_REPO")
    if status == "DIRTY":
        brief = _porcelain_head(ctx, repo)
        detail = f" ({brief})" if brief else ""
        return f"{name} DIRTY{detail}"
    min_mem = int(limits.get("min_mem_mb", 1000))
    min_disk = int(limits.get("min_disk_var_tmp_mb", 3000))
    if mem_mb < min_mem:
        return f"LOW_MEM RAM {mem_mb}MB < {min_mem}MB"
    if disk_mb < min_disk:
        return f"LOW_DISK /var/tmp {disk_mb}MB < {min_disk}MB"
    if not clean:
        return ""
    return ""


def _stall_remediation(label: str) -> str:
    if label.startswith("PAUSED"):
        return "Run `qctl resume` when the hold window is finished."
    if "DIRTY" in label:
        return "Clean the target repo so `git status --porcelain` is empty, then wait for the next tick."
    if "SHA256SUMS" in label:
        return "Restore launchkit/SHA256SUMS to the pinned digest."
    if label.startswith("LOW_MEM"):
        return "Free RAM until MemAvailable meets min_mem_mb."
    if label.startswith("LOW_DISK"):
        return "Free space on /var/tmp until min_disk_var_tmp_mb is met."
    return "Clear the interlock and let the next tick dispatch."


def send_telegram(
    session: str,
    sha: str,
    text: str,
    extra: Optional[Dict[str, Any]] = None,
    **kwargs: Any,
) -> bool:
    """Thin stdlib/CLI Telegram send. Monkeypatchable; no-op when notify is disabled."""
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    payload = dict(extra or {})
    payload.update(kwargs)
    afleet = "/root/atools/bin/afleet"
    if os.path.isfile(afleet) and os.access(afleet, os.X_OK):
        try:
            proc = subprocess.run(
                [afleet, "notify", "send", str(session), str(sha), str(text)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode == 0:
                return True
        except Exception:
            pass
    token = os.environ.get("ATOOLS_TG_BOT_TOKEN") or ""
    chat = os.environ.get("ATOOLS_TG_CHAT_ID") or ""
    if not token or not chat:
        return False
    try:
        import urllib.request

        body = json.dumps(
            {
                "chat_id": chat,
                "text": str(text),
                "disable_notification": bool(payload.get("disable_notification")),
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            return 200 <= getattr(resp, "status", 200) < 300
    except Exception:
        return False


def _send_bench_alert(text: str) -> None:
    """Best-effort #General alert. Sandbox (QCTL_ROOT) and ATOOLS_NOTIFY_DISABLE stay silent."""
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return
    if os.environ.get("QCTL_ROOT"):
        return
    try:
        send_telegram(
            "qctl",
            "bench_alert",
            text,
            general_group="bench_alert",
            disable_notification=False,
        )
    except Exception:
        return


def _fixed_exp_token(exp: Any) -> str:
    """Stable fingerprint token for hold_expires_at. Remaining TTL must not be part of it."""
    if exp is None or exp == "":
        return ""
    try:
        exp_f = float(exp)
    except (TypeError, ValueError):
        return str(exp)
    if abs(exp_f - round(exp_f)) < 1e-6:
        return str(int(round(exp_f)))
    return f"{exp_f:.3f}"


def _clear_stall_artifacts(ctx: QueueContext) -> None:
    _unlink_quiet(ctx.state_dir / "stall_tracker.json")
    _unlink_quiet(ctx.alerts_dir / "QUEUE_STALLED.md")


def _clear_stale_pause_artifacts(ctx: QueueContext) -> None:
    _unlink_quiet(ctx.state_dir / "stale_pause_tracker.json")
    _unlink_quiet(ctx.alerts_dir / "STALE_PAUSED.md")


def _check_stale_pause_alert(
    ctx: QueueContext,
    pool: List[Dict[str, Any]],
    limits: Dict[str, Any],
) -> None:
    """Deduped alert when PAUSE has lasted >= stale_pause_alert_sec with queued work."""
    queued = [task for task in pool if task.get("state") == "queued"]
    if not ctx.pause_path.is_file() or not queued:
        _clear_stale_pause_artifacts(ctx)
        return
    try:
        reason = ctx.pause_path.read_text(encoding="utf-8").strip() or "manual"
        pause_mtime = ctx.pause_path.stat().st_mtime
    except OSError:
        return
    now = time.time()
    age = max(0, int(now - pause_mtime))
    state = load_queue_state(ctx)
    owner = str(state.get("pause_owner") or state.get("hold_owner") or "")
    exp = state.get("hold_expires_at")
    exp_token = _fixed_exp_token(exp)
    ttl_sec: Optional[int] = None
    if exp_token:
        try:
            ttl_sec = max(0, int(float(exp) - now))
        except (TypeError, ValueError):
            ttl_sec = None
    fingerprint = f"{int(pause_mtime)}|{reason}|{owner}|{exp_token}"
    threshold = int(limits.get("stale_pause_alert_sec", 600))
    tracker_path = ctx.state_dir / "stale_pause_tracker.json"
    if age < threshold:
        return
    ttl_text = "none" if ttl_sec is None else f"{ttl_sec}s"
    body = "\n".join([
        "# STALE_PAUSED",
        "",
        f"- reason: {reason}",
        f"- pause_age_sec: {age}",
        f"- owner: {owner or '(unset)'}",
        f"- hold_expires_at: {exp_token or '(unset)'}",
        f"- ttl_sec: {ttl_text}",
        "- remediation: Review the pause reason and run `qctl resume` when the merge window is done.",
        "",
    ])
    atomic_write(ctx.alerts_dir / "STALE_PAUSED.md", body, 0o644)
    tracker = _read_json_dict(tracker_path)
    if tracker.get("alerted_fingerprint") == fingerprint:
        return
    ctx.emit_event(
        "STALE_PAUSED",
        {
            "reason": reason,
            "pause_age_sec": age,
            "owner": owner,
            "hold_expires_at": exp,
            "ttl_sec": ttl_sec,
            "fingerprint": fingerprint,
        },
    )
    _write_json(tracker_path, {
        "alerted_fingerprint": fingerprint,
        "first_seen_ts": pause_mtime,
        "fingerprint": fingerprint,
    })
    owner_bit = f" owner={owner}" if owner else ""
    _send_bench_alert(
        f"STALE_PAUSED {age}s reason={reason}{owner_bit} ttl={ttl_text}. "
        "Review the hold and run qctl resume."
    )


def check_and_emit_stall_alert(
    ctx: QueueContext,
    pool: List[Dict[str, Any]],
    history: List[Dict[str, Any]],
    limits: Dict[str, Any],
) -> None:
    """One QUEUE_STALLED alert per hard-interlock fingerprint after stall_alert_sec."""
    _check_stale_pause_alert(ctx, pool, limits)
    pool_by_id = {task["id"]: task for task in pool}
    done_map = find_done_history(history)
    running_repos = {str(task.get("repo") or "") for task in pool if task.get("state") == "running"}
    kit_ok, _kit_msg = verify_kit_integrity(ctx, limits)
    mem_mb, disk_mb = host_telemetry_mb("/var/tmp")
    labels: List[str] = []
    for task in pool:
        if task.get("state") != "queued":
            continue
        dep_state, _note = dependency_status(ctx, task, pool_by_id, done_map)
        if dep_state != "READY":
            continue
        repo = str(task.get("repo") or "")
        if repo in running_repos:
            continue
        label = _hard_interlock_label(ctx, task, limits, mem_mb, disk_mb, kit_ok)
        if label:
            labels.append(label)
    if not labels:
        _clear_stall_artifacts(ctx)
        return
    unique = sorted(set(labels))
    fingerprint = "|".join(unique)
    label = "; ".join(unique)
    now = time.time()
    tracker_path = ctx.state_dir / "stall_tracker.json"
    tracker = _read_json_dict(tracker_path)
    if tracker.get("blocker_fingerprint") != fingerprint:
        tracker = {
            "first_seen_ts": now,
            "blocker_fingerprint": fingerprint,
            "alerted_fingerprint": "",
        }
    first_seen = float(tracker.get("first_seen_ts") or now)
    tracker["first_seen_ts"] = first_seen
    tracker["blocker_fingerprint"] = fingerprint
    threshold = int(limits.get("stall_alert_sec", 120))
    elapsed = max(0, int(now - first_seen))
    if elapsed >= threshold and tracker.get("alerted_fingerprint") != fingerprint:
        remediation = _stall_remediation(label)
        body = "\n".join([
            "# QUEUE_STALLED",
            "",
            f"- blocker: {label}",
            f"- remediation: {remediation}",
            f"- fingerprint: {fingerprint}",
            f"- stalled_sec: {elapsed}",
            "",
        ])
        atomic_write(ctx.alerts_dir / "QUEUE_STALLED.md", body, 0o644)
        ctx.emit_event(
            "QUEUE_STALLED",
            {
                "blocker": label,
                "remediation": remediation,
                "fingerprint": fingerprint,
                "stalled_sec": elapsed,
            },
        )
        tracker["alerted_fingerprint"] = fingerprint
        _write_json(tracker_path, tracker)
        _send_bench_alert(f"QUEUE_STALLED {label}. {remediation}")
        return
    _write_json(tracker_path, tracker)


def _report_tail(pool: List[Dict[str, Any]], wave_id: Optional[str], line_count: int) -> str:
    sections: List[str] = []
    seen = set()
    for task in pool:
        if task.get("state") != "running":
            continue
        wid = str(task.get("wave_id") or "")
        if wave_id and wid != wave_id:
            continue
        if not wid or wid in seen:
            continue
        seen.add(wid)
        report = pathlib.Path(str(task.get("out_dir") or "")) / "REPORT.txt"
        if not report.is_file():
            sections.append(f"## {wid} REPORT.txt\n(missing)\n")
            continue
        try:
            lines = report.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            sections.append(f"## {wid} REPORT.txt\n(missing)\n")
            continue
        tail = lines[-line_count:]
        sections.append(f"## {wid} REPORT.txt\n" + "\n".join(tail) + "\n")
    return "\n".join(sections)


def _stdout_tty() -> bool:
    try:
        return bool(sys.stdout.isatty())
    except Exception:
        return False


def _emit_live(text: str, tail: str) -> None:
    sys.stdout.write(text)
    if text and not text.endswith("\n"):
        sys.stdout.write("\n")
    if tail:
        sys.stdout.write(tail)
        if not tail.endswith("\n"):
            sys.stdout.write("\n")
    sys.stdout.flush()


def _live_snapshot(ctx: QueueContext, wave_id: Optional[str], line_count: int) -> Tuple[str, str]:
    with QueueLock(ctx):
        pool = ctx.load_pool()
        history = ctx.load_history()
        limits = ctx.load_limits()
        text = render_status_md(ctx, pool, history, limits)
        tail = _report_tail(pool, wave_id, line_count)
    return text, tail


def cmd_live(ctx: QueueContext, args: argparse.Namespace) -> int:
    """Print status and the active REPORT tail. Interactive TTY refreshes until Ctrl+C."""
    wave_id = getattr(args, "wave_id", None) or None
    once = bool(getattr(args, "once", False))
    if once or not _call_stdout_tty():
        text, tail = _live_snapshot(ctx, wave_id, 25)
        _emit_live(text, tail)
        return 0
    try:
        while True:
            text, tail = _live_snapshot(ctx, wave_id, 15)
            if _call_stdout_tty():
                sys.stdout.write("\033[2J\033[H")
            _emit_live(text, tail)
            time.sleep(2)
    except KeyboardInterrupt:
        return 0


def render_status_md(ctx: QueueContext, pool: List[Dict[str, Any]], history: List[Dict[str, Any]], limits: Dict[str, Any]) -> str:
    recompute_etas(pool, history, limits)
    kit_ok, kit_msg = verify_kit_integrity(ctx, limits)
    mem_mb, disk_mb = host_telemetry_mb("/var/tmp")
    camp_lock_state = "FREE" if is_campaign_lock_free(ctx) else "BUSY"
    repo_statuses = []
    dirty_lines: List[str] = []
    for rp in limits.get("allowed_repos", []):
        if pathlib.Path(rp).exists():
            _, st = repo_is_clean(ctx, rp)
            repo_statuses.append(f"{pathlib.Path(rp).name}: {st}")
            if st == "DIRTY":
                for entry in repo_dirty_entries(ctx, rp):
                    dirty_lines.append(f"- {pathlib.Path(rp).name}: {entry}")
    paused = ctx.pause_path.is_file()
    queue_state = load_queue_state(ctx)
    if paused:
        try:
            pause_reason = ctx.pause_path.read_text(encoding="utf-8").strip() or "manual"
        except OSError:
            pause_reason = "manual"
        pause_note = f"PAUSED ({pause_reason})"
        if queue_state.get("hold_expires_at") is not None:
            try:
                hold_rem = max(0, int(float(queue_state["hold_expires_at"]) - time.time()))
                pause_note += f" hold_expires_at={hold_rem}s"
            except (TypeError, ValueError):
                pass
    else:
        pause_note = "ACTIVE"
    running = [t for t in pool if t["state"] == "running"]
    awaiting = [t for t in pool if t["state"] == "awaiting_ok"]
    queued = [t for t in pool if t["state"] == "queued"]
    blocked = [t for t in pool if t["state"] == "blocked_dependency"]
    now_ts = time.time()
    aging_sec = int(limits.get("aging_sec_per_tier", 14400))
    queued.sort(key=lambda x: sort_key_for_task(x, now_ts, aging_sec))
    awaiting.sort(key=lambda x: (int(x["priority"]), parse_iso(x.get("admitted_at", "")), x["id"]))
    pool_by_id = {t["id"]: t for t in pool}
    done_map = find_done_history(history)
    lane_labels = "".join(f" | lane={lane}" for lane in sorted({_task_lane(t) for t in pool}))
    lines = [
        "# MochiClaw qctl — Live Status",
        "",
        f"- Updated: {utc_iso()} | State: {pause_note} (slots: {len(running)}/{limits.get('max_slots', 1)}, batch_cap: {limits.get('max_batch_size', 1)}){lane_labels}",
        f"- Interlocks: SHA256SUMS: {'OK' if kit_ok else 'FAIL (' + kit_msg + ')'} | CampaignLock: {camp_lock_state} | RAM: {mem_mb} MB | /var/tmp: {disk_mb} MB"
        + (" | " + " | ".join(repo_statuses) if repo_statuses else ""),
        "",
        "## 1. Active Wave (running)",
        "",
    ]
    if not running:
        lines.append("- (idle)")
    else:
        by_wave: Dict[str, List[Dict[str, Any]]] = {}
        for task in running:
            by_wave.setdefault(str(task.get("wave_id") or "wave-unknown"), []).append(task)
        for wid, wtasks in by_wave.items():
            lead = wtasks[0]
            telem = read_wave_telemetry(pathlib.Path(str(lead.get("out_dir") or "")))
            base_ref = str(lead.get("base_ref") or "")
            phase = str(telem.get("phase") or "?")
            age_sec = int(telem.get("age_sec") or 0)
            last_line = str(telem.get("last_line") or "")
            item_phases = telem.get("items") if isinstance(telem.get("items"), dict) else {}
            lines.append(
                f"- {wid} ({lead['profile']} [{_task_lane(lead)}] on {lead['repo']}) "
                f"base={base_ref} | MAXPAR={len(wtasks)} | phase={phase} | "
                f"last_activity={age_sec}s ago: \"{last_line}\""
            )
            for task in wtasks:
                item_phase = str(item_phases.get(task["id"]) or phase or "?")
                lines.append(
                    f"  - P{task['priority']} [{_task_lane(task)}] {task['id']} "
                    f"(base={task.get('base_ref')} -> wip/qctl-{task['id']}-{task.get('slug', 'task')}"
                    f"{_merge_tag(task, limits)}) — phase={item_phase}, "
                    f"started {task.get('started_at', '?')}, ETA {task.get('corrected_eta_finish', '?')}"
                )
    lines += ["", "## 2. Needs Owner Approval (awaiting_ok)", ""]
    if not awaiting:
        lines.append("- (none)")
    else:
        for t in awaiting:
            sb = t.get("submitted_by") or {}
            who = f"{sb.get('symbol', '?')}/{sb.get('session', '?')}"
            note = f" [{t['last_note']}]" if t.get("last_note") else ""
            lines.append(f"- P{t['priority']} lane={_task_lane(t)} {t['id']} ({t['profile']}, est {max(1, int(t['est_sec']) // 60)}m, workload {t['workload_id']}, by {who}){note}")
            lines.append(f"  - Approve: qctl approve {t['id']} | Workload: qctl approve --workload {t['workload_id']}")
    lines += ["", "## 3. Approved Runway (queued — Priority + Aging Sorted)", ""]
    if not queued:
        lines.append("- (empty)")
    else:
        for idx, t in enumerate(queued, 1):
            inline = task_interlock_blocker(ctx, t, pool_by_id, done_map, limits, mem_mb, disk_mb)
            if t.get("singleton_only"):
                inline += " [singleton-retry]"
            lines.append(
                f"{idx}. P{t['priority']} [{_task_lane(t)}] {t['id']} "
                f"({t['profile']} | base={t.get('base_ref')} -> wip/qctl-{t['id']}-{t.get('slug', 'task')} | "
                f"{_merge_mode_label(t, limits)}) — ETA {t.get('corrected_eta_start', '?')} -> "
                f"{t.get('corrected_eta_finish', '?')}{inline}"
            )
    if blocked:
        lines += ["", "## 3b. Blocked Dependencies (blocked_dependency)", ""]
        for t in blocked:
            lines.append(f"- P{t['priority']} lane={_task_lane(t)} {t['id']} — {t.get('last_note', 'dependency cancelled/failed')}")
    lines += ["", "## 4. Ready for Review (Latest Bundles)", ""]
    bundles = [r for r in history if r.get("event") == "WAVE_COMPLETED" and r.get("bundle_path")]
    if not bundles:
        lines.append("- (no completed waves yet)")
    else:
        for b in reversed(bundles[-5:]):
            tag_list = ", ".join(b.get("passed_tasks") or b.get("tasks") or [])
            verdict = "OK" if b.get("exit_code") == 0 else f"EXIT-{b.get('exit_code')}"
            lines.append(f"- {verdict} {b['ts']} ({tag_list}):")
            lines.append(f"  Bundle: {b.get('bundle_path')}")
            if b.get("merge_plan"):
                lines.append(f"  Merge plan: {b.get('merge_plan')}")
    rejected = [r for r in history if r.get("event") == "REJECTED"]
    if rejected:
        lines += ["", "## 5. Recent Ingress Rejections (REJECTED)", ""]
        for rej in reversed(rejected[-5:]):
            who = rej.get("workload_id") or rej.get("file") or "?"
            lines.append(f"- {rej.get('ts', '?')} `{who}`: {rej.get('reason', 'rejected')}")
    if dirty_lines:
        lines += ["", "## Dirty repos", ""]
        lines.extend(dirty_lines)
    lines.append("")
    text = "\n".join(lines)
    if not text.endswith("\n"):
        text += "\n"
    try:
        if ctx.status_path.is_symlink() or ctx.status_path.exists():
            ctx.status_path.unlink()
    except OSError:
        pass
    try:
        from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot
        maybe_publish_status_snapshot(ctx, pool, history, limits)
    except Exception:
        pass
    return text

__all__ = ['_call_stdout_tty', 'task_interlock_blocker', '_hard_interlock_label', '_stall_remediation', 'send_telegram', '_send_bench_alert', '_fixed_exp_token', '_clear_stall_artifacts', '_clear_stale_pause_artifacts', '_check_stale_pause_alert', 'check_and_emit_stall_alert', '_report_tail', '_stdout_tty', '_emit_live', '_live_snapshot', 'cmd_live', 'render_status_md']
