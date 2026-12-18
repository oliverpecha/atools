"""Hermetic coverage for lease-based qctl hold administration."""
import fcntl
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import time

import pytest

from pre_actl import hold_admin, scheduler

ROOT = pathlib.Path(__file__).resolve().parents[2]
QCTL = ROOT / "bin" / "qctl"


def _git_env():
    env = dict(os.environ)
    env.update({
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@local",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@local",
    })
    return env


def _git(repo, *args):
    proc = subprocess.run(
        ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True, text=True, env=_git_env(),
    )
    return proc.stdout.strip()


def _init_repo(repo: pathlib.Path, files):
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", "init", "-b", "main"],
        check=True, capture_output=True, text=True, env=_git_env(),
    )
    _git(repo, "config", "user.email", "test@local")
    _git(repo, "config", "user.name", "test")
    for name, body in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")


def _sandbox(tmp_path, monkeypatch):
    root = tmp_path / "qctl-root"
    root.mkdir()
    monkeypatch.setenv("QCTL_ROOT", str(root))
    monkeypatch.setenv("CAMPAIGN_LOCK", str(tmp_path / "camp.lock"))
    monkeypatch.setenv("ATOOLS_NOTIFY_DISABLE", "1")
    monkeypatch.setenv("QCTL_OWNER_KEY", str(tmp_path / "owner.key"))
    monkeypatch.delenv("ATOOLS_ALLOW_MAIN", raising=False)
    monkeypatch.delenv("ATOOLS_ALLOW_PUSH", raising=False)
    return root


def _run(args, check=False, timeout=30):
    return subprocess.run(
        [str(QCTL), *args],
        capture_output=True, text=True, timeout=timeout, check=check, env=os.environ.copy(),
    )


def _state(ctx):
    path = ctx.state_dir / "state.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _events(ctx, name):
    return [row for row in ctx.load_history() if row.get("event") == name]


def test_help_lists_scheduler_and_lease_commands():
    proc = _run(["--help"])
    assert proc.returncode == 0, proc.stderr
    for name in ("status", "approve", "hold", "selftest", "with-hold", "ref-ff", "wt-prune", "defer"):
        assert name in proc.stdout


