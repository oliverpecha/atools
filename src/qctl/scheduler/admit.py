"""qctl.scheduler.admit."""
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


def reject_inbox_file(ctx: QueueContext, fpath: pathlib.Path, reason: str, wid: str = "", cb: Optional[str] = None) -> None:
    dst = ctx.rejected_dir / f"{utc_stamp()}_{fpath.name}"
    try:
        os.replace(fpath, dst)
    except OSError:
        shutil.move(str(fpath), str(dst))
    ctx.emit_event("REJECTED", {"file": fpath.name, "workload_id": wid, "reason": reason}, callback_path=cb)


def propagate_blocked_deps(ctx: QueueContext, pool: List[Dict[str, Any]], failed_or_cancelled: set, label: str) -> None:
    if not failed_or_cancelled:
        return
    blocked_set = set(failed_or_cancelled)
    changed = True
    while changed:
        changed = False
        for t in pool:
            if t["state"] not in ("running", "blocked_dependency") and any(d in blocked_set for d in (t.get("depends_on") or [])):
                hit = sorted(set(t.get("depends_on") or []) & blocked_set)
                t["state"] = "blocked_dependency"
                t["last_note"] = f"dependency {label}: {hit}"
                ctx.remove_marker(t["id"])
                blocked_set.add(t["id"])
                changed = True
                ctx.emit_event(
                    "BLOCKED_DEPENDENCY",
                    {"task_id": t["id"], "workload_id": t["workload_id"], "reason": t["last_note"]},
                    callback_path=t.get("callback_path"),
                )


def process_cancel_payload(
    ctx: QueueContext,
    data: Dict[str, Any],
    pool: List[Dict[str, Any]],
    owner_override: bool = False,
) -> Tuple[List[Dict[str, Any]], int]:
    sub = data.get("submitted_by") or {}
    req_session = str(sub.get("session") or "")
    cancel_token = str(data.get("cancel_token") or "")
    wid = data.get("workload_id")
    prios = set(data.get("priorities") or [])
    tids = set(data.get("task_ids") or [])
    reason = str(data.get("reason") or "cancelled")[:200]
    cancelled_ids: set = set()
    kept: List[Dict[str, Any]] = []
    for t in pool:
        match_wid = (not wid) or (t.get("workload_id") == wid)
        match_prio = (not prios) or (int(t.get("priority", -1)) in prios)
        match_tid = (not tids) or (t["id"] in tids)
        if not (wid or prios or tids) or not (match_wid and match_prio and match_tid):
            kept.append(t)
            continue
        if not owner_override:
            task_sess = str((t.get("submitted_by") or {}).get("session") or "")
            if not req_session or req_session != task_sess:
                ctx.emit_event("CANCEL_FORBIDDEN", {"task_id": t["id"], "workload_id": t["workload_id"], "reason": "session mismatch"}, callback_path=t.get("callback_path"))
                kept.append(t)
                continue
            expected_tok_hash = t.get("cancel_token_sha256") or ""
            if expected_tok_hash and (not cancel_token or sha256_bytes(cancel_token.encode("utf-8")) != expected_tok_hash):
                ctx.emit_event("CANCEL_FORBIDDEN", {"task_id": t["id"], "workload_id": t["workload_id"], "reason": "cancel_token mismatch"}, callback_path=t.get("callback_path"))
                kept.append(t)
                continue
        if t["state"] == "running":
            ctx.emit_event("CANCEL_REJECTED_IN_FLIGHT", {"task_id": t["id"], "workload_id": t["workload_id"], "wave_id": t.get("wave_id")}, callback_path=t.get("callback_path"))
            kept.append(t)
            continue
        ctx.remove_marker(t["id"])
        cancelled_ids.add(t["id"])
        ctx.emit_event("CANCELLED", {"task_id": t["id"], "workload_id": t["workload_id"], "state": "cancelled", "reason": reason}, callback_path=t.get("callback_path"))
    propagate_blocked_deps(ctx, kept, cancelled_ids, "cancelled")
    return kept, len(cancelled_ids)


