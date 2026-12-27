"""WI-QCTL_ISO-5 hardening tests: real QueueContext HMAC, scope ingress, fail-closed import gate."""
from __future__ import annotations

import hashlib
import json
import pathlib
import subprocess
import sys

import pytest

THIS_DIR = pathlib.Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

from qctl import foreman_lint
from qctl.scheduler import import_gate, sandbox_exec
from qctl.scheduler.admit import ingest_inbox_locked
from qctl.scheduler.core import QueueContext, atomic_write
from test_qctl_worker_sandbox import (
    BRANCH,
    COMMIT_MSG,
    HOOKS,
    REPO_ROOT,
    TASK_ID,
    WAVE_ID,
    WORKER,
    _bundle,
    _commit_on_branch,
    _Ctx,
    _git,
    _import_setup,
    _init_repo,
    _stage_worker,
    _task,
)


@pytest.fixture
def waves_root(tmp_path, monkeypatch):
    root = tmp_path / "waves"
    root.mkdir()
    monkeypatch.setattr(sandbox_exec, "WAVES_ROOT", root)
    monkeypatch.setattr(sandbox_exec, "WORKER_HOME", tmp_path)
    return root


def test_import_gate_owner_hmac_and_bundle_scope_against_real_queue_context(tmp_path, waves_root, monkeypatch):
    monkeypatch.setenv("QCTL_OWNER_KEY", str(tmp_path / "owner.key"))
    repo = tmp_path / "canonical"
    _init_repo(repo)
    (repo / "src" / "qctl").mkdir(parents=True)
    (repo / "src" / "qctl" / "x.py").write_text("x = 0\n", encoding="utf-8")
    _git(repo, "add", "src/qctl/x.py")
    _git(repo, "commit", "-m", "seed sensitive path")
    base = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "branch", "wip/train-iso5", base)

    qroot = tmp_path / "qctl_root"
    ctx = QueueContext(root=qroot, code_root=REPO_ROOT / "src" / "qctl")
    limits = ctx.load_limits()
    limits.update({
        "allowed_repos": [str(repo)],
        "allowed_profiles": ["python-actl"],
        "worker_user": "qrunner",
        "allow_bot_bundles": True,
        "auto_approve": {
            "enabled": True,
            "daily_budget_tasks": 10,
            "max_backlog_sec": 3600,
            "max_est_sec": 1200,
            "max_reruns": 2,
            "max_runner_wait_sec": 3600,
        },
    })
    atomic_write(ctx.limits_path, json.dumps(limits), 0o600)

    def _drop_bundle(wid: str, allowed_paths: str, lane: str = "standard", profile: str = "python-actl") -> str:
        bdir = ctx.inbox_dir / f"{wid}.bundle"
        (bdir / "prompts").mkdir(parents=True)
        (bdir / "checks").mkdir()
        pbytes = b"Prompt for {{TAG}}\n"
        cbytes = b"#!/usr/bin/env bash\n# abash-class: read-only\ntrue\n"
        tid = f"WI-{wid.upper().replace('_', '-')}"
        wl = {
            "schema_version": 3,
            "action": "submit",
            "workload_id": wid,
            "repo": str(repo),
            "base_ref": "wip/train-iso5",
            "profile": profile,
            "submitted_by": {"provider": "gemini", "session": "iso5", "symbol": "note"},
            "tasks": [{
                "id": tid,
                "slug": "sens",
                "allowed_paths": allowed_paths,
                "lane": lane,
                "mode": "refactor",
                "est_sec": 120,
                "prompt": "prompts/p.md",
                "check": "checks/c.sh",
                "verify": "true",
            }],
        }
        wbytes = json.dumps(wl).encode("utf-8")
        (bdir / "workload.json").write_bytes(wbytes)
        (bdir / "prompts" / "p.md").write_bytes(pbytes)
        (bdir / "checks" / "c.sh").write_bytes(cbytes)
        man = "\n".join([
            f"{hashlib.sha256(cbytes).hexdigest()}  checks/c.sh",
            f"{hashlib.sha256(pbytes).hexdigest()}  prompts/p.md",
            f"{hashlib.sha256(wbytes).hexdigest()}  workload.json",
            "",
        ])
        (bdir / "MANIFEST.sha256").write_text(man, encoding="utf-8")
        return tid

    # 1) Bundle ingress rejects scope-widening (.., absolute, glob, directory in python-actl, unknown profile)
    for idx, (bad_scope, bad_prof) in enumerate([
        ("../etc/passwd", "python-actl"),
        ("/etc/passwd", "python-actl"),
        ("src/*.py", "python-actl"),
        ("src/qctl/", "python-actl"),
        ("src/demo.py", "untrusted-prof"),
    ]):
        pool, hist = [], []
        _drop_bundle(f"badscope_{idx}", bad_scope, profile=bad_prof)
        msgs = ingest_inbox_locked(ctx, pool, hist, limits)
        assert pool == [], f"scope widening accepted: {bad_scope} / {bad_prof} -> {msgs}"

    # 2) Sensitive path in non-strict bundle is auto-forced to lane="strict", NOT auto-approved,
    #    and fails import without an Owner HMAC marker.
    pool, hist = [], []
    tid_std = _drop_bundle("sens_std", "src/qctl/x.py", lane="standard")
    ingest_inbox_locked(ctx, pool, hist, limits)
    assert len(pool) == 1
    assert pool[0]["requested_lane"] == "standard"
    assert pool[0]["lane"] == "strict"
    assert pool[0]["state"] == "awaiting_ok"
    pool[0]["wave_id"] = WAVE_ID
    ctx.save_pool(pool)

    worker_repo = tmp_path / "w_sens"
    subprocess.run(["git", "clone", "--quiet", str(repo), str(worker_repo)], check=True)
    _git(worker_repo, "config", "core.hooksPath", str(HOOKS))
    br_std = f"wip/qctl-{tid_std}-sens"
    msg_std = COMMIT_MSG.replace(TASK_ID, tid_std).replace("src/demo.py", "src/qctl/x.py")
    _commit_on_branch(worker_repo, br_std, "src/qctl/x.py", "x = 1\n", msg=msg_std)
    wave_dir = _stage_worker(
        waves_root,
        f"tag\tfanout\tgate\tbranch\tsha\treason\n{tid_std}\tAPPROVE\tPASS\t{br_std}\tdeadbeef\t\n",
    )
    _bundle(worker_repo, wave_dir / "export" / f"{tid_std}.bundle", base, branch=br_std)
    meta = {"out_dir": str(tmp_path / "out_nomarker"), "repo": str(repo), "base_ref": "wip/train-iso5", "base_sha": base, "profile": "python-actl"}

    # Strict lane without marker fails closed (rc=13, owner_path)
    assert import_gate.import_wave_outputs(ctx, WAVE_ID, meta, limits, 0) == 13
    assert "owner_path" in (pathlib.Path(meta["out_dir"]) / "RESULT.tsv").read_text(encoding="utf-8")

    # Non-strict pool row touching owner_paths fails closed EVEN WITH a signed marker
    pool[0]["lane"] = "standard"
    ctx.save_pool(pool)
    atomic_write(ctx.owner_ok_dir / f"{tid_std}.sha256", ctx.sign_approval(tid_std, pool[0]["task_sha256"]), 0o600)
    meta["out_dir"] = str(tmp_path / "out_std_forced")
    assert import_gate.import_wave_outputs(ctx, WAVE_ID, meta, limits, 0) == 13
    assert "owner_path" in (pathlib.Path(meta["out_dir"]) / "RESULT.tsv").read_text(encoding="utf-8")

    # Tuple truthy trap (False, reason) and tampered task_sha256 marker both fail closed
    pool[0]["lane"] = "strict"
    ctx.save_pool(pool)
    tuple_ctx = _Ctx(pool, marker_result=(False, "denied_tuple"))
    meta["out_dir"] = str(tmp_path / "out_tuple")
    assert import_gate.import_wave_outputs(tuple_ctx, WAVE_ID, meta, limits, 0) == 13

    atomic_write(ctx.owner_ok_dir / f"{tid_std}.sha256", ctx.sign_approval(tid_std, "0" * 64), 0o600)
    meta["out_dir"] = str(tmp_path / "out_badsha")
    assert import_gate.import_wave_outputs(ctx, WAVE_ID, meta, limits, 0) == 13

    # 3) Strict lane WITH exact real QueueContext HMAC marker succeeds
    atomic_write(ctx.owner_ok_dir / f"{tid_std}.sha256", ctx.sign_approval(tid_std, pool[0]["task_sha256"]), 0o600)
    meta["out_dir"] = str(tmp_path / "out_strict_ok")
    assert import_gate.import_wave_outputs(ctx, WAVE_ID, meta, limits, 0) == 0
    assert _git(repo, "rev-parse", "--verify", br_std).returncode == 0

    # 4) foreman_lint resets ALLOWED_LINES across runs
    s1 = tmp_path / "s1.sh"
    s2 = tmp_path / "s2.sh"
    s1.write_text("#!/bin/bash\n# abash-class: read-only\necho hi # lint-allow: demo\n", encoding="utf-8")
    s2.write_text("#!/bin/bash\n# abash-class: read-only\necho clean\n", encoding="utf-8")
    assert foreman_lint.lint(str(s1)) == [] and len(foreman_lint.ALLOWED_LINES) == 1
    assert foreman_lint.lint(str(s2)) == [] and foreman_lint.ALLOWED_LINES == []


