"""Root-only live systemd-run smoke for qrunner python-actl and rust-w7 waves."""
from __future__ import annotations

import json
import os
import pwd
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from qctl.scheduler.core import QueueContext, atomic_write
from qctl.scheduler import sandbox_exec

pytestmark = pytest.mark.skipif(os.geteuid() != 0, reason="live systemd sandbox requires root")

REPO_ROOT = Path(__file__).resolve().parents[2]
FAKE_AROUTER = textwrap.dedent(
    """\
    #!/usr/bin/env bash
    set -eu
    label=""; role=""; while [ $# -gt 0 ]; do
      case "$1" in --label) label=$2; shift 2 ;; --role) role=$2; shift 2 ;; *) shift ;; esac
    done
    root=${ATOOLS_SESSIONS_ROOT:?}; mkdir -p "$root/$label"
    printf '{"id":"%s","label":"%s"}\\n' "$label" "$label" > "$root/$label/meta.json"
    probe=${SCRATCH_ROOT:-/var/lib/qctl-worker/scratch}/live-probe.txt
    { echo "uid=$(id -u)"; echo "model=${RUNNER_MODEL-}"; echo "cargo=${CARGO_TARGET_DIR-}";
      echo "root_ok=$( [ -r /root ] && echo 1 || echo 0 )"; echo "qctl_ok=$( [ -r /var/lib/qctl ] && echo 1 || echo 0 )";
      for d in cargo-target cargo-home sccache scratch; do echo "$d=$( [ -w /var/lib/qctl-worker/$d ] && echo 1 || echo 0 )"; done
    } > "$probe"
    if [ "$role" != verifier ]; then
      src=${LIVE_EDIT_PATH:-src/live.py}; mkdir -p "$(dirname "$src")"
      printf 'VALUE = 1\\n' > "$src"; git add "$src"
      git commit -qm "$(printf 'feat(live): add sandbox smoke file (%s)\\n\\nWhy: live qrunner smoke.\\n\\nWhat changed:\\n- %s: add smoke file\\n\\nResult: import gate accepts the commit.\\n' "${LIVE_TASK_ID:-WI-LIVE-PY}" "$src")"
    fi
    echo 0 > "$root/$label/exit.code"
    """
)


