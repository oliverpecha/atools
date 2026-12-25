#!/usr/bin/env python3
"""qctl v3.1 — Lean Priority Task Scheduler & Dynamic Batcher over untouched launchkit."""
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
PINNED_KIT_SUMS_DEFAULT = "59c9fcfce6edbf8656733884fb182fd99dbc979cf051e2bee84e0c96a587fdde"
LANES = ("express", "standard", "strict")
DEFAULT_REQUIRE_OWNER_PATHS = [
    "hooks/",
    "audit/",
    "proof/",
    "bin/qctl",
    "src/qctl/",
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
DEFAULT_ALLOWED_RUNNER_MODELS = ["grok-4.7", "grok-4.7-fast", "grok-4.7-xhigh-fast", "cheap", "balanced", "smart"]
ALLOWED_RUNNER_THINKING = ("low", "medium", "high", "xhigh")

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
            default_code = pathlib.Path(__file__).resolve().parents[1]
            self.code_root = (
                code_root or pathlib.Path(os.environ.get("QCTL_CODE_ROOT", str(default_code)))
            ).resolve()
            self.var_dir = (
                var_dir or pathlib.Path(os.environ.get("QCTL_VAR_DIR", "/var/lib/qctl"))
            ).resolve()
            self.sync_dir = (
                sync_dir or pathlib.Path(os.environ.get("QCTL_SYNC_DIR", "/home/syncer/Sync/qctl"))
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
            os.environ.get("QCTL_OWNER_KEY", "/root/.config/qctl/qctl_owner.key")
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
            "allowed_runner_models": list(DEFAULT_ALLOWED_RUNNER_MODELS),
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
        try:
            if self.owner_key_path.is_file():
                return self.owner_key_path.read_bytes().strip()
        except PermissionError:
            pass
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

__all__ = ['TAG_RE', 'SLUG_RE', 'WID_RE', 'CTRL_RE', 'PINNED_KIT_SUMS_DEFAULT', 'LANES', 'DEFAULT_REQUIRE_OWNER_PATHS', 'DEFAULT_AUTO_APPROVE', 'DEFAULT_ALLOWED_RUNNER_MODELS', 'ALLOWED_RUNNER_THINKING', 'READONLY_GIT_SUBCMDS', '_VAR_TMP_ORPHAN_PREFIXES', '_INFRA_MARKERS', 'utc_now', 'utc_iso', 'utc_stamp', 'parse_iso', 'sha256_bytes', 'sha256_file', 'atomic_write', 'append_jsonl', 'has_ctrl', 'validate_scope_entry', '_scope_components', 'scope_touches_sensitive', 'merged_owner_paths', 'resolve_admission_lane', 'scopes_disjoint', 'profile_rules', 'compute_task_sha256', 'QueueContext', 'QueueLock']
