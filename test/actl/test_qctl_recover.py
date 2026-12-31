"""Hermetic coverage for read-only qctl recover and INTEG=FAIL archive."""
import argparse
import json
import os
import pathlib
import subprocess
import sys

from qctl import scheduler
from qctl.recover import cmd_recover


def _git_env():
    env = dict(os.environ)
    env.pop("ATOOLS_ALLOW_PUSH", None)
    env.pop("ATOOLS_ALLOW_MAIN", None)
    env.update({
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@local",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@local",
    })
    return env


def _git(repo, *args, check=True):
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
        check=check,
        capture_output=True,
        text=True,
        env=_git_env(),
    )


def _init_repo(repo: pathlib.Path):
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@local")
    _git(repo, "config", "user.name", "test")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "config", "core.hooksPath", "/dev/null")
    (repo / "a.py").write_text("a = 1\n", encoding="utf-8")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-m", "init")
    return repo.resolve()


def _snap(repo: pathlib.Path) -> str:
    refs = _git(repo, "for-each-ref").stdout
    trees = _git(repo, "worktree", "list", "--porcelain").stdout
    status = _git(repo, "status", "--porcelain=v1").stdout
    return refs + "\n" + trees + "\n" + status


def _bind(tmp_path, monkeypatch, repo: pathlib.Path):
    code = tmp_path / "code"
    var = tmp_path / "var"
    sync = tmp_path / "sync"
    (code / "launchkit" / "profiles").mkdir(parents=True)
    (var / "campaigns" / "c1" / "prompts").mkdir(parents=True)
    (code / "launchkit" / "profiles" / "python-actl.sh").write_text("# mock\n", encoding="utf-8")
    (code / "launchkit" / "profiles" / "rust-w7.sh").write_text("# mock\n", encoding="utf-8")
    monkeypatch.delenv("QCTL_ROOT", raising=False)
    monkeypatch.setenv("QCTL_ALLOW_UNSANDBOXED", "1")
    monkeypatch.delenv("ATOOLS_ALLOW_PUSH", raising=False)
    monkeypatch.delenv("ATOOLS_ALLOW_MAIN", raising=False)
    monkeypatch.setenv("QCTL_CODE_ROOT", str(code))
    monkeypatch.setenv("QCTL_VAR_DIR", str(var))
    monkeypatch.setenv("QCTL_SYNC_DIR", str(sync))
    monkeypatch.setenv("QCTL_ABASH_ROOT", str(tmp_path / "abash"))
    monkeypatch.setenv("QCTL_OWNER_KEY", str(tmp_path / "owner.key"))
    monkeypatch.setenv("CAMPAIGN_LOCK", str(tmp_path / "camp.lock"))
    (tmp_path / "abash").mkdir()
    ctx = scheduler.QueueContext()
    limits = ctx.load_limits()
    limits["allowed_repos"] = [str(repo)]
    limits["allowed_profiles"] = ["python-actl", "rust-w7"]
    limits["min_mem_mb"] = 1
    limits["min_mem_per_extra_slot_mb"] = 1
    limits["min_disk_var_tmp_mb"] = 1
    scheduler.atomic_write(ctx.limits_path, json.dumps(limits) + "\n")
    (var / "campaigns" / "c1" / "prompts" / "task.md").write_text("Do {{TAG}}\n", encoding="utf-8")
    return ctx


def _branch_at(repo, name: str, commit: bool):
    if commit:
        _git(repo, "checkout", "-B", name)
        (repo / "a.py").write_text(f"a = {name}\n", encoding="utf-8")
        _git(repo, "add", "a.py")
        _git(repo, "commit", "-m", f"feat(actl): scratch ({name})")
        _git(repo, "checkout", "main")
    else:
        _git(repo, "branch", name, "HEAD")
    return _git(repo, "rev-parse", name).stdout.strip()


def _add_worktree(repo, tid: str, branch: str) -> pathlib.Path:
    path = pathlib.Path(f"{repo}-wt-qctl-{tid}")
    _git(repo, "worktree", "add", str(path), branch)
    return path


