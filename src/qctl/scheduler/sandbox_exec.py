"""Root-side disposable clone + systemd-run worker sandbox for qctl waves."""
from __future__ import annotations

import os
import pwd
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional
WORKER_HOME = Path("/var/lib/qctl-worker")
WAVES_ROOT = WORKER_HOME / "waves"
HOOKS_PATH = "/root/atools/hooks"
INACCESSIBLE_CANDIDATES = (
    "/home",
    "/root/atools/.git",
    "/var/lib/qctl",
    "/var/log/atools",
    "/var/log/abash",
    "/srv/git",
)
_WORKER_ENV_STATIC = {
    "HOME": "/var/lib/qctl-worker",
    "S3_HOME": "/var/lib/qctl-worker",
    "XDG_CONFIG_HOME": "/var/lib/qctl-worker/.config",
    "GROK_HOME": "/var/lib/qctl-worker/.grok",
    "HOOKDIR": HOOKS_PATH,
    "ATOOLS_ENV_FILE": "/etc/qctl/qrunner.env",
    "ATOOLS_CONFIG": "/var/lib/qctl-worker/.atools/arouter/config.json",
    "ATOOLS_SESSIONS_ROOT": "/var/lib/qctl-worker/sessions",
    "ATOOLS_LOG_DIR": "/var/lib/qctl-worker/sessions",
    "ATOOLS_TELEGRAM_AUDIT_LOG": "/var/lib/qctl-worker/sessions/telegram_wiretap.jsonl",
    "SHELL": "/bin/bash",
    "TMUX_TMPDIR": "/var/lib/qctl-worker/tmux",
    "SCRATCH_ROOT": "/var/lib/qctl-worker/scratch",
    "CARGO_TARGET_DIR": "/var/lib/qctl-worker/cargo-target",
    "CARGO_TARGET_DIR_LOCKED": "1",
    "CARGO_HOME": "/var/lib/qctl-worker/cargo-home",
    "SCCACHE_DIR": "/var/lib/qctl-worker/sccache",
    "HEAVY_LOCK": "/tmp/atools-heavy.lock",
    "CAMPAIGN_NOTIFY": "none",
    "DETACH": "0",
    "GO": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
}


def _ensure_worker_home_layout(uid: int, gid: int) -> None:
    WORKER_HOME.mkdir(parents=True, exist_ok=True)
    os.chmod(WORKER_HOME, 0o750)
    os.chown(WORKER_HOME, 0, gid)
    for name in ("cargo-target", "cargo-home", "sccache", "scratch", "sessions", "tmux", ".grok", ".cache"):
        _mkdir_owned(WORKER_HOME / name, 0o700, uid, gid)
    cfg = WORKER_HOME / ".config"
    if not cfg.exists():
        _mkdir_owned(cfg, 0o750, uid, gid)


def _validate_qrunner_env_file(env_path: Path = Path("/etc/qctl/qrunner.env")) -> None:
    try:
        if not env_path.is_file() or not os.access(env_path, os.R_OK):
            return
        text = env_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    for raw in text.splitlines():
        ln = raw.strip()
        if not ln or ln.startswith("#") or "=" not in ln:
            continue
        key = ln.split("=", 1)[0].strip()
        if key and not key.endswith(("_API_KEY", "_TOKEN")):
            raise RuntimeError(f"forbidden non-secret key in {env_path}: {key}")


def resolve_worker_user(limits: Dict[str, Any]) -> str:
    worker_user = str(limits.get("worker_user") or "").strip()
    if worker_user in ("root", "0"):
        raise ValueError("worker_user must not be root or 0")
    if not worker_user:
        raise ValueError("worker_user is empty")
    return worker_user


def inaccessible_paths() -> List[str]:
    return [p for p in INACCESSIBLE_CANDIDATES if os.path.lexists(p)]


