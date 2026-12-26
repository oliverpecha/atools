"""Unit tests for qctl 3-plane scheduler and foreman_lint."""
import argparse
import json
import os
import pathlib
import subprocess
import sys

from qctl import scheduler


def test_three_plane_context_and_sandbox_override(tmp_path, monkeypatch):
    code = tmp_path / "code"
    var = tmp_path / "var"
    sync = tmp_path / "sync"
    code.mkdir()
    monkeypatch.delenv("QCTL_ROOT", raising=False)
    monkeypatch.setenv("QCTL_CODE_ROOT", str(code))
    monkeypatch.setenv("QCTL_VAR_DIR", str(var))
    monkeypatch.setenv("QCTL_SYNC_DIR", str(sync))
    monkeypatch.setenv("QCTL_OWNER_KEY", str(tmp_path / "owner.key"))

    ctx = scheduler.QueueContext()
    assert ctx.kit_dir == code / "launchkit"
    assert ctx.pool_path == var / "pool.jsonl"
    assert ctx.campaigns_dir == (var / "campaigns").resolve()
    assert ctx.inbox_dir == sync / "inbox"
    assert ctx.outbox_dir == sync / "outbox"
    assert ctx.alerts_dir == sync / "outbox" / "alerts"
    assert ctx.status_path == sync / "outbox" / "STATUS.md"

    sb = tmp_path / "sandbox"
    monkeypatch.setenv("QCTL_ROOT", str(sb))
    ctx_sb = scheduler.QueueContext()
    assert ctx_sb.kit_dir == sb / "launchkit"
    assert ctx_sb.pool_path == sb / "pool.jsonl"
    assert ctx_sb.inbox_dir == sb / "inbox"
    assert ctx_sb.status_path == sb / "outbox" / "STATUS.md"


def test_builtin_selftest_passes():
    assert scheduler.run_selftest() == 0


def test_three_plane_wave_publishes_outbox_artifacts_and_alerts(tmp_path, monkeypatch):
    code = tmp_path / "code"
    var = tmp_path / "var"
    sync = tmp_path / "sync"
    abash = tmp_path / "abash"
    repo = tmp_path / "repo"
    (code / "launchkit" / "profiles").mkdir(parents=True)
    (var / "campaigns" / "c1" / "prompts").mkdir(parents=True)
    abash.mkdir()
    repo.mkdir()

    git_env = dict(os.environ)
    git_env.update({
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@local",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@local",
    })
    def g(*args):
        subprocess.run(
            ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
            check=True, capture_output=True, text=True, env=git_env,
        )
    g("init", "-b", "main")
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    g("add", ".")
    g("commit", "-m", "init")

    mode_file = tmp_path / "mode.txt"
    mode_file.write_text("OK", encoding="utf-8")
    camp_sh = code / "launchkit" / "campaign.sh"
    camp_sh.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'CAMP="$1"; OUT="${OUT_DIR:?}"; mkdir -p "$OUT" "$CAMP/bundles"\n'
        f'MODE=$(cat "{mode_file}")\n'
        'printf "tag\tfanout\tgate\tbranch\tsha\treason\n" > "$OUT/RESULT.tsv"\n'
        'if [ "$MODE" = "TAMPER" ]; then echo "13" > "$OUT/EXIT_CODE"; exit 13; fi\n'
        "while IFS=$'\\t' read -r id slug paths pr ver md; do\n"
        '  [ -z "$id" ] && continue\n'
        '  SHA=$(git -C "$REPO" rev-parse HEAD)\n'
        '  printf "%s\tAPPROVE\tPASS\twip/s3-%s-%s\t%s\t\n" "$id" "$id" "$slug" "$SHA" >> "$OUT/RESULT.tsv"\n'
        'done < "$CAMP/manifest.tsv"\n'
        'echo "#!/usr/bin/env bash" > "$OUT/MERGE_PLAN.sh"\n'
        'echo "# bundle" > "$CAMP/bundles/20261216T1850Z_wave_BUNDLE.md"\n'
        'echo "integration: PASS" > "$OUT/REPORT.txt"\n'
        'echo "0" > "$OUT/EXIT_CODE"\n',
        encoding="utf-8",
    )
    os.chmod(camp_sh, 0o755)
    (code / "launchkit" / "profiles" / "python-actl.sh").write_text("# mock\n", encoding="utf-8")
    sums = subprocess.run(
        ["sha256sum", "campaign.sh", "profiles/python-actl.sh"],
        cwd=str(code / "launchkit"), capture_output=True, text=True, check=True,
    ).stdout
    (code / "launchkit" / "SHA256SUMS").write_text(sums, encoding="utf-8")
    sums_sha = scheduler.sha256_file(code / "launchkit" / "SHA256SUMS")

    monkeypatch.delenv("QCTL_ROOT", raising=False)
    monkeypatch.setenv("QCTL_CODE_ROOT", str(code))
    monkeypatch.setenv("QCTL_VAR_DIR", str(var))
    monkeypatch.setenv("QCTL_SYNC_DIR", str(sync))
    monkeypatch.setenv("QCTL_ABASH_ROOT", str(abash))
    monkeypatch.setenv("QCTL_OWNER_KEY", str(tmp_path / "owner.key"))
    monkeypatch.setenv("CAMPAIGN_LOCK", str(tmp_path / "camp.lock"))

    ctx = scheduler.QueueContext()
    limits = ctx.load_limits()
    limits.update({
        "allowed_repos": [str(repo.resolve())],
        "min_mem_mb": 1,
        "min_mem_per_extra_slot_mb": 1,
        "min_disk_var_tmp_mb": 1,
        "pinned_kit_sha256sums": sums_sha,
    })
    scheduler.atomic_write(ctx.limits_path, json.dumps(limits, indent=2) + "\n")

    camp = var / "campaigns" / "c1"
    (camp / "prompts" / "WI-T3-ONE.md").write_text("Task {{TAG}}\n", encoding="utf-8")
    wl = {
        "schema_version": 3,
        "action": "submit",
        "workload_id": "wl_3plane_ok",
        "submitted_by": {"provider": "gemini", "session": "s3p", "symbol": "tbd"},
        "source_dir": str(camp),
        "repo": str(repo),
        "base_ref": "main",
        "profile": "python-actl",
        "tasks": [{
            "id": "WI-T3-ONE",
            "slug": "one",
            "priority": 0,
            "allowed_paths": "a.py",
            "prompt": "prompts/WI-T3-ONE.md",
            "verify": "true",
        }],
    }
    (ctx.inbox_dir / "01.workload.json").write_text(json.dumps(wl), encoding="utf-8")
    stale_status = ctx.status_path
    stale_status.write_text("stale\n", encoding="utf-8")
    assert scheduler.run_tick(ctx, sync_wave=True) == 0
    status_text = scheduler.render_status_md(ctx, ctx.load_pool(), ctx.load_history(), ctx.load_limits())
    assert isinstance(status_text, str)
    assert "WI-T3-ONE" in status_text
    assert "lane=standard" in status_text
    assert not ctx.status_path.exists()

    scheduler.cmd_approve(ctx, argparse.Namespace(all=True, p0=False, workload=None, task_ids=[]))
    assert scheduler.run_tick(ctx, sync_wave=True) == 0
    assert list(ctx.outbox_dir.glob("wave-*_BUNDLE.md"))
    assert not list(ctx.outbox_dir.glob("wave-*_SUMMARY.md"))
    assert list(ctx.outbox_dir.glob("wave-*_MERGE_PLAN.sh"))
    assert not list(ctx.alerts_dir.iterdir())

    # Trigger tamper alert in outbox/alerts/
    mode_file.write_text("TAMPER", encoding="utf-8")
    wl2 = dict(wl, workload_id="wl_3plane_tamper", tasks=[dict(wl["tasks"][0], id="WI-T3-TWO", slug="two")])
    (camp / "prompts" / "WI-T3-TWO.md").write_text("Task {{TAG}}\n", encoding="utf-8")
    wl2["tasks"][0]["prompt"] = "prompts/WI-T3-TWO.md"
    (ctx.inbox_dir / "02.workload.json").write_text(json.dumps(wl2), encoding="utf-8")
    scheduler.run_tick(ctx, sync_wave=True)
    scheduler.cmd_approve(ctx, argparse.Namespace(all=True, p0=False, workload=None, task_ids=[]))
    scheduler.run_tick(ctx, sync_wave=True)
    assert list(ctx.alerts_dir.glob("*_TAMPER.md"))