def _queue_backlog_sec(pool: List[Dict[str, Any]], history: List[Dict[str, Any]], now_ts: float) -> int:
    running_rem = 0
    for task in pool:
        if task.get("state") != "running":
            continue
        started = parse_iso(task.get("started_at") or utc_iso())
        gate = observed_gate_overhead_sec(history, str(task.get("profile") or ""))
        rem = int(max(0, started + int(task.get("est_sec", 0)) + gate - now_ts))
        if rem > running_rem:
            running_rem = rem
    queued_sum = 0
    for task in pool:
        if task.get("state") != "queued":
            continue
        gate = observed_gate_overhead_sec(history, str(task.get("profile") or ""))
        queued_sum += int(task.get("est_sec", 0)) + gate
    return running_rem + queued_sum


def _auto_approved_today(history: List[Dict[str, Any]]) -> int:
    day = utc_now().strftime("%Y-%m-%d")
    return sum(
        1
        for rec in history
        if rec.get("event") == "AUTO_APPROVED" and str(rec.get("ts") or "").startswith(day)
    )


def _lint_check_script(check_path: pathlib.Path, check_bytes: bytes) -> Optional[str]:
    head = b"\n".join(check_bytes.splitlines()[:12])
    if b"# abash-class:" not in head:
        return None
    from qctl.foreman_lint import lint as foreman_lint_lint

    bad = foreman_lint_lint(str(check_path))
    if not bad:
        return None
    return "; ".join(f"line {num}: {msg}" for num, msg in bad[:4])


def _auto_approve_hold_reason(
    t: Dict[str, Any],
    limits: Dict[str, Any],
    aa: Dict[str, Any],
    auto_on: bool,
    sensitive_paths: List[str],
    daily_auto_count: int,
    existing_backlog_sec: int,
) -> str:
    env = t.get("env_overrides") or {}
    try:
        maxrerun = int(env.get("MAXRERUN", 2))
    except (TypeError, ValueError):
        maxrerun = 2
    try:
        rwait = int(env.get("RUNNER_WAIT", 3600))
    except (TypeError, ValueError):
        rwait = 3600
    is_valid_train = bool(re.fullmatch(r"wip/train-[a-z0-9-]+", str(t.get("base_ref") or ""))) and staging_auto_merge_applies(t, limits)
    if not auto_on:
        return "AUTO_APPROVE_DISABLED"
    if t.get("lane") == "strict":
        return "STRICT_LANE"
    if scope_touches_sensitive(t["allowed_paths"], sensitive_paths):
        return "SENSITIVE_SCOPE"
    if maxrerun > int(aa.get("max_reruns", 2)):
        return "RERUN_POLICY"
    if (not is_valid_train) and rwait > int(aa.get("max_runner_wait_sec", 3600)):
        return "WAIT_POLICY"
    if (not is_valid_train) and int(t["est_sec"]) > int(aa.get("max_est_sec", 2700)):
        return "EST_SEC_POLICY"
    if (not is_valid_train) and daily_auto_count >= int(aa.get("daily_budget_tasks", 12)):
        return "DAILY_BUDGET"
    max_backlog = int(aa.get("max_backlog_sec", 1800))
    if (not is_valid_train) and not (existing_backlog_sec == 0 or existing_backlog_sec <= max_backlog):
        return "BACKLOG_CAP"
    return ""


