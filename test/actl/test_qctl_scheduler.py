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
    assert scheduler.run_tick(ctx, sync_wave=True) == 0
    assert ctx.status_path.is_file()
    assert "WI-T3-ONE" in ctx.status_path.read_text(encoding="utf-8")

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