def test_import_gate_fails_closed_on_nul_or_invalid_utf8_and_bad_ref_and_git_env(tmp_path, waves_root, monkeypatch):
    # 1) NUL byte in worker log fails wave closed (rc=13, corrupt_artifact, blocked MERGE_PLAN)
    repo, base, wave_dir, out_dir, meta, ctx = _import_setup(tmp_path / "nul", waves_root)
    (wave_dir / "camp" / "output" / WAVE_ID / "REPORT.txt").write_bytes(b"integration: PASS\x00hidden\n")
    rc = import_gate.import_wave_outputs(ctx, WAVE_ID, meta, {}, 0)
    assert rc == 13
    assert "corrupt_artifact" in (out_dir / "RESULT.tsv").read_text(encoding="utf-8")
    assert "exit 1" in (out_dir / "MERGE_PLAN.sh").read_text(encoding="utf-8")
    assert not (wave_dir / "repo").exists()

    # 2) Invalid UTF-8 in RESULT.tsv fails wave closed (never falls back to stale/default pass)
    waves2 = tmp_path / "waves2"
    waves2.mkdir()
    monkeypatch.setattr(sandbox_exec, "WAVES_ROOT", waves2)
    repo2, base2, wave_dir2, out_dir2, meta2, ctx2 = _import_setup(tmp_path / "utf8", waves2)
    (wave_dir2 / "camp" / "output" / WAVE_ID / "RESULT.tsv").write_bytes(b"tag\tfanout\n\xff\xfe")
    rc2 = import_gate.import_wave_outputs(ctx2, WAVE_ID, meta2, {}, 0)
    assert rc2 == 13
    assert "corrupt_artifact" in (out_dir2 / "RESULT.tsv").read_text(encoding="utf-8")
    assert _git(repo2, "rev-parse", "--verify", BRANCH, check=False).returncode != 0

    # 3) bad_ref_format caught per-task (rc=13, does not crash sibling cleanup or MERGE_PLAN)
    waves3 = tmp_path / "waves3"
    waves3.mkdir()
    monkeypatch.setattr(sandbox_exec, "WAVES_ROOT", waves3)
    repo3, base3, wave_dir3, out_dir3, meta3, _ = _import_setup(tmp_path / "badref", waves3)
    bad_ctx = _Ctx([_task(repo=str(repo3), slug="bad..slug")])
    rc3 = import_gate.import_wave_outputs(bad_ctx, WAVE_ID, meta3, {}, 0)
    assert rc3 == 13
    assert "bad_ref_format" in (out_dir3 / "RESULT.tsv").read_text(encoding="utf-8")
    assert (out_dir3 / "MERGE_PLAN.sh").is_file()
    assert not (wave_dir3 / "repo").exists()

    # 4) Hostile GIT_* and ATOOLS_ALLOW_* env vars are stripped in _git() and _commit_msg_ok()
    waves4 = tmp_path / "waves4"
    waves4.mkdir()
    monkeypatch.setattr(sandbox_exec, "WAVES_ROOT", waves4)
    repo4, base4, wave_dir4, out_dir4, meta4, ctx4 = _import_setup(tmp_path / "gitenv", waves4)
    pwn = tmp_path / "pwn_git_env"
    monkeypatch.setenv("GIT_DIR", "/nonexistent/hostile.git")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.fsmonitor")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", f"touch {pwn}")
    assert import_gate.import_wave_outputs(ctx4, WAVE_ID, meta4, {}, 0) == 0
    assert not pwn.exists()


