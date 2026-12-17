"""Unit tests for pre-actl (qctl) 3-plane scheduler and foreman_lint."""
import argparse
import json
import os
import pathlib
import subprocess
import sys

from pre_actl import scheduler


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
    lint_py = repo_root / "src" / "pre_actl" / "foreman_lint.py"
    qctl_sh = repo_root / "bin" / "qctl"
    daemon_sh = repo_root / "src" / "pre_actl" / "daemon.sh"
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
    assert scheduler.scope_touches_sensitive("src/pre_actl/scheduler.py", prefixes) is True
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
        ("wl_pre", "WI-LANE-PRE", "src/pre_actl/scheduler.py"),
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


def test_foreman_lint_accepts_qctl_namespace(tmp_path):
    from pre_actl import foreman_lint

    script = tmp_path / "qctl_job.sh"
    script.write_text(
        "# abash-class: campaign-write\n"
        "git branch wip/qctl-WI-LINT-QCTL-demo\n"
        "git update-ref refs/qctl-archive/WI-LINT-QCTL deadbeef\n"
        "git update-ref refs/archive/qctl/WI-LINT-QCTL deadbeef\n"
        "git worktree add ../repo-wt-qctl-WI-LINT-QCTL wip/qctl-WI-LINT-QCTL-demo\n"
        "git branch -D wip/s3-WI-LINT-S3-demo\n"
        "git worktree remove ../repo-wt-s3-WI-LINT-S3\n"
        "git update-ref refs/s3-archive/WI-LINT-S3 deadbeef\n",
        encoding="utf-8",
    )
    assert foreman_lint.lint(str(script)) == []