def _git_env() -> Dict[str, str]:
    env = dict(os.environ)
    env.pop("ATOOLS_ALLOW_PUSH", None)
    env.pop("ATOOLS_ALLOW_MAIN", None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _run_git(args: List[str], cwd: Optional[str] = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=_git_env())


def _chown_tree(path: Path, uid: int, gid: int) -> None:
    os.chown(path, uid, gid, follow_symlinks=False)
    if path.is_dir() and not path.is_symlink():
        for root, dirs, files in os.walk(path, followlinks=False):
            for name in dirs + files:
                os.chown(os.path.join(root, name), uid, gid, follow_symlinks=False)


def _mkdir_owned(path: Path, mode: int, uid: int, gid: int) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, mode)
    os.chown(path, uid, gid)


def wave_dir_for(wave_id: str) -> Path:
    return WAVES_ROOT / wave_id


def prepare_wave_envelope(wave_id: str, worker_user: str, meta: Dict[str, Any]) -> Path:
    pw = pwd.getpwnam(worker_user)
    uid, gid = pw.pw_uid, pw.pw_gid
    _validate_qrunner_env_file()
    _ensure_worker_home_layout(uid, gid)
    if os.geteuid() == 0:
        from qctl.role_config import sync_arouter_tier_config
        from qctl.scheduler.auth_sync import sync_worker_grok_auth
        sync_arouter_tier_config(gid=gid)
        sync_worker_grok_auth(worker_user=worker_user, dst_home=WORKER_HOME)
    WAVES_ROOT.mkdir(parents=True, exist_ok=True)
    os.chmod(WAVES_ROOT, 0o755)
    os.chown(WAVES_ROOT, 0, 0)
    wave_dir = wave_dir_for(wave_id)
    if wave_dir.exists():
        shutil.rmtree(wave_dir)
    _mkdir_owned(wave_dir, 0o755, 0, 0)
    camp = wave_dir / "camp"
    _mkdir_owned(camp, 0o755, 0, 0)
    for rel in ("work", "work/repo", "export", "locks", f"camp/output/{wave_id}", "camp/run", "camp/bundles"):
        _mkdir_owned(wave_dir / rel, 0o750, uid, gid)
    src_camp = Path(meta["wave_camp_dir"])
    prompts = camp / "prompts"
    checks = camp / "checks"
    _mkdir_owned(prompts, 0o750, 0, gid)
    _mkdir_owned(checks, 0o750, 0, gid)
    if (src_camp / "manifest.tsv").is_file():
        shutil.copyfile(src_camp / "manifest.tsv", camp / "manifest.tsv")
        os.chmod(camp / "manifest.tsv", 0o444)
        os.chown(camp / "manifest.tsv", 0, gid)
    if (src_camp / "prompts").is_dir():
        for src in (src_camp / "prompts").glob("*.md"):
            dst = prompts / src.name
            shutil.copyfile(src, dst)
            os.chmod(dst, 0o444)
            os.chown(dst, 0, gid)
    if (src_camp / "checks").is_dir():
        for src in (src_camp / "checks").glob("*.sh"):
            dst = checks / src.name
            shutil.copyfile(src, dst)
            os.chmod(dst, 0o550)
            os.chown(dst, 0, gid)
    _clone_disposable(str(meta["repo"]), wave_dir / "work" / "repo", str(meta["base_ref"]), str(meta["base_sha"]), uid, gid)
    _write_wrapper(wave_dir)
    return wave_dir


def _clone_disposable(canonical: str, dest: Path, base_ref: str, base_sha: str, uid: int, gid: int) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    cloned = _run_git(["clone", "--quiet", "--no-hardlinks", canonical, str(dest)])
    if cloned.returncode != 0:
        raise RuntimeError(f"clone failed: {cloned.stderr.strip()}")
    for key, val in (("remote.origin.url", "/dev/null"), ("remote.origin.pushurl", "blocked://no-push")):
        _run_git(["-C", str(dest), "config", key, val])
    refs = _run_git(["-C", str(dest), "for-each-ref", "--format=%(refname)", "refs/remotes/origin"])
    for ref in (refs.stdout or "").splitlines():
        if ref.strip():
            _run_git(["-C", str(dest), "update-ref", "-d", ref.strip()])
    # Checkout before installing canonical hooks so BASE_REF=main is not refused.
    checked = _run_git(["-C", str(dest), "-c", "core.hooksPath=/dev/null", "checkout", "-q", "-B", base_ref, base_sha])
    if checked.returncode != 0:
        raise RuntimeError(f"checkout failed: {checked.stderr.strip()}")
    for key, val in (("core.hooksPath", HOOKS_PATH), ("atools.guardMain", "true")):
        _run_git(["-C", str(dest), "config", key, val])
    os.chmod(dest, 0o750)
    _chown_tree(dest, uid, gid)