def test_systemd_run_failure_fails_closed_without_root_fallback(tmp_path, waves_root, monkeypatch):
    repo, base, wave_dir, out_dir, meta, ctx = _import_setup(tmp_path, waves_root)
    camp = tmp_path / "src_camp"
    camp.mkdir()
    (camp / "manifest.tsv").write_text("", encoding="utf-8")
    meta["wave_camp_dir"] = str(camp)
    calls = []
    monkeypatch.setattr(sandbox_exec, "prepare_wave_envelope", lambda wid, wu, m: wave_dir)

    real_run = subprocess.run

    def _fake_run(argv, **kwargs):
        if argv and argv[0] == "systemd-run":
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 203)
        return real_run(argv, **kwargs)

    monkeypatch.setattr(sandbox_exec.subprocess, "run", _fake_run)
    for f in (wave_dir / "camp" / "output" / WAVE_ID).iterdir():
        f.unlink()
    rc = sandbox_exec.run_sandboxed_wave(ctx, WAVE_ID, meta, {"worker_user": WORKER})
    assert rc == 203
    assert len(calls) == 1
    assert (out_dir / "EXIT_CODE").read_text(encoding="utf-8").strip() == "203"
    assert "exit 1" in (out_dir / "MERGE_PLAN.sh").read_text(encoding="utf-8")


