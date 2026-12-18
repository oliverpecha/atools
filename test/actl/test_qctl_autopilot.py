"""Hermetic coverage for qctl submit, wait, sync-pin, stage-stack, and lessons."""
import json
import os
import pathlib
import subprocess
import threading
import time

from pre_actl import autopilot, scheduler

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
    monkeypatch.delenv("QCTL_LESSONS_FILE", raising=False)
    return root


def _run(args, timeout=30):
    return subprocess.run(
        [str(QCTL), *args],
        capture_output=True, text=True, timeout=timeout, env=os.environ.copy(),
    )


def _prepare_submit(tmp_path, monkeypatch):
    root = _sandbox(tmp_path, monkeypatch)
    (tmp_path / "owner.key").write_text("owner-secret\n", encoding="utf-8")
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n"})
    kit = root / "launchkit" / "profiles"
    kit.mkdir(parents=True)
    (kit / "python-actl.sh").write_text("# mock\n", encoding="utf-8")
    camp = root / "campaigns" / "c1"
    (camp / "prompts").mkdir(parents=True)
    (camp / "prompts" / "task.md").write_text("Do {{TAG}}\n", encoding="utf-8")
    ctx = scheduler.QueueContext()
    limits = ctx.load_limits()
    limits["allowed_repos"] = [str(repo.resolve())]
    limits["allowed_profiles"] = ["python-actl"]
    limits["auto_approve"] = {"enabled": False}
    scheduler.atomic_write(ctx.limits_path, json.dumps(limits) + "\n")
    return ctx, camp, repo


def _workload(camp, repo, wid, tasks):
    return {
        "schema_version": 3,
        "action": "submit",
        "workload_id": wid,
        "submitted_by": {"provider": "gemini", "session": "s", "symbol": "t"},
        "source_dir": str(camp),
        "repo": str(repo),
        "base_ref": "main",
        "profile": "python-actl",
        "tasks": tasks,
    }


def _task(tid, slug):
    return {
        "id": tid,
        "slug": slug,
        "priority": 2,
        "allowed_paths": "a.py",
        "prompt": "prompts/task.md",
        "verify": "true",
        "est_sec": 100,
    }


def test_help_lists_autopilot_commands():
    proc = _run(["--help"])
    assert proc.returncode == 0, proc.stderr
    for name in ("submit", "wait", "sync-pin", "stage-stack", "lessons", "recover", "hold", "approve"):
        assert name in proc.stdout


def test_recover_reports_missing_module(monkeypatch, capsys):
    import sys
    import pre_actl
    from pre_actl import cli
    monkeypatch.delattr(pre_actl, "recover", raising=False)
    monkeypatch.setitem(sys.modules, "pre_actl.recover", None)
    rc = cli._cmd_recover([])
    captured = capsys.readouterr()
    assert rc == 1
    assert "not merged" in captured.err