def wrapper_script() -> str:
    return r"""#!/usr/bin/env bash
set -u
rc=0
if [ "${QCTL_PRUNE_IDLE:-0}" = "1" ] && [ -d /var/lib/qctl-worker/sessions ] && [ ! -L /var/lib/qctl-worker/sessions ]; then
  while IFS= read -r d || [ -n "${d:-}" ]; do
    [ -n "${d:-}" ] || continue
    if [ -f "$d/exit.code" ] || [ -f "${d}.exit" ]; then
      rm -rf -- "$d"
    fi
  done < <(find /var/lib/qctl-worker/sessions -mindepth 1 -maxdepth 1 -type d ! -type l -mtime +1 2>/dev/null)
fi
bash "$KIT/campaign.sh" "$CAMP_DIR" || rc=$?
if [ -f "$CAMP_DIR/manifest.tsv" ]; then
  while IFS=$'\t' read -r id slug _paths _prompt _verify _mode _extra || [ -n "${id:-}" ]; do
    [ -z "${id:-}" ] && continue
    [[ "$id" == \#* ]] && continue
    br="wip/qctl-${id}-${slug}"
    if git -C "$REPO" show-ref --verify --quiet "refs/heads/${br}"; then
      git -C "$REPO" bundle create "$EXPORT_DIR/${id}.bundle" "$BASE_SHA..refs/heads/${br}" || true
    fi
  done < "$CAMP_DIR/manifest.tsv"
fi
exit "$rc"
"""


def _write_wrapper(wave_dir: Path) -> Path:
    path = wave_dir / "worker_run.sh"
    path.write_text(wrapper_script(), encoding="utf-8")
    os.chmod(path, 0o555)
    os.chown(path, 0, 0)
    return path


def worker_env(
    wave_id: str,
    wave_dir: Path,
    meta: Dict[str, Any],
    kit_dir: Path,
    limits: Dict[str, Any] | None = None,
) -> Dict[str, str]:
    env = dict(_WORKER_ENV_STATIC)
    env.update({
        "KIT": str(kit_dir),
        "CAMP_DIR": str(wave_dir / "camp"),
        "CAMPAIGN_LOCK": str(wave_dir / "locks" / "camp.lock"),
        "REPO": str(wave_dir / "work" / "repo"),
        "OUT_DIR": str(wave_dir / "camp" / "output" / wave_id),
        "S3RUN": str(wave_dir / "camp" / "run"),
        "EXPORT_DIR": str(wave_dir / "export"),
        "BASE_REF": str(meta["base_ref"]),
        "BASE_SHA": str(meta["base_sha"]),
        "WAVE_LANE": str(meta.get("lane", "standard")),
        "MAXPAR": str(meta.get("maxpar", 1)),
        "PROFILE": str(meta.get("profile", "python-actl")),
    })
    if meta.get("runner_symbol") and meta.get("runner_glyph"):
        env["RUNNER_SYMBOL"] = str(meta["runner_symbol"])
        env["RUNNER_GLYPH"] = str(meta["runner_glyph"])
    from qctl.role_config import role_env_defaults
    role_cfg = (
        meta.get("role_limits")
        or ({"roles": meta.get("roles")} if meta.get("roles") else None)
        or limits
        or {}
    )
    env.update(role_env_defaults(role_cfg))
    for key, val in (meta.get("env_overrides") or {}).items():
        if key in ("RUNNER_WAIT", "MAXRERUN"):
            env[key] = str(val)
        elif key == "RUNNER_MODEL" and isinstance(val, str) and bool(val) and "\n" not in val and "\r" not in val and re.fullmatch(r"[A-Za-z0-9._:-]+", val):
            env[key] = val
        elif key == "RUNNER_THINKING" and isinstance(val, str) and val in ("low", "medium", "high", "xhigh"):
            env[key] = val
    env.pop("ATOOLS_SESSION_DIR", None)
    prune_idle = meta.get("prune_idle")
    if prune_idle is True or prune_idle == 1 or str(prune_idle or "").lower() in ("1", "true"):
        env["QCTL_PRUNE_IDLE"] = "1"
    return {k: v for k, v in env.items() if not str(k).startswith("ATOOLS_ALLOW_")}