def _try_auto_approve_pool(
    ctx: QueueContext,
    pool: List[Dict[str, Any]],
    history: List[Dict[str, Any]],
    limits: Dict[str, Any],
    task_ids: Optional[set] = None,
    first_pass: bool = False,
) -> None:
    aa = limits.get("auto_approve") if isinstance(limits.get("auto_approve"), dict) else {}
    auto_on = bool(aa.get("enabled") is True)
    sensitive_paths = merged_owner_paths(limits)
    existing_backlog_sec = _queue_backlog_sec(pool, history, time.time()) if auto_on else 0
    daily_auto_count = _auto_approved_today(history) if auto_on else 0
    for t in pool:
        if t.get("state") != "awaiting_ok":
            continue
        if task_ids is not None and t.get("id") not in task_ids:
            continue
        hold = _auto_approve_hold_reason(t, limits, aa, auto_on, sensitive_paths, daily_auto_count, existing_backlog_sec)
        if hold:
            note = f"awaiting_ok:{hold}"
            if t.get("last_note") != note:
                t["last_note"] = note
                payload = {"task_id": t["id"], "workload_id": t.get("workload_id"), "hold_reason": hold, "state": "awaiting_ok"}
                ctx.emit_event("AWAITING_OK", payload, callback_path=t.get("callback_path"))
            elif first_pass:
                t["last_note"] = note
            continue
        try:
            marker = ctx.sign_approval(t["id"], t["task_sha256"])
        except RuntimeError:
            continue
        atomic_write(ctx.owner_ok_dir / f"{t['id']}.sha256", marker, 0o600)
        t["state"] = "queued"
        t["last_note"] = ""
        ctx.emit_event(
            "AUTO_APPROVED",
            {
                "task_id": t["id"],
                "workload_id": t.get("workload_id"),
                "priority": t["priority"],
                "lane": t.get("lane", "standard"),
                "task_sha256": t["task_sha256"],
                "state": "queued",
            },
            callback_path=t.get("callback_path"),
        )
        daily_auto_count += 1
        existing_backlog_sec += int(t["est_sec"]) + observed_gate_overhead_sec(history, t["profile"])


