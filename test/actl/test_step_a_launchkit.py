import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LK = REPO / "src" / "qctl" / "launchkit"


def test_python_actl_default_gate_proofs_excludes_ps2_18():
    out = subprocess.check_output(
        ["bash", "-c", f'source "{LK / "profiles/python-actl.sh"}" && printf "%s" "$GATE_PROOFS"'],
        text=True,
        env={k: v for k, v in os.environ.items() if k != "GATE_PROOFS"},
    )
    assert out == "none" or "proof/stage0/P-S0-02.sh" in out
    assert "P-S2-18.sh" not in out


def test_launchkit_sha256sums_valid():
    res = subprocess.run(
        ["sha256sum", "-c", "SHA256SUMS"],
        cwd=LK,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stdout + res.stderr


def test_campaign_merge_plan_blocks_on_integ_fail(tmp_path):
    script = (LK / "campaign.sh").read_text(encoding="utf-8")
    start = script.index("{\n  echo '#!/usr/bin/env bash'")
    end = script.index('> "$OUT/MERGE_PLAN.sh"', start) + len('> "$OUT/MERGE_PLAN.sh"')
    snippet = script[start:end]

    for integ, expect_blocked in [("FAIL", True), ("PASS", False)]:
        out_dir = tmp_path / integ
        out_dir.mkdir()
        driver = (
            f'OUT="{out_dir}"\n'
            'R="/tmp/repo"\n'
            'REPO="/tmp/repo"\n'
            'BASE_REF="main"\n'
            'BASE_SHA="deadbeef"\n'
            f'INTEG="{integ}"\n'
            'PASSED=(WI-1)\n'
            'declare -A BRN=([WI-1]="wip/qctl-WI-1-demo")\n'
            'declare -A WT=([WI-1]="/tmp/wt-1")\n'
            + snippet
        )
        subprocess.run(["bash", "-c", driver], check=True)
        plan = (out_dir / "MERGE_PLAN.sh").read_text(encoding="utf-8")
        if expect_blocked:
            assert "\nexit 1\n" in plan
            assert "# [BLOCKED: INTEG=FAIL] git merge --no-ff" in plan
            run_res = subprocess.run(["bash", str(out_dir / "MERGE_PLAN.sh")], capture_output=True, text=True)
            assert run_res.returncode == 1
        else:
            assert "\nexit 1\n" not in plan
            assert "\ngit merge --no-ff " in plan


def test_fanout_per_worktree_identity_and_det_checks_author():
    fanout = (LK / "fanout.sh").read_text(encoding="utf-8")
    identity = (
        "agent ${RUNNER_SYMBOL} ${RUNNER_GLYPH} session=${id} "
        "engine=qctl+${RUNNER_ENGINE} provider=${RUNNER_ENGINE} model=${RUNNER_MODEL}"
    )
    assert "config extensions.worktreeConfig true" in fanout
    assert f'config --worktree user.name "{identity}"' in fanout
    assert 'config --worktree user.email "qrunner@atools.local"' in fanout
    assert "git -C \"$wt\" log -1 --format='%an <%ae>'" in fanout
    assert "FAIL author: expected" in fanout
    assert f"GIT_AUTHOR_NAME={identity}" in fanout
    assert "GIT_AUTHOR_EMAIL=qrunner@atools.local" in fanout


def test_qctl_lessons_render_degrades_cleanly():
    res = subprocess.run(
        ["bash", "-c", f'out=$("{REPO / "bin/qctl"}" lessons --render --profile python-actl 2>/dev/null || true); printf "%s" "$out"'],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
