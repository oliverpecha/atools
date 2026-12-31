"""Hermetic coverage for headless wip/* train bootstrap, EXIT-10 survivor merges, and cutover."""
import argparse
import json
import os
import pathlib
import subprocess
import sys

from qctl import autopilot, scheduler, trains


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
    env.pop("ATOOLS_ALLOW_MAIN", None)
    env.pop("ATOOLS_ALLOW_PUSH", None)
    return env


def _git(repo, *args):
    proc = subprocess.run(
        ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True, text=True, env=_git_env(),
    )
    return proc.stdout.strip()


def _init_repo(repo: pathlib.Path, files, branch="main"):
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", "init", "-b", branch],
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


def _bind_planes(tmp_path, monkeypatch, repo: pathlib.Path):
    code = tmp_path / "code"
    var = tmp_path / "var"
    sync = tmp_path / "sync"
    (code / "launchkit" / "profiles").mkdir(parents=True)
    (var / "campaigns" / "c1" / "prompts").mkdir(parents=True)
    (code / "launchkit" / "profiles" / "python-actl.sh").write_text("# mock\n", encoding="utf-8")
    (code / "launchkit" / "profiles" / "rust-w7.sh").write_text("# mock\n", encoding="utf-8")
    monkeypatch.delenv("QCTL_ROOT", raising=False)
    monkeypatch.setenv("QCTL_ALLOW_UNSANDBOXED", "1")
    monkeypatch.setenv("QCTL_CODE_ROOT", str(code))
    monkeypatch.setenv("QCTL_VAR_DIR", str(var))
    monkeypatch.setenv("QCTL_SYNC_DIR", str(sync))
    monkeypatch.setenv("QCTL_OWNER_KEY", str(tmp_path / "owner.key"))
    monkeypatch.setenv("CAMPAIGN_LOCK", str(tmp_path / "camp.lock"))
    monkeypatch.setenv("ATOOLS_NOTIFY_DISABLE", "1")
    monkeypatch.delenv("ATOOLS_ALLOW_MAIN", raising=False)
    monkeypatch.delenv("ATOOLS_ALLOW_PUSH", raising=False)
    ctx = scheduler.QueueContext()
    limits = ctx.load_limits()
    limits["allowed_repos"] = [str(repo.resolve())]
    limits["allowed_profiles"] = ["python-actl", "rust-w7"]
    scheduler.atomic_write(ctx.limits_path, json.dumps(limits) + "\n")
    (var / "campaigns" / "c1" / "prompts" / "task.md").write_text("Do {{TAG}}\n", encoding="utf-8")
    return ctx, var / "campaigns" / "c1"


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


def _approve(ctx):
    scheduler.cmd_approve(ctx, argparse.Namespace(all=True, p0=False, workload=None, task_ids=[]))


_HEADLESS_CAMPAIGN = """#!/usr/bin/env bash
set -euo pipefail
CAMP="$1"; OUT="${OUT_DIR:?}"; mkdir -p "$OUT" "$CAMP/bundles"
printf "tag\\tfanout\\tgate\\tbranch\\tsha\\treason\\n" > "$OUT/RESULT.tsv"
fail=0
while IFS=$'\\t' read -r id slug paths pr ver md; do
  [ -z "$id" ] && continue
  BR="wip/qctl-${id}-${slug}"
  WT="${REPO}-wt-qctl-${id}"
  git -C "$REPO" worktree add -b "$BR" "$WT" "$BASE_SHA"
  FILE="${paths%% *}"
  echo "$id" >> "$WT/$FILE"
  git -C "$WT" add "$FILE"
  git -C "$WT" -c core.hooksPath=/dev/null -c commit.gpgsign=false \\
    -c user.name=test -c user.email=test@local commit -m "feat(actl): scratch ($id)"
  SHA=$(git -C "$WT" rev-parse HEAD)
  GATE=PASS
  if [ "$id" = "WI-E10-BAD" ]; then GATE=FAIL; fail=1; fi
  printf "%s\\tAPPROVE\\t%s\\t%s\\t%s\\t\\n" "$id" "$GATE" "$BR" "$SHA" >> "$OUT/RESULT.tsv"
done < "$CAMP/manifest.tsv"
echo "#!/usr/bin/env bash" > "$OUT/MERGE_PLAN.sh"
echo "# bundle" > "$CAMP/bundles/bundle_BUNDLE.md"
echo "integration: PASS" > "$OUT/REPORT.txt"
if [ "$fail" -eq 1 ]; then echo "10" > "$OUT/EXIT_CODE"; exit 10; fi
echo "0" > "$OUT/EXIT_CODE"
exit 0
"""