def validate_and_admit_workload(
    ctx: QueueContext,
    fpath: pathlib.Path,
    data: Dict[str, Any],
    pool: List[Dict[str, Any]],
    history: List[Dict[str, Any]],
    limits: Dict[str, Any],
    dry_run: bool = False,
    staged_out: Optional[List[Dict[str, Any]]] = None,
    allow_external_source_dir: bool = False,
) -> Tuple[bool, str]:
    if data.get("schema_version") != 3:
        return False, f"invalid schema_version {data.get('schema_version')!r} (expected 3)"
    if data.get("action") != "submit":
        return False, f"invalid action {data.get('action')!r} (expected 'submit')"
    wid = data.get("workload_id")
    if not isinstance(wid, str) or not WID_RE.match(wid):
        return False, f"invalid workload_id {wid!r} (expected 3..128 [A-Za-z0-9_.-])"
    seen_wids = {t["workload_id"] for t in pool} | {r.get("workload_id") for r in history if r.get("event") == "ADMITTED"}
    if wid in seen_wids:
        return False, f"duplicate workload_id: {wid}"
    if data.get("stage_merge") is True:
        return False, "stage_merge=true is forbidden in qctl v3"
    raw_allowed = limits.get("allowed_repos") or (["/root/atools"] if dry_run else [])
    allowed_repos = [os.path.normpath(str(r)) for r in raw_allowed]
    repo_raw = data.get("repo")
    if (repo_raw is None or (isinstance(repo_raw, str) and not repo_raw.strip())) and len(allowed_repos) == 1:
        repo_raw = allowed_repos[0]
    if not isinstance(repo_raw, str) or not repo_raw.strip() or has_ctrl(repo_raw):
        return False, "invalid repo"
    repo_norm = os.path.normpath(repo_raw)
    repo_path = pathlib.Path(repo_raw)
    try:
        repo_ok = (not repo_path.is_symlink()) and repo_path.is_dir()
    except OSError:
        repo_ok = False
    if not repo_ok and dry_run and repo_norm == "/root/atools" and pathlib.Path("/home/bot/atools/.git").exists():
        repo_path = pathlib.Path("/home/bot/atools")
        repo_ok = True
    if not repo_ok:
        return False, f"repo not found or symlink: {repo_raw}"
    repo = str(repo_path.resolve()) if repo_norm != "/root/atools" or str(repo_path) == "/root/atools" else "/root/atools"
    git_repo = str(repo_path.resolve())
    if repo not in allowed_repos and git_repo not in allowed_repos:
        return False, f"repo not in allowed_repos: {repo}"
    profile = data.get("profile")
    if not isinstance(profile, str) or profile not in set(limits.get("allowed_profiles", [])):
        return False, f"profile not in allowed_profiles: {profile}"
    prof_file = (ctx.kit_dir / "profiles" / f"{profile}.sh").resolve()
    if not prof_file.is_file() or prof_file.parent != (ctx.kit_dir / "profiles").resolve():
        return False, f"profile script invalid: {profile}"
    base_ref = data.get("base_ref")
    if not isinstance(base_ref, str) or not base_ref or has_ctrl(base_ref) or base_ref.startswith("-"):
        return False, "invalid base_ref"
    if ctx.git_ro(git_repo, ["check-ref-format", "--allow-onelevel", base_ref]).returncode != 0:
        return False, f"invalid git ref format: {base_ref}"
    if "auto_merge_staging" in data:
        auto_merge_staging = data.get("auto_merge_staging")
        if not isinstance(auto_merge_staging, bool):
            return False, "auto_merge_staging must be a bool"
        if auto_merge_staging is True and not base_ref.startswith("wip/"):
            return False, "auto_merge_staging requires a wip/* base_ref"
    else:
        auto_merge_staging = False
    if "bootstrap_from" in data and data.get("bootstrap_from") is not None:
        if data.get("bootstrap_from") != "main":
            return False, "bootstrap_from must be main"
    if dry_run:
        probe_refs = [f"{base_ref}^{{commit}}", f"origin/{base_ref}^{{commit}}"]
        if re.fullmatch(r"wip/train-[a-z0-9-]+", base_ref):
            probe_refs.extend(["main^{commit}", "origin/main^{commit}", "HEAD^{commit}"])
        elif base_ref.startswith("wip/"):
            if all(ctx.git_ro(git_repo, ["rev-parse", "--verify", "--quiet", r]).returncode != 0 for r in probe_refs):
                return False, f"missing base_ref {base_ref}: auto-bootstrap restricted to wip/train-[a-z0-9-]+"
        resolved_base_sha = ""
        for pr in probe_refs:
            rr = ctx.git_ro(git_repo, ["rev-parse", "--verify", "--quiet", pr])
            if rr.returncode == 0 and rr.stdout.strip():
                resolved_base_sha = rr.stdout.strip()
                break
        if not resolved_base_sha:
            return False, f"base_ref does not resolve to commit: {base_ref}"
    else:
        from qctl.trains import ensure_wip_base_ref
        boot_ok, boot_msg = ensure_wip_base_ref(ctx, git_repo, base_ref, source_ref="main")
        if not boot_ok:
            return False, boot_msg
        rev_res = ctx.git_ro(git_repo, ["rev-parse", "--verify", f"{base_ref}^{{commit}}"])
        if rev_res.returncode != 0:
            return False, f"base_ref does not resolve to commit: {base_ref}"
        resolved_base_sha = rev_res.stdout.strip()
    src_raw = data.get("source_dir")
    if not isinstance(src_raw, str) or has_ctrl(src_raw):
        return False, "invalid source_dir"
    src_p = pathlib.Path(src_raw)
    if src_p.is_symlink() or not src_p.is_dir():
        return False, f"source_dir missing or symlink: {src_raw}"
    source_dir = src_p.resolve()
    if not (dry_run and allow_external_source_dir) and not str(source_dir).startswith(str(ctx.campaigns_dir) + "/"):
        return False, f"source_dir outside campaigns/: {source_dir}"
    cb_raw = data.get("callback_path")
    callback_path: Optional[str] = None
    if cb_raw is not None:
        if not isinstance(cb_raw, str) or has_ctrl(cb_raw):
            return False, "invalid callback_path"
        cbp = pathlib.Path(cb_raw)
        if cbp.exists() and cbp.is_symlink():
            return False, "callback_path cannot be symlink"
        cb_parent = cbp.parent.resolve() if cbp.parent.exists() else pathlib.Path(os.path.normpath(str(cbp.parent)))
        if not (str(cb_parent).startswith(str(ctx.abash_root) + "/") or str(cb_parent) == str(ctx.abash_root)):
            return False, f"callback_path outside {ctx.abash_root}: {cb_raw}"
        callback_path = str(cb_parent / cbp.name)
    env_raw = data.get("env_overrides") or {}
    if not isinstance(env_raw, dict):
        return False, "env_overrides must be object"
    allowed_models = limits.get("allowed_runner_models")
    if allowed_models is None:
        allowed_models = DEFAULT_ALLOWED_RUNNER_MODELS
    clean_env: Dict[str, str] = {}
    for k, v in env_raw.items():
        if k not in ("RUNNER_WAIT", "MAXRERUN", "RUNNER_MODEL", "RUNNER_THINKING"):
            return False, f"unsupported env_overrides key: {k}"
        if k in ("RUNNER_WAIT", "MAXRERUN"):
            try:
                iv = int(str(v))
            except ValueError:
                return False, f"non-integer env_overrides[{k}]"
            if k == "RUNNER_WAIT" and not (60 <= iv <= 14400):
                return False, "RUNNER_WAIT out of bounds (60..14400)"
            if k == "MAXRERUN" and not (0 <= iv <= 3):
                return False, "MAXRERUN out of bounds (0..3)"
            clean_env[k] = str(iv)
            continue
        if k == "RUNNER_MODEL":
            if not isinstance(v, str) or not v or v != v.strip() or "\n" in v or "\r" in v or has_ctrl(v) or v not in allowed_models:
                return False, f"RUNNER_MODEL {v!r} not in allowed_runner_models"
            clean_env[k] = v
            continue
        if not isinstance(v, str) or v not in ALLOWED_RUNNER_THINKING:
            return False, f"invalid RUNNER_THINKING: {v!r}"
        clean_env[k] = v
    sub_by = data.get("submitted_by") or {}
    if not isinstance(sub_by, dict) or not sub_by.get("session") or has_ctrl(str(sub_by.get("session"))):
        return False, "submitted_by.session required"
    clean_sub = {
        "provider": str(sub_by.get("provider") or "unknown")[:32],
        "session": str(sub_by["session"])[:64],
        "symbol": str(sub_by.get("symbol") or "tbd")[:32],
    }
    if any(has_ctrl(v) for v in clean_sub.values()):
        return False, "control char in submitted_by"
    cancel_tok_sha = str(data.get("cancel_token_sha256") or "")
    if cancel_tok_sha and not re.match(r"^[0-9a-f]{64}$", cancel_tok_sha):
        return False, "cancel_token_sha256 must be 64-hex sha256"
    tasks_in = data.get("tasks")
    if not isinstance(tasks_in, list) or not (1 <= len(tasks_in) <= 512):
        return False, "tasks must be non-empty list (<=512)"
    prules = profile_rules(profile)
    existing_ids = {t["id"] for t in pool}
    done_ids = set(find_done_history(history).keys())
    git_subjects = ctx.git_ro(git_repo, ["log", "--all", "--format=%s"]).stdout
    batch_ids: set = set()
    staged_tasks: List[Dict[str, Any]] = []
    for raw_t in tasks_in:
        if not isinstance(raw_t, dict):
            return False, "task entry must be object"
        tid, slug = raw_t.get("id"), raw_t.get("slug")
        if not isinstance(tid, str) or not TAG_RE.match(tid):
            return False, f"invalid task id: {tid}"
        if not isinstance(slug, str) or not SLUG_RE.match(slug) or len(slug) > 64:
            return False, f"invalid slug for {tid}: {slug}"
        if tid in existing_ids or tid in batch_ids:
            return False, f"duplicate active task id: {tid}"
        if f"({tid})" in git_subjects:
            return False, f"tag already in git history: {tid}"
        leftover_branch = (
            ctx.git_ro(git_repo, ["branch", "--list", f"wip/qctl-{tid}-*"]).stdout.strip()
        )
        leftover_worktree = (
            pathlib.Path(f"{repo}-wt-qctl-{tid}").exists()
        )
        if leftover_branch or leftover_worktree:
            return False, f"leftover branch or worktree for {tid}"
        prio = raw_t.get("priority", 2)
        slots = raw_t.get("slots", 1)
        est_sec = raw_t.get("est_sec", 1200)
        if not isinstance(prio, int) or isinstance(prio, bool) or not (0 <= prio <= 3):
            return False, f"invalid priority for {tid}"
        if not isinstance(slots, int) or isinstance(slots, bool) or slots != 1:
            return False, f"slots must be 1 in qctl v3.0 for {tid}"
        if not isinstance(est_sec, int) or isinstance(est_sec, bool) or not (10 <= est_sec <= 86400):
            return False, f"invalid est_sec for {tid}"
        mode = raw_t.get("mode", "default")
        if mode not in ("default", "refactor"):
            return False, f"invalid mode for {tid}: {mode}"
        allowed_paths = raw_t.get("allowed_paths")
        verify_cmd = raw_t.get("verify")
        if isinstance(allowed_paths, list):
            if not allowed_paths or any(not isinstance(x, str) or not x.strip() or " " in x.strip() or has_ctrl(x) for x in allowed_paths):
                return False, f"invalid allowed_paths for {tid} (expected non-empty space-separated str or list[str] of paths)"
            allowed_paths = " ".join(x.strip() for x in allowed_paths)
        elif not isinstance(allowed_paths, str) or not allowed_paths.strip() or has_ctrl(allowed_paths):
            return False, f"invalid allowed_paths for {tid} (expected non-empty str or list[str], got {type(allowed_paths).__name__})"
        scope_entries: List[str] = []
        for sf in allowed_paths.split():
            if prules["allow_dir_scope"] and not sf.endswith("/") and (pathlib.Path(git_repo) / sf).is_dir():
                sf = sf + "/"
            if not validate_scope_entry(sf, prules["allow_dir_scope"]):
                return False, f"invalid scope entry '{sf}' for {tid}"
            if not sf.endswith("/") and (pathlib.Path(git_repo) / sf).is_dir():
                return False, f"directory scope '{sf}' missing trailing slash for {tid}"
            scope_entries.append(sf)
        if not isinstance(verify_cmd, str) or not verify_cmd.strip() or has_ctrl(verify_cmd) or len(verify_cmd) > 1024:
            return False, f"invalid verify command for {tid}"
        prompt_rel = raw_t.get("prompt")
        if not isinstance(prompt_rel, str) or not prompt_rel or has_ctrl(prompt_rel) or prompt_rel.startswith("/"):
            return False, f"invalid prompt path for {tid}"
        prompt_p = source_dir / prompt_rel
        if prompt_p.is_symlink() or not prompt_p.resolve().is_file():
            return False, f"prompt file missing or symlink for {tid}"
        if not str(prompt_p.resolve()).startswith(str(source_dir) + "/"):
            return False, f"prompt path escapes source_dir for {tid}"
        prompt_bytes = prompt_p.resolve().read_bytes()
        if b"{{TAG}}" not in prompt_bytes:
            return False, f"prompt missing {{{{TAG}}}} placeholder for {tid}"
        check_rel = raw_t.get("check") or ""
        check_bytes: Optional[bytes] = None
        if check_rel:
            if not isinstance(check_rel, str) or has_ctrl(check_rel) or check_rel.startswith("/"):
                return False, f"invalid check path for {tid}"
            check_p = source_dir / check_rel
            if check_p.is_symlink() or not check_p.resolve().is_file():
                return False, f"check file missing or symlink for {tid}"
            if not str(check_p.resolve()).startswith(str(source_dir) + "/"):
                return False, f"check path escapes source_dir for {tid}"
            check_bytes = check_p.resolve().read_bytes()
        elif prules["require_item_check"]:
            default_chk = source_dir / "checks" / f"{tid}.sh"
            if default_chk.is_symlink() or not default_chk.resolve().is_file():
                return False, f"profile {profile} requires check script for {tid}"
            check_rel = f"checks/{tid}.sh"
            check_p = default_chk
            check_bytes = default_chk.resolve().read_bytes()
        if check_bytes is not None:
            lint_err = _lint_check_script(check_p.resolve(), check_bytes)
            if lint_err:
                return False, f"foreman_lint failed for {tid}: {lint_err}"
        deps = raw_t.get("depends_on") or []
        if not isinstance(deps, list) or any(not isinstance(d, str) or not TAG_RE.match(d) for d in deps):
            return False, f"invalid depends_on for {tid}"
        if len(set(deps)) != len(deps) or tid in deps:
            return False, f"duplicate or self dependency in {tid}"
        pin_base = bool(raw_t.get("pin_base_sha", data.get("pin_base_sha", False)))
        norm_paths = " ".join(scope_entries)
        clamped_from: Optional[int] = None
        if prio == 0:
            clamped_from = 0
            prio = 1
        try:
            requested_lane, lane, lane_downgrade_reason = resolve_admission_lane(
                raw_t.get("lane", "standard"),
                norm_paths,
                mode,
                est_sec,
                merged_owner_paths(limits),
            )
        except ValueError:
            return False, f"invalid lane for {tid}"
        t_obj: Dict[str, Any] = {
            "id": tid,
            "slug": slug,
            "workload_id": wid,
            "submitted_by": clean_sub,
            "cancel_token_sha256": cancel_tok_sha,
            "source_dir": str(source_dir),
            "repo": repo,
            "base_ref": base_ref,
            "pin_base_sha": pin_base,
            "pinned_base_sha": resolved_base_sha if pin_base else None,
            "profile": profile,
            "priority": prio,
            "requested_lane": requested_lane,
            "lane": lane,
            "slots": 1,
            "est_sec": est_sec,
            "mode": mode,
            "allowed_paths": norm_paths,
            "prompt": prompt_rel,
            "check": check_rel,
            "verify": verify_cmd,
            "depends_on": deps,
            "env_overrides": clean_env,
            "callback_path": callback_path,
            "auto_merge_staging": auto_merge_staging is True,
            "admitted_at": utc_iso(),
            "state": "awaiting_ok",
            "preflight_retries": 0,
            "infra_retries": 0,
            "singleton_only": False,
            "last_note": "",
        }
        if clamped_from is not None:
            t_obj["priority_clamped_from"] = clamped_from
        if lane_downgrade_reason:
            t_obj["lane_downgrade_reason"] = lane_downgrade_reason
        t_obj["task_sha256"] = compute_task_sha256(t_obj, prompt_bytes, check_bytes)
        batch_ids.add(tid)
        staged_tasks.append(t_obj)
    known_universe = existing_ids | done_ids | batch_ids
    adj: Dict[str, List[str]] = {t["id"]: list(t["depends_on"]) for t in pool}
    for t in staged_tasks:
        for d in t["depends_on"]:
            if d not in known_universe:
                return False, f"unknown dependency {d} in {t['id']}"
        adj[t["id"]] = list(t["depends_on"])
    indeg = {node: 0 for node in adj}
    children: Dict[str, List[str]] = {node: [] for node in adj}
    for node, deps in adj.items():
        for dep in deps:
            if dep in indeg:
                indeg[node] += 1
                children[dep].append(node)
    ready = [node for node, deg in indeg.items() if deg == 0]
    seen = 0
    while ready:
        node = ready.pop()
        seen += 1
        for child in children[node]:
            indeg[child] -= 1
            if indeg[child] == 0:
                ready.append(child)
    if seen != len(adj):
        leftover = next(node for node, deg in indeg.items() if deg > 0)
        return False, f"dependency cycle detected involving {leftover}"
    if staged_out is not None:
        staged_out.extend(staged_tasks)
    if dry_run:
        return True, f"validated {len(staged_tasks)} task(s) from {wid}"
    for t in staged_tasks:
        pool.append(t)
        admitted_payload: Dict[str, Any] = {
            "task_id": t["id"],
            "workload_id": wid,
            "priority": t["priority"],
            "task_sha256": t["task_sha256"],
            "state": "awaiting_ok",
            "lane": t.get("lane", "standard"),
            "requested_lane": t.get("requested_lane", "standard"),
        }
        if "priority_clamped_from" in t:
            admitted_payload["priority_clamped_from"] = t["priority_clamped_from"]
        if t.get("lane_downgrade_reason"):
            admitted_payload["lane_downgrade_reason"] = t["lane_downgrade_reason"]
        ctx.emit_event("ADMITTED", admitted_payload, callback_path=callback_path)
    _try_auto_approve_pool(ctx, pool, history, limits, task_ids={t["id"] for t in staged_tasks}, first_pass=True)
    fpath.unlink()
    return True, f"admitted {len(staged_tasks)} task(s) from {wid}"