def _git(repo: Path, *args: str) -> str:
    env = dict(os.environ, GIT_AUTHOR_NAME="live", GIT_AUTHOR_EMAIL="live@local", GIT_COMMITTER_NAME="live", GIT_COMMITTER_EMAIL="live@local", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
    subprocess.run(["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True, env=env)
    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()


def _init_repo(repo: Path) -> str:
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    (repo / "src").mkdir()
    (repo / "src" / "live.py").write_text("VALUE = 0\n", encoding="utf-8")
    (repo / "src" / "rustlive.rs").write_text("fn main() {}\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    return _git(repo, "rev-parse", "HEAD")


def _stage_camp(camp: Path, task_id: str, slug: str, path: str) -> None:
    (camp / "prompts").mkdir(parents=True)
    (camp / "checks").mkdir(parents=True)
    (camp / "prompts" / f"{task_id}.md").write_text(f"Implement {{{{TAG}}}} in {path}\n", encoding="utf-8")
    chk = camp / "checks" / f"{task_id}.sh"
    chk.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    chk.chmod(0o755)
    (camp / "manifest.tsv").write_text(f"{task_id}\t{slug}\t{path}\tprompts/{task_id}.md\ttrue\tdefault\n", encoding="utf-8")


def _run_profile_wave(tmp_path: Path, monkeypatch, profile: str, task_id: str, slug: str, path: str, maxpar: int) -> None:
    qrunner = pwd.getpwnam("qrunner")
    repo = tmp_path / f"repo-{profile}"
    base = _init_repo(repo)
    var = tmp_path / f"var-{profile}"
    sync = tmp_path / f"sync-{profile}"
    monkeypatch.setenv("QCTL_VAR_DIR", str(var))
    monkeypatch.setenv("QCTL_SYNC_DIR", str(sync))
    monkeypatch.delenv("QCTL_ROOT", raising=False)
    ctx = QueueContext(code_root=REPO_ROOT / "src" / "qctl", var_dir=var, sync_dir=sync)
    ctx.ensure_dirs()
    limits = ctx.load_limits()
    limits.update({"worker_user": "qrunner", "allowed_repos": [str(repo)], "min_mem_mb": 1, "min_disk_var_tmp_mb": 1})
    atomic_write(ctx.limits_path, json.dumps(limits) + "\n")
    wave_id = f"wave-live-{profile}"
    camp = ctx.campaigns_dir / "_waves" / wave_id
    _stage_camp(camp, task_id, slug, path)
    bindir = Path("/var/lib/qctl-worker/scratch/live-arouter-bin")
    bindir.mkdir(parents=True, exist_ok=True)
    os.chown(bindir, qrunner.pw_uid, qrunner.pw_gid)
    arouter = bindir / "arouter"
    arouter.write_text(FAKE_AROUTER, encoding="utf-8")
    arouter.chmod(0o755)
    os.chown(arouter, qrunner.pw_uid, qrunner.pw_gid)
    real_env = sandbox_exec.worker_env

    def _env(wid, wave_dir, meta, kit_dir):
        env = real_env(wid, wave_dir, meta, kit_dir)
        env["LAUNCHKIT_PATH_PREFIX"] = str(bindir)
        env["LIVE_TASK_ID"] = task_id
        env["LIVE_EDIT_PATH"] = path
        env["RUNNER_WAIT"] = "60"
        env["MAXRERUN"] = "0"
        return env

    monkeypatch.setattr(sandbox_exec, "worker_env", _env)
    task = {
        "id": task_id, "slug": slug, "repo": str(repo), "base_ref": "main", "profile": profile,
        "allowed_paths": path, "lane": "express", "task_sha256": "0" * 64, "wave_id": wave_id,
    }
    atomic_write(ctx.pool_path, json.dumps(task) + "\n")
    meta = {
        "wave_id": wave_id, "wave_camp_dir": str(camp), "out_dir": str(camp / "output" / wave_id),
        "repo": str(repo), "base_ref": "main", "base_sha": base, "profile": profile, "lane": "express",
        "maxpar": maxpar, "env_overrides": {"RUNNER_MODEL": "grok-4.7", "RUNNER_WAIT": "60", "MAXRERUN": "0"},
        "task_ids": [task_id], "runner_symbol": "t", "runner_glyph": "x",
    }
    Path(meta["out_dir"]).mkdir(parents=True, exist_ok=True)
    rc = sandbox_exec.run_sandboxed_wave(ctx, wave_id, meta, limits)
    probe = Path("/var/lib/qctl-worker/scratch/live-probe.txt")
    assert probe.is_file(), f"missing worker probe; rc={rc}"
    data = dict(line.split("=", 1) for line in probe.read_text(encoding="utf-8").splitlines() if "=" in line)
    assert data["uid"] == str(qrunner.pw_uid)
    assert data["root_ok"] == "0" and data["qctl_ok"] == "0"
    assert data["cargo-target"] == data["cargo-home"] == data["sccache"] == data["scratch"] == "1"
    assert data["cargo"].startswith("/var/lib/qctl-worker/cargo-target")
    assert data["model"] == "grok-4.7"
    clean = subprocess.run(
        ["bash", "-c", f'source "{REPO_ROOT / "src/qctl/launchkit/profiles/python-actl.sh"}"; d=$(mktemp -d); git -C "$d" init -q -b main; echo x > "$d/f"; git -C "$d" add f; cd "$d" && _python_actl_clean_exec git commit -qm clean'],
        capture_output=True, text=True,
    )
    assert clean.returncode == 0, clean.stdout + clean.stderr
    branch = f"wip/qctl-{task_id}-{slug}"
    imported = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", branch], capture_output=True, text=True)
    assert rc == 0, (camp / "output" / wave_id / "RESULT.tsv").read_text(encoding="utf-8") if (camp / "output" / wave_id / "RESULT.tsv").is_file() else rc
    assert imported.returncode == 0, imported.stderr
    shutil.rmtree(sandbox_exec.wave_dir_for(wave_id), ignore_errors=True)


def test_live_python_actl_sandboxed_wave(tmp_path, monkeypatch):
    _run_profile_wave(tmp_path, monkeypatch, "python-actl", "WI-LIVE-PY", "py", "src/live.py", 1)


def test_live_rust_w7_sandboxed_wave(tmp_path, monkeypatch):
    _run_profile_wave(tmp_path, monkeypatch, "rust-w7", "WI-LIVE-RS", "rs", "src/rustlive.rs", 2)
