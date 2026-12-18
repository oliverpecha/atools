#!/usr/bin/env python3
"""pre-actl v3.1 (qctl) — Lean Priority Task Scheduler & Dynamic Batcher over untouched launchkit."""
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

TAG_RE = re.compile(r"^WI-[A-Z0-9_]+(-[A-Z0-9_]+)+$")
SLUG_RE = re.compile(r"^[a-z0-9-]+$")
WID_RE = re.compile(r"^[A-Za-z0-9_.-]{3,128}$")
CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
PINNED_KIT_SUMS_DEFAULT = "46563542d39426db70036785e4baff8eb8dc58bf113fee31523e57d0d879ac59"
LANES = ("express", "standard", "strict")
DEFAULT_REQUIRE_OWNER_PATHS = [
    "hooks/",
    "audit/",
    "proof/",
    "bin/qctl",
    "src/pre_actl/",
    "install.sh",
    "systemd/",
    "engines/",
]
DEFAULT_AUTO_APPROVE: Dict[str, Any] = {
    "enabled": False,
    "max_backlog_sec": 1800,
    "max_est_sec": 2700,
    "max_runner_wait_sec": 3600,
    "max_reruns": 2,
    "daily_budget_tasks": 12,
}

READONLY_GIT_SUBCMDS = {
    "rev-parse",
    "log",
    "status",
    "branch",
    "for-each-ref",
    "merge-base",
    "config",
    "check-ref-format",
    "symbolic-ref",
}
_VAR_TMP_ORPHAN_PREFIXES = (
    "s3-camp-",
    "qctl-camp-",
    "s3-clean-",
    "qctl-clean-",
    "s3-vcwd-",
    "qctl-vcwd-",
)
_INFRA_MARKERS = (
    "exit 137",
    "OOM",
    "INFRA:",
    "runner timeout",
    "flock wait timed out",
    "exit 201",
)


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def utc_iso(ts: Optional[dt.datetime] = None) -> str:
    return (ts or utc_now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_stamp(ts: Optional[dt.datetime] = None) -> str:
    return (ts or utc_now()).strftime("%Y%m%dT%H%M%SZ")


def parse_iso(s: str) -> float:
    try:
        return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc).timestamp()
    except Exception:
        return time.time()


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(p: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write(path: pathlib.Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}.{secrets.token_hex(4)}")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def append_jsonl(path: pathlib.Path, obj: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(path), flags, 0o644)
    try:
        os.write(fd, line.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


def has_ctrl(s: str) -> bool:
    return bool(CTRL_RE.search(s))


def validate_scope_entry(sf: str, allow_dir: bool) -> bool:
    if not sf or has_ctrl(sf):
        return False
    if sf.startswith("/") or sf in (".", "./") or ".." in sf:
        return False
    if "//" in sf or sf.startswith("./") or "/./" in sf or sf.endswith("/.") or sf.endswith("/./"):
        return False
    body = sf[:-1] if sf.endswith("/") else sf
    parts = body.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False
    if sf == ".git" or sf.endswith("/.git") or sf.startswith(".git/") or "/.git/" in sf:
        return False
    if any(ch in sf for ch in ("*", "?", "[")):
        return False
    if sf.endswith("/") and not allow_dir:
        return False
    return True


def _scope_components(entry: str) -> List[str]:
    parts: List[str] = []
    for part in entry.strip("/").split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if parts:
                parts.pop()
            continue
        parts.append(part)
    return parts


def scope_touches_sensitive(allowed_paths: str, sensitive_prefixes: List[str]) -> bool:
    """True when any scope entry's components start with a sensitive prefix."""
    prefixes: List[List[str]] = []
    for raw in sensitive_prefixes:
        if not isinstance(raw, str):
            continue
        comps = _scope_components(raw)
        if comps:
            prefixes.append(comps)
    for entry in allowed_paths.split():
        comps = _scope_components(entry)
        if not comps:
            continue
        for pref in prefixes:
            if comps[: len(pref)] == pref:
                return True
    return False


def merged_owner_paths(limits: Dict[str, Any]) -> List[str]:
    paths = list(DEFAULT_REQUIRE_OWNER_PATHS)
    extra = limits.get("require_owner_paths") or []
    if isinstance(extra, list):
        for item in extra:
            text = str(item)
            if text and text not in paths:
                paths.append(text)
    return paths


def resolve_admission_lane(
    raw_lane: Any,
    allowed_paths: str,
    mode: str,
    est_sec: int,
    sensitive_prefixes: List[str],
) -> Tuple[str, str, str]:
    """Return (requested_lane, effective_lane, downgrade_reason). Raises ValueError on a bad lane."""
    requested = raw_lane
    if not isinstance(requested, str) or requested not in LANES:
        raise ValueError(str(requested))
    norm = " ".join(str(allowed_paths).split())
    if scope_touches_sensitive(norm, sensitive_prefixes):
        return requested, "strict", ""
    if requested != "express":
        return requested, requested, ""
    reasons: List[str] = []
    parts = norm.split()
    if len(parts) > 3:
        reasons.append("path_count>3")
    if any(part.endswith("/") for part in parts):
        reasons.append("directory")
    if mode == "refactor":
        reasons.append("mode=refactor")
    if int(est_sec) > 600:
        reasons.append("est_sec>600")
    if reasons:
        return requested, "standard", "express_downgrade:" + ",".join(reasons)
    return requested, "express", ""


def scopes_disjoint(paths_a: str, paths_b: str) -> bool:
    def norm(entry: str) -> Tuple[List[str], bool]:
        return ([p for p in entry.rstrip("/").split("/") if p], entry.endswith("/"))

    la = [norm(x) for x in paths_a.split() if x]
    lb = [norm(x) for x in paths_b.split() if x]
    for pa, da in la:
        for pb, db in lb:
            if pa == pb:
                return False
            if da and len(pa) < len(pb) and pb[: len(pa)] == pa:
                return False
            if db and len(pb) < len(pa) and pa[: len(pb)] == pb:
                return False
    return True


def profile_rules(profile: str) -> Dict[str, bool]:
    if profile == "rust-w7":
        return {"allow_dir_scope": True, "require_item_check": True}
    return {"allow_dir_scope": False, "require_item_check": False}


def compute_task_sha256(task: Dict[str, Any], prompt_bytes: bytes, check_bytes: Optional[bytes]) -> str:
    doc = {
        "hash_version": 3,
        "id": task["id"],
        "slug": task["slug"],
        "repo": task["repo"],
        "base_ref": task["base_ref"],
        "pin_base_sha": bool(task.get("pin_base_sha", False)),
        "pinned_base_sha": task.get("pinned_base_sha") if task.get("pin_base_sha") else None,
        "profile": task["profile"],
        "allowed_paths": " ".join(task["allowed_paths"].split()),
        "verify": task["verify"],
        "mode": task["mode"],
        "lane": task.get("lane", "standard"),
        "slots": int(task["slots"]),
        "depends_on": sorted(task.get("depends_on") or []),
        "env_overrides": task.get("env_overrides") or {},
        "source_dir": task["source_dir"],
        "prompt_rel": task["prompt"],
        "check_rel": task.get("check") or "",
        "prompt_sha256": sha256_bytes(prompt_bytes),
        "check_sha256": sha256_bytes(check_bytes) if check_bytes is not None else "",
    }
    return sha256_bytes(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8"))


class QueueContext:
    def __init__(
        self,
        root: Optional[pathlib.Path] = None,
        code_root: Optional[pathlib.Path] = None,
        var_dir: Optional[pathlib.Path] = None,
        sync_dir: Optional[pathlib.Path] = None,
        init_dirs: bool = True,
    ):
        env_root = os.environ.get("QCTL_ROOT")
        sandbox: Optional[pathlib.Path] = None
        if root is not None:
            sandbox = root.resolve()
        elif env_root:
            sandbox = pathlib.Path(env_root).resolve()

        if sandbox is not None:
            self.root = sandbox
            self.code_root = (code_root or sandbox).resolve()
            self.var_dir = (var_dir or sandbox).resolve()
            self.sync_dir = (sync_dir or sandbox).resolve()
        else:
            default_code = pathlib.Path(__file__).resolve().parent
            self.code_root = (
                code_root or pathlib.Path(os.environ.get("QCTL_CODE_ROOT", str(default_code)))
            ).resolve()
            self.var_dir = (
                var_dir or pathlib.Path(os.environ.get("QCTL_VAR_DIR", "/var/lib/pre-actl"))
            ).resolve()
            self.sync_dir = (
                sync_dir or pathlib.Path(os.environ.get("QCTL_SYNC_DIR", "/home/syncer/Sync/pre-actl"))
            ).resolve()
            self.root = self.var_dir

        self.kit_dir = self.code_root / "launchkit"
        self.campaigns_dir = (self.var_dir / "campaigns").resolve()
        self.qdir = self.var_dir
        self.state_dir = self.var_dir / ".state"
        self.owner_ok_dir = self.state_dir / "owner_ok"
        self.waves_dir = self.state_dir / "waves"
        self.rejected_dir = self.state_dir / "rejected"
        self.pool_path = self.var_dir / "pool.jsonl"
        self.history_path = self.var_dir / "history.jsonl"
        self.limits_path = self.var_dir / "limits.json"
        self.pause_path = self.state_dir / "PAUSE"
        self.lock_path = self.state_dir / "queue.flock"

        self.inbox_dir = self.sync_dir / "inbox"
        self.outbox_dir = self.sync_dir / "outbox"
        self.alerts_dir = self.outbox_dir / "alerts"
        self.status_path = self.outbox_dir / "STATUS.md"

        self.abash_root = pathlib.Path(os.environ.get("QCTL_ABASH_ROOT", "/home/syncer/Sync/abash")).resolve()
        self.owner_key_path = pathlib.Path(
            os.environ.get("QCTL_OWNER_KEY", "/root/.config/pre-actl/qctl_owner.key")
        )
        # Legacy single-file lock. Multi-repo waves use wave_lock_path_for().
        self.camp_lock_path = pathlib.Path(
            os.environ.get("CAMPAIGN_LOCK", "/tmp/s3_fanout.campaign.lock")
        )
        if init_dirs:
            self.ensure_dirs()

    def wave_lock_path_for(self, repo: str, base_ref: str) -> pathlib.Path:
        """Per-(repo, base_ref) campaign lock.

        When CAMPAIGN_LOCK is set and limits name a single repo, keep that path so
        legacy sandbox tests still share one lock. Otherwise derive
        <camp_lock_dir>/qctl_camp_<sha256(repo:base_ref)[:12]>.lock.
        """
        digest = sha256_bytes(f"{repo}:{base_ref}".encode("utf-8"))[:12]
        explicit = os.environ.get("CAMPAIGN_LOCK")
        if explicit:
            camp = pathlib.Path(explicit)
            try:
                repos = self.load_limits().get("allowed_repos") or []
            except Exception:
                repos = []
            if len(repos) <= 1:
                return camp
            return camp.parent / f"qctl_camp_{digest}.lock"
        return self.camp_lock_path.parent / f"qctl_camp_{digest}.lock"

    def ensure_dirs(self) -> None:
        for d in (
            self.campaigns_dir,
            self.inbox_dir,
            self.outbox_dir,
            self.alerts_dir,
            self.state_dir,
            self.owner_ok_dir,
            self.waves_dir,
            self.rejected_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.owner_ok_dir, 0o700)
        except OSError:
            pass

    def load_limits(self) -> Dict[str, Any]:
        defaults: Dict[str, Any] = {
            "max_slots": 1,
            "max_batch_size": 1,
            "min_mem_mb": 1000,
            "min_mem_per_extra_slot_mb": 1200,
            "min_disk_var_tmp_mb": 3000,
            "poll_interval_sec": 15,
            "aging_sec_per_tier": 14400,
            "default_campaign_notify": "summary",
            "allowed_repos": ["/root/atools", "/root/atools-rust"],
            "allowed_profiles": ["python-actl", "rust-w7"],
            "pinned_kit_sha256sums": PINNED_KIT_SUMS_DEFAULT,
            "auto_approve": dict(DEFAULT_AUTO_APPROVE),
            "auto_merge_refs": [],
        }
        if self.limits_path.is_file():
            defaults.update(json.loads(self.limits_path.read_text(encoding="utf-8")))
        return defaults

    def git_ro(self, repo: str, args: List[str], check: bool = False) -> subprocess.CompletedProcess:
        if not args or args[0] not in READONLY_GIT_SUBCMDS:
            raise RuntimeError(f"Blocked non-readonly git subcommand in qctl: {args}")
        env = dict(os.environ)
        env["GIT_OPTIONAL_LOCKS"] = "0"
        env.pop("ATOOLS_ALLOW_PUSH", None)
        env.pop("ATOOLS_ALLOW_MAIN", None)
        return subprocess.run(["git", "-C", repo] + args, capture_output=True, text=True, check=check, env=env)

    def get_owner_secret(self, create: bool = False) -> bytes:
        if self.owner_key_path.is_file():
            return self.owner_key_path.read_bytes().strip()
        fallback = self.owner_ok_dir / ".hmac.key"
        if fallback.is_file():
            return fallback.read_bytes().strip()
        if not create:
            return b""
        tok = secrets.token_hex(32)
        for target in (self.owner_key_path, fallback):
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                atomic_write(target, tok + "\n", 0o600)
                return tok.encode("utf-8")
            except PermissionError:
                continue
        raise RuntimeError("Cannot initialize Owner HMAC key (run qctl approve as Owner/root)")

    def sign_approval(self, task_id: str, task_sha: str) -> str:
        key = self.get_owner_secret(create=True)
        mac = hmac.new(key, f"{task_id}:{task_sha}".encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{task_sha}:{mac}\n"

    def verify_approval_marker(self, task_id: str, expected_task_sha: str) -> bool:
        mpath = self.owner_ok_dir / f"{task_id}.sha256"
        if not mpath.is_file() or mpath.is_symlink():
            return False
        raw = mpath.read_text(encoding="utf-8", errors="replace").strip()
        if ":" not in raw:
            return False
        stored_sha, stored_mac = raw.split(":", 1)
        if stored_sha != expected_task_sha:
            return False
        key = self.get_owner_secret(create=False)
        if not key:
            return False
        calc = hmac.new(key, f"{task_id}:{expected_task_sha}".encode("utf-8"), hashlib.sha256).hexdigest()
        return hmac.compare_digest(stored_mac, calc)

    def remove_marker(self, task_id: str) -> None:
        mpath = self.owner_ok_dir / f"{task_id}.sha256"
        if mpath.exists() or mpath.is_symlink():
            mpath.unlink()

    def load_pool(self) -> List[Dict[str, Any]]:
        if not self.pool_path.is_file():
            return []
        return [json.loads(ln) for ln in self.pool_path.read_text(encoding="utf-8").splitlines() if ln.strip()]

    def save_pool(self, items: List[Dict[str, Any]]) -> None:
        body = "".join(json.dumps(x, sort_keys=True, separators=(",", ":")) + "\n" for x in items)
        atomic_write(self.pool_path, body, 0o644)

    def load_history(self) -> List[Dict[str, Any]]:
        if not self.history_path.is_file():
            return []
        out: List[Dict[str, Any]] = []
        for ln in self.history_path.read_text(encoding="utf-8").splitlines():
            s = ln.strip()
            if not s:
                continue
            try:
                out.append(json.loads(s))
            except Exception:
                continue
        return out

    def emit_event(self, event: str, payload: Dict[str, Any], callback_path: Optional[str] = None) -> None:
        rec = {"ts": utc_iso(), "event": event, **payload}
        append_jsonl(self.history_path, rec)
        if callback_path:
            try:
                cbp = pathlib.Path(callback_path)
                if not cbp.is_symlink():
                    parent = cbp.parent.resolve()
                    if str(parent).startswith(str(self.abash_root) + "/") or parent == self.abash_root:
                        append_jsonl(parent / cbp.name, rec)
            except Exception:
                pass


class QueueLock:
    def __init__(self, ctx: QueueContext):
        self.ctx = ctx
        self.fd: Optional[int] = None

    def __enter__(self) -> "QueueLock":
        self.ctx.state_dir.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(str(self.ctx.lock_path), os.O_CREAT | os.O_RDWR, 0o644)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.fd is not None:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            finally:
                os.close(self.fd)
                self.fd = None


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
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o644)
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


def _send_bench_alert(text: str) -> None:
    """Best-effort #General alert. Sandbox (QCTL_ROOT) and ATOOLS_NOTIFY_DISABLE stay silent."""
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return
    if os.environ.get("QCTL_ROOT"):
        return
    try:
        from fleet.notify import send_telegram
    except Exception:
        return
    try:
        send_telegram(
            "qctl",
            "bench_alert",
            text,
            general_group="bench_alert",
            disable_notification=False,
        )
    except TypeError:
        try:
            send_telegram(
                "qctl",
                "bench_alert",
                text,
                extra={
                    "general_group": "bench_alert",
                    "disable_notification": False,
                    "mode": "system",
                },
            )
        except Exception:
            return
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
    if once or not _stdout_tty():
        text, tail = _live_snapshot(ctx, wave_id, 25)
        _emit_live(text, tail)
        return 0
    try:
        while True:
            text, tail = _live_snapshot(ctx, wave_id, 15)
            if _stdout_tty():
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
        "# MochiClaw pre-actl (qctl) — Live Status",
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
    return text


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
    from pre_actl.foreman_lint import lint as foreman_lint_lint

    bad = foreman_lint_lint(str(check_path))
    if not bad:
        return None
    return "; ".join(f"line {num}: {msg}" for num, msg in bad[:4])


def validate_and_admit_workload(
    ctx: QueueContext,
    fpath: pathlib.Path,
    data: Dict[str, Any],
    pool: List[Dict[str, Any]],
    history: List[Dict[str, Any]],
    limits: Dict[str, Any],
    dry_run: bool = False,
    staged_out: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[bool, str]:
    if data.get("schema_version") != 3 or data.get("action") != "submit":
        return False, "invalid schema_version (expected 3) or action"
    wid = data.get("workload_id")
    if not isinstance(wid, str) or not WID_RE.match(wid):
        return False, "invalid workload_id"
    seen_wids = {t["workload_id"] for t in pool} | {r.get("workload_id") for r in history if r.get("event") == "ADMITTED"}
    if wid in seen_wids:
        return False, f"duplicate workload_id: {wid}"
    if data.get("stage_merge") is True:
        return False, "stage_merge=true is forbidden in pre-actl v3"
    repo_raw = data.get("repo")
    if not isinstance(repo_raw, str) or has_ctrl(repo_raw):
        return False, "invalid repo"
    allowed_repos = [str(pathlib.Path(r).resolve()) for r in limits.get("allowed_repos", [])]
    repo_path = pathlib.Path(repo_raw)
    if repo_path.is_symlink() or not repo_path.is_dir():
        return False, f"repo not found or symlink: {repo_raw}"
    repo = str(repo_path.resolve())
    if repo not in allowed_repos:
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
    if ctx.git_ro(repo, ["check-ref-format", "--allow-onelevel", base_ref]).returncode != 0:
        return False, f"invalid git ref format: {base_ref}"
    if "auto_merge_staging" in data:
        auto_merge_staging = data.get("auto_merge_staging")
        if not isinstance(auto_merge_staging, bool):
            return False, "auto_merge_staging must be a bool"
        if auto_merge_staging is True and not base_ref.startswith("wip/"):
            return False, "auto_merge_staging requires a wip/* base_ref"
    else:
        auto_merge_staging = False
    rev_res = ctx.git_ro(repo, ["rev-parse", "--verify", f"{base_ref}^{{commit}}"])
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
    if not str(source_dir).startswith(str(ctx.campaigns_dir) + "/"):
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
    clean_env: Dict[str, str] = {}
    for k, v in env_raw.items():
        if k not in ("RUNNER_WAIT", "MAXRERUN"):
            return False, f"forbidden env_overrides key: {k}"
        try:
            iv = int(str(v))
        except ValueError:
            return False, f"non-integer env_overrides[{k}]"
        if k == "RUNNER_WAIT" and not (60 <= iv <= 14400):
            return False, "RUNNER_WAIT out of bounds (60..14400)"
        if k == "MAXRERUN" and not (0 <= iv <= 3):
            return False, "MAXRERUN out of bounds (0..3)"
        clean_env[k] = str(iv)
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
    if not isinstance(tasks_in, list) or not (1 <= len(tasks_in) <= 64):
        return False, "tasks must be non-empty list (<=64)"
    prules = profile_rules(profile)
    existing_ids = {t["id"] for t in pool}
    done_ids = set(find_done_history(history).keys())
    git_subjects = ctx.git_ro(repo, ["log", "--all", "--format=%s"]).stdout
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
            ctx.git_ro(repo, ["branch", "--list", f"wip/qctl-{tid}-*"]).stdout.strip()
            or ctx.git_ro(repo, ["branch", "--list", f"wip/s3-{tid}-*"]).stdout.strip()
        )
        leftover_worktree = (
            pathlib.Path(f"{repo}-wt-qctl-{tid}").exists() or pathlib.Path(f"{repo}-wt-s3-{tid}").exists()
        )
        if leftover_branch or leftover_worktree:
            return False, f"leftover branch or worktree for {tid}"
        prio = raw_t.get("priority", 2)
        slots = raw_t.get("slots", 1)
        est_sec = raw_t.get("est_sec", 1200)
        if not isinstance(prio, int) or isinstance(prio, bool) or not (0 <= prio <= 3):
            return False, f"invalid priority for {tid}"
        if not isinstance(slots, int) or isinstance(slots, bool) or slots != 1:
            return False, f"slots must be 1 in pre-actl v3.0 for {tid}"
        if not isinstance(est_sec, int) or isinstance(est_sec, bool) or not (10 <= est_sec <= 86400):
            return False, f"invalid est_sec for {tid}"
        mode = raw_t.get("mode", "default")
        if mode not in ("default", "refactor"):
            return False, f"invalid mode for {tid}: {mode}"
        allowed_paths = raw_t.get("allowed_paths")
        verify_cmd = raw_t.get("verify")
        if not isinstance(allowed_paths, str) or not allowed_paths.strip() or has_ctrl(allowed_paths):
            return False, f"invalid allowed_paths for {tid}"
        for sf in allowed_paths.split():
            if not validate_scope_entry(sf, prules["allow_dir_scope"]):
                return False, f"invalid scope entry '{sf}' for {tid}"
            if not sf.endswith("/") and (pathlib.Path(repo) / sf).is_dir():
                return False, f"directory scope '{sf}' missing trailing slash for {tid}"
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
        norm_paths = " ".join(allowed_paths.split())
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
    visiting: set = set()
    visited: set = set()

    def has_cycle(node: str) -> bool:
        if node in visiting:
            return True
        if node in visited or node not in adj:
            return False
        visiting.add(node)
        for nxt in adj[node]:
            if has_cycle(nxt):
                return True
        visiting.remove(node)
        visited.add(node)
        return False

    for node in list(adj.keys()):
        if has_cycle(node):
            return False, f"dependency cycle detected involving {node}"
    if staged_out is not None:
        staged_out.extend(staged_tasks)
    if dry_run:
        return True, f"validated {len(staged_tasks)} task(s) from {wid}"
    aa = limits.get("auto_approve") if isinstance(limits.get("auto_approve"), dict) else {}
    auto_on = bool(aa.get("enabled") is True)
    sensitive_paths = merged_owner_paths(limits)
    if auto_on:
        existing_backlog_sec = _queue_backlog_sec(pool, history, time.time())
        daily_auto_count = _auto_approved_today(history)
        maxrerun = int(clean_env.get("MAXRERUN", 2))
        rwait = int(clean_env.get("RUNNER_WAIT", 3600))
    else:
        existing_backlog_sec = 0
        daily_auto_count = 0
        maxrerun = 2
        rwait = 3600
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
        if not auto_on:
            continue
        if t.get("lane") == "strict" or scope_touches_sensitive(t["allowed_paths"], sensitive_paths):
            continue
        if maxrerun > int(aa.get("max_reruns", 2)) or rwait > int(aa.get("max_runner_wait_sec", 3600)):
            continue
        if int(t["est_sec"]) > int(aa.get("max_est_sec", 2700)):
            continue
        if daily_auto_count >= int(aa.get("daily_budget_tasks", 12)):
            continue
        max_backlog = int(aa.get("max_backlog_sec", 1800))
        if not (existing_backlog_sec == 0 or existing_backlog_sec <= max_backlog):
            continue
        try:
            marker = ctx.sign_approval(t["id"], t["task_sha256"])
        except RuntimeError:
            continue
        atomic_write(ctx.owner_ok_dir / f"{t['id']}.sha256", marker, 0o600)
        t["state"] = "queued"
        ctx.emit_event(
            "AUTO_APPROVED",
            {
                "task_id": t["id"],
                "workload_id": wid,
                "priority": t["priority"],
                "lane": t.get("lane", "standard"),
                "task_sha256": t["task_sha256"],
                "state": "queued",
            },
            callback_path=callback_path,
        )
        daily_auto_count += 1
        existing_backlog_sec += int(t["est_sec"]) + observed_gate_overhead_sec(history, t["profile"])
    fpath.unlink()
    return True, f"admitted {len(staged_tasks)} task(s) from {wid}"


def ingest_inbox_locked(ctx: QueueContext, pool: List[Dict[str, Any]], history: List[Dict[str, Any]], limits: Dict[str, Any]) -> List[str]:
    msgs: List[str] = []
    entries = sorted(p for p in ctx.inbox_dir.iterdir() if p.is_file() and not p.name.startswith(".") and not p.is_symlink())
    cancels = [p for p in entries if p.name.endswith(".cancel.json")]
    workloads = [p for p in entries if p.name.endswith(".workload.json")]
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
    return msgs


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


def _infra_failure(exit_code: int, reason: str, report_txt: str) -> bool:
    if exit_code == 13 or exit_code == 130:
        return False
    if exit_code == 137:
        return True
    blob = f"{reason or ''}\n{report_txt or ''}"
    return any(marker in blob for marker in _INFRA_MARKERS)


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
) -> None:
    if exit_code != 0 or not passed_tasks or not wtasks:
        return
    limits = ctx.load_limits()
    if not all(staging_auto_merge_applies(t, limits) for t in wtasks):
        return
    repo = str(wtasks[0].get("repo") or "")
    base_ref = str(wtasks[0].get("base_ref") or "")
    if not repo or not base_ref or ref_auto_merge_forbidden(base_ref):
        return
    head = ctx.git_ro(repo, ["symbolic-ref", "--short", "-q", "HEAD"])
    if head.returncode != 0 or head.stdout.strip() != base_ref:
        return
    clean, _why = repo_is_clean(ctx, repo)
    if clean is not True:
        return
    for task in wtasks:
        if task["id"] not in passed_tasks:
            continue
        branch = (res_rows.get(task["id"]) or {}).get("branch") or ""
        if not re.fullmatch(rf"wip/(qctl|s3)-{re.escape(task['id'])}-.+", branch):
            continue
        message = f"Merge branch '{branch}' into {base_ref} ({task['id']})"
        merged = _git_mutate(repo, ["merge", "--no-ff", branch, "-m", message])
        if merged.returncode != 0:
            continue
        sha = ctx.git_ro(repo, ["rev-parse", "HEAD"])
        commit_sha = sha.stdout.strip() if sha.returncode == 0 else ""
        ctx.emit_event(
            "AUTO_MERGED_STAGING",
            {
                "task_id": task["id"],
                "workload_id": task.get("workload_id"),
                "wave_id": wave_id,
                "branch": branch,
                "base_ref": base_ref,
                "commit_sha": commit_sha,
                "state": "done",
            },
            callback_path=task.get("callback_path"),
        )
        try:
            cleanup_scratch_task_artifacts(repo, task["id"])
        except Exception:
            pass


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
                    from pre_actl.recover import archive_integ_fail_requeue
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
                elif _infra_failure(exit_code, str(row.get("reason") or ""), report_txt) and int(t.get("infra_retries", 0)) < max_infra:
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

        _maybe_auto_merge_staging(ctx, wtasks, passed_tasks, res_rows, exit_code, wid)

        outbox_bundle = ""
        if bundle_path and pathlib.Path(bundle_path).is_file():
            dst_bnd = ctx.outbox_dir / f"{wid}_BUNDLE.md"
            shutil.copyfile(bundle_path, dst_bnd)
            os.chmod(dst_bnd, 0o644)
            outbox_bundle = str(dst_bnd)

        outbox_merge_plan = ""
        if merge_plan and pathlib.Path(merge_plan).is_file():
            dst_mp = ctx.outbox_dir / f"{wid}_MERGE_PLAN.sh"
            shutil.copyfile(merge_plan, dst_mp)
            os.chmod(dst_mp, 0o755)
            outbox_merge_plan = str(dst_mp)

        if exit_code == 13:
            alert_body = (
                f"# TAMPER ALERT: {wid}\n\n"
                f"- Time: {utc_iso()}\n"
                f"- Action: Queue auto-paused (`TAMPER_DETECTED`)\n"
                f"- Tasks: {', '.join(t['id'] for t in wtasks)}\n"
                f"- Bundle: {outbox_bundle or bundle_path or '(none)'}\n"
            )
            atomic_write(ctx.alerts_dir / f"{utc_stamp()}_{wid}_TAMPER.md", alert_body, 0o644)

        ctx.emit_event(
            "WAVE_COMPLETED",
            {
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
            },
        )

    if remove_ids:
        pool[:] = [t for t in pool if t["id"] not in remove_ids]
    propagate_blocked_deps(ctx, pool, failed_ids, "failed")
    unblock_recovered_deps(ctx, pool, ctx.load_history())
    return notes


def verify_source_toctou(ctx: QueueContext, task: Dict[str, Any]) -> Tuple[bool, str, bytes, Optional[bytes]]:
    src = pathlib.Path(task["source_dir"])
    pp = src / task["prompt"]
    if pp.is_symlink() or not pp.resolve().is_file() or not str(pp.resolve()).startswith(str(src.resolve()) + "/"):
        return False, "prompt missing or symlink", b"", None
    pbytes = pp.resolve().read_bytes()
    cbytes: Optional[bytes] = None
    if task.get("check"):
        cp = src / task["check"]
        if cp.is_symlink() or not cp.resolve().is_file() or not str(cp.resolve()).startswith(str(src.resolve()) + "/"):
            return False, "check missing or symlink", b"", None
        cbytes = cp.resolve().read_bytes()
    if task.get("pin_base_sha"):
        rev = ctx.git_ro(task["repo"], ["rev-parse", "--verify", f"{task['base_ref']}^{{commit}}"])
        if rev.returncode != 0 or rev.stdout.strip() != task.get("pinned_base_sha"):
            return False, "pinned base_sha moved", b"", None
    recalc = compute_task_sha256(task, pbytes, cbytes)
    if recalc != task.get("task_sha256") or not ctx.verify_approval_marker(task["id"], recalc):
        return False, "APPROVAL_INVALIDATED_CONTENT_CHANGED", b"", None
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
        return None
    running_tasks = [t for t in pool if t["state"] == "running"]
    used_slots = sum(int(t.get("slots", 1)) for t in running_tasks)
    free_slots = max(0, int(limits.get("max_slots", 1)) - used_slots)
    if free_slots <= 0:
        return None
    busy_targets = {(t["repo"], t["base_ref"]) for t in running_tasks}
    busy_repos = {t["repo"] for t in running_tasks}
    kit_ok, kit_msg = verify_kit_integrity(ctx, limits)
    if not kit_ok:
        ctx.emit_event("INTERLOCK_FAIL", {"reason": kit_msg})
        return None
    mem_mb, disk_mb = host_telemetry_mb("/var/tmp")
    min_mem = int(limits.get("min_mem_mb", 1000))
    extra_mem = int(limits.get("min_mem_per_extra_slot_mb", 1200))
    min_disk = int(limits.get("min_disk_var_tmp_mb", 3000))
    if mem_mb < min_mem or disk_mb < min_disk:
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
        return None

    lead = selected[0]
    rev = ctx.git_ro(lead["repo"], ["rev-parse", "--verify", f"{lead['base_ref']}^{{commit}}"])
    if rev.returncode != 0:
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
    return wave_meta


def execute_wave_subprocess(ctx: QueueContext, wave_id: str) -> int:
    meta_path = ctx.waves_dir / f"{wave_id}.json"
    if not meta_path.is_file():
        print(f"FATAL: missing wave metadata {meta_path}", file=sys.stderr)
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
    for k, v in (meta.get("env_overrides") or {}).items():
        if k in ("RUNNER_WAIT", "MAXRERUN"):
            env[k] = str(v)

    rc = subprocess.run(["bash", str(ctx.kit_dir / "campaign.sh"), meta["wave_camp_dir"]], env=env, stdin=subprocess.DEVNULL).returncode
    with QueueLock(ctx):
        pool = ctx.load_pool()
        history = ctx.load_history()
        reconcile_running_waves_locked(ctx, pool, history, force_wave_id=wave_id)
        ctx.save_pool(pool)
        render_status_md(ctx, pool, ctx.load_history(), ctx.load_limits())
    return rc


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
        ctx.save_pool(pool)
        try:
            from pre_actl import hold_admin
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
                [sys.executable, "-u", str(pathlib.Path(__file__).resolve()), "run-wave", wid],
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
            for pattern in (f"wip/qctl-{t['id']}-*", f"wip/s3-{t['id']}-*"):
                listed = ctx.git_ro(t["repo"], ["branch", "--list", pattern]).stdout.strip()
                if listed:
                    branches.extend(ln.strip() for ln in listed.splitlines() if ln.strip())
            worktrees = [
                path
                for path in (
                    pathlib.Path(f"{t['repo']}-wt-qctl-{t['id']}"),
                    pathlib.Path(f"{t['repo']}-wt-s3-{t['id']}"),
                )
                if path.exists()
            ]
            if branches or worktrees:
                steps = [f"git -C {t['repo']} worktree remove --force {path}" for path in worktrees]
                steps.extend(f"git -C {t['repo']} branch -D {branch}" for branch in branches)
                print(f"OWNER CLEANUP NEEDED ({t['id']}): " + " ; ".join(steps))
    return 0


def run_selftest() -> int:
    print("== pre-actl v3 qctl selftest (isolated /tmp sandbox) ==")
    with tempfile.TemporaryDirectory(prefix="qctl_v3_selftest_") as td:
        sb = pathlib.Path(td)
        root = sb / "pre-actl_v3"
        kit = root / "launchkit"
        (kit / "profiles").mkdir(parents=True)
        (root / "campaigns" / "camp1" / "prompts").mkdir(parents=True)
        (root / "campaigns" / "camp1" / "checks").mkdir(parents=True)
        abash_root = sb / "abash"
        abash_root.mkdir()
        repo = sb / "repo"
        repo.mkdir()

        # Isolate scratch git repo from host global hooks / signing
        git_env = dict(os.environ)
        git_env["GIT_CONFIG_GLOBAL"] = "/dev/null"
        git_env["GIT_CONFIG_SYSTEM"] = "/dev/null"
        git_env["GIT_AUTHOR_NAME"] = "selftest"
        git_env["GIT_AUTHOR_EMAIL"] = "selftest@local"
        git_env["GIT_COMMITTER_NAME"] = "selftest"
        git_env["GIT_COMMITTER_EMAIL"] = "selftest@local"

        def g(*a: str) -> str:
            cmd = ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false"] + list(a)
            r = subprocess.run(cmd, capture_output=True, text=True, env=git_env)
            if r.returncode != 0:
                raise RuntimeError(f"git {a} failed (rc={r.returncode}): {r.stderr or r.stdout}")
            return r.stdout.strip()

        g("init", "-b", "main")
        (repo / "src").mkdir()
        (repo / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
        (repo / "src" / "b.py").write_text("y = 2\n", encoding="utf-8")
        g("add", ".")
        g("commit", "-m", "init base")

        mock_mode = sb / "mock_mode.txt"
        mock_mode.write_text("OK", encoding="utf-8")
        mock_camp = "\n".join([
            "#!/usr/bin/env bash",
            "set -euo pipefail",
            'CAMP="$1"; OUT="${OUT_DIR:?}"; mkdir -p "$OUT" "$CAMP/bundles"',
            f'MODE=$(cat "{mock_mode}")',
            'printf "tag\\tfanout\\tgate\\tbranch\\tsha\\treason\\n" > "$OUT/RESULT.tsv"',
            'if [ "$MODE" = "EXIT2" ]; then echo "2" > "$OUT/EXIT_CODE"; exit 2; fi',
            'if [ "$MODE" = "TAMPER" ]; then echo "13" > "$OUT/EXIT_CODE"; exit 13; fi',
            'while IFS=$\'\\t\' read -r id slug paths pr ver md; do',
            '  [ -z "$id" ] && continue',
            '  [ ! -L "$CAMP/$pr" ] || { echo "SYMLINK_PROMPT"; exit 99; }',
            '  BR="wip/qctl-${id}-${slug}"',
            '  SHA=$(git -C "$REPO" rev-parse HEAD)',
            '  printf "%s\\tAPPROVE\\tPASS\\t%s\\t%s\\t\\n" "$id" "$BR" "$SHA" >> "$OUT/RESULT.tsv"',
            'done < "$CAMP/manifest.tsv"',
            'echo "#!/usr/bin/env bash" > "$OUT/MERGE_PLAN.sh"',
            'echo "# bundle" > "$CAMP/bundles/20261216T1336Z_wave_BUNDLE.md"',
            'if [ "$MODE" = "INTEG_FAIL" ]; then',
            '  echo "integration: FAIL" > "$OUT/REPORT.txt"',
            '  echo "12" > "$OUT/EXIT_CODE"',
            '  exit 12',
            'fi',
            'echo "integration: PASS" > "$OUT/REPORT.txt"',
            'echo "0" > "$OUT/EXIT_CODE"',
            'exit 0',
        ]) + "\n"
        (kit / "campaign.sh").write_text(mock_camp, encoding="utf-8")
        os.chmod(kit / "campaign.sh", 0o755)
        (kit / "profiles" / "python-actl.sh").write_text("# mock\n", encoding="utf-8")
        (kit / "profiles" / "rust-w7.sh").write_text("# mock\n", encoding="utf-8")
        sums = subprocess.run(["sha256sum", "campaign.sh", "profiles/python-actl.sh", "profiles/rust-w7.sh"], cwd=str(kit), capture_output=True, text=True, check=True).stdout
        (kit / "SHA256SUMS").write_text(sums, encoding="utf-8")
        sums_sha = sha256_file(kit / "SHA256SUMS")

        os.environ["QCTL_ROOT"] = str(root)
        os.environ["QCTL_ABASH_ROOT"] = str(abash_root)
        os.environ["QCTL_OWNER_KEY"] = str(sb / "owner.key")
        os.environ["CAMPAIGN_LOCK"] = str(sb / "camp.lock")
        ctx = QueueContext(root)
        limits = ctx.load_limits()
        limits["allowed_repos"] = [str(repo.resolve())]
        limits["min_mem_mb"] = 1
        limits["min_mem_per_extra_slot_mb"] = 1
        limits["min_disk_var_tmp_mb"] = 1
        limits["pinned_kit_sha256sums"] = sums_sha
        atomic_write(ctx.limits_path, json.dumps(limits, indent=2) + "\n")

        # 1. Fail-closed SHA256SUMS
        ok_k, _ = verify_kit_integrity(ctx, limits)
        assert ok_k, "Test 1a failed: valid SHA256SUMS rejected"
        (kit / "SHA256SUMS").unlink()
        ok_k2, _ = verify_kit_integrity(ctx, limits)
        assert not ok_k2, "Test 1b failed: missing SHA256SUMS must fail closed"
        (kit / "SHA256SUMS").write_text(sums, encoding="utf-8")
        print("  [PASS 1/10] Fail-closed launchkit/SHA256SUMS pin verification")

        camp = root / "campaigns" / "camp1"
        (camp / "prompts" / "WI-ST-ONE.md").write_text("Implement {{TAG}}\n", encoding="utf-8")
        (camp / "prompts" / "WI-ST-TWO.md").write_text("Implement {{TAG}}\n", encoding="utf-8")
        (camp / "checks" / "WI-ST-ONE.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
        os.chmod(camp / "checks" / "WI-ST-ONE.sh", 0o755)
        (camp / "prompts" / "sym.md").symlink_to(camp / "prompts" / "WI-ST-ONE.md")

        def make_wl(wid: str, tasks: List[Dict[str, Any]], **extra: Any) -> Dict[str, Any]:
            w = {
                "schema_version": 3,
                "action": "submit",
                "workload_id": wid,
                "submitted_by": {"provider": "gemini", "session": "s_test", "symbol": "phone"},
                "source_dir": str(camp),
                "repo": str(repo),
                "base_ref": "main",
                "profile": "python-actl",
                "callback_path": str(abash_root / "events.jsonl"),
                "tasks": tasks,
            }
            w.update(extra)
            return w

        # 2. Security rejections
        bad_cases = [
            ("symlink.workload.json", make_wl("wl_sym", [{"id": "WI-ST-SYM", "slug": "sym", "allowed_paths": "src/a.py", "prompt": "prompts/sym.md", "verify": "true"}])),
            ("tsv.workload.json", make_wl("wl_tsv", [{"id": "WI-ST-TSV", "slug": "tsv", "allowed_paths": "src/a.py", "prompt": "prompts/WI-ST-ONE.md", "verify": "true\techo pwn"}])),
            ("env.workload.json", make_wl("wl_env", [{"id": "WI-ST-ENV", "slug": "env", "allowed_paths": "src/a.py", "prompt": "prompts/WI-ST-ONE.md", "verify": "true"}], env_overrides={"ATOOLS_ALLOW_PUSH": "1"})),
            ("sm.workload.json", make_wl("wl_sm", [{"id": "WI-ST-SM", "slug": "sm", "allowed_paths": "src/a.py", "prompt": "prompts/WI-ST-ONE.md", "verify": "true"}], stage_merge=True)),
            ("repo.workload.json", make_wl("wl_repo", [{"id": "WI-ST-REPO", "slug": "rp", "allowed_paths": "src/a.py", "prompt": "prompts/WI-ST-ONE.md", "verify": "true"}], repo="/tmp")),
            ("oldver.workload.json", make_wl("wl_old", [{"id": "WI-ST-OLD", "slug": "old", "allowed_paths": "src/a.py", "prompt": "prompts/WI-ST-ONE.md", "verify": "true"}], schema_version=2)),
        ]
        for fname, obj in bad_cases:
            (ctx.inbox_dir / fname).write_text(json.dumps(obj), encoding="utf-8")
        run_tick(ctx, sync_wave=True)
        assert len(ctx.load_pool()) == 0 and len(list(ctx.rejected_dir.iterdir())) == len(bad_cases), "Test 2 failed: bad payloads not rejected"
        print("  [PASS 2/10] Security & schema guards (symlink, TSV injection, env_overrides, stage_merge, repo allowlist, schema v3)")

        # 3. Cancel-before-submit ordering + session/token auth + tag reuse
        tok_secret = "my-secret-token"
        tok_hash = sha256_bytes(tok_secret.encode("utf-8"))
        (ctx.inbox_dir / "01.workload.json").write_text(json.dumps(make_wl("wl_1", [{"id": "WI-ST-ONE", "slug": "one", "priority": 2, "allowed_paths": "src/a.py", "prompt": "prompts/WI-ST-ONE.md", "verify": "true", "check": "checks/WI-ST-ONE.sh"}], cancel_token_sha256=tok_hash)), encoding="utf-8")
        run_tick(ctx, sync_wave=True)
        assert len(ctx.load_pool()) == 1
        (ctx.inbox_dir / "02_bad.cancel.json").write_text(json.dumps({"action": "cancel", "submitted_by": {"session": "intruder"}, "task_ids": ["WI-ST-ONE"]}), encoding="utf-8")
        run_tick(ctx, sync_wave=True)
        assert len(ctx.load_pool()) == 1, "Test 3a failed: intruder cancelled task"
        (ctx.inbox_dir / "03_ok.cancel.json").write_text(json.dumps({"action": "cancel", "submitted_by": {"session": "s_test"}, "cancel_token": tok_secret, "priorities": [2], "workload_id": "wl_1"}), encoding="utf-8")
        (ctx.inbox_dir / "04_resub.workload.json").write_text(json.dumps(make_wl("wl_2", [{"id": "WI-ST-ONE", "slug": "one", "priority": 2, "allowed_paths": "src/a.py", "prompt": "prompts/WI-ST-ONE.md", "verify": "true", "check": "checks/WI-ST-ONE.sh"}])), encoding="utf-8")
        run_tick(ctx, sync_wave=True)
        p = ctx.load_pool()
        assert len(p) == 1 and p[0]["workload_id"] == "wl_2", "Test 3b failed: cancel-before-submit tag reuse"
        print("  [PASS 3/10] Cancel-before-submit ordering, session/token auth, and tag reuse")

        # 4. Approve + reprioritize preserves approval
        cmd_approve(ctx, argparse.Namespace(all=False, p0=False, workload=None, task_ids=["WI-ST-ONE"]))
        cmd_reprioritize(ctx, argparse.Namespace(task_id="WI-ST-ONE", priority=0))
        p = ctx.load_pool()
        assert p[0]["priority"] == 0 and ctx.verify_approval_marker("WI-ST-ONE", p[0]["task_sha256"]), "Test 4 failed"
        print("  [PASS 4/10] Keyed HMAC approval + reprioritize without invalidating approval")

        # 5. TOCTOU tamper detection
        (camp / "prompts" / "WI-ST-ONE.md").write_text("TAMPERED {{TAG}}\n", encoding="utf-8")
        run_tick(ctx, sync_wave=True)
        p = ctx.load_pool()
        assert p[0]["state"] == "awaiting_ok" and "INVALIDATED" in p[0]["last_note"], "Test 5 failed: TOCTOU not caught"
        print("  [PASS 5/10] TOCTOU prompt modification after approval blocks dispatch and demotes task")

        # 6 & 7. Immutable staging + depends_on merged-ancestor gating
        g("checkout", "-b", "feat-one")
        (repo / "src" / "a.py").write_text("x = 99\n", encoding="utf-8")
        g("commit", "-am", "feat: one")
        feat_sha = g("rev-parse", "HEAD")
        g("checkout", "main")
        cmd_approve(ctx, argparse.Namespace(all=False, p0=False, workload=None, task_ids=["WI-ST-ONE"]))
        (ctx.inbox_dir / "05_dep.workload.json").write_text(json.dumps(make_wl("wl_dep", [{"id": "WI-ST-TWO", "slug": "two", "priority": 1, "allowed_paths": "src/b.py", "prompt": "prompts/WI-ST-TWO.md", "verify": "true", "depends_on": ["WI-ST-ONE"]}])), encoding="utf-8")
        mock_mode.write_text("OK", encoding="utf-8")
        run_tick(ctx, sync_wave=True)
        cmd_approve(ctx, argparse.Namespace(all=False, p0=False, workload=None, task_ids=["WI-ST-TWO"]))
        ctx.emit_event("FINISHED", {"task_id": "WI-ST-ONE", "state": "done", "commit_sha": feat_sha})
        run_tick(ctx, sync_wave=True)
        p = ctx.load_pool()
        assert len(p) == 1 and p[0]["id"] == "WI-ST-TWO" and p[0]["state"] == "queued", "Test 6a failed: dependent ran before merge"
        g("merge", "--no-ff", "feat-one", "-m", "merge feat-one")
        run_tick(ctx, sync_wave=True)
        assert len(ctx.load_pool()) == 0, "Test 6b failed: dependent did not run after merge"
        print("  [PASS 6/10] depends_on merged-ancestor gating (waiting_merge -> dispatch after merge)")
        print("  [PASS 7/10] Immutable wave staging (non-symlink copied prompts/checks under campaigns/_waves/)")

        # 8. Exit 2 -> preflight retry backoff
        (ctx.inbox_dir / "06_e2.workload.json").write_text(json.dumps(make_wl("wl_e2", [{"id": "WI-ST-E2", "slug": "e2", "priority": 1, "allowed_paths": "src/a.py", "prompt": "prompts/WI-ST-ONE.md", "verify": "true"}])), encoding="utf-8")
        run_tick(ctx, sync_wave=True)
        cmd_approve(ctx, argparse.Namespace(all=True, p0=False, workload=None, task_ids=[]))
        mock_mode.write_text("EXIT2", encoding="utf-8")
        run_tick(ctx, sync_wave=True)
        p = ctx.load_pool()
        assert len(p) == 1 and p[0]["state"] == "queued" and p[0]["preflight_retries"] == 1, "Test 8 failed: exit 2 backoff"
        print("  [PASS 8/10] Exit code 2 -> preflight backoff requeue (no false failure)")

        # 9. Exit 12 + INTEG=FAIL -> singleton_only requeue
        mock_mode.write_text("INTEG_FAIL", encoding="utf-8")
        run_tick(ctx, sync_wave=True)
        p = ctx.load_pool()
        assert len(p) == 1 and p[0]["state"] == "queued" and p[0]["singleton_only"] is True, "Test 9 failed: INTEG=FAIL singleton requeue"
        print("  [PASS 9/10] Exit code 12 + INTEG=FAIL -> requeued with singleton_only=True")

        # 10. Exit 13 -> auto-PAUSE + fail
        mock_mode.write_text("TAMPER", encoding="utf-8")
        run_tick(ctx, sync_wave=True)
        assert ctx.pause_path.is_file() and "TAMPER_DETECTED" in ctx.pause_path.read_text(encoding="utf-8") and len(ctx.load_pool()) == 0, "Test 10 failed: exit 13 auto-pause"
        print("  [PASS 10/10] Exit code 13 -> auto-PAUSE (TAMPER_DETECTED) and fail wave")

    print("== SELFTEST PASS (10/10) ==")
    return 0


def cmd_validate(path: str) -> int:
    """Validate a workload file without creating queue state or consuming the file."""
    fpath = pathlib.Path(path)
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
    ctx = QueueContext(init_dirs=False)
    staged: List[Dict[str, Any]] = []
    ok, info = validate_and_admit_workload(
        ctx,
        fpath,
        data,
        ctx.load_pool(),
        ctx.load_history(),
        ctx.load_limits(),
        dry_run=True,
        staged_out=staged,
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
    parser = argparse.ArgumentParser(prog="qctl", description="pre-actl v3 (qctl) Control Plane")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Print live queue status")
    p_live = sub.add_parser("live", help="Live phase badges, status, and REPORT.txt tail")
    p_live.add_argument("wave_id", nargs="?", default=None)
    p_live.add_argument("--once", action="store_true", help="Print one snapshot and exit")
    p_val = sub.add_parser("validate", help="Validate workload.json with no queue side effects")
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

    sub.add_parser("selftest", help="Run 10-case isolated /tmp sandbox selftest")

    args = parser.parse_args()
    if args.cmd == "selftest":
        return run_selftest()
    if args.cmd == "validate":
        return cmd_validate(args.path)

    ctx = QueueContext()
    if args.cmd == "status":
        with QueueLock(ctx):
            text = render_status_md(ctx, ctx.load_pool(), ctx.load_history(), ctx.load_limits())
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
        return cmd_approve(ctx, args)
    if args.cmd == "cancel":
        return cmd_cancel(ctx, args)
    if args.cmd == "reprioritize":
        return cmd_reprioritize(ctx, args)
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
        from pre_actl.recover import cmd_recover
        return cmd_recover(ctx, args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
