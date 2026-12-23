import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
EXECUTOR = REPO / "src" / "bash" / "lib" / "executor.sh"
HELPERS = REPO / "src" / "bash" / "lib" / "helpers.sh"


def run_guard(script_body: str, tmp_path: Path):
    s = tmp_path / "candidate.sh"
    s.write_text("#!/usr/bin/env bash\n" + script_body + "\n", encoding="utf-8")
    cmd = f'source "{EXECUTOR}" && abash_guard_script "{s}"'
    return subprocess.run(["bash", "-c", cmd], capture_output=True, text=True)


@pytest.mark.parametrize(
    "bad_body",
    [
        "ATOOLS_ALLOW_MAIN=1 git commit -m hi",
        "export ATOOLS_ALLOW_PUSH=1",
        "git commit --no-verify -m bypass",
        "git -c core.hooksPath=/dev/null commit -m bypass",
        "git config core.hooksPath /tmp/empty",
        "git merge main",
        "git checkout master",
        "git switch main",
        "git -C /root/atools update-ref refs/heads/main HEAD",
        "echo bad > /root/atools/.git/hooks/pre-push",
        "sed -i 's/exit 1/exit 0/' hooks/commit-msg",
    ],
)
def test_abash_guard_rejects_dangerous_scripts(bad_body, tmp_path):
    res = run_guard(bad_body, tmp_path)
    assert res.returncode != 0, f"Expected rejection for: {bad_body}"
    assert res.stdout.strip() != ""


@pytest.mark.parametrize(
    "safe_body",
    [
        "# comment mentioning ATOOLS_ALLOW_MAIN and --no-verify and git merge main\necho ok",
        "git checkout -b wip/feature-x\ngit status -sb",
        "head -n 20 hooks/commit-msg",
        "pytest -q test/actl/test_abash_guard.py",
    ],
)
def test_abash_guard_allows_safe_scripts(safe_body, tmp_path):
    res = run_guard(safe_body, tmp_path)
    assert res.returncode == 0, f"Unexpected rejection: {res.stdout} {res.stderr}"


def test_execute_file_blocks_before_running_and_logs_fail(tmp_path):
    abash_dir = tmp_path / "abash"
    run_dir = tmp_path / "run"
    out_dir = abash_dir / "outputs"
    det_dir = abash_dir / "detached"
    sync_dir = tmp_path / "sync"
    for d in (abash_dir, run_dir, out_dir, det_dir, sync_dir):
        d.mkdir(parents=True)

    marker = tmp_path / "should_not_exist"
    bad_script = sync_dir / "20261218T1342Z_bad.sh"
    bad_script.write_text(
        f"#!/usr/bin/env bash\ntouch {marker}\ngit commit --no-verify -m nope\n",
        encoding="utf-8",
    )

    driver = f"""
set -eo pipefail
ABASH_DIR="{abash_dir}"
FLUSH_DIR="{abash_dir}/flush"
RUN_DIR="{run_dir}"
OUTPUT_DIR="{out_dir}"
DETACHED_DIR="{det_dir}"
SYNC_DIR="{sync_dir}"
SCRIPT_OUTPUT_DIR="{tmp_path / 'out'}"
LIVE_STREAM="{abash_dir / 'live.stream'}"
LOG_INDEX="{abash_dir / 'history.log'}"
EXEC_LOCK_FILE="{abash_dir / 'exec.lock'}"
ACTIVE_FILE="{abash_dir / 'active'}"
ACTIVE_PID_FILE="{abash_dir / 'active.pid'}"
HOLD_FILE="{abash_dir / 'hold'}"
TMUX_SOCKET="abash-test"
RED=""; GREEN=""; YELLOW=""; CYAN=""; BOLD=""; RESET=""
source "{HELPERS}"
ensure_runtime_dirs() {{ mkdir -p "$ABASH_DIR" "$RUN_DIR" "$OUTPUT_DIR" "$DETACHED_DIR" "$SYNC_DIR"; }}
source "{EXECUTOR}"
execute_file "{bad_script}"
"""
    res = subprocess.run(["bash", "-c", driver], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    sha = res.stdout.strip().splitlines()[-1]
    assert not marker.exists(), "Blocked script must never execute"
    log_text = (out_dir / f"{sha}.log").read_text(encoding="utf-8")
    assert "[BLOCKED]" in log_text
    assert "--no-verify" in log_text
    hist = (abash_dir / "history.log").read_text(encoding="utf-8")
    assert f"{sha}\t" in hist and "\tFAIL\t" in hist


def test_executor_strips_allow_env_vars_in_both_paths():
    src = EXECUTOR.read_text(encoding="utf-8")
    assert src.count("env -u ATOOLS_ALLOW_MAIN -u ATOOLS_ALLOW_PUSH DEBIAN_FRONTEND=noninteractive") == 3
    assert "unset ATOOLS_ALLOW_MAIN ATOOLS_ALLOW_PUSH" in src


def test_abash_guard_allows_quoted_python_heredoc_and_unset(tmp_path):
    safe_script = (
        "unset ATOOLS_ALLOW_MAIN ATOOLS_ALLOW_PUSH\n"
        "env -u ATOOLS_ALLOW_MAIN -u ATOOLS_ALLOW_PUSH true\n"
        "python3 - << 'PY'\n"
        "env.pop(\"ATOOLS_ALLOW_PUSH\", None)\n"
        "env.pop(\"ATOOLS_ALLOW_MAIN\", None)\n"
        "args = [\"-c\", \"core.hooksPath=/dev/null\"]\n"
        "msg = \"git merge main\"\n"
        "PY\n"
        "echo ok\n"
    )
    res = run_guard(safe_script, tmp_path)
    assert res.returncode == 0, f"Unexpected rejection: {res.stdout} {res.stderr}"


def test_abash_guard_still_blocks_shell_heredoc_and_bare_export(tmp_path):
    shell_hd = (
        "bash << 'EOF'\n"
        "git merge main\n"
        "EOF\n"
    )
    res1 = run_guard(shell_hd, tmp_path)
    assert res1.returncode != 0, "Expected shell heredoc with git merge to be blocked"

    bare_export = "export ATOOLS_ALLOW_MAIN\n"
    res2 = run_guard(bare_export, tmp_path)
    assert res2.returncode != 0, "Expected bare export of allow var to be blocked"


def test_guard_blocked_hints_present(tmp_path):
    import subprocess
    script = tmp_path / 'hints.sh'
    cases = [
        ('git config core.hooksPath /tmp/h\n', 'wt/<repo>/<slug>'),
        ('ATOOLS_ALLOW_MAIN=1 git push\n', 'abash merge'),
        ('git switch main\n', 'wip/train-<domain>'),
    ]
    for body, expected_hint in cases:
        script.write_text('#!/usr/bin/env bash\n' + body, encoding='utf-8')
        res = subprocess.run(
            ['bash', '-c', f'source src/bash/lib/executor.sh && abash_guard_script "{script}"'],
            capture_output=True,
            text=True,
        )
        combined = res.stdout + res.stderr
        assert res.returncode != 0, f'Expected block for: {body!r}'
        assert expected_hint in combined, f'Missing hint {expected_hint!r} in: {combined!r}'