def ingest_inbox_locked(ctx: QueueContext, pool: List[Dict[str, Any]], history: List[Dict[str, Any]], limits: Dict[str, Any]) -> List[str]:
    msgs: List[str] = []
    if limits.get("allow_bot_bundles") is True:
        if limits.get("worker_user") != "qrunner":
            ctx.emit_event(
                "INTERLOCK_FAIL",
                {"reason": "allow_bot_bundles requires worker_user=qrunner"},
            )
        else:
            from qctl.scheduler.bundle import reject_bundle, stage_bundles

            staged_msgs, bundle_failures = stage_bundles(ctx)
            msgs.extend(staged_msgs)
            for b_path, b_reason, b_wid, b_cb in bundle_failures:
                reject_bundle(ctx, b_path, b_reason, b_wid, b_cb)
                msgs.append(f"REJECT {b_path.name}: {b_reason}")
    entries = sorted(p for p in ctx.inbox_dir.iterdir() if p.is_file() and not p.name.startswith(".") and not p.is_symlink())
    cancels = [p for p in entries if p.name.endswith(".cancel.json")]
    workloads = [p for p in entries if p.name.endswith(".workload.json") or p.name.endswith("_workload.json")]
    others = [p for p in entries if p not in cancels and p not in workloads]
    for op in others:
        reject_inbox_file(ctx, op, "unrecognized inbox filename extension")
        msgs.append(f"REJECT {op.name}: unrecognized filename")
    for cp in cancels:
        try:
            data = json.loads(cp.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("action") != "cancel":
                raise ValueError("action must be cancel")
        except Exception as exc:
            reject_inbox_file(ctx, cp, f"malformed cancel.json: {exc}")
            msgs.append(f"REJECT {cp.name}: {exc}")
            continue
        pool[:], n_can = process_cancel_payload(ctx, data, pool, owner_override=False)
        cp.unlink()
        msgs.append(f"CANCEL {cp.name}: evicted {n_can} task(s)")
    for wp in workloads:
        try:
            data = json.loads(wp.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON root must be object")
        except Exception as exc:
            reject_inbox_file(ctx, wp, f"malformed workload.json: {exc}")
            msgs.append(f"REJECT {wp.name}: {exc}")
            continue
        ok, info = validate_and_admit_workload(ctx, wp, data, pool, history, limits)
        if not ok:
            cb_raw = data.get("callback_path") if isinstance(data.get("callback_path"), str) else None
            reject_inbox_file(ctx, wp, info, wid=str(data.get("workload_id") or ""), cb=cb_raw)
            msgs.append(f"REJECT {wp.name}: {info}")
        else:
            msgs.append(f"ADMIT {wp.name}: {info}")
    from qctl.scheduler.reconcile import unblock_recovered_deps
    unblock_recovered_deps(ctx, pool, history)
    _try_auto_approve_pool(ctx, pool, history, limits)
    return msgs

__all__ = ['reject_inbox_file', 'propagate_blocked_deps', 'process_cancel_payload', '_queue_backlog_sec', '_auto_approved_today', '_lint_check_script', '_try_auto_approve_pool', 'validate_and_admit_workload', 'ingest_inbox_locked']