def _merged_ids(ctx):
    return [r.get("task_id") for r in ctx.load_history() if r.get("event") == "AUTO_MERGED_STAGING"]


def _assert_primary_main(repo: pathlib.Path, main_sha: str) -> None:
    assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert _git(repo, "rev-parse", "HEAD") == main_sha
    assert _git(repo, "status", "--porcelain=v1", "--untracked-files=normal") == ""


def test_headless_multi_project_bootstrap_and_automerge(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n", "b.py": "b = 1\n"})
    ctx, camp = _bind_planes(tmp_path, monkeypatch, repo)
    _install_mock_kit(ctx, _HEADLESS_CAMPAIGN)
    main_sha = _git(repo, "rev-parse", "HEAD")

    side = tmp_path / "nomain"
    _init_repo(side, {"a.py": "side\n"}, branch="other")
    ok, msg = trains.ensure_wip_base_ref(ctx, str(side.resolve()), "main")
    assert ok and msg == ""
    missing = subprocess.run(
        ["git", "-C", str(side), "rev-parse", "--verify", "refs/heads/main"],
        capture_output=True, text=True, env=_git_env(),
    )
    assert missing.returncode != 0
    side_head = _git(side, "rev-parse", "HEAD")
    ok, msg = trains.ensure_wip_base_ref(ctx, str(side.resolve()), "wip/train-from-head")
    assert ok, msg
    assert _git(side, "rev-parse", "refs/heads/wip/train-from-head") == side_head
    assert _git(side, "rev-parse", "--abbrev-ref", "HEAD") == "other"
    ok, msg = trains.ensure_wip_base_ref(ctx, str(side.resolve()), "release/1")
    assert ok and msg == ""
    assert subprocess.run(
        ["git", "-C", str(side), "rev-parse", "--verify", "refs/heads/release/1"],
        capture_output=True, text=True, env=_git_env(),
    ).returncode != 0

    ok, info, _pool = _admit(
        ctx, camp, repo, "wl_alpha",
        [_task("WI-ALPHA-ONE", slug="one")],
        base_ref="wip/train-proj-alpha",
        auto_merge_staging=True,
    )
    assert ok, info
    ok, info, _pool = _admit(
        ctx, camp, repo, "wl_beta",
        [_task("WI-BETA-ONE", slug="one")],
        base_ref="wip/train-proj-beta",
        auto_merge_staging=True,
    )
    assert ok, info
    assert _git(repo, "rev-parse", "--verify", "refs/heads/wip/train-proj-alpha")
    assert _git(repo, "rev-parse", "--verify", "refs/heads/wip/train-proj-beta")
    _assert_primary_main(repo, main_sha)

    _approve(ctx)
    assert scheduler.run_tick(ctx, sync_wave=True) == 0
    assert scheduler.run_tick(ctx, sync_wave=True) == 0
    _assert_primary_main(repo, main_sha)
    assert _merged_ids(ctx) == ["WI-ALPHA-ONE", "WI-BETA-ONE"]
    assert "WI-ALPHA-ONE" in _git(repo, "show", "wip/train-proj-alpha:a.py")
    assert "WI-BETA-ONE" in _git(repo, "show", "wip/train-proj-beta:a.py")
    assert "WI-ALPHA-ONE" not in (repo / "a.py").read_text(encoding="utf-8")
    assert "WI-BETA-ONE" not in (repo / "a.py").read_text(encoding="utf-8")
    assert "qctl-train-" not in _git(repo, "worktree", "list")
    assert _git(repo, "worktree", "list") .count("\n") == 0 or _git(repo, "worktree", "list").count(str(repo.resolve())) == 1
    for rec in ctx.load_history():
        if rec.get("event") != "WAVE_COMPLETED":
            continue
        leftovers = list(pathlib.Path("/var/tmp").glob(f"qctl-train-{rec['wave_id']}-*"))
        assert leftovers == []
    assert ctx.load_pool() == []


def test_exit10_survivor_merges_and_unblocks_dependent(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n", "b.py": "b = 1\n"})
    ctx, camp = _bind_planes(tmp_path, monkeypatch, repo)
    _install_mock_kit(ctx, _HEADLESS_CAMPAIGN)
    limits = ctx.load_limits()
    limits["max_slots"] = 2
    limits["max_batch_size"] = 2
    scheduler.atomic_write(ctx.limits_path, json.dumps(limits) + "\n")
    main_sha = _git(repo, "rev-parse", "HEAD")
    ok, info, _pool = _admit(
        ctx, camp, repo, "wl_e10",
        [
            _task("WI-E10-ONE", slug="one", allowed_paths="a.py"),
            _task("WI-E10-BAD", slug="bad", allowed_paths="b.py"),
            _task("WI-E10-DEP", slug="dep", allowed_paths="a.py", depends_on=["WI-E10-ONE"]),
        ],
        base_ref="wip/train-proj-alpha",
        auto_merge_staging=True,
    )
    assert ok, info
    _approve(ctx)
    assert scheduler.run_tick(ctx, sync_wave=True) == 10
    _assert_primary_main(repo, main_sha)
    completed = [r for r in ctx.load_history() if r.get("event") == "WAVE_COMPLETED"]
    assert len(completed) == 1
    assert completed[0]["exit_code"] == 10
    assert completed[0]["integ_fail"] is False
    assert completed[0]["passed_tasks"] == ["WI-E10-ONE"]
    assert completed[0]["failed_tasks"] == ["WI-E10-BAD"]
    assert _merged_ids(ctx) == ["WI-E10-ONE"]
    assert "WI-E10-ONE" in _git(repo, "show", "wip/train-proj-alpha:a.py")
    assert not pathlib.Path(f"{repo.resolve()}-wt-qctl-WI-E10-ONE").exists()
    assert _git(repo, "branch", "--list", "wip/qctl-WI-E10-ONE-*") == ""
    bad_branch = _git(repo, "branch", "--list", "wip/qctl-WI-E10-BAD-*")
    assert "wip/qctl-WI-E10-BAD-" in bad_branch
    assert pathlib.Path(f"{repo.resolve()}-wt-qctl-WI-E10-BAD").is_dir()
    waiting = {t["id"]: t for t in ctx.load_pool()}
    assert list(waiting) == ["WI-E10-DEP"]
    assert waiting["WI-E10-DEP"]["state"] == "queued"

    assert scheduler.run_tick(ctx, sync_wave=True) == 0
    _assert_primary_main(repo, main_sha)
    assert ctx.load_pool() == []
    assert _merged_ids(ctx) == ["WI-E10-ONE", "WI-E10-DEP"]
    assert "wip/qctl-WI-E10-BAD-" in _git(repo, "branch", "--list", "wip/qctl-WI-E10-BAD-*")
    assert "WI-E10-DEP" in _git(repo, "show", "wip/train-proj-alpha:a.py")
    for rec in ctx.load_history():
        if rec.get("event") != "WAVE_COMPLETED":
            continue
        assert list(pathlib.Path("/var/tmp").glob(f"qctl-train-{rec['wave_id']}-*")) == []


def test_stage_stack_exit10_and_cutover_readonly(tmp_path, monkeypatch, capsys):
    root = tmp_path / "qctl-root"
    root.mkdir()
    monkeypatch.setenv("QCTL_ROOT", str(root))
    monkeypatch.setenv("CAMPAIGN_LOCK", str(tmp_path / "camp.lock"))
    monkeypatch.setenv("QCTL_OWNER_KEY", str(tmp_path / "owner.key"))
    monkeypatch.delenv("ATOOLS_ALLOW_MAIN", raising=False)
    monkeypatch.delenv("ATOOLS_ALLOW_PUSH", raising=False)
    repo = tmp_path / "repo"
    _init_repo(repo, {"a.py": "a = 1\n", "b.py": "b = 1\n"})
    main_sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-b", "wip/qctl-WI-STK10-ONE-one")
    (repo / "a.py").write_text("a = stacked\n", encoding="utf-8")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-m", "feat(actl): survivor (WI-STK10-ONE)")
    one = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "main")

    ctx = scheduler.QueueContext()
    ctx.emit_event("FINISHED", {
        "task_id": "WI-STK10-ONE",
        "wave_id": "wave-e10",
        "state": "done",
        "branch": "wip/qctl-WI-STK10-ONE-one",
        "commit_sha": one,
    })
    ctx.emit_event("WAVE_COMPLETED", {
        "wave_id": "wave-e10",
        "repo": str(repo.resolve()),
        "base_sha": main_sha,
        "base_ref": "wip/train-proj-alpha",
        "exit_code": 10,
        "integ_fail": False,
        "passed_tasks": ["WI-STK10-ONE"],
        "failed_tasks": ["WI-STK10-BAD"],
    })
    args = autopilot.stage_stack_parser().parse_args([
        "--from-wave", "wave-e10", "--into", "wip/train-stack-e10", "--repo", str(repo),
    ])
    assert autopilot.cmd_stage_stack(ctx, args) == 0
    stacked = capsys.readouterr().out
    assert "STAGE_STACK OK:" in stacked
    assert _git(repo, "merge-base", "--is-ancestor", one, "wip/train-stack-e10") == ""
    _assert_primary_main(repo, main_sha)

    ctx.emit_event("WAVE_COMPLETED", {
        "wave_id": "wave-integ",
        "repo": str(repo.resolve()),
        "base_sha": main_sha,
        "base_ref": "wip/train-proj-alpha",
        "exit_code": 10,
        "integ_fail": True,
        "passed_tasks": ["WI-STK10-ONE"],
        "failed_tasks": ["WI-STK10-BAD"],
    })
    refused = autopilot.stage_stack_parser().parse_args([
        "--from-wave", "wave-integ", "--into", "wip/train-stack-integ", "--repo", str(repo),
    ])
    assert autopilot.cmd_stage_stack(ctx, refused) != 0
    assert "integ_fail" in capsys.readouterr().err
    assert _git(repo, "branch", "--list", "wip/train-stack-integ") == ""

    _git(repo, "checkout", "-b", "wip/cut-preview")
    sums = repo / "src" / "qctl" / "launchkit" / "SHA256SUMS"
    sums.parent.mkdir(parents=True, exist_ok=True)
    sums.write_text("abc\n", encoding="utf-8")
    _git(repo, "add", "src/qctl/launchkit/SHA256SUMS")
    _git(repo, "commit", "-m", "pin kit sums")
    _git(repo, "checkout", "main")
    assert _git(repo, "rev-parse", "HEAD") == main_sha

    code = autopilot.cmd_cutover(ctx, ["wip/cut-preview", "--repo", str(repo)])
    listed = capsys.readouterr().out
    assert code == 0, listed
    assert "pin kit sums" in listed
    assert "SHA256SUMS: changed" in listed
    assert "diffstat:" in listed
    owner = (
        f"owner: qctl with-hold --ttl 5m --repo {repo.resolve()} --ref main -- "
        f"env ATOOLS_ALLOW_MAIN=1 git -C {repo.resolve()} merge --no-ff wip/cut-preview && qctl sync-pin"
    )
    assert owner in listed
    assert os.environ.get("ATOOLS_ALLOW_MAIN") in (None, "")
    _assert_primary_main(repo, main_sha)

    ns = autopilot.cutover_parser().parse_args(["wip/cut-preview", "--repo", str(repo), "--target", "main"])
    assert autopilot.cmd_cutover(ctx, ns) == 0
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["qctl", "cutover", "wip/cut-preview", "--repo", str(repo)])
    assert scheduler.main() == 0
    via_scheduler = capsys.readouterr().out
    assert "pin kit sums" in via_scheduler
    assert "qctl sync-pin" in via_scheduler
    _assert_primary_main(repo, main_sha)