def runtime_max_sec(meta: Dict[str, Any], limits: Dict[str, Any]) -> int:
    overrides = meta.get("env_overrides") or {}
    try:
        rwait = max(60, int(overrides.get("RUNNER_WAIT") or 3600))
    except (TypeError, ValueError):
        rwait = 3600
    try:
        floor = max(60, int(limits.get("worker_runtime_max_sec") or 10800))
    except (TypeError, ValueError):
        floor = 10800
    n_tasks = max(1, len(meta.get("task_ids") or [1]))
    return min(43200, max(floor, n_tasks * rwait + 1800))


def build_systemd_run_argv(
    wave_id: str,
    worker_user: str,
    wave_dir: Path,
    env: Dict[str, str],
    runtime_sec: int,
) -> List[str]:
    argv = [
        "systemd-run",
        f"--unit=qctl-wave-{wave_id}",
        "--wait",
        "--pipe",
        "--collect",
        "-p", "Type=exec",
        "-p", f"User={worker_user}",
        "-p", f"Group={worker_user}",
        "-p", "KillMode=control-group",
        "-p", "MemoryAccounting=yes",
        "-p", "OOMScoreAdjust=200",
        "-p", "MemoryHigh=2000M",
        "-p", "MemoryMax=2400M",
        "-p", "TasksMax=1024",
        "-p", "EnvironmentFile=-/etc/qctl/qrunner.env",
        "-p", f"RuntimeMaxSec={runtime_sec}",
        "-p", "NoNewPrivileges=yes",
        "-p", "CapabilityBoundingSet=",
        "-p", "AmbientCapabilities=",
        "-p", "ProtectSystem=strict",
        "-p", "PrivateTmp=yes",
        "-p", "PrivateDevices=yes",
        "-p", "ProtectKernelTunables=yes",
        "-p", "ProtectControlGroups=yes",
        "-p", "ProtectProc=invisible",
        "-p", "RestrictSUIDSGID=yes",
        "-p", "RestrictNamespaces=yes",
        "-p", "TemporaryFileSystem=/root:ro",
        "-p", "BindReadOnlyPaths=/root/atools:/root/atools",
    ]
    blocked = inaccessible_paths()
    if blocked:
        argv.extend(["-p", "InaccessiblePaths=" + " ".join(blocked)])
    argv.extend([
        "-p", "ReadWritePaths=/var/lib/qctl-worker /run/atools-locks",
        "-p", "BindPaths=/run/atools-locks/atools-heavy.lock:/tmp/atools-heavy.lock",
        "-p", "BindPaths=/run/atools-locks/atools-cargo.lock:/tmp/atools-cargo.lock",
        "-p", "BindPaths=/run/atools-locks/atools-git-wt.lock:/tmp/atools-git-wt.lock",
        "-p", f"WorkingDirectory={wave_dir / 'camp'}",
    ])
    for key, val in env.items():
        if str(key).startswith("ATOOLS_ALLOW_"):
            continue
        argv.append(f"--setenv={key}={val}")
    argv.extend(["--", "bash", str(wave_dir / "worker_run.sh")])
    return argv


def run_sandboxed_wave(ctx: Any, wave_id: str, meta: Dict[str, Any], limits: Dict[str, Any]) -> int:
    worker_user = resolve_worker_user(limits)
    wave_dir = prepare_wave_envelope(wave_id, worker_user, meta)
    env = worker_env(wave_id, wave_dir, meta, Path(ctx.kit_dir), limits=limits)
    argv = build_systemd_run_argv(wave_id, worker_user, wave_dir, env, runtime_max_sec(meta, limits))
    proc = subprocess.run(argv, stdin=subprocess.DEVNULL)
    rc = int(proc.returncode)
    from qctl.scheduler.import_gate import import_wave_outputs
    return import_wave_outputs(ctx, wave_id, meta, limits, rc)