def test_recover_readonly_lists_unmerged_pass_and_orphan(tmp_path, monkeypatch, capsys):
    repo = _init_repo(tmp_path / "repo")
    ctx = _bind(tmp_path, monkeypatch, repo)
    pass_tid = "WI-RCV-KEEP"
    fail_tid = "WI-RCV-FAIL"
    pass_branch = f"wip/qctl-{pass_tid}-keep"
    fail_branch = f"wip/qctl-{fail_tid}-fail"
    pass_sha = _branch_at(repo, pass_branch, commit=True)
    _branch_at(repo, fail_branch, commit=False)
    fail_wt = _add_worktree(repo, fail_tid, fail_branch)
    wid = "wave-rcv-keep"
    plan = ctx.outbox_dir / f"{wid}_MERGE_PLAN.sh"
    plan.write_text(f"git merge --no-ff {pass_branch}\n", encoding="utf-8")
    result = ctx.outbox_dir / "RESULT.tsv"
    result.write_text(
        "tag\tfanout\tgate\tbranch\tsha\treason\n"
        f"{pass_tid}\tAPPROVE\tPASS\t{pass_branch}\t{pass_sha}\t\n"
        f"{fail_tid}\tAPPROVE\tFAIL\t{fail_branch}\t{'0' * 40}\tgate fail\n",
        encoding="utf-8",
    )
    ctx.emit_event("WAVE_COMPLETED", {
        "wave_id": wid,
        "repo": str(repo),
        "base_ref": "main",
        "tasks": [pass_tid, fail_tid],
        "passed_tasks": [pass_tid],
        "failed_tasks": [fail_tid],
        "requeued_tasks": [],
        "merge_plan": str(plan),
    })
    ctx.emit_event("FAILED", {
        "task_id": fail_tid,
        "wave_id": wid,
        "state": "failed",
        "reason": "gate fail",
    })
    ctx.save_pool([
        {
            "id": "WI-RCV-WAIT",
            "state": "awaiting_ok",
            "repo": str(repo),
            "base_ref": "main",
            "last_note": "needs owner review",
        },
        {
            "id": fail_tid,
            "state": "failed",
            "repo": str(repo),
            "base_ref": "main",
            "wave_id": wid,
            "last_note": "gate exploded",
        },
    ])
    before_git = _snap(repo)
    before_hist = ctx.history_path.read_bytes()
    before_pool = ctx.pool_path.read_bytes()

    rc = cmd_recover(ctx, [])
    out = capsys.readouterr().out
    assert rc == 0
    assert f"UNMERGED_PASS {pass_tid} {pass_branch} {repo} main {pass_sha}" in out
    assert f"merge --no-ff {pass_branch}" in out
    assert f"MERGE_PLAN {plan}" in out
    assert f"ORPHAN_BRANCH {fail_branch} {fail_tid}" in out
    assert f"ORPHAN_WORKTREE {fail_wt} {fail_tid}" in out
    orphan_lines = [ln for ln in out.splitlines() if ln.startswith("ORPHAN_")]
    assert all(pass_branch not in ln for ln in orphan_lines)
    assert "QUEUE_TASK WI-RCV-WAIT awaiting_ok needs owner review" in out
    assert f"QUEUE_TASK {fail_tid} failed gate exploded" in out
    assert _snap(repo) == before_git
    assert ctx.history_path.read_bytes() == before_hist
    assert ctx.pool_path.read_bytes() == before_pool

    monkeypatch.setattr(sys, "argv", ["qctl", "recover"])
    assert scheduler.main() == 0
    out_main = capsys.readouterr().out
    assert f"UNMERGED_PASS {pass_tid} {pass_branch}" in out_main
    assert _snap(repo) == before_git
    assert ctx.history_path.read_bytes() == before_hist


