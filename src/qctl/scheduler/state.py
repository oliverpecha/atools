"""qctl.scheduler.state."""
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


def verify_kit_integrity(ctx: QueueContext, limits: Dict[str, Any]) -> Tuple[bool, str]:
    sums_file = ctx.kit_dir / "SHA256SUMS"
    if not sums_file.is_file() or sums_file.is_symlink() or sums_file.stat().st_size == 0:
        return False, "launchkit/SHA256SUMS missing or empty"
    expected_pin = limits.get("pinned_kit_sha256sums") or ""
    actual_pin = sha256_file(sums_file)
    if expected_pin and not expected_pin.startswith("__PINNED") and actual_pin != expected_pin:
        return False, f"SHA256SUMS manifest mismatch ({actual_pin[:12]} != {expected_pin[:12]})"
    res = subprocess.run(["sha256sum", "-c", "--quiet", "SHA256SUMS"], cwd=str(ctx.kit_dir), capture_output=True, text=True)
    if res.returncode != 0:
        return False, f"sha256sum -c failed: {(res.stderr or res.stdout).strip()[:120]}"
    return True, "OK"


def host_telemetry_mb(var_tmp_path: str = "/var/tmp") -> Tuple[int, int]:
    mem_mb = 0
    try:
        for ln in pathlib.Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if ln.startswith("MemAvailable:"):
                mem_mb = int(ln.split()[1]) // 1024
                break
    except Exception:
        mem_mb = 0
    try:
        st = os.statvfs(var_tmp_path)
        disk_mb = (st.f_bavail * st.f_frsize) // (1024 * 1024)
    except Exception:
        disk_mb = 0
    return mem_mb, disk_mb


def _lock_file_free(path: pathlib.Path) -> bool:
    """True when the lock is absent or not held. Never creates the file or its parent."""
    if not path.exists():
        return True
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return True
    except PermissionError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
            return True
        except BlockingIOError:
            return False
    finally:
        os.close(fd)


def is_campaign_lock_free(
    ctx: QueueContext,
    repo: Optional[str] = None,
    base_ref: Optional[str] = None,
) -> bool:
    """True when the requested campaign lock is not held.

    No repo/base_ref: backward-compatible scan. Free only when the legacy
    CAMPAIGN_LOCK and every qctl_camp_*.lock beside it are free.
    """
    if repo is not None and base_ref is not None:
        return _lock_file_free(ctx.wave_lock_path_for(repo, base_ref))
    paths = [ctx.camp_lock_path]
    lock_dir = ctx.camp_lock_path.parent
    if lock_dir.is_dir():
        for candidate in sorted(lock_dir.glob("qctl_camp_*.lock")):
            if candidate not in paths:
                paths.append(candidate)
    return all(_lock_file_free(path) for path in paths)


def repo_is_clean(ctx: QueueContext, repo: str) -> Tuple[bool, str]:
    if not pathlib.Path(repo).is_dir():
        return False, "MISSING_REPO"
    r = ctx.git_ro(repo, ["status", "--porcelain=v1", "--untracked-files=normal"])
    if r.returncode != 0:
        return False, "GIT_ERR"
    return (False, "DIRTY") if r.stdout.strip() else (True, "CLEAN")