def test_foreman_lint_passes_on_qctl_scripts():
    repo_root = pathlib.Path(__file__).resolve().parents[2]
    lint_py = repo_root / "src" / "qctl" / "foreman_lint.py"
    qctl_sh = repo_root / "bin" / "qctl"
    daemon_sh = repo_root / "src" / "qctl" / "daemon.sh"
    res = subprocess.run([sys.executable, str(lint_py), str(qctl_sh), str(daemon_sh)], capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr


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


def _init_repo(repo: pathlib.Path, files):
    repo.mkdir(parents=True, exist_ok=True)
    env = _git_env()

    def g(*args):
        subprocess.run(
            ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
            check=True, capture_output=True, text=True, env=env,
        )

    g("init", "-b", "main")
    for name, body in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    g("add", ".")
    g("commit", "-m", "init")
    return g


def _bind_planes(tmp_path, monkeypatch, repo: pathlib.Path):
    code = tmp_path / "code"
    var = tmp_path / "var"
    sync = tmp_path / "sync"
    (code / "launchkit" / "profiles").mkdir(parents=True)
    (var / "campaigns" / "c1" / "prompts").mkdir(parents=True)
    (code / "launchkit" / "profiles" / "python-actl.sh").write_text("# mock\n", encoding="utf-8")
    (code / "launchkit" / "profiles" / "rust-w7.sh").write_text("# mock\n", encoding="utf-8")
    monkeypatch.delenv("QCTL_ROOT", raising=False)
    monkeypatch.setenv("QCTL_CODE_ROOT", str(code))
    monkeypatch.setenv("QCTL_VAR_DIR", str(var))
    monkeypatch.setenv("QCTL_SYNC_DIR", str(sync))
    monkeypatch.setenv("QCTL_OWNER_KEY", str(tmp_path / "owner.key"))
    monkeypatch.setenv("CAMPAIGN_LOCK", str(tmp_path / "camp.lock"))
    ctx = scheduler.QueueContext()
    limits = ctx.load_limits()
    limits["allowed_repos"] = [str(repo.resolve())]
    limits["allowed_profiles"] = ["python-actl", "rust-w7"]
    scheduler.atomic_write(ctx.limits_path, json.dumps(limits) + "\n")
    prompt = var / "campaigns" / "c1" / "prompts" / "task.md"
    prompt.write_text("Do {{TAG}}\n", encoding="utf-8")
    return ctx, var / "campaigns" / "c1"


def _workload(camp, repo, wid, tasks, **extra):
    wl = {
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
    wl.update(extra)
    return wl


def _task(tid, **overrides):
    task = {
        "id": tid,
        "slug": tid.split("-")[-1].lower(),
        "priority": 2,
        "allowed_paths": "a.py",
        "prompt": "prompts/task.md",
        "verify": "true",
        "est_sec": 100,
    }
    task.update(overrides)
    return task


def _admit(ctx, camp, repo, wid, tasks, **extra):
    data = _workload(camp, repo, wid, tasks, **extra)
    fpath = ctx.inbox_dir / f"{wid}.workload.json"
    fpath.write_text(json.dumps(data), encoding="utf-8")
    pool = ctx.load_pool()
    ok, info = scheduler.validate_and_admit_workload(
        ctx, fpath, data, pool, ctx.load_history(), ctx.load_limits()
    )
    if ok:
        ctx.save_pool(pool)
    return ok, info, pool


def test_scope_evasion_and_sensitive_prefix():
    assert scheduler.validate_scope_entry("hooks/./x", True) is False
    assert scheduler.validate_scope_entry("a//b", True) is False
    assert scheduler.validate_scope_entry("a/../b", False) is False
    assert scheduler.validate_scope_entry("src/a.py", False) is True
    prefixes = scheduler.DEFAULT_REQUIRE_OWNER_PATHS
    assert scheduler.scope_touches_sensitive("hooks/x src/ok.py", prefixes) is True
    assert scheduler.scope_touches_sensitive("src/qctl/scheduler.py", prefixes) is True
    assert scheduler.scope_touches_sensitive("src/other.py", prefixes) is False


def test_p0_clamp_and_lane_rules(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n", "b.py": "b = 1\n", "c.py": "c = 1\n", "d.py": "d = 1\n", "src/lib.rs": "fn main() {}\n"})
    ctx, camp = _bind_planes(tmp_path, monkeypatch, repo)

    ok, info, pool = _admit(ctx, camp, repo, "wl_p0", [_task("WI-LANE-P0", priority=0)])
    assert ok, info
    assert pool[0]["priority"] == 1
    assert pool[0]["priority_clamped_from"] == 0
    admitted = [r for r in ctx.load_history() if r.get("event") == "ADMITTED" and r.get("task_id") == "WI-LANE-P0"]
    assert admitted[-1]["priority_clamped_from"] == 0

    ok, info, pool = _admit(
        ctx, camp, repo, "wl_bad_lane", [_task("WI-LANE-BAD", lane="turbo")]
    )
    assert not ok and "invalid lane" in info

    cases = [
        ("wl_files", _task("WI-LANE-FILES", lane="express", allowed_paths="a.py b.py c.py d.py"), "path_count>3"),
        ("wl_ref", _task("WI-LANE-REF", lane="express", mode="refactor"), "mode=refactor"),
        ("wl_est", _task("WI-LANE-EST", lane="express", est_sec=601), "est_sec>600"),
    ]
    for wid, task, token in cases:
        ok, info, pool = _admit(ctx, camp, repo, wid, [task])
        assert ok, info
        got = pool[-1]
        assert got["requested_lane"] == "express" and got["lane"] == "standard", got
        assert token in got["lane_downgrade_reason"]
        ev = [r for r in ctx.load_history() if r.get("event") == "ADMITTED" and r.get("task_id") == task["id"]][-1]
        assert ev["lane_downgrade_reason"] == got["lane_downgrade_reason"]

    (camp / "checks").mkdir(exist_ok=True)
    (camp / "checks" / "WI-LANE-DIR.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    ok, info, pool = _admit(
        ctx, camp, repo, "wl_dir",
        [_task("WI-LANE-DIR", slug="dir", lane="express", allowed_paths="src/", est_sec=100)],
        profile="rust-w7",
    )
    assert ok, info
    assert pool[-1]["lane"] == "standard"
    assert "directory" in pool[-1]["lane_downgrade_reason"]

    for wid, tid, paths in (
        ("wl_hooks", "WI-LANE-HOOKS", "hooks/x"),
        ("wl_pre", "WI-LANE-PRE", "src/qctl/scheduler.py"),
    ):
        ok, info, pool = _admit(ctx, camp, repo, wid, [_task(tid, slug=tid.split("-")[-1].lower(), lane="express", allowed_paths=paths)])
        assert ok, info
        assert pool[-1]["requested_lane"] == "express" and pool[-1]["lane"] == "strict"

    express = _task("WI-LANE-OK", lane="express")
    strict = dict(express, lane="strict")
    base = {
        "id": "WI-LANE-OK",
        "slug": "ok",
        "repo": str(repo),
        "base_ref": "main",
        "profile": "python-actl",
        "allowed_paths": "a.py",
        "verify": "true",
        "mode": "default",
        "slots": 1,
        "source_dir": str(camp),
        "prompt": "prompts/task.md",
        "priority": 2,
        "lane": "express",
    }
    same = scheduler.compute_task_sha256(base, b"Do {{TAG}}\n", None)
    assert same == scheduler.compute_task_sha256(dict(base, priority=0), b"Do {{TAG}}\n", None)
    assert same != scheduler.compute_task_sha256(dict(base, lane="strict"), b"Do {{TAG}}\n", None)


def test_auto_approve_backlog_halts_third_task(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n"})
    ctx, camp = _bind_planes(tmp_path, monkeypatch, repo)
    limits = ctx.load_limits()
    limits["auto_approve"] = dict(scheduler.DEFAULT_AUTO_APPROVE)
    limits["auto_approve"]["enabled"] = True
    scheduler.atomic_write(ctx.limits_path, json.dumps(limits) + "\n")
    tasks = [
        _task("WI-AA-ONE", slug="one", est_sec=800, allowed_paths="a.py"),
        _task("WI-AA-TWO", slug="two", est_sec=800, allowed_paths="a.py"),
        _task("WI-AA-THREE", slug="three", est_sec=800, allowed_paths="a.py"),
    ]
    ok, info, pool = _admit(ctx, camp, repo, "wl_aa", tasks)
    assert ok, info
    by_id = {t["id"]: t for t in pool}
    assert by_id["WI-AA-ONE"]["state"] == "queued"
    assert by_id["WI-AA-TWO"]["state"] == "queued"
    assert by_id["WI-AA-THREE"]["state"] == "awaiting_ok"
    assert (ctx.owner_ok_dir / "WI-AA-ONE.sha256").is_file()
    assert (ctx.owner_ok_dir / "WI-AA-TWO.sha256").is_file()
    assert not (ctx.owner_ok_dir / "WI-AA-THREE.sha256").exists()
    assert sum(1 for r in ctx.load_history() if r.get("event") == "AUTO_APPROVED") == 2


def test_validate_is_side_effect_free_and_matches_admit(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n"})
    code = tmp_path / "code"
    var = tmp_path / "var"
    sync = tmp_path / "sync"
    (code / "launchkit" / "profiles").mkdir(parents=True)
    camp = var / "campaigns" / "c1"
    (camp / "prompts").mkdir(parents=True)
    (camp / "checks").mkdir(parents=True)
    (code / "launchkit" / "profiles" / "python-actl.sh").write_text("# mock\n", encoding="utf-8")
    (camp / "prompts" / "task.md").write_text("Do {{TAG}}\n", encoding="utf-8")
    (camp / "checks" / "ok.sh").write_text(
        "# abash-class: campaign-write\n"
        "git branch wip/qctl-WI-VAL-ONE-one\n"
        "git update-ref refs/qctl-archive/WI-VAL-ONE deadbeef\n",
        encoding="utf-8",
    )
    limits = {
        "allowed_repos": [str(repo.resolve())],
        "allowed_profiles": ["python-actl"],
        "min_mem_mb": 1,
        "min_disk_var_tmp_mb": 1,
    }
    (var / "limits.json").write_text(json.dumps(limits), encoding="utf-8")
    owner = tmp_path / "owner.key"
    monkeypatch.delenv("QCTL_ROOT", raising=False)
    monkeypatch.setenv("QCTL_CODE_ROOT", str(code))
    monkeypatch.setenv("QCTL_VAR_DIR", str(var))
    monkeypatch.setenv("QCTL_SYNC_DIR", str(sync))
    monkeypatch.setenv("QCTL_OWNER_KEY", str(owner))
    monkeypatch.setenv("CAMPAIGN_LOCK", str(tmp_path / "camp.lock"))
    wl_path = tmp_path / "workload.json"
    tasks = [
        _task("WI-VAL-ONE", slug="one", priority=0, lane="express", check="checks/ok.sh"),
        _task("WI-VAL-TWO", slug="two", lane="express", est_sec=700),
    ]
    payload = _workload(camp, repo, "wl_val", tasks)
    wl_path.write_text(json.dumps(payload), encoding="utf-8")
    before = sorted(p.relative_to(var).as_posix() for p in var.rglob("*"))
    rc = scheduler.cmd_validate(str(wl_path))
    out = capsys.readouterr().out
    assert rc == 0, out
    after = sorted(p.relative_to(var).as_posix() for p in var.rglob("*"))
    assert before == after
    assert not sync.exists()
    assert not owner.exists()
    assert not (var / "pool.jsonl").exists()
    assert not (var / "history.jsonl").exists()
    assert not (var / ".state").exists()
    assert wl_path.is_file()
    parsed = {}
    for ln in out.splitlines():
        if not ln.startswith("WI-"):
            continue
        bits = ln.split()
        parsed[bits[0]] = dict(item.split("=", 1) for item in bits[1:])
    assert parsed["WI-VAL-ONE"]["priority"] == "1"
    assert parsed["WI-VAL-ONE"]["lane"] == "express"
    assert "downgrade" not in parsed["WI-VAL-ONE"]
    assert parsed["WI-VAL-TWO"]["lane"] == "standard"
    assert "est_sec>600" in parsed["WI-VAL-TWO"]["downgrade"]

    ctx = scheduler.QueueContext()
    pool = []
    ok, info = scheduler.validate_and_admit_workload(
        ctx, wl_path, payload, pool, [], ctx.load_limits()
    )
    assert ok, info
    by_id = {t["id"]: t for t in pool}
    assert str(by_id["WI-VAL-ONE"]["priority"]) == parsed["WI-VAL-ONE"]["priority"]
    assert by_id["WI-VAL-ONE"]["lane"] == parsed["WI-VAL-ONE"]["lane"]
    assert by_id["WI-VAL-TWO"]["lane"] == parsed["WI-VAL-TWO"]["lane"]
    assert by_id["WI-VAL-TWO"]["lane_downgrade_reason"] == parsed["WI-VAL-TWO"]["downgrade"]
    assert by_id["WI-VAL-ONE"]["state"] == "awaiting_ok"
    assert not wl_path.exists()

    bad = tmp_path / "bad.json"
    bad_payload = _workload(camp, repo, "wl_bad_scope", [_task("WI-VAL-BAD", slug="bad", allowed_paths="a//b")])
    bad.write_text(json.dumps(bad_payload), encoding="utf-8")
    assert scheduler.cmd_validate(str(bad)) == 1
    err = capsys.readouterr().out
    assert "INVALID" in err
    assert bad.is_file()
    evade = tmp_path / "evade.json"
    evade_payload = _workload(camp, repo, "wl_evade", [_task("WI-VAL-EVADE", slug="evade", allowed_paths="hooks/./x")])
    evade.write_text(json.dumps(evade_payload), encoding="utf-8")
    assert scheduler.cmd_validate(str(evade)) == 1
    assert evade.is_file()


def test_dirty_alert_is_deduped_and_cleared(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n"})
    ctx, camp = _bind_planes(tmp_path, monkeypatch, repo)
    code = pathlib.Path(os.environ["QCTL_CODE_ROOT"])
    mode = tmp_path / "mode.txt"
    mode.write_text("OK", encoding="utf-8")
    camp_sh = code / "launchkit" / "campaign.sh"
    camp_sh.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'CAMP="$1"; OUT="${OUT_DIR:?}"; mkdir -p "$OUT" "$CAMP/bundles"\n'
        'printf "tag\tfanout\tgate\tbranch\tsha\treason\n" > "$OUT/RESULT.tsv"\n'
        "while IFS=$'\\t' read -r id slug paths pr ver md; do\n"
        '  [ -z "$id" ] && continue\n'
        '  SHA=$(git -C "$REPO" rev-parse HEAD)\n'
        '  printf "%s\tAPPROVE\tPASS\twip/qctl-%s-%s\t%s\t\n" "$id" "$id" "$slug" "$SHA" >> "$OUT/RESULT.tsv"\n'
        "done < \"$CAMP/manifest.tsv\"\n"
        'echo "#!/usr/bin/env bash" > "$OUT/MERGE_PLAN.sh"\n'
        'echo "# bundle" > "$CAMP/bundles/bundle_BUNDLE.md"\n'
        'echo "integration: PASS" > "$OUT/REPORT.txt"\n'
        'echo "0" > "$OUT/EXIT_CODE"\n',
        encoding="utf-8",
    )
    os.chmod(camp_sh, 0o755)
    sums = subprocess.run(
        ["sha256sum", "campaign.sh", "profiles/python-actl.sh", "profiles/rust-w7.sh"],
        cwd=str(code / "launchkit"), capture_output=True, text=True, check=True,
    ).stdout
    (code / "launchkit" / "SHA256SUMS").write_text(sums, encoding="utf-8")
    limits = ctx.load_limits()
    limits["pinned_kit_sha256sums"] = scheduler.sha256_file(code / "launchkit" / "SHA256SUMS")
    limits["min_mem_mb"] = 1
    limits["min_mem_per_extra_slot_mb"] = 1
    limits["min_disk_var_tmp_mb"] = 1
    scheduler.atomic_write(ctx.limits_path, json.dumps(limits) + "\n")

    ok, info, pool = _admit(ctx, camp, repo, "wl_dirty", [_task("WI-DIRTY-ONE", slug="one")])
    assert ok, info
    ctx.save_pool(pool)
    scheduler.cmd_approve(ctx, argparse.Namespace(all=True, p0=False, workload=None, task_ids=[]))
    (repo / "dirty.txt").write_text("noise\n", encoding="utf-8")
    ctx.status_path.write_text("stale status\n", encoding="utf-8")
    assert scheduler.run_tick(ctx, sync_wave=False) == 0
    assert not ctx.status_path.exists()
    alert = ctx.alerts_dir / f"DIRTY_{repo.name}.md"
    assert alert.is_file()
    body = alert.read_text(encoding="utf-8")
    assert "porcelain_sha256:" in body
    assert "size=" in body and "mtime=" in body
    status = scheduler.render_status_md(ctx, ctx.load_pool(), ctx.load_history(), ctx.load_limits())
    assert "lane=standard" in status and "size=" in status
    stamp = alert.stat().st_mtime_ns
    time_mod = __import__("time")
    time_mod.sleep(1.1)
    assert scheduler.run_tick(ctx, sync_wave=False) == 0
    assert alert.stat().st_mtime_ns == stamp
    assert alert.read_text(encoding="utf-8") == body
    (repo / "dirty.txt").unlink()
    assert scheduler.run_tick(ctx, sync_wave=True) == 0
    assert not alert.exists()


def _install_mock_kit(ctx, body: str) -> None:
    code = pathlib.Path(os.environ["QCTL_CODE_ROOT"])
    kit = code / "launchkit"
    camp_sh = kit / "campaign.sh"
    camp_sh.write_text(body, encoding="utf-8")
    os.chmod(camp_sh, 0o755)
    sums = subprocess.run(
        ["sha256sum", "campaign.sh", "profiles/python-actl.sh", "profiles/rust-w7.sh"],
        cwd=str(kit), capture_output=True, text=True, check=True,
    ).stdout
    (kit / "SHA256SUMS").write_text(sums, encoding="utf-8")
    limits = ctx.load_limits()
    limits["pinned_kit_sha256sums"] = scheduler.sha256_file(kit / "SHA256SUMS")
    limits["min_mem_mb"] = 1
    limits["min_mem_per_extra_slot_mb"] = 1
    limits["min_disk_var_tmp_mb"] = 1
    scheduler.atomic_write(ctx.limits_path, json.dumps(limits) + "\n")


def _pass_campaign_sh() -> str:
    return (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'CAMP="$1"; OUT="${OUT_DIR:?}"; mkdir -p "$OUT" "$CAMP/bundles"\n'
        'printf "tag\\tfanout\\tgate\\tbranch\\tsha\\treason\\n" > "$OUT/RESULT.tsv"\n'
        "while IFS=$'\\t' read -r id slug paths pr ver md; do\n"
        '  [ -z "$id" ] && continue\n'
        '  SHA=$(git -C "$REPO" rev-parse HEAD)\n'
        '  printf "%s\\tAPPROVE\\tPASS\\twip/qctl-%s-%s\\t%s\\t\\n" "$id" "$id" "$slug" "$SHA" >> "$OUT/RESULT.tsv"\n'
        "done < \"$CAMP/manifest.tsv\"\n"
        'echo "#!/usr/bin/env bash" > "$OUT/MERGE_PLAN.sh"\n'
        'echo "# bundle" > "$CAMP/bundles/bundle_BUNDLE.md"\n'
        'echo "integration: PASS" > "$OUT/REPORT.txt"\n'
        'echo "0" > "$OUT/EXIT_CODE"\n'
        "exit 0\n"
    )


def test_concurrent_waves_on_distinct_repos(tmp_path, monkeypatch):
    repo_a = tmp_path / "repo_a"
    repo_b = tmp_path / "repo_b"
    _init_repo(repo_a, {"a.py": "a = 1\n"})
    _init_repo(repo_b, {"a.py": "b = 1\n"})
    ctx, camp = _bind_planes(tmp_path, monkeypatch, repo_a)
    _install_mock_kit(ctx, _pass_campaign_sh())
    limits = ctx.load_limits()
    limits["allowed_repos"] = [str(repo_a.resolve()), str(repo_b.resolve())]
    limits["max_slots"] = 3
    limits["max_batch_size"] = 1
    scheduler.atomic_write(ctx.limits_path, json.dumps(limits) + "\n")

    ok, info, _pool = _admit(ctx, camp, repo_a, "wl_wave_a", [
        _task("WI-WAVE-A1", slug="a1"),
        _task("WI-WAVE-A2", slug="a2"),
    ])
    assert ok, info
    ok, info, _pool = _admit(ctx, camp, repo_b, "wl_wave_b", [_task("WI-WAVE-B1", slug="b1")])
    assert ok, info
    scheduler.cmd_approve(ctx, argparse.Namespace(all=True, p0=False, workload=None, task_ids=[]))

    pool = ctx.load_pool()
    history = ctx.load_history()
    limits = ctx.load_limits()
    meta_a = scheduler.select_and_stage_wave_locked(ctx, pool, history, limits)
    meta_b = scheduler.select_and_stage_wave_locked(ctx, pool, history, limits)
    assert meta_a is not None and meta_b is not None
    assert meta_a["repo"] == str(repo_a.resolve())
    assert meta_b["repo"] == str(repo_b.resolve())
    assert meta_a["wave_id"] != meta_b["wave_id"]
    assert meta_a["campaign_lock"] != meta_b["campaign_lock"]
    assert pathlib.Path(meta_a["campaign_lock"]).name.startswith("qctl_camp_")
    assert pathlib.Path(meta_b["campaign_lock"]).name.startswith("qctl_camp_")
    assert os.environ["CAMPAIGN_LOCK"] not in (meta_a["campaign_lock"], meta_b["campaign_lock"])
    running = [t for t in pool if t["state"] == "running"]
    assert {t["id"] for t in running} == {"WI-WAVE-A1", "WI-WAVE-B1"}
    assert {t["repo"] for t in running} == {str(repo_a.resolve()), str(repo_b.resolve())}
    parked = next(t for t in pool if t["id"] == "WI-WAVE-A2")
    assert parked["state"] == "queued"
    assert scheduler.select_and_stage_wave_locked(ctx, pool, history, limits) is None

    held = os.open(meta_b["campaign_lock"], os.O_CREAT | os.O_RDWR, 0o644)
    try:
        import fcntl
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert scheduler.is_campaign_lock_free(ctx) is False
        assert scheduler.is_campaign_lock_free(ctx, repo=str(repo_b.resolve()), base_ref="main") is False
        assert scheduler.is_campaign_lock_free(ctx, repo=str(repo_a.resolve()), base_ref="main") is True
    finally:
        fcntl.flock(held, fcntl.LOCK_UN)
        os.close(held)
    assert scheduler.is_campaign_lock_free(ctx) is True


def test_oom_exit_137_requeues_without_blocking_dependents(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n"})
    ctx, camp = _bind_planes(tmp_path, monkeypatch, repo)
    mode = tmp_path / "mode.txt"
    mode.write_text("OOM", encoding="utf-8")
    script = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'CAMP="$1"; OUT="${OUT_DIR:?}"; mkdir -p "$OUT" "$CAMP/bundles"\n'
        f'MODE=$(cat "{mode}")\n'
        'printf "tag\\tfanout\\tgate\\tbranch\\tsha\\treason\\n" > "$OUT/RESULT.tsv"\n'
        'if [ "$MODE" = "OOM" ]; then\n'
        '  echo "runner OOM exit 137" > "$OUT/REPORT.txt"\n'
        '  echo "137" > "$OUT/EXIT_CODE"\n'
        "  while IFS=$'\\t' read -r id slug paths pr ver md; do\n"
        '    [ -z "$id" ] && continue\n'
        '    BR="wip/qctl-${id}-${slug}"\n'
        '    git -C "$REPO" branch "$BR" HEAD || true\n'
        '    git -C "$REPO" worktree add "${REPO}-wt-qctl-${id}" "$BR" || true\n'
        "  done < \"$CAMP/manifest.tsv\"\n"
        "  exit 137\n"
        "fi\n"
        "while IFS=$'\\t' read -r id slug paths pr ver md; do\n"
        '  [ -z "$id" ] && continue\n'
        '  SHA=$(git -C "$REPO" rev-parse HEAD)\n'
        '  printf "%s\\tAPPROVE\\tPASS\\twip/qctl-%s-%s\\t%s\\t\\n" "$id" "$id" "$slug" "$SHA" >> "$OUT/RESULT.tsv"\n'
        "done < \"$CAMP/manifest.tsv\"\n"
        'echo "#!/usr/bin/env bash" > "$OUT/MERGE_PLAN.sh"\n'
        'echo "# bundle" > "$CAMP/bundles/bundle_BUNDLE.md"\n'
        'echo "integration: PASS" > "$OUT/REPORT.txt"\n'
        'echo "0" > "$OUT/EXIT_CODE"\n'
        "exit 0\n"
    )
    _install_mock_kit(ctx, script)
    ok, info, _pool = _admit(ctx, camp, repo, "wl_oom", [
        _task("WI-OOM-ONE", slug="one"),
        _task("WI-OOM-DEP", slug="dep", depends_on=["WI-OOM-ONE"]),
    ])
    assert ok, info
    scheduler.cmd_approve(ctx, argparse.Namespace(all=True, p0=False, workload=None, task_ids=[]))
    assert scheduler.run_tick(ctx, sync_wave=True) == 137
    pool = {t["id"]: t for t in ctx.load_pool()}
    assert pool["WI-OOM-ONE"]["state"] == "queued"
    assert pool["WI-OOM-ONE"]["infra_retries"] == 1
    assert pool["WI-OOM-ONE"]["last_note"] == "oom/infra self-heal retry 1/2"
    assert "wave_id" not in pool["WI-OOM-ONE"]
    assert pool["WI-OOM-DEP"]["state"] == "queued"
    events = ctx.load_history()
    assert any(r.get("event") == "REQUEUED_INFRA" and r.get("task_id") == "WI-OOM-ONE" for r in events)
    assert not any(r.get("event") == "FAILED" and r.get("task_id") == "WI-OOM-ONE" for r in events)
    assert not any(r.get("event") == "BLOCKED_DEPENDENCY" and r.get("task_id") == "WI-OOM-DEP" for r in events)
    assert not pathlib.Path(f"{repo.resolve()}-wt-qctl-WI-OOM-ONE").exists()
    branches = subprocess.run(
        ["git", "-C", str(repo), "branch", "--list", "wip/qctl-WI-OOM-ONE-*"],
        capture_output=True, text=True, check=True, env=_git_env(),
    ).stdout
    assert branches.strip() == ""

    mode.write_text("OK", encoding="utf-8")
    assert scheduler.run_tick(ctx, sync_wave=True) == 0
    assert scheduler.run_tick(ctx, sync_wave=True) == 0
    assert ctx.load_pool() == []
    done = [r for r in ctx.load_history() if r.get("event") == "FINISHED" and r.get("state") == "done"]
    assert {r["task_id"] for r in done} >= {"WI-OOM-ONE", "WI-OOM-DEP"}


def test_auto_merge_staging_wip_only_and_unblocks_dependent(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    g = _init_repo(repo, {"a.py": "a = 1\n"})
    ctx, camp = _bind_planes(tmp_path, monkeypatch, repo)
    ok, info, _pool = _admit(
        ctx, camp, repo, "wl_merge_main",
        [_task("WI-MERGE-BAD", slug="bad")],
        auto_merge_staging=True,
    )
    assert not ok and "wip/" in info
    ok, info, _pool = _admit(
        ctx, camp, repo, "wl_merge_rel",
        [_task("WI-MERGE-REL", slug="rel")],
        base_ref="release/1.0",
        auto_merge_staging=True,
    )
    assert not ok and "wip/" in info

    g("checkout", "-b", "wip/stage-test")
    script = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'CAMP="$1"; OUT="${OUT_DIR:?}"; mkdir -p "$OUT" "$CAMP/bundles"\n'
        'printf "tag\\tfanout\\tgate\\tbranch\\tsha\\treason\\n" > "$OUT/RESULT.tsv"\n'
        "while IFS=$'\\t' read -r id slug paths pr ver md; do\n"
        '  [ -z "$id" ] && continue\n'
        '  BR="wip/qctl-${id}-${slug}"\n'
        '  git -C "$REPO" checkout -B "$BR"\n'
        '  echo "$id" >> "$REPO/a.py"\n'
        '  git -C "$REPO" add a.py\n'
        '  git -C "$REPO" -c core.hooksPath=/dev/null -c commit.gpgsign=false '
        '-c user.name=test -c user.email=test@local commit -m "feat(actl): scratch ($id)"\n'
        '  SHA=$(git -C "$REPO" rev-parse HEAD)\n'
        '  git -C "$REPO" checkout "$BASE_REF"\n'
        '  git -C "$REPO" worktree add "${REPO}-wt-qctl-${id}" "$BR"\n'
        '  printf "%s\\tAPPROVE\\tPASS\\t%s\\t%s\\t\\n" "$id" "$BR" "$SHA" >> "$OUT/RESULT.tsv"\n'
        "done < \"$CAMP/manifest.tsv\"\n"
        'echo "#!/usr/bin/env bash" > "$OUT/MERGE_PLAN.sh"\n'
        'echo "# bundle" > "$CAMP/bundles/bundle_BUNDLE.md"\n'
        'echo "integration: PASS" > "$OUT/REPORT.txt"\n'
        'echo "0" > "$OUT/EXIT_CODE"\n'
        "exit 0\n"
    )
    _install_mock_kit(ctx, script)
    ok, info, _pool = _admit(
        ctx, camp, repo, "wl_merge_wip",
        [
            _task("WI-MERGE-ONE", slug="one"),
            _task("WI-MERGE-DEP", slug="dep", depends_on=["WI-MERGE-ONE"]),
        ],
        base_ref="wip/stage-test",
        auto_merge_staging=True,
    )
    assert ok, info
    assert all(t["auto_merge_staging"] is True for t in ctx.load_pool())
    scheduler.cmd_approve(ctx, argparse.Namespace(all=True, p0=False, workload=None, task_ids=[]))
    assert scheduler.run_tick(ctx, sync_wave=True) == 0
    merged = [r for r in ctx.load_history() if r.get("event") == "AUTO_MERGED_STAGING"]
    assert len(merged) == 1 and merged[0]["task_id"] == "WI-MERGE-ONE"
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True, env=_git_env(),
    ).stdout.strip()
    assert merged[0]["commit_sha"] == head
    assert not pathlib.Path(f"{repo.resolve()}-wt-qctl-WI-MERGE-ONE").exists()
    branches = subprocess.run(
        ["git", "-C", str(repo), "branch", "--list", "wip/qctl-WI-MERGE-ONE-*"],
        capture_output=True, text=True, check=True, env=_git_env(),
    ).stdout
    assert branches.strip() == ""
    waiting = {t["id"]: t for t in ctx.load_pool()}
    assert waiting["WI-MERGE-DEP"]["state"] == "queued"
    assert scheduler.run_tick(ctx, sync_wave=True) == 0
    assert ctx.load_pool() == []
    assert any(
        r.get("event") == "AUTO_MERGED_STAGING" and r.get("task_id") == "WI-MERGE-DEP"
        for r in ctx.load_history()
    )


def test_gc_var_tmp_orphans_prunes_only_stale_qctl_camp(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n"})
    ctx, _camp = _bind_planes(tmp_path, monkeypatch, repo)
    root = tmp_path / "vartmp"
    root.mkdir()
    stale = root / "qctl-camp-stale"
    fresh = root / "qctl-camp-fresh"
    other = root / "keep-me"
    owned = root / "qctl-camp-owned"
    for path in (stale, fresh, other, owned):
        path.mkdir()
    old = __import__("time").time() - 4000
    for path in (stale, other, owned):
        os.utime(path, (old, old))
    ctx.save_pool([{
        "id": "WI-GC-RUN",
        "state": "running",
        "wave_id": "wave-owned",
        "wave_camp_dir": str(owned),
        "out_dir": str(owned / "out"),
        "repo": str(repo),
        "base_ref": "main",
    }])
    removed = scheduler.gc_var_tmp_orphans(ctx, max_age_sec=2700, root_dir=str(root))
    assert removed == 1
    assert not stale.exists()
    assert fresh.exists()
    assert other.exists()
    assert owned.exists()


def test_foreman_lint_accepts_qctl_namespace(tmp_path):
    from qctl import foreman_lint

    script = tmp_path / "qctl_job.sh"
    script.write_text(
        "# abash-class: campaign-write\n"
        "git branch wip/qctl-WI-LINT-QCTL-demo\n"
        "git update-ref refs/qctl-archive/WI-LINT-QCTL deadbeef\n"
        "git update-ref refs/archive/qctl/WI-LINT-QCTL deadbeef\n"
        "git worktree add ../repo-wt-qctl-WI-LINT-QCTL wip/qctl-WI-LINT-QCTL-demo\n",
        encoding="utf-8",
    )
    assert foreman_lint.lint(str(script)) == []
    legacy = tmp_path / "legacy_s3_job.sh"
    legacy.write_text(
        "# abash-class: campaign-write\n"
        "git branch -D wip/s3-WI-LINT-S3-demo\n"
        "git worktree remove ../repo-wt-s3-WI-LINT-S3\n",
        encoding="utf-8",
    )
    assert len(foreman_lint.lint(str(legacy))) == 2


def _running_task(tid, wave_id, out_dir, repo, **extra):
    task = {
        "id": tid,
        "slug": extra.pop("slug", tid.split("-")[-1].lower()),
        "priority": 2,
        "lane": "standard",
        "state": "running",
        "profile": "python-actl",
        "repo": str(repo),
        "base_ref": "main",
        "wave_id": wave_id,
        "out_dir": str(out_dir),
        "started_at": "2026-12-17T23:00:00Z",
        "est_sec": 100,
        "allowed_paths": "a.py",
        "slots": 1,
        "admitted_at": "2026-12-17T22:00:00Z",
    }
    task.update(extra)
    return task


def test_live_phase_badges_across_waves_and_live_once(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n"})
    ctx, _camp = _bind_planes(tmp_path, monkeypatch, repo)
    out_a = tmp_path / "wave_a" / "output" / "wave-a"
    out_b = tmp_path / "wave_b" / "output" / "wave-b"
    out_a.mkdir(parents=True)
    out_b.mkdir(parents=True)
    (out_a / "phase.json").write_text(json.dumps({
        "phase": "prove",
        "updated_epoch": 10,
        "items": {"WI-LIVE-A": {"phase": "gate"}},
    }), encoding="utf-8")
    (out_b / "phase.json").write_text(json.dumps({
        "phase": "edit",
        "updated_epoch": 11,
        "items": {"WI-LIVE-B": {"phase": "implement"}},
    }), encoding="utf-8")
    report_a_lines = [f"line-{i:02d}" for i in range(30)]
    report_a = out_a / "REPORT.txt"
    report_a.write_text("\n".join(report_a_lines) + "\n", encoding="utf-8")
    report_b = out_b / "REPORT.txt"
    report_b.write_text("\x1b[31mnoise\x1b[0m\n\nmilestone bravo\n", encoding="utf-8")
    log_b = out_b / "run" / "slot1" / "WI-LIVE-B.log"
    log_b.parent.mkdir(parents=True)
    log_b.write_text("log activity\n", encoding="utf-8")
    now = __import__("time").time()
    os.utime(report_b, (now - 50, now - 50))
    os.utime(log_b, (now - 8, now - 8))
    pool = [
        _running_task("WI-LIVE-A", "wave-a", out_a, repo.resolve(), slug="a"),
        _running_task("WI-LIVE-B", "wave-b", out_b, repo.resolve(), slug="b", base_ref="wip/stage"),
    ]
    ctx.save_pool(pool)
    text = scheduler.render_status_md(ctx, pool, [], ctx.load_limits())
    assert "wave-a" in text and "wave-b" in text
    assert "base=main | MAXPAR=1 | phase=prove | last_activity=" in text
    assert "base=wip/stage | MAXPAR=1 | phase=edit | last_activity=" in text
    assert 'last_activity=' in text and 'ago: "line-29"' in text
    assert 'ago: "milestone bravo"' in text
    assert "phase=gate" in text and "phase=implement" in text
    assert "base=main -> wip/qctl-WI-LIVE-A-a | manual-merge" in text
    assert "base=wip/stage -> wip/qctl-WI-LIVE-B-b | manual-merge" in text
    import re
    match = re.search(r'phase=edit \| last_activity=(\d+)s ago: "milestone bravo"', text)
    assert match, text
    assert 8 <= int(match.group(1)) <= 12

    rc = scheduler.cmd_live(ctx, argparse.Namespace(wave_id=None, once=True))
    assert rc == 0
    live = capsys.readouterr().out
    assert "phase=prove" in live and "phase=edit" in live
    assert "line-05" in live and "line-29" in live
    assert "line-00" not in live
    assert "milestone bravo" in live
    rc = scheduler.cmd_live(ctx, argparse.Namespace(wave_id="wave-a", once=True))
    assert rc == 0
    only_a = capsys.readouterr().out
    assert "## wave-a REPORT.txt" in only_a
    assert "## wave-b REPORT.txt" not in only_a
    assert "line-29" in only_a

    def _raise_interrupt(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(scheduler, "_stdout_tty", lambda: True)
    monkeypatch.setattr(scheduler.time, "sleep", _raise_interrupt)
    assert scheduler.cmd_live(ctx, argparse.Namespace(wave_id="wave-b", once=False)) == 0


def test_inline_dirty_blocker_and_branch_label(tmp_path, monkeypatch):
    repo = tmp_path / "atools-rust"
    _init_repo(repo, {"a.py": "a = 1\n"})
    ctx, camp = _bind_planes(tmp_path, monkeypatch, repo)
    _install_mock_kit(ctx, _pass_campaign_sh())
    ok, info, _pool = _admit(ctx, camp, repo, "wl_block", [_task("WI-BLOCK-ONE", slug="one")])
    assert ok, info
    scheduler.cmd_approve(ctx, argparse.Namespace(all=True, p0=False, workload=None, task_ids=[]))
    bench = repo / "bench"
    bench.mkdir()
    (bench / "note.txt").write_text("x\n", encoding="utf-8")
    status = scheduler.render_status_md(ctx, ctx.load_pool(), ctx.load_history(), ctx.load_limits())
    assert "[BLOCKED: atools-rust DIRTY (?? bench/)]" in status
    assert "base=main -> wip/qctl-WI-BLOCK-ONE-one | manual-merge" in status
    assert "lane=standard" in status


def test_queue_stalled_alert_dedup_and_clear(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n"})
    ctx, camp = _bind_planes(tmp_path, monkeypatch, repo)
    _install_mock_kit(ctx, _pass_campaign_sh())
    ok, info, _pool = _admit(ctx, camp, repo, "wl_stall", [_task("WI-STALL-ONE", slug="one")])
    assert ok, info
    scheduler.cmd_approve(ctx, argparse.Namespace(all=True, p0=False, workload=None, task_ids=[]))
    (repo / "dirty.txt").write_text("noise\n", encoding="utf-8")
    calls = []

    def _fake_send(*args, **kwargs):
        calls.append({"args": args, "kwargs": kwargs})
        return True

    monkeypatch.delenv("ATOOLS_NOTIFY_DISABLE", raising=False)
    monkeypatch.delenv("QCTL_ROOT", raising=False)
    monkeypatch.setattr("qctl.scheduler.status.send_telegram", _fake_send)
    clock = {"t": 1_700_000_000.0}
    monkeypatch.setattr(scheduler.time, "time", lambda: clock["t"])
    pool = ctx.load_pool()
    history = ctx.load_history()
    limits = ctx.load_limits()
    scheduler.check_and_emit_stall_alert(ctx, pool, history, limits)
    tracker = ctx.state_dir / "stall_tracker.json"
    assert tracker.is_file()
    assert not (ctx.alerts_dir / "QUEUE_STALLED.md").exists()
    assert calls == []
    clock["t"] += 120
    scheduler.check_and_emit_stall_alert(ctx, pool, history, limits)
    alert = ctx.alerts_dir / "QUEUE_STALLED.md"
    assert alert.is_file()
    body = alert.read_text(encoding="utf-8")
    assert "DIRTY" in body and "dirty.txt" in body
    assert "remediation:" in body
    stalled = [r for r in ctx.load_history() if r.get("event") == "QUEUE_STALLED"]
    assert len(stalled) == 1
    assert len(calls) == 1
    assert calls[0]["kwargs"].get("general_group") == "bench_alert"
    assert calls[0]["kwargs"].get("disable_notification") is False
    clock["t"] += 30
    scheduler.check_and_emit_stall_alert(ctx, pool, history, limits)
    assert len([r for r in ctx.load_history() if r.get("event") == "QUEUE_STALLED"]) == 1
    assert len(calls) == 1
    (repo / "dirty.txt").unlink()
    scheduler.check_and_emit_stall_alert(ctx, pool, history, limits)
    assert not tracker.exists()
    assert not alert.exists()


def test_auto_merge_refs_pattern_merges_wip_and_refuses_main(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    g = _init_repo(repo, {"a.py": "a = 1\n"})
    ctx, camp = _bind_planes(tmp_path, monkeypatch, repo)
    script = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'CAMP="$1"; OUT="${OUT_DIR:?}"; mkdir -p "$OUT" "$CAMP/bundles"\n'
        'printf "tag\\tfanout\\tgate\\tbranch\\tsha\\treason\\n" > "$OUT/RESULT.tsv"\n'
        "while IFS=$'\\t' read -r id slug paths pr ver md; do\n"
        '  [ -z "$id" ] && continue\n'
        '  BR="wip/qctl-${id}-${slug}"\n'
        '  git -C "$REPO" checkout -B "$BR"\n'
        '  echo "$id" >> "$REPO/a.py"\n'
        '  git -C "$REPO" add a.py\n'
        '  git -C "$REPO" -c core.hooksPath=/dev/null -c commit.gpgsign=false '
        '-c user.name=test -c user.email=test@local commit -m "feat(actl): scratch ($id)"\n'
        '  SHA=$(git -C "$REPO" rev-parse HEAD)\n'
        '  git -C "$REPO" checkout "$BASE_REF"\n'
        '  git -C "$REPO" worktree add "${REPO}-wt-qctl-${id}" "$BR"\n'
        '  printf "%s\\tAPPROVE\\tPASS\\t%s\\t%s\\t\\n" "$id" "$BR" "$SHA" >> "$OUT/RESULT.tsv"\n'
        "done < \"$CAMP/manifest.tsv\"\n"
        'echo "#!/usr/bin/env bash" > "$OUT/MERGE_PLAN.sh"\n'
        'echo "# bundle" > "$CAMP/bundles/bundle_BUNDLE.md"\n'
        'echo "integration: PASS" > "$OUT/REPORT.txt"\n'
        'echo "0" > "$OUT/EXIT_CODE"\n'
        "exit 0\n"
    )
    _install_mock_kit(ctx, script)
    limits = ctx.load_limits()
    limits["auto_merge_refs"] = ["*", "main", "wip/*"]
    scheduler.atomic_write(ctx.limits_path, json.dumps(limits) + "\n")
    assert ctx.load_limits()["auto_merge_refs"] == ["*", "main", "wip/*"]
    fresh = scheduler.QueueContext(tmp_path / "empty-defaults")
    assert fresh.load_limits()["auto_merge_refs"] == []

    ok, info, _pool = _admit(ctx, camp, repo, "wl_am_main", [_task("WI-AMREF-MAIN", slug="main")])
    assert ok, info
    assert ctx.load_pool()[0]["auto_merge_staging"] is False
    scheduler.cmd_approve(ctx, argparse.Namespace(all=True, p0=False, workload=None, task_ids=[]))
    assert scheduler.run_tick(ctx, sync_wave=True) == 0
    assert not any(r.get("event") == "AUTO_MERGED_STAGING" for r in ctx.load_history())
    main_body = (repo / "a.py").read_text(encoding="utf-8")
    assert "WI-AMREF-MAIN" not in main_body

    g("checkout", "-b", "wip/rust-w7-stage")
    ok, info, _pool = _admit(
        ctx, camp, repo, "wl_am_wip",
        [_task("WI-AMREF-WIP", slug="wip")],
        base_ref="wip/rust-w7-stage",
    )
    assert ok, info
    assert any(t["id"] == "WI-AMREF-WIP" and t["auto_merge_staging"] is False for t in ctx.load_pool())
    scheduler.cmd_approve(ctx, argparse.Namespace(all=True, p0=False, workload=None, task_ids=[]))
    queued = ctx.load_pool()
    status = scheduler.render_status_md(ctx, queued, ctx.load_history(), ctx.load_limits())
    assert "base=wip/rust-w7-stage -> wip/qctl-WI-AMREF-WIP-wip | auto-merge" in status
    assert scheduler.run_tick(ctx, sync_wave=True) == 0
    merged = [r for r in ctx.load_history() if r.get("event") == "AUTO_MERGED_STAGING"]
    assert len(merged) == 1 and merged[0]["task_id"] == "WI-AMREF-WIP"
    assert "WI-AMREF-WIP" in (repo / "a.py").read_text(encoding="utf-8")
    assert not pathlib.Path(f"{repo.resolve()}-wt-qctl-WI-AMREF-WIP").exists()


def test_scoped_hold_blocks_only_matching_ref_and_stale_pause(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    g = _init_repo(repo, {"a.py": "a = 1\n"})
    g("checkout", "-b", "other")
    g("checkout", "main")
    ctx, camp = _bind_planes(tmp_path, monkeypatch, repo)
    _install_mock_kit(ctx, _pass_campaign_sh())
    limits = ctx.load_limits()
    limits["max_slots"] = 2
    limits["max_batch_size"] = 1
    scheduler.atomic_write(ctx.limits_path, json.dumps(limits) + "\n")
    ok, info, _pool = _admit(
        ctx, camp, repo, "wl_hold_main",
        [_task("WI-HOLD-MAIN", slug="main", priority=1)],
        base_ref="main",
    )
    assert ok, info
    ok, info, _pool = _admit(
        ctx, camp, repo, "wl_hold_other",
        [_task("WI-HOLD-OTHER", slug="other", priority=2)],
        base_ref="other",
    )
    assert ok, info
    scheduler.cmd_approve(ctx, argparse.Namespace(all=True, p0=False, workload=None, task_ids=[]))
    canon = str(repo.resolve())
    exp = __import__("time").time() + 3600
    scheduler.atomic_write(ctx.state_dir / "state.json", json.dumps({
        "scoped_holds": {
            f"{canon}::main": {
                "expires_at": exp,
                "reason": "branch freeze",
                "owner": "owner1",
            }
        }
    }) + "\n")
    pool = ctx.load_pool()
    history = ctx.load_history()
    limits = ctx.load_limits()
    meta = scheduler.select_and_stage_wave_locked(ctx, pool, history, limits)
    assert meta is not None
    assert meta["base_ref"] == "other"
    assert meta["task_ids"] == ["WI-HOLD-OTHER"]
    held = next(t for t in pool if t["id"] == "WI-HOLD-MAIN")
    assert held["state"] == "queued"
    status = scheduler.render_status_md(ctx, pool, history, limits)
    assert "[BLOCKED: SCOPED_HOLD (branch freeze," in status
    assert "s left)]" in status

    ctx.save_pool(pool)
    pause_exp = __import__("time").time() + 5000
    scheduler.atomic_write(ctx.state_dir / "state.json", json.dumps({
        "scoped_holds": {
            f"{canon}::main": {
                "expires_at": exp,
                "reason": "branch freeze",
                "owner": "owner1",
            }
        },
        "hold_expires_at": pause_exp,
        "pause_owner": "owner1",
    }) + "\n")
    scheduler.atomic_write(ctx.pause_path, "merge window\n", 0o644)
    old = __import__("time").time() - 700
    os.utime(ctx.pause_path, (old, old))
    monkeypatch.setenv("ATOOLS_NOTIFY_DISABLE", "1")
    assert scheduler.run_tick(ctx, sync_wave=False) == 0
    stale = ctx.alerts_dir / "STALE_PAUSED.md"
    assert stale.is_file()
    first_body = stale.read_text(encoding="utf-8")
    assert "merge window" in first_body
    assert "owner1" in first_body
    assert "ttl_sec:" in first_body
    header = scheduler.render_status_md(ctx, ctx.load_pool(), ctx.load_history(), ctx.load_limits())
    assert "State: PAUSED (merge window) hold_expires_at=" in header
    events = [r for r in ctx.load_history() if r.get("event") == "STALE_PAUSED"]
    assert len(events) == 1
    __import__("time").sleep(1.1)
    assert scheduler.run_tick(ctx, sync_wave=False) == 0
    second_body = stale.read_text(encoding="utf-8")
    first_ttl = next(line for line in first_body.splitlines() if line.startswith("- ttl_sec:"))
    second_ttl = next(line for line in second_body.splitlines() if line.startswith("- ttl_sec:"))
    assert first_ttl != second_ttl
    assert len([r for r in ctx.load_history() if r.get("event") == "STALE_PAUSED"]) == 1
    tracker = json.loads((ctx.state_dir / "stale_pause_tracker.json").read_text(encoding="utf-8"))
    assert "ttl" not in tracker["alerted_fingerprint"].split("|")[-1] or tracker["alerted_fingerprint"].endswith(
        scheduler._fixed_exp_token(pause_exp)
    )
    assert tracker["alerted_fingerprint"].endswith(scheduler._fixed_exp_token(pause_exp))
    scheduler.cmd_resume(ctx)
    assert not stale.exists()
    assert not ctx.pause_path.exists()



def test_status_surfaces_rejected_events_and_tui_once_md(tmp_path, monkeypatch):
    """Regression: recent REJECTED events appear in Markdown and TUI status; --md/--once behave cleanly."""
    from qctl import tui

    monkeypatch.setenv("QCTL_ROOT", str(tmp_path))
    ctx = scheduler.QueueContext()
    ctx.ensure_dirs()
    ctx.emit_event("REJECTED", {"file": "bad.workload.json", "workload_id": "wl_bad_1", "reason": "bad schema"})
    md = scheduler.render_status_md(ctx, ctx.load_pool(), ctx.load_history(), ctx.load_limits())
    assert "Recent Ingress Rejections (REJECTED)" in md
    assert "wl_bad_1" in md
    assert "bad schema" in md
    dash = tui.render_dashboard(ctx, color=False)
    assert "RECENT REJECTIONS" in dash
    assert "wl_bad_1" in dash
    assert tui.cmd_status(ctx, ["--md"]) is None
    assert tui.cmd_status(ctx, ["--tui", "--once", "--no-color"]) == 0