def test_prune_refuses_pass_and_running_and_removes_failed_wave(tmp_path, monkeypatch, capsys):
    repo = _init_repo(tmp_path / "repo")
    ctx = _bind(tmp_path, monkeypatch, repo)
    wid = "wave-rcv-prune"
    specs = {
        "WI-RCV-PASS": True,
        "WI-RCV-FAIL": False,
        "WI-RCV-RUN": False,
    }
    shas = {}
    trees = {}
    for tid, commit in specs.items():
        slug = tid.split("-")[-1].lower()
        branch = f"wip/qctl-{tid}-{slug}"
        shas[tid] = _branch_at(repo, branch, commit=commit)
        trees[tid] = _add_worktree(repo, tid, branch)
    pass_branch = "wip/qctl-WI-RCV-PASS-pass"
    fail_branch = "wip/qctl-WI-RCV-FAIL-fail"
    run_branch = "wip/qctl-WI-RCV-RUN-run"
    ctx.emit_event("WAVE_COMPLETED", {
        "wave_id": wid,
        "repo": str(repo),
        "base_ref": "main",
        "tasks": list(specs),
        "passed_tasks": ["WI-RCV-PASS"],
        "failed_tasks": ["WI-RCV-FAIL"],
        "requeued_tasks": [],
        "merge_plan": "",
    })
    ctx.emit_event("FINISHED", {
        "task_id": "WI-RCV-PASS",
        "state": "done",
        "wave_id": wid,
        "branch": pass_branch,
        "commit_sha": shas["WI-RCV-PASS"],
    })
    ctx.emit_event("FAILED", {
        "task_id": "WI-RCV-FAIL",
        "state": "failed",
        "wave_id": wid,
        "reason": "gate fail",
    })
    ctx.save_pool([{
        "id": "WI-RCV-RUN",
        "state": "running",
        "wave_id": wid,
        "repo": str(repo),
        "base_ref": "main",
        "last_note": "running",
    }])
    before_git = _snap(repo)
    before_hist = ctx.history_path.read_bytes()

    rc = cmd_recover(ctx, ["--prune"])
    captured = capsys.readouterr()
    assert rc == 2
    assert "REFUSE" in (captured.err + captured.out)
    assert "--wave" in (captured.err + captured.out)
    assert _snap(repo) == before_git
    assert ctx.history_path.read_bytes() == before_hist

    rc = cmd_recover(ctx, argparse.Namespace(prune=True, wave=wid))
    out = capsys.readouterr().out
    assert rc == 2
    assert f"REFUSE unmerged PASS branch {pass_branch}" in out
    assert f"REFUSE running worktree {trees['WI-RCV-RUN']}" in out
    assert f"PRUNED_BRANCH {fail_branch}" in out
    assert trees["WI-RCV-PASS"].exists()
    assert trees["WI-RCV-RUN"].exists()
    assert not trees["WI-RCV-FAIL"].exists()
    assert _git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{pass_branch}").returncode == 0
    assert _git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{run_branch}").returncode == 0
    assert _git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{fail_branch}", check=False).returncode != 0
    assert ctx.history_path.read_bytes() == before_hist


