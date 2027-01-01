"""Tests for drop-in UX: single-repo default, schema_lint, fanout failure tail/quota, cached resolved_roles."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from qctl import autopilot, cli, role_config
from qctl.scheduler import QueueContext, outbox_telemetry, schema_lint


def _seed_sandbox(ctx: QueueContext) -> None:
    real_kit = Path(__file__).resolve().parents[2] / "src/qctl/launchkit"
    shutil.copytree(real_kit, ctx.kit_dir, dirs_exist_ok=True)
    if not ctx.owner_key_path.exists():
        ctx.owner_key_path.parent.mkdir(parents=True, exist_ok=True)
        ctx.owner_key_path.write_bytes(b"test-owner-hmac-key-dropin-ux\n")


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "wip/train-demo"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@local"], check=True)
    (repo / "src").mkdir()
    (repo / "src/a.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)


def test_submit_help_shows_path_and_dropin_keys():
    help_text = autopilot.submit_parser().format_help()
    assert "qctl submit /tmp/<id>.bundle" in help_text
    assert "allowed_paths" in help_text
    assert "# abash-class: read-only" in help_text


def test_schema_lint_accumulates_all_errors_and_typo_hints_without_banning_extra_keys():
    bad = {
        "schema_version": 2,
        "action": "run",
        "base": "wip/train-demo",
        "submitted_by": {"provider": "google", "bot_uuid": "benign-extra"},
        "extra_meta": "allowed",
        "tasks": [
            {
                "id": "WI-UX-1",
                "slug": "ux-1",
                "allowed_paths": ["src/a.py"],
                "verify_cmd": "true",
                "prompt_file": "prompts/WI-UX-1.md",
                "check_script": "checks/WI-UX-1.sh",
                "custom_note": "benign-extra",
            }
        ],
    }
    errs = schema_lint.lint_workload_schema(bad, {"allowed_repos": ["/root/atools", "/other"]}, dry_run=True)
    joined = "\n".join(errs)
    assert "invalid schema_version 2 (expected 3)" in joined
    assert "invalid action 'run' (expected 'submit')" in joined
    assert "unknown key 'base' (did you mean 'base_ref'?)" in joined
    assert "missing required key 'repo'" in joined
    assert "submitted_by.session required" in joined
    assert "unknown key 'prompt_file' (did you mean 'prompt'?)" in joined
    assert "unknown key 'check_script' (did you mean 'check'?)" in joined
    assert "unknown key 'verify_cmd' (did you mean 'verify'?)" in joined
    assert "extra_meta" not in joined
    assert "custom_note" not in joined


def test_qctl_submit_defaults_single_allowed_repo_and_reports_all_typos_once(tmp_path: Path, monkeypatch, capsys):
    qroot = tmp_path / "qroot"
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    monkeypatch.setenv("QCTL_ROOT", str(qroot))
    monkeypatch.setenv("QCTL_OWNER_KEY", str(qroot / "owner.key"))
    ctx = QueueContext(root=qroot)
    ctx.ensure_dirs()
    _seed_sandbox(ctx)
    limits = ctx.load_limits()
    limits["allowed_repos"] = [str(repo)]
    limits["allow_bot_bundles"] = True
    ctx.limits_path.write_text(json.dumps(limits), encoding="utf-8")

    bdir = tmp_path / "drop_ux"
    (bdir / "prompts").mkdir(parents=True)
    (bdir / "prompts/WI-UX-ONE.md").write_text("Task {{TAG}}\n", encoding="utf-8")

    # 1. Missing repo + prompt_file typo + missing verify -> single-pass reports both typos/missing, NOT missing repo
    wl_bad = {
        "schema_version": 3,
        "action": "submit",
        "workload_id": "wl_ux_test_1",
        "base_ref": "wip/train-demo",
        "profile": "python-actl",
        "auto_merge_staging": True,
        "submitted_by": {"provider": "google", "session": "s1", "symbol": "phone"},
        "tasks": [
            {
                "id": "WI-UX-ONE",
                "slug": "ux-one",
                "allowed_paths": ["src/a.py"],
                "prompt_file": "prompts/WI-UX-ONE.md",
            }
        ],
    }
    (bdir / "workload.json").write_text(json.dumps(wl_bad, indent=2) + "\n", encoding="utf-8")
    rc = cli.main(["submit", str(bdir), "--inbox-only"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "did you mean 'prompt'?" in out
    assert "missing required key 'verify'" in out
    assert "missing required key 'repo'" not in out
    assert list(ctx.inbox_dir.iterdir()) == []

    # 2. Fix prompt + verify while still omitting repo -> single allowed_repos defaults cleanly
    wl_ok = dict(wl_bad)
    wl_ok["tasks"] = [
        {
            "id": "WI-UX-ONE",
            "slug": "ux-one",
            "allowed_paths": ["src/a.py"],
            "verify": "true",
            "prompt": "prompts/WI-UX-ONE.md",
            "benign_extra_field": 123,
        }
    ]
    (bdir / "workload.json").write_text(json.dumps(wl_ok, indent=2) + "\n", encoding="utf-8")
    rc2 = cli.main(["submit", str(bdir), "--inbox-only"])
    out2 = capsys.readouterr().out
    assert rc2 == 0, out2
    assert "SUBMITTED" in out2
    assert (ctx.inbox_dir / "wl_ux_test_1.bundle" / "MANIFEST.sha256").is_file()


def test_fanout_failure_tail_normalizes_cr_sanitizes_tsv_and_short_circuits_quota(tmp_path: Path):
    fanout = (Path(__file__).resolve().parents[2] / "src/qctl/launchkit/fanout.sh").read_text(encoding="utf-8")
    s_start = fanout.index("  strip_ansi(){")
    s_end = fanout.index("  build_runner_brief(){", s_start)
    fn_block = fanout[s_start:s_end]

    # Verify quota short-circuit exists in runner non-zero branch
    assert "provider quota/usage limit reached; skipping remaining retries" in fanout

    run_dir = tmp_path / "run"
    vdir = run_dir / "WI-Q-1" / "v1"
    sdir = tmp_path / "sess_abc"
    vdir.mkdir(parents=True)
    sdir.mkdir(parents=True)
    (sdir / "meta.json").write_text(json.dumps({"id": "sess-123"}), encoding="utf-8")
    # Simulate PTY \r redraws, ANSI escapes, tabs, and >140 char quota error line
    long_tail = "X" * 200
    (sdir / "console.log").write_bytes(
        b"\x1b[32mspinner1\rspinner2\rError:\tWeekly usage limit reached.\t" + long_tail.encode() + b"\n"
    )
    (vdir / "feedback.txt").write_text("FAIL runner session exited non-zero (1)\n", encoding="utf-8")

    driver = (
        f'RUN="{run_dir}"\n'
        f'find_session_dir(){{ echo "{sdir}"; }}\n'
        + fn_block
        + f'\nrecord_session_failure_tail "WI-Q-1" "lbl-1" "{vdir}" "runner exit 1"\n'
    )
    subprocess.run(["bash", "-c", driver], check=True)
    reason_lines = (run_dir / "WI-Q-1" / "reason.txt").read_text(encoding="utf-8").splitlines()
    line1 = reason_lines[0]
    assert "\t" not in line1
    assert "Weekly usage limit reached." in line1
    assert "[session=sess-123 label=lbl-1]" in line1
    # Ensure extracted detail is capped (~140 chars + header overhead)
    assert len(line1) < 220
    tail_txt = (vdir / "console.tail.txt").read_text(encoding="utf-8")
    assert "spinner1" in tail_txt and "spinner2" in tail_txt
    assert "\x1b[" not in tail_txt


def test_resolved_roles_cache_zero_idle_churn_and_nonroot_config_fallback(tmp_path: Path, monkeypatch, capsys):
    qroot = tmp_path / "qroot"
    monkeypatch.setenv("QCTL_ROOT", str(qroot))
    ctx = QueueContext(root=qroot)
    ctx.ensure_dirs()
    limits = ctx.load_limits()
    limits["roles"] = {"runner": "grok:balanced", "verifier": "goose:balanced"}
    ctx.limits_path.write_text(json.dumps(limits), encoding="utf-8")

    calls = {"n": 0}
    def fake_query(abin, eng, tier, env_override=None):
        calls["n"] += 1
        return "grok-4.7-medium" if eng == "grok" else "google:gemini-4-hydrogen"

    monkeypatch.setattr(role_config, "_query_arouter_tier", fake_query)

    # First publish resolves once (2 calls) and writes status.json + .state cache
    outbox_telemetry.publish_status_snapshot(ctx, pool=[], history=[], limits=limits)
    assert calls["n"] == 2
    status_path = ctx.outbox_dir / "status.json"
    snap = json.loads(status_path.read_text(encoding="utf-8"))
    assert snap["roles"] == {"runner": "grok:balanced", "verifier": "goose:balanced"}
    assert snap["resolved_roles"] == {"runner": "grok-4.7-medium", "verifier": "google:gemini-4-hydrogen"}
    mtime_1 = status_path.stat().st_mtime_ns

    # Second publish within TTL -> 0 subprocess calls, 0 status.json rewrite
    outbox_telemetry.publish_status_snapshot(ctx, pool=[], history=[], limits=limits)
    assert calls["n"] == 2
    assert status_path.stat().st_mtime_ns == mtime_1

    # Expire .state cache TTL with unchanged resolved models -> re-queries once, still ZERO status.json rewrite
    cache_p = ctx.state_dir / "resolved_roles_cache.json"
    cobj = json.loads(cache_p.read_text(encoding="utf-8"))
    cobj["checked_at"] = time.time() - 600
    cache_p.write_text(json.dumps(cobj), encoding="utf-8")
    outbox_telemetry.publish_status_snapshot(ctx, pool=[], history=[], limits=limits)
    assert calls["n"] == 4
    assert status_path.stat().st_mtime_ns == mtime_1

    # Simulate non-root bot running qctl config with unreadable worker config -> reads status.json fallback
    monkeypatch.delenv("QCTL_ROOT", raising=False)
    monkeypatch.setattr(os, "geteuid", lambda: 1001)
    monkeypatch.setattr(os, "access", lambda p, m: False)
    monkeypatch.setattr(role_config, "_query_arouter_tier", lambda *a, **kw: "")
    rc = role_config.cmd_config(ctx, role_config.config_parser().parse_args([]))
    out = capsys.readouterr().out
    assert rc == 0
    assert "grok:balanced" in out and "grok-4.7-medium" in out
    assert "goose:balanced" in out and "google:gemini-4-hydrogen" in out
def test_stage_bundle_to_inbox_preserves_group_write_under_umask_022(tmp_path: Path):
    from qctl.scheduler.bundle import stage_bundle_to_inbox, write_bundle_manifest

    src = tmp_path / "wl_perm_test.bundle"
    (src / "prompts").mkdir(parents=True)
    (src / "checks").mkdir(parents=True)
    (src / "workload.json").write_text(json.dumps({"workload_id": "wl_perm_test"}) + "\n", encoding="utf-8")
    (src / "prompts" / "WI-T-1.md").write_text("# {{TAG}}\n", encoding="utf-8")
    (src / "checks" / "WI-T-1.sh").write_text("#!/usr/bin/env bash\n# abash-class: read-only\ntrue\n", encoding="utf-8")
    write_bundle_manifest(src)

    inbox = tmp_path / "inbox"
    inbox.mkdir()
    old_umask = os.umask(0o022)
    try:
        dest = stage_bundle_to_inbox(src, inbox, "wl_perm_test")
        # umask must be restored after staging
        check_mask = os.umask(0o022)
        os.umask(check_mask)
        assert check_mask == 0o022
    finally:
        os.umask(old_umask)

    assert (dest.stat().st_mode & 0o020) == 0o020
    assert ((dest / "prompts").stat().st_mode & 0o020) == 0o020
    assert ((dest / "checks").stat().st_mode & 0o020) == 0o020
    assert ((dest / "workload.json").stat().st_mode & 0o020) == 0o020
    assert ((dest / "MANIFEST.sha256").stat().st_mode & 0o020) == 0o020
    assert ((dest / "checks" / "WI-T-1.sh").stat().st_mode & 0o775) == 0o775


def test_validate_bundle_dir_allows_missing_manifest_outside_inbox_but_checks_corrupt_and_lint(tmp_path: Path):
    import pytest
    from qctl.scheduler.bundle import BundleError, validate_bundle_dir

    bdir = tmp_path / "wl_ext.bundle"
    (bdir / "prompts").mkdir(parents=True)
    (bdir / "checks").mkdir(parents=True)
    (bdir / "workload.json").write_text(json.dumps({"workload_id": "wl_ext"}) + "\n", encoding="utf-8")
    (bdir / "prompts" / "WI-T-1.md").write_text("# {{TAG}}\n", encoding="utf-8")
    (bdir / "checks" / "WI-T-1.sh").write_text("#!/usr/bin/env bash\n# abash-class: read-only\ntrue\n", encoding="utf-8")

    # External dry-run without MANIFEST.sha256 passes
    data = validate_bundle_dir(bdir, require_manifest=False)
    assert data["workload_id"] == "wl_ext"

    # Strict mode (default / inbox) still rejects missing MANIFEST.sha256
    with pytest.raises(BundleError, match="MANIFEST.sha256 missing"):
        validate_bundle_dir(bdir, require_manifest=True)

    # Check-script lint still runs even when MANIFEST.sha256 is absent
    (bdir / "checks" / "WI-T-1.sh").write_text("#!/usr/bin/env bash\ntrue\n", encoding="utf-8")
    with pytest.raises(BundleError, match="# abash-class: read-only"):
        validate_bundle_dir(bdir, require_manifest=False)

    # Present-but-corrupt MANIFEST.sha256 is still rejected even when require_manifest=False
    (bdir / "checks" / "WI-T-1.sh").write_text("#!/usr/bin/env bash\n# abash-class: read-only\ntrue\n", encoding="utf-8")
    (bdir / "MANIFEST.sha256").write_text("0" * 64 + "  workload.json\n", encoding="utf-8")
    with pytest.raises(BundleError, match="MANIFEST|sha256 mismatch"):
        validate_bundle_dir(bdir, require_manifest=False)


def test_outbox_status_snapshot_sorts_queued_and_awaiting_by_priority(tmp_path: Path, monkeypatch):
    from qctl.scheduler.core import QueueContext
    from qctl.scheduler.outbox_telemetry import maybe_publish_status_snapshot

    ctx = QueueContext(root=tmp_path / "qctl", init_dirs=True)
    monkeypatch.setattr("qctl.role_config.cached_resolved_roles", lambda *a, **k: ({}, {}))
    monkeypatch.setattr("qctl.scheduler.outbox_telemetry._unmerged_trains", lambda *a, **k: [])

    now_iso = "2027-01-01T18:00:00Z"
    pool = [
        {"id": "WI-T-P3", "state": "queued", "priority": 3, "admitted_at": now_iso, "profile": "python-actl"},
        {"id": "WI-T-P2", "state": "queued", "priority": 2, "admitted_at": now_iso, "profile": "python-actl"},
        {"id": "WI-T-AW3", "state": "awaiting_ok", "priority": 3, "admitted_at": now_iso, "profile": "python-actl"},
        {"id": "WI-T-AW1", "state": "awaiting_ok", "priority": 1, "admitted_at": now_iso, "profile": "python-actl"},
    ]
    ctx.save_pool(pool)
    maybe_publish_status_snapshot(ctx)
    snap = json.loads((ctx.outbox_dir / "status.json").read_text(encoding="utf-8"))
    assert [t["id"] for t in snap["queued"]] == ["WI-T-P2", "WI-T-P3"]
    assert [t["id"] for t in snap["awaiting_ok"]] == ["WI-T-AW1", "WI-T-AW3"]
def test_flock_o_prevents_background_child_from_holding_lock_fd(tmp_path: Path):
    import shutil, subprocess

    flock_bin = shutil.which("flock")
    if not flock_bin:
        return
    lock = tmp_path / "atools-heavy.lock"
    pid_file = tmp_path / "bg.pid"
    cmd = (
        f"flock -o -w 5 {lock} bash -c "
        f"'sleep 30 </dev/null >/dev/null 2>&1 & echo $! > {pid_file}'"
    )
    subprocess.run(["bash", "-c", cmd], check=True)
    bg_pid = int(pid_file.read_text(encoding="utf-8").strip())
    try:
        probe = subprocess.run([flock_bin, "-n", str(lock), "true"], check=False)
        assert probe.returncode == 0, "background child inherited lock FD and blocked flock -n"
    finally:
        try:
            os.kill(bg_pid, 9)
        except OSError:
            pass

    kit = Path(__file__).resolve().parents[2] / "src/qctl/launchkit"
    for rel in ("campaign.sh", "fanout.sh", "profiles/rust-w7.sh", "profiles/python-actl.sh"):
        txt = (kit / rel).read_text(encoding="utf-8")
        for ln in txt.splitlines():
            s = ln.strip()
            if s.startswith("#") or "flock" not in s or "flock -n " in s or "serialize it with:" in s:
                continue
            if "flock " in s and ("$LOCK" in s or "$GIT_LOCK" in s or "/tmp/atools-cargo.lock" in s):
                assert "flock -o " in s, f"{rel} missing flock -o: {s}"
    rust_w7 = (kit / "profiles/rust-w7.sh").read_text(encoding="utf-8")
    assert "--start-server </dev/null >/dev/null 2>&1 3>&- 8>&- 9>&-" in rust_w7


def test_qctl_status_md_flag_delegates_and_renders_markdown(tmp_path: Path, monkeypatch, capsys):
    import sys
    from qctl import scheduler, tui

    qroot = tmp_path / "qctl"
    ctx = scheduler.QueueContext(root=qroot, init_dirs=True)
    monkeypatch.setenv("QCTL_ROOT", str(qroot))

    assert tui.cmd_status(ctx, ["--md"]) is None

    monkeypatch.setattr(sys, "argv", ["qctl", "status", "--md"])
    rc = scheduler.main()
    out = capsys.readouterr().out
    assert rc == 0
    assert "# MochiClaw qctl — Live Status" in out