def find_done_history(history: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    done_map: Dict[str, Dict[str, Any]] = {}
    for rec in history:
        ev = rec.get("event")
        tid = rec.get("task_id")
        if not tid:
            continue
        if ev == "FINISHED" and rec.get("state") == "done":
            done_map[tid] = rec
        elif ev == "AUTO_MERGED_STAGING" and tid in done_map and rec.get("commit_sha"):
            done_map[tid] = {**done_map[tid], "commit_sha": rec["commit_sha"]}
        elif ev in ("CANCELLED", "REJECTED", "FAILED"):
            done_map.pop(tid, None)
    return done_map


def dependency_status(
    ctx: QueueContext,
    task: Dict[str, Any],
    pool_by_id: Dict[str, Dict[str, Any]],
    done_map: Dict[str, Dict[str, Any]],
) -> Tuple[str, str]:
    deps = task.get("depends_on") or []
    if not deps:
        return "READY", ""
    base_res = ctx.git_ro(task["repo"], ["rev-parse", "--verify", f"{task['base_ref']}^{{commit}}"])
    base_sha = base_res.stdout.strip() if base_res.returncode == 0 else ""
    for dep_id in deps:
        if dep_id in pool_by_id:
            if pool_by_id[dep_id]["state"] == "blocked_dependency":
                return "BLOCKED", f"dep {dep_id} blocked"
            return "WAITING_RUN", f"waiting_task({dep_id})"
        if dep_id not in done_map:
            return "BLOCKED", f"dep {dep_id} not done"
        dep_sha = done_map[dep_id].get("commit_sha") or ""
        if dep_sha and dep_sha != "-" and base_sha:
            anc = ctx.git_ro(task["repo"], ["merge-base", "--is-ancestor", dep_sha, base_sha])
            if anc.returncode != 0:
                return "WAITING_MERGE", f"waiting_merge({dep_id})"
    return "READY", ""


def observed_gate_overhead_sec(history: List[Dict[str, Any]], profile: str) -> int:
    samples = [
        int(r["gate_sec"])
        for r in history
        if r.get("event") == "WAVE_COMPLETED" and r.get("profile") == profile and isinstance(r.get("gate_sec"), int)
    ]
    if samples:
        return max(30, sum(samples[-10:]) // len(samples[-10:]))
    return 180 if profile == "rust-w7" else 120


def sort_key_for_task(t: Dict[str, Any], now_ts: float, aging_sec: int) -> Tuple[int, float, str]:
    admitted_ts = parse_iso(t.get("admitted_at", ""))
    waited = max(0.0, now_ts - admitted_ts)
    boost = int(waited // aging_sec) if aging_sec > 0 else 0
    return (max(0, int(t["priority"]) - boost), admitted_ts, t["id"])


def recompute_etas(pool: List[Dict[str, Any]], history: List[Dict[str, Any]], limits: Dict[str, Any]) -> None:
    now_ts = time.time()
    max_slots = max(1, int(limits.get("max_slots", 1)))
    aging_sec = int(limits.get("aging_sec_per_tier", 14400))
    active_end = now_ts
    for t in pool:
        if t["state"] == "running":
            started = parse_iso(t.get("started_at") or utc_iso())
            est = int(t.get("est_sec", 1200)) + observed_gate_overhead_sec(history, t["profile"])
            rem = max(30.0, (started + est) - now_ts)
            t["corrected_eta_start"] = t.get("started_at") or utc_iso()
            t["corrected_eta_finish"] = utc_iso(dt.datetime.fromtimestamp(now_ts + rem, tz=dt.timezone.utc))
            active_end = max(active_end, now_ts + rem)
    slots_free = [active_end for _ in range(max_slots)]
    queued = [t for t in pool if t["state"] == "queued"]
    queued.sort(key=lambda x: sort_key_for_task(x, now_ts, aging_sec))
    for t in queued:
        slots_free.sort()
        start_ts = slots_free[0]
        fin_ts = start_ts + int(t.get("est_sec", 1200)) + observed_gate_overhead_sec(history, t["profile"])
        slots_free[0] = fin_ts
        t["corrected_eta_start"] = utc_iso(dt.datetime.fromtimestamp(start_ts, tz=dt.timezone.utc))
        t["corrected_eta_finish"] = utc_iso(dt.datetime.fromtimestamp(fin_ts, tz=dt.timezone.utc))


def repo_dirty_entries(ctx: QueueContext, repo: str) -> List[str]:
    """Porcelain v1 lines, with size and UTC mtime when the path exists on disk."""
    if not pathlib.Path(repo).is_dir():
        return []
    result = ctx.git_ro(repo, ["status", "--porcelain=v1", "--untracked-files=normal"])
    if result.returncode != 0:
        return []
    lines: List[str] = []
    for raw in result.stdout.splitlines():
        if not raw.strip():
            continue
        payload = raw[3:] if len(raw) >= 4 else raw
        if " -> " in payload:
            payload = payload.split(" -> ", 1)[1]
        payload = payload.strip()
        if len(payload) >= 2 and payload[0] == '"' and payload[-1] == '"':
            try:
                payload = json.loads(payload)
            except Exception:
                payload = payload[1:-1]
        suffix = ""
        full = pathlib.Path(repo) / payload
        try:
            if payload and full.exists():
                st = full.stat()
                mtime = dt.datetime.fromtimestamp(st.st_mtime, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                suffix = f" (size={st.st_size}B, mtime={mtime})"
        except OSError:
            suffix = ""
        lines.append(f"{raw}{suffix}")
    return lines


def _task_lane(task: Dict[str, Any]) -> str:
    lane = task.get("lane", "standard")
    return lane if isinstance(lane, str) else "standard"


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_PROTECTED_BASE_REFS = ("main", "master")


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def load_queue_state(ctx: QueueContext) -> Dict[str, Any]:
    path = ctx.state_dir / "state.json"
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _canonical_repo(repo: str) -> str:
    try:
        return str(pathlib.Path(repo).resolve())
    except OSError:
        return str(repo)


def ref_auto_merge_forbidden(base_ref: str) -> bool:
    """main, master, and release* never auto-merge, even if listed in auto_merge_refs."""
    ref = str(base_ref or "").strip()
    if ref in _PROTECTED_BASE_REFS:
        return True
    return ref.startswith("release")


def _auto_merge_patterns(limits: Dict[str, Any]) -> List[str]:
    raw = limits.get("auto_merge_refs") or []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    return [str(pat) for pat in raw if isinstance(pat, str) and pat]


def staging_auto_merge_applies(task: Dict[str, Any], limits: Dict[str, Any]) -> bool:
    """Workload flag or fnmatch(base_ref, auto_merge_refs). Protected refs never match."""
    base = str(task.get("base_ref") or "")
    if not base or ref_auto_merge_forbidden(base):
        return False
    if task.get("auto_merge_staging") is True:
        return True
    return any(fnmatch.fnmatchcase(base, pat) for pat in _auto_merge_patterns(limits))


def _merge_mode_label(task: Dict[str, Any], limits: Dict[str, Any]) -> str:
    if staging_auto_merge_applies(task, limits):
        return "auto-merge"
    return "manual-merge"


def _merge_tag(task: Dict[str, Any], limits: Dict[str, Any]) -> str:
    if staging_auto_merge_applies(task, limits):
        return f" | auto-merge->{task.get('base_ref')}"
    return " | manual-merge"


def _unlink_quiet(path: pathlib.Path) -> None:
    try:
        if path.is_symlink() or path.exists():
            path.unlink()
    except OSError:
        pass


def _read_json_dict(path: pathlib.Path) -> Dict[str, Any]:
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: pathlib.Path, obj: Dict[str, Any]) -> None:
    atomic_write(path, json.dumps(obj, sort_keys=True, indent=2) + "\n", 0o644)


def _last_nonempty_line(path: pathlib.Path) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    last = ""
    for raw in text.splitlines():
        cleaned = _strip_ansi(raw).strip()
        if cleaned:
            last = cleaned
    return last[:100]


def _wave_log_files(out_dir: pathlib.Path) -> List[pathlib.Path]:
    """run/*/WI-*.log next to the wave output, never above the wave root."""
    bases = [out_dir]
    parent = out_dir.parent
    if parent != out_dir:
        bases.append(parent)
    grand = parent.parent
    if grand != parent and len(grand.parts) >= 3:
        bases.append(grand)
    found: List[pathlib.Path] = []
    seen = set()
    for base in bases:
        run_root = base / "run"
        if not run_root.is_dir():
            continue
        try:
            matches = sorted(run_root.glob("*/WI-*.log"))
        except OSError:
            continue
        for path in matches:
            if not path.is_file():
                continue
            key = str(path)
            if key in seen:
                continue
            seen.add(key)
            found.append(path)
    return found


def read_wave_telemetry(out_dir: pathlib.Path) -> Dict[str, Any]:
    """phase.json badge plus REPORT.txt / run log age for one wave output directory."""
    if not isinstance(out_dir, pathlib.Path):
        out_dir = pathlib.Path(out_dir)
    if not out_dir.is_absolute():
        return {
            "phase": "?",
            "updated_epoch": None,
            "items": {},
            "last_line": "",
            "age_sec": 0,
        }
    phase = "?"
    updated_epoch: Any = None
    items: Dict[str, str] = {}
    phase_path = out_dir / "phase.json"
    if phase_path.is_file() and not phase_path.is_symlink():
        try:
            data = json.loads(phase_path.read_text(encoding="utf-8"))
        except Exception:
            data = None
        if isinstance(data, dict):
            raw_phase = data.get("phase")
            if isinstance(raw_phase, str) and raw_phase.strip():
                phase = raw_phase.strip()
            updated_epoch = data.get("updated_epoch")
            raw_items = data.get("items") or {}
            if isinstance(raw_items, dict):
                for tid, info in raw_items.items():
                    if isinstance(info, dict):
                        item_phase = info.get("phase")
                    else:
                        item_phase = info
                    text = str(item_phase).strip() if item_phase is not None else ""
                    items[str(tid)] = text or phase

    mtimes: List[float] = []
    last_line = ""
    report = out_dir / "REPORT.txt"
    if report.is_file() and not report.is_symlink():
        try:
            mtimes.append(report.stat().st_mtime)
        except OSError:
            pass
        last_line = _last_nonempty_line(report)
    log_files = _wave_log_files(out_dir)
    newest_log: Optional[pathlib.Path] = None
    newest_log_mtime = -1.0
    for path in log_files:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        mtimes.append(mtime)
        if mtime >= newest_log_mtime:
            newest_log_mtime = mtime
            newest_log = path
    if not last_line and newest_log is not None:
        last_line = _last_nonempty_line(newest_log)
    if mtimes:
        age_sec = max(0, int(time.time() - max(mtimes)))
    else:
        age_sec = 0
    return {
        "phase": phase,
        "updated_epoch": updated_epoch,
        "items": items,
        "last_line": last_line,
        "age_sec": age_sec,
    }


def _porcelain_head(ctx: QueueContext, repo: str, limit: int = 2) -> str:
    if not pathlib.Path(repo).is_dir():
        return ""
    result = ctx.git_ro(repo, ["status", "--porcelain=v1", "--untracked-files=normal"])
    if result.returncode != 0:
        return ""
    lines = [ln.strip() for ln in (result.stdout or "").splitlines() if ln.strip()]
    return ", ".join(lines[:limit])


def matching_scoped_hold(
    state: Dict[str, Any],
    repo: str,
    base_ref: str,
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Unexpired scoped_holds entry for canonical repo::ref or repo::*."""
    holds = state.get("scoped_holds") or {}
    if not isinstance(holds, dict):
        return None
    now_ts = time.time() if now is None else now
    canon = _canonical_repo(repo)
    for key, rec in holds.items():
        if not isinstance(key, str) or "::" not in key or not isinstance(rec, dict):
            continue
        key_repo, key_ref = key.rsplit("::", 1)
        if _canonical_repo(key_repo) != canon:
            continue
        if key_ref not in (base_ref, "*"):
            continue
        try:
            exp = float(rec.get("expires_at"))
        except (TypeError, ValueError):
            continue
        if exp > now_ts:
            return rec
    return None


def _hold_remaining_sec(rec: Dict[str, Any], now: Optional[float] = None) -> int:
    now_ts = time.time() if now is None else now
    try:
        exp = float(rec.get("expires_at"))
    except (TypeError, ValueError):
        return 0
    return max(0, int(exp - now_ts))


def _scoped_hold_active(ctx: QueueContext, repo: str, base_ref: str) -> bool:
    return matching_scoped_hold(load_queue_state(ctx), repo, base_ref) is not None

__all__ = ['verify_kit_integrity', 'host_telemetry_mb', '_lock_file_free', 'is_campaign_lock_free', 'repo_is_clean', 'find_done_history', 'dependency_status', 'observed_gate_overhead_sec', 'sort_key_for_task', 'recompute_etas', 'repo_dirty_entries', '_task_lane', '_ANSI_RE', '_PROTECTED_BASE_REFS', '_strip_ansi', 'load_queue_state', '_canonical_repo', 'ref_auto_merge_forbidden', '_auto_merge_patterns', 'staging_auto_merge_applies', '_merge_mode_label', '_merge_tag', '_unlink_quiet', '_read_json_dict', '_write_json', '_last_nonempty_line', '_wave_log_files', 'read_wave_telemetry', '_porcelain_head', 'matching_scoped_hold', '_hold_remaining_sec', '_scoped_hold_active']