def test_integ_fail_requeue_archives_stale_branch_for_clean_preflight(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path / "repo")
    ctx = _bind(tmp_path, monkeypatch, repo)
    mode = tmp_path / "mode.txt"
    mode.write_text("INTEG", encoding="utf-8")
    script = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'CAMP="$1"; OUT="${OUT_DIR:?}"; mkdir -p "$OUT" "$CAMP/bundles"\n'
        f'MODE=$(cat "{mode}")\n'
        'printf "tag\\tfanout\\tgate\\tbranch\\tsha\\treason\\n" > "$OUT/RESULT.tsv"\n'
        'if [ "$MODE" = "INTEG" ]; then\n'
        "  while IFS=$'\\t' read -r id slug paths pr ver md; do\n"
        '    [ -z "$id" ] && continue\n'
        '    BR="wip/qctl-${id}-${slug}"\n'
        '    git -C "$REPO" branch "$BR" HEAD\n'
        '    git -C "$REPO" worktree add "${REPO}-wt-qctl-${id}" "$BR"\n'
        '    SHA=$(git -C "$REPO" rev-parse "$BR")\n'
        '    printf "%s\\tAPPROVE\\tPASS\\t%s\\t%s\\t\\n" "$id" "$BR" "$SHA" >> "$OUT/RESULT.tsv"\n'
        "  done < \"$CAMP/manifest.tsv\"\n"
        '  echo "integration: FAIL" > "$OUT/REPORT.txt"\n'
        '  echo "12" > "$OUT/EXIT_CODE"\n'
        "  exit 12\n"
        "fi\n"
        "while IFS=$'\\t' read -r id slug paths pr ver md; do\n"
        '  [ -z "$id" ] && continue\n'
        '  if git -C "$REPO" branch --list "wip/qctl-${id}-*" | grep -q . || [ -e "${REPO}-wt-qctl-${id}" ]; then\n'
        '    echo "EXIT-2 leftover branch/worktree" > "$OUT/REPORT.txt"\n'
        '    echo "2" > "$OUT/EXIT_CODE"\n'
        "    exit 2\n"
        "  fi\n"
        '  SHA=$(git -C "$REPO" rev-parse HEAD)\n'
        '  printf "%s\\tAPPROVE\\tPASS\\twip/qctl-%s-%s\\t%s\\t\\n" "$id" "$id" "$slug" "$SHA" >> "$OUT/RESULT.tsv"\n'
        "done < \"$CAMP/manifest.tsv\"\n"
        'echo "#!/usr/bin/env bash" > "$OUT/MERGE_PLAN.sh"\n'
        'echo "# bundle" > "$CAMP/bundles/bundle_BUNDLE.md"\n'
        'echo "integration: PASS" > "$OUT/REPORT.txt"\n'
        'echo "0" > "$OUT/EXIT_CODE"\n'
        "exit 0\n"
    )
    code = pathlib.Path(os.environ["QCTL_CODE_ROOT"])
    kit = code / "launchkit"
    camp_sh = kit / "campaign.sh"
    camp_sh.write_text(script, encoding="utf-8")
    os.chmod(camp_sh, 0o755)
    sums = subprocess.run(
        ["sha256sum", "campaign.sh", "profiles/python-actl.sh", "profiles/rust-w7.sh"],
        cwd=str(kit), capture_output=True, text=True, check=True,
    ).stdout
    (kit / "SHA256SUMS").write_text(sums, encoding="utf-8")
    limits = ctx.load_limits()
    limits["pinned_kit_sha256sums"] = scheduler.sha256_file(kit / "SHA256SUMS")
    scheduler.atomic_write(ctx.limits_path, json.dumps(limits) + "\n")

    camp = ctx.var_dir / "campaigns" / "c1"
    tid = "WI-HEAL-ONE"
    data = {
        "schema_version": 3,
        "action": "submit",
        "workload_id": "wl_heal",
        "submitted_by": {"provider": "gemini", "session": "s", "symbol": "t"},
        "source_dir": str(camp),
        "repo": str(repo),
        "base_ref": "main",
        "profile": "python-actl",
        "tasks": [{
            "id": tid,
            "slug": "one",
            "priority": 2,
            "allowed_paths": "a.py",
            "prompt": "prompts/task.md",
            "verify": "true",
            "est_sec": 100,
        }],
    }
    fpath = ctx.inbox_dir / "wl_heal.workload.json"
    fpath.write_text(json.dumps(data), encoding="utf-8")
    pool = ctx.load_pool()
    ok, info = scheduler.validate_and_admit_workload(
        ctx, fpath, data, pool, ctx.load_history(), ctx.load_limits()
    )
    assert ok, info
    ctx.save_pool(pool)
    assert scheduler.cmd_approve(
        ctx, argparse.Namespace(all=True, p0=False, workload=None, task_ids=[])
    ) == 0
    assert scheduler.run_tick(ctx, sync_wave=True) == 12

    task = ctx.load_pool()[0]
    assert task["id"] == tid
    assert task["state"] == "queued"
    assert task["singleton_only"] is True
    assert not pathlib.Path(f"{repo}-wt-qctl-{tid}").exists()
    listed = _git(repo, "branch", "--list", f"wip/qctl-{tid}-*").stdout
    assert listed.strip() == ""
    events = [rec for rec in ctx.load_history() if rec.get("event") == "STALE_WORKTREE_ARCHIVED"]
    assert len(events) == 1
    archive_ref = events[0]["archive_ref"]
    assert archive_ref.startswith("refs/qctl-archive/")
    assert events[0]["branch"] == f"wip/qctl-{tid}-one"
    assert events[0]["task_id"] == tid
    archived = _git(repo, "rev-parse", f"{archive_ref}^{{commit}}").stdout.strip()
    assert archived == events[0]["commit_sha"]
    assert _git(repo, "merge-base", "--is-ancestor", archived, "main").returncode == 0

    mode.write_text("OK", encoding="utf-8")
    assert scheduler.run_tick(ctx, sync_wave=True) == 0
    assert ctx.load_pool() == []
    assert any(
        rec.get("event") == "FINISHED" and rec.get("task_id") == tid and rec.get("state") == "done"
        for rec in ctx.load_history()
    )