def test_hold_timeout_rolls_back_pause(tmp_path, monkeypatch):
    _sandbox(tmp_path, monkeypatch)
    ctx = scheduler.QueueContext()
    fd = os.open(str(ctx.camp_lock_path), os.O_CREAT | os.O_RDWR, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        proc = _run(["hold", "--timeout", "1", "--reason", "merge window"], timeout=15)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    assert proc.returncode != 0, proc.stdout + proc.stderr
    state = _state(ctx)
    assert state["paused"] is False
    assert not ctx.pause_path.exists()
    assert _events(ctx, "HOLD_ABORTED")


def test_hold_ttl_auto_resumes_on_tick(tmp_path, monkeypatch):
    root = _sandbox(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n"})
    ctx = scheduler.QueueContext()
    limits = ctx.load_limits()
    limits["allowed_repos"] = [str(repo.resolve())]
    scheduler.atomic_write(ctx.limits_path, json.dumps(limits) + "\n")
    proc = _run(["hold", "--ttl", "2s", "--timeout", "5", "--reason", "lease"])
    assert proc.returncode == 0, proc.stderr
    state = _state(ctx)
    assert state["paused"] is True
    remaining = float(state["hold_expires_at"]) - time.time()
    assert 0 < remaining <= 3
    assert ctx.pause_path.is_file()
    time.sleep(remaining + 0.6)
    proc = _run(["tick"], timeout=30)
    assert proc.returncode == 0, proc.stderr
    state = _state(ctx)
    assert state["paused"] is False
    assert "hold_expires_at" not in state
    assert not ctx.pause_path.exists()
    assert _events(ctx, "HOLD_EXPIRED_AUTO_RESUMED")
    assert root.is_dir()


def test_with_hold_pauses_then_resumes_with_command_status(tmp_path, monkeypatch):
    _sandbox(tmp_path, monkeypatch)
    ctx = scheduler.QueueContext()
    marker = tmp_path / "saw-pause"
    probe = (
        "import json, pathlib, sys\n"
        f"pause = pathlib.Path({str(ctx.pause_path)!r})\n"
        f"state = json.loads(pathlib.Path({str(ctx.state_dir / 'state.json')!r}).read_text())\n"
        f"pathlib.Path({str(marker)!r}).write_text('1' if pause.is_file() and state.get('paused') is True else '0')\n"
        "sys.exit(7)\n"
    )
    proc = _run(["with-hold", "--ttl", "5m", "--timeout", "5", "--", sys.executable, "-c", probe], timeout=20)
    assert proc.returncode == 7, proc.stderr + proc.stdout
    assert marker.read_text(encoding="utf-8") == "1"
    state = _state(ctx)
    assert state["paused"] is False
    assert not ctx.pause_path.exists()


def _load_sched_helpers():
    path = pathlib.Path(__file__).with_name("test_qctl_scheduler.py")
    spec = importlib.util.spec_from_file_location("qctl_sched_helpers", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_scoped_hold_blocks_only_matching_ref_and_admin_is_immediate(tmp_path, monkeypatch):
    helpers = _load_sched_helpers()
    repo_a = tmp_path / "repoA"
    repo_b = tmp_path / "repoB"
    _init_repo(repo_a, {"a.py": "a = 1\n"})
    _init_repo(repo_b, {"a.py": "b = 1\n"})
    _git(repo_a, "checkout", "-b", "wip/stage")
    _git(repo_a, "checkout", "main")
    _git(repo_a, "checkout", "-b", "wip/rust-w7-stage")
    (repo_a / "a.py").write_text("a = 2\n", encoding="utf-8")
    _git(repo_a, "add", "a.py")
    _git(repo_a, "commit", "-m", "stage")
    _git(repo_a, "checkout", "main")
    _git(repo_a, "branch", "wip/rust-migration")
    _git(repo_a, "checkout", "-b", "wip/prune-me")
    (repo_a / "a.py").write_text("a = 3\n", encoding="utf-8")
    _git(repo_a, "add", "a.py")
    _git(repo_a, "commit", "-m", "prune")
    _git(repo_a, "checkout", "main")
    _git(repo_a, "merge", "--ff-only", "wip/prune-me")
    wt = tmp_path / "wt-prune"
    _git(repo_a, "worktree", "add", str(wt), "wip/prune-me")
    main_sha = _git(repo_a, "rev-parse", "HEAD")

    ctx, camp = helpers._bind_planes(tmp_path, monkeypatch, repo_a)
    monkeypatch.setenv("ATOOLS_NOTIFY_DISABLE", "1")
    monkeypatch.delenv("ATOOLS_ALLOW_MAIN", raising=False)
    monkeypatch.delenv("ATOOLS_ALLOW_PUSH", raising=False)
    limits = ctx.load_limits()
    limits["allowed_repos"] = [str(repo_a.resolve()), str(repo_b.resolve())]
    limits["max_slots"] = 2
    limits["max_batch_size"] = 1
    scheduler.atomic_write(ctx.limits_path, json.dumps(limits) + "\n")
    helpers._install_mock_kit(ctx, helpers._pass_campaign_sh())
    ok, info, _pool = helpers._admit(
        ctx, camp, repo_a, "wl_a_main",
        [helpers._task("WI-HOLD-MAIN", slug="main", priority=0)],
        base_ref="main",
    )
    assert ok, info
    ok, info, _pool = helpers._admit(
        ctx, camp, repo_a, "wl_a_stage",
        [helpers._task("WI-HOLD-STAGE", slug="stage", priority=1)],
        base_ref="wip/stage",
    )
    assert ok, info
    ok, info, _pool = helpers._admit(
        ctx, camp, repo_b, "wl_b_main",
        [helpers._task("WI-HOLD-OTHER", slug="other", priority=2)],
        base_ref="main",
    )
    assert ok, info
    scheduler.cmd_approve(ctx, __import__("argparse").Namespace(all=True, p0=False, workload=None, task_ids=[]))

    proc = _run(["hold", "--repo", str(repo_a), "--ref", "main", "--ttl", "5m", "--timeout", "5"])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    state = _state(ctx)
    assert state.get("paused") is not True
    assert not ctx.pause_path.exists()
    canon_a = str(repo_a.resolve())
    canon_b = str(repo_b.resolve())
    assert scheduler.matching_scoped_hold(state, canon_a, "main") is not None
    assert scheduler.matching_scoped_hold(state, canon_a, "wip/stage") is None
    assert scheduler.matching_scoped_hold(state, canon_b, "main") is None
    assert scheduler.is_campaign_lock_free(ctx, canon_a, "main") is False
    assert scheduler.is_campaign_lock_free(ctx, canon_a, "wip/stage") is True
    assert scheduler.is_campaign_lock_free(ctx, canon_b, "main") is True

    pool = ctx.load_pool()
    meta = scheduler.select_and_stage_wave_locked(ctx, pool, ctx.load_history(), ctx.load_limits())
    assert meta is not None
    assert meta["base_ref"] == "wip/stage"
    assert meta["task_ids"] == ["WI-HOLD-STAGE"]

    disk = ctx.load_pool()
    for task in disk:
        if task["id"] == "WI-HOLD-MAIN":
            task["state"] = "running"
            task["wave_id"] = "wave-active-main"
            task["runner_pid"] = os.getpid()
            task["started_at"] = scheduler.utc_iso()
    ctx.save_pool(disk)
    busy = [
        ctx.camp_lock_path,
        ctx.wave_lock_path_for(canon_a, "main"),
    ]
    fds = []
    for path in busy:
        fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX)
        fds.append(fd)
    try:
        started = time.monotonic()
        denied = _run(["ref-ff", str(repo_a), "main", "wip/rust-w7-stage"], timeout=15)
        assert denied.returncode == 2
        assert main_sha == _git(repo_a, "rev-parse", "HEAD")
        ff = _run(["ref-ff", str(repo_a), "wip/rust-migration", "wip/rust-w7-stage"], timeout=15)
        assert ff.returncode == 0, ff.stderr + ff.stdout
        assert time.monotonic() - started < 10
        assert _git(repo_a, "rev-parse", "wip/rust-migration") == _git(repo_a, "rev-parse", "wip/rust-w7-stage")
        assert _git(repo_a, "rev-parse", "HEAD") == main_sha
        pruned = _run(["wt-prune", str(repo_a), str(wt), "--merged-into", "HEAD"], timeout=15)
        assert pruned.returncode == 0, pruned.stderr + pruned.stdout
        assert time.monotonic() - started < 10
    finally:
        for fd in fds:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
    assert not wt.exists()
    assert _git(repo_a, "branch", "--list", "wip/prune-me") == ""


def test_ref_ff_merge_ff_only_when_checked_out_clean(tmp_path, monkeypatch):
    _sandbox(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n"})
    _git(repo, "checkout", "-b", "wip/source")
    (repo / "a.py").write_text("a = 2\n", encoding="utf-8")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-m", "source")
    source = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-b", "wip/checked", "HEAD~1")
    assert _git(repo, "status", "--porcelain") == ""
    proc = _run(["ref-ff", str(repo), "wip/checked", "wip/source"], timeout=15)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert _git(repo, "rev-parse", "HEAD") == source
    assert _git(repo, "branch", "--show-current") == "wip/checked"
    reflog = _git(repo, "reflog", "show", "-1", "--format=%gs")
    assert "Fast-forward" in reflog


def test_defer_runs_once_after_wave_exit_zero(tmp_path, monkeypatch):
    _sandbox(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n"})
    ctx = scheduler.QueueContext()
    limits = ctx.load_limits()
    limits["allowed_repos"] = [str(repo.resolve())]
    scheduler.atomic_write(ctx.limits_path, json.dumps(limits) + "\n")
    marker = tmp_path / "ran.txt"
    script = (
        "import pathlib\n"
        f"p = pathlib.Path({str(marker)!r})\n"
        "n = int(p.read_text()) if p.exists() else 0\n"
        "p.write_text(str(n + 1))\n"
    )
    ctx.save_pool([{
        "id": "WI-DEFER-ONE",
        "state": "running",
        "wave_id": "wave-123",
        "repo": str(repo.resolve()),
        "base_ref": "main",
        "slug": "one",
        "runner_pid": os.getpid(),
        "started_at": scheduler.utc_iso(),
        "admitted_at": scheduler.utc_iso(),
        "profile": "python-actl",
        "priority": 2,
        "lane": "standard",
        "est_sec": 100,
        "slots": 1,
        "out_dir": "",
        "wave_camp_dir": "",
    }])
    proc = _run([
        "defer", "--after-wave", "wave-123", "--id", "later",
        "--", sys.executable, "-c", script,
    ])
    assert proc.returncode == 0, proc.stderr
    tick = _run(["tick"], timeout=30)
    assert tick.returncode == 0, tick.stderr
    doc = json.loads((ctx.root / "deferred.json").read_text(encoding="utf-8"))
    assert doc["items"][0]["status"] == "pending"
    assert not marker.exists()

    ctx.save_pool([])
    ctx.emit_event("WAVE_COMPLETED", {"wave_id": "wave-123", "exit_code": 0})
    tick = _run(["tick"], timeout=30)
    assert tick.returncode == 0, tick.stderr
    assert marker.read_text(encoding="utf-8") == "1"
    doc = json.loads((ctx.root / "deferred.json").read_text(encoding="utf-8"))
    assert doc["items"][0]["status"] == "done"
    assert doc["items"][0]["exit_code"] == 0
    assert _events(ctx, "DEFERRED_EXECUTED")
    tick = _run(["tick"], timeout=30)
    assert tick.returncode == 0, tick.stderr
    assert marker.read_text(encoding="utf-8") == "1"


def test_ttl_parser_clamps_without_force_and_caps_with_force():
    assert hold_admin.parse_ttl("300") == 300
    assert hold_admin.parse_ttl("90s") == 90
    assert hold_admin.parse_ttl("5m") == 300
    assert hold_admin.clamp_ttl(hold_admin.parse_ttl("20m"), False) == 900
    assert hold_admin.clamp_ttl(hold_admin.parse_ttl("40m"), True) == 1800
    with pytest.raises(ValueError):
        hold_admin.parse_ttl("2h")