def test_import_wave_outputs_accepts_bundles_archives_subdir(tmp_path: Path) -> None:
    qroot = tmp_path / "qctl"
    repo = tmp_path / "repo"
    base_sha = _init_repo(repo)
    from pathlib import Path as _Path
    ctx = QueueContext(root=qroot, code_root=_Path(__file__).resolve().parents[2] / "src" / "qctl")
    wid = "wave-arch-sub"
    wdir = tmp_path / "waves" / wid
    camp_out = wdir / "camp" / "output" / wid
    bundles_arch = wdir / "camp" / "bundles" / "archives"
    camp_out.mkdir(parents=True)
    bundles_arch.mkdir(parents=True)
    (wdir / "export").mkdir(parents=True)
    (camp_out / "RESULT.tsv").write_text("tag\tfanout\tgate\tbranch\tsha\treason\n", encoding="utf-8")
    (wdir / "camp" / "bundles" / "20261221T0000Z_camp_BUNDLE.md").write_text("# BUNDLE\n", encoding="utf-8")
    (bundles_arch / "old_BUNDLE.md").write_text("# OLD\n", encoding="utf-8")
    out_dir = tmp_path / "out"
    meta = {"repo": str(repo), "base_ref": "wip/t", "base_sha": base_sha, "out_dir": str(out_dir)}
    from unittest import mock
    with mock.patch("qctl.scheduler.import_gate.wave_dir_for", return_value=wdir):
        rc = import_gate.import_wave_outputs(ctx, wid, meta, ctx.load_limits(), worker_rc=0)
    assert rc == 0
    assert (out_dir / "bundles" / "20261221T0000Z_camp_BUNDLE.md").is_file()
    assert (out_dir / "bundles" / "archives" / "old_BUNDLE.md").is_file()