def test_submit_approves_without_dispatch_and_rejects_invalid(tmp_path, monkeypatch):
    ctx, camp, repo = _prepare_submit(tmp_path, monkeypatch)
    bad = tmp_path / "bad.workload.json"
    bad.write_text(json.dumps({"schema_version": 2, "action": "submit"}), encoding="utf-8")
    proc = _run(["submit", str(bad), "--approve", "--no-dispatch"])
    assert proc.returncode != 0, proc.stdout + proc.stderr
    assert "INVALID" in proc.stdout
    assert bad.is_file()
    assert list(ctx.inbox_dir.iterdir()) == []
    assert ctx.load_pool() == []

    good = tmp_path / "ok.workload.json"
    payload = _workload(camp, repo, "wl_sub", [_task("WI-SUB-ONE", "one")])
    good.write_text(json.dumps(payload), encoding="utf-8")
    proc = _run(["submit", str(good), "--approve", "--no-dispatch"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    pool = ctx.load_pool()
    assert len(pool) == 1
    assert pool[0]["id"] == "WI-SUB-ONE"
    assert pool[0]["state"] == "queued"
    assert pool[0].get("wave_id") is None
    assert ctx.verify_approval_marker("WI-SUB-ONE", pool[0]["task_sha256"])
    assert good.is_file()
    assert list(ctx.inbox_dir.iterdir()) == []


def test_submit_approve_fails_closed_when_owner_key_unreadable(tmp_path, monkeypatch):
    ctx, camp, repo = _prepare_submit(tmp_path, monkeypatch)
    key = pathlib.Path(os.environ["QCTL_OWNER_KEY"])
    key.unlink()
    key.mkdir()
    good = tmp_path / "ok.workload.json"
    good.write_text(json.dumps(_workload(camp, repo, "wl_key", [_task("WI-SUB-KEY", "key")])), encoding="utf-8")
    proc = _run(["submit", str(good), "--approve", "--no-dispatch"])
    assert proc.returncode != 0, proc.stdout + proc.stderr
    assert "REFUSED" in proc.stderr
    assert ctx.load_pool() == []
    assert list(ctx.inbox_dir.iterdir()) == []
    assert not any(ctx.owner_ok_dir.glob("*.sha256"))


def _write_phase(out, phase):
    payload = {"phase": phase, "items": {"WI-WAIT-ONE": {"phase": phase}}}
    (out / "phase.json").write_text(json.dumps(payload), encoding="utf-8")


def _collect(proc, bucket):
    for line in proc.stdout:
        bucket.append(line)


def test_wait_streams_phase_and_returns_wave_status(tmp_path, monkeypatch):
    root = _sandbox(tmp_path, monkeypatch)
    ctx = scheduler.QueueContext()
    wave = "wave-wait-ok"
    out = root / "wave-out"
    out.mkdir()
    (ctx.waves_dir / f"{wave}.json").write_text(
        json.dumps({"wave_id": wave, "out_dir": str(out.resolve())}),
        encoding="utf-8",
    )
    _write_phase(out, "fanout")
    proc = subprocess.Popen(
        [str(QCTL), "wait", wave, "--timeout", "5s", "--poll", "0.1"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=os.environ.copy(),
    )
    lines = []
    thread = threading.Thread(target=_collect, args=(proc, lines))
    thread.start()
    deadline = time.time() + 3
    while time.time() < deadline and not any("phase=fanout" in line for line in lines):
        time.sleep(0.05)
    assert any("phase=fanout" in line for line in lines), lines
    _write_phase(out, "gate")
    deadline = time.time() + 3
    while time.time() < deadline and not any("phase=gate" in line for line in lines):
        time.sleep(0.05)
    assert any("phase=gate" in line for line in lines), lines
    fanout_lines = [line for line in lines if "phase=fanout" in line]
    assert len(fanout_lines) == 1
    scheduler.append_jsonl(ctx.history_path, {
        "ts": scheduler.utc_iso(),
        "event": "WAVE_COMPLETED",
        "wave_id": wave,
        "exit_code": 0,
        "passed_tasks": ["WI-WAIT-ONE"],
        "failed_tasks": [],
        "merge_plan": str(out / "MERGE_PLAN.sh"),
    })
    rc = proc.wait(timeout=5)
    thread.join(timeout=2)
    stdout = "".join(lines)
    assert rc == 0, stdout + (proc.stderr.read() or "")
    assert "WAVE_COMPLETED wave-wait-ok exit_code=0 passed=WI-WAIT-ONE" in stdout
    assert stdout.count("phase=fanout") == 1
    assert "phase=gate" in stdout

    failed = "wave-wait-bad"
    bad_out = root / "wave-bad"
    bad_out.mkdir()
    (ctx.waves_dir / f"{failed}.json").write_text(
        json.dumps({"wave_id": failed, "out_dir": str(bad_out.resolve())}),
        encoding="utf-8",
    )
    _write_phase(bad_out, "done")
    scheduler.append_jsonl(ctx.history_path, {
        "ts": scheduler.utc_iso(),
        "event": "WAVE_COMPLETED",
        "wave_id": failed,
        "exit_code": 7,
        "passed_tasks": [],
        "failed_tasks": ["WI-WAIT-BAD"],
        "merge_plan": "",
    })
    proc = _run(["wait", failed, "--timeout", "5s", "--poll", "0.1"])
    assert proc.returncode == 7, proc.stdout + proc.stderr
    assert "exit_code=7" in proc.stdout
    lesson = (ctx.root / "lessons.md").read_text(encoding="utf-8")
    assert "wave-wait-bad" in lesson
    assert "WI-WAIT-BAD" in lesson


def test_wait_times_out(tmp_path, monkeypatch):
    root = _sandbox(tmp_path, monkeypatch)
    ctx = scheduler.QueueContext()
    wave = "wave-wait-timeout"
    out = root / "wave-timeout"
    out.mkdir()
    (ctx.waves_dir / f"{wave}.json").write_text(
        json.dumps({"wave_id": wave, "out_dir": str(out.resolve())}),
        encoding="utf-8",
    )
    _write_phase(out, "fanout")
    proc = _run(["wait", wave, "--timeout", "5s", "--poll", "0.1"], timeout=15)
    assert proc.returncode == 124, proc.stdout + proc.stderr
    assert "TIMEOUT" in proc.stderr
    assert "phase=fanout" in proc.stdout
    assert proc.stdout.count("phase=fanout") == 1


def _kit_sums(kit: pathlib.Path, name: str, body: str) -> str:
    (kit / name).write_text(body, encoding="utf-8")
    proc = subprocess.run(
        ["sha256sum", name], cwd=str(kit), check=True, capture_output=True, text=True,
    )
    (kit / "SHA256SUMS").write_text(proc.stdout, encoding="utf-8")
    return scheduler.sha256_file(kit / "SHA256SUMS")


def test_sync_pin_updates_valid_sums_and_refuses_tamper_or_dirty(tmp_path, monkeypatch):
    root = _sandbox(tmp_path, monkeypatch)
    repo = tmp_path / "pin-repo"
    _init_repo(repo, {"README": "base\n"})
    kit = repo / "src" / "pre_actl" / "launchkit"
    kit.mkdir(parents=True)
    readme = repo / "src" / "pre_actl" / "README.md"
    readme.write_text("operator notes\n", encoding="utf-8")
    pin = _kit_sums(kit, "campaign.sh", "echo ok\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "kit")
    ctx = scheduler.QueueContext()
    scheduler.atomic_write(ctx.limits_path, json.dumps({"pinned_kit_sha256sums": "oldpin"}) + "\n")
    proc = _run(["sync-pin", "--repo", str(repo)])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert f"SYNC_PIN OK: oldpin -> {pin}" in proc.stdout
    limits = json.loads(ctx.limits_path.read_text(encoding="utf-8"))
    assert limits["pinned_kit_sha256sums"] == pin
    assert (ctx.sync_dir / "README.md").read_text(encoding="utf-8") == "operator notes\n"

    (kit / "SHA256SUMS").write_text("0" * 64 + "  campaign.sh\n", encoding="utf-8")
    _git(repo, "add", "src/pre_actl/launchkit/SHA256SUMS")
    _git(repo, "commit", "-m", "tamper sums")
    proc = _run(["sync-pin", "--repo", str(repo)])
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "sha256sum" in proc.stderr
    limits = json.loads(ctx.limits_path.read_text(encoding="utf-8"))
    assert limits["pinned_kit_sha256sums"] == pin

    _git(repo, "checkout", "-b", "wip/not-main")
    pin2 = _kit_sums(kit, "campaign.sh", "echo ok\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "restore sums on branch")
    proc = _run(["sync-pin", "--repo", str(repo)])
    assert proc.returncode == 1
    assert "not main" in proc.stderr
    proc = _run(["sync-pin", "--repo", str(repo), "--allow-branch"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert pin2 in proc.stdout

    (repo / "dirty.txt").write_text("noise\n", encoding="utf-8")
    proc = _run(["sync-pin", "--repo", str(repo), "--allow-branch"])
    assert proc.returncode == 1
    assert "DIRTY" in proc.stderr
    assert root.is_dir()


def _wave_history(ctx, wave, repo, base_sha, passed, exit_code=0):
    for task_id, branch, sha in passed:
        ctx.emit_event("FINISHED", {
            "task_id": task_id,
            "wave_id": wave,
            "state": "done",
            "branch": branch,
            "commit_sha": sha,
        })
    ctx.emit_event("WAVE_COMPLETED", {
        "wave_id": wave,
        "repo": str(repo),
        "base_sha": base_sha,
        "base_ref": "main",
        "exit_code": exit_code,
        "passed_tasks": [task_id for task_id, _branch, _sha in passed],
        "failed_tasks": [] if exit_code == 0 else ["WI-STK-BAD"],
        "merge_plan": "",
    })


def test_stage_stack_merges_into_wip_and_refuses_main(tmp_path, monkeypatch):
    _sandbox(tmp_path, monkeypatch)
    repo = tmp_path / "stack-repo"
    _init_repo(repo, {"a.py": "a = 1\n", "b.py": "b = 1\n"})
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-b", "wip/qctl-WI-STK-ONE-one")
    (repo / "a.py").write_text("a = 2\n", encoding="utf-8")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-m", "feat: one (WI-STK-ONE)")
    one = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "main")
    _git(repo, "checkout", "-b", "wip/qctl-WI-STK-TWO-two")
    (repo / "b.py").write_text("b = 2\n", encoding="utf-8")
    _git(repo, "add", "b.py")
    _git(repo, "commit", "-m", "feat: two (WI-STK-TWO)")
    two = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "main")
    main_before = _git(repo, "rev-parse", "HEAD")
    branch_before = _git(repo, "branch", "--show-current")

    ctx = scheduler.QueueContext()
    _wave_history(ctx, "wave-stack", repo.resolve(), base, [
        ("WI-STK-ONE", "wip/qctl-WI-STK-ONE-one", one),
        ("WI-STK-TWO", "wip/qctl-WI-STK-TWO-two", two),
    ])
    proc = _run(["stage-stack", "--from-wave", "wave-stack", "--into", "main", "--repo", str(repo)])
    assert proc.returncode != 0
    assert "wip/" in proc.stderr
    assert _git(repo, "rev-parse", "HEAD") == main_before
    assert _git(repo, "branch", "--show-current") == "main"

    proc = _run([
        "stage-stack", "--from-wave", "wave-stack", "--into", "wip/stack-next", "--repo", str(repo),
    ])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "STAGE_STACK OK:" in proc.stdout
    assert "merged 2 branch(es) from wave-stack" in proc.stdout
    stacked = proc.stdout.strip().split("=", 1)[1].split()[0]
    assert _git(repo, "rev-parse", "HEAD") == main_before
    assert _git(repo, "branch", "--show-current") == branch_before
    assert _git(repo, "merge-base", "--is-ancestor", one, "wip/stack-next") == ""
    assert _git(repo, "merge-base", "--is-ancestor", two, "wip/stack-next") == ""
    assert _git(repo, "rev-parse", "wip/stack-next") == stacked
    assert (repo / "a.py").read_text(encoding="utf-8") == "a = 1\n"
    log = _git(repo, "log", "--oneline", "wip/stack-next")
    assert "Merge branch 'wip/qctl-WI-STK-ONE-one' into wip/stack-next" in log
    assert "Merge branch 'wip/qctl-WI-STK-TWO-two' into wip/stack-next" in log
    again = _run([
        "stage-stack", "--from-wave", "wave-stack", "--into", "wip/stack-next",
        "--repo", str(repo), "--base", base,
    ])
    assert again.returncode == 0, again.stdout + again.stderr
    assert _git(repo, "rev-parse", "HEAD") == main_before
    assert _git(repo, "branch", "--show-current") == "main"

    _wave_history(ctx, "wave-fail", repo.resolve(), base, [
        ("WI-STK-ONE", "wip/qctl-WI-STK-ONE-one", one),
    ], exit_code=4)
    proc = _run(["stage-stack", "--from-wave", "wave-fail", "--into", "wip/stack-fail", "--repo", str(repo)])
    assert proc.returncode != 0
    assert "exit_code=4" in proc.stderr
    missing = _git(repo, "branch", "--list", "wip/stack-fail")
    assert missing == ""

    ctx.save_pool([{
        "id": "WI-STK-RUN",
        "slug": "run",
        "state": "running",
        "repo": str(repo.resolve()),
        "base_ref": "wip/stack-live",
        "wave_id": "wave-live",
    }])
    proc = _run(["stage-stack", "--from-wave", "wave-stack", "--into", "wip/stack-live", "--repo", str(repo)])
    assert proc.returncode != 0
    assert "active wave" in proc.stderr


def test_lessons_add_dedupes_and_rejects_symlink(tmp_path, monkeypatch):
    root = _sandbox(tmp_path, monkeypatch)
    ctx = scheduler.QueueContext()
    proc = _run(["lessons", "--add", "keep inbox paths relative"])
    assert proc.returncode == 0, proc.stderr
    proc = _run(["lessons", "--add", "keep inbox paths relative"])
    assert proc.returncode == 0, proc.stderr
    proc = _run(["lessons", "--add", "pin launchkit before dispatch"])
    assert proc.returncode == 0, proc.stderr
    body = (root / "lessons.md").read_text(encoding="utf-8")
    assert body.splitlines() == [
        "- keep inbox paths relative",
        "- pin launchkit before dispatch",
    ]
    shown = _run(["lessons"])
    assert shown.returncode == 0
    assert shown.stdout == body

    for index in range(31):
        proc = _run(["lessons", "--add", f"rule {index:02d}"])
        assert proc.returncode == 0, proc.stderr
    capped = (root / "lessons.md").read_text(encoding="utf-8").splitlines()
    assert len(capped) == 30
    assert capped[-1] == "- rule 30"
    assert "- rule 00" not in capped
    assert len((root / "lessons.md").read_bytes()) <= 4096

    huge = "x" * 5000
    proc = _run(["lessons", "--add", huge])
    assert proc.returncode != 0
    assert "4096" in proc.stderr
    assert huge not in (root / "lessons.md").read_text(encoding="utf-8")

    target = tmp_path / "real-lessons.md"
    target.write_text("- original\n", encoding="utf-8")
    link = tmp_path / "linked-lessons.md"
    link.symlink_to(target)
    monkeypatch.setenv("QCTL_LESSONS_FILE", str(link))
    proc = _run(["lessons", "--add", "should not follow"])
    assert proc.returncode != 0
    assert "symlink" in proc.stderr
    assert target.read_text(encoding="utf-8") == "- original\n"
    assert link.is_symlink()

    autopilot.record_lesson_if_needed(ctx, {
        "event": "WAVE_COMPLETED",
        "wave_id": "wave-ok",
        "exit_code": 0,
        "failed_tasks": [],
    })
    assert "wave-ok" not in target.read_text(encoding="utf-8")
