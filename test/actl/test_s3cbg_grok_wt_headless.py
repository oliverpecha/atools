"""WI-S3CBG8-GROK_WT_HEADLESS: force grok.sh -p for worktree, headless, and bypass batch runners."""
from __future__ import annotations

import json
import os
import pty
import stat
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
GROK_SH = REPO_ROOT / "engines" / "grok.sh"
TMUX_FAKE = "/tmp/fake,1,0"
PROMPT = "do work"

_POP_KEYS = (
    "ATOOLS_DETACHED",
    "ATOOLS_SINGLE_SHOT",
    "ATOOLS_MAX_TURNS",
    "ATOOLS_MAX_ACTIONS",
    "ATOOLS_THINKING",
    "ATOOLS_GROK_OUTPUT_FORMAT",
    "ATOOLS_GROK_ALWAYS_APPROVE",
    "ATOOLS_GROK_PERMISSION_MODE",
    "ATOOLS_WORKTREE_MODE",
    "ATOOLS_HEADLESS",
    "TMUX",
)


def _make_fake_grok(tmp_path: Path) -> Path:
    bin_path = tmp_path / "fake_grok"
    bin_path.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "if len(sys.argv) > 1 and sys.argv[1] == 'whoami':\n"
        "    print('Logged in as test@cursor.com')\n"
        "    sys.exit(0)\n"
        "print(json.dumps(sys.argv[1:]))\n",
        encoding="utf-8",
    )
    bin_path.chmod(bin_path.stat().st_mode | stat.S_IXUSR)
    return bin_path


def _base_env(fake_grok: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["ATOOLS_GROK_BIN"] = str(fake_grok)
    env["ATOOLS_SKIP_GROK_AUTH_PREFLIGHT"] = "1"
    for key in _POP_KEYS:
        env.pop(key, None)
    if extra:
        env.update(extra)
    return env


def _run_tmux_pty(
    fake_grok: Path,
    args: list[str],
    extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = _base_env(fake_grok, extra)
    env["TMUX"] = TMUX_FAKE
    master, slave = pty.openpty()
    try:
        proc = subprocess.Popen(
            [str(GROK_SH), *args],
            env=env,
            stdin=slave,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        os.close(slave)
        slave = -1
        stdout, stderr = proc.communicate(timeout=10)
        return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)
    finally:
        if slave >= 0:
            os.close(slave)
        os.close(master)


def _argv(res: subprocess.CompletedProcess[str]) -> list[str]:
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout.strip())


def test_worktree_mode_on_tmux_pty_passes_dash_p(tmp_path):
    fake = _make_fake_grok(tmp_path)
    res = _run_tmux_pty(
        fake,
        ["grok-4.7", PROMPT],
        {"ATOOLS_DETACHED": "1", "ATOOLS_WORKTREE_MODE": "1"},
    )
    argv = _argv(res)
    assert "-p" in argv and argv[argv.index("-p") + 1] == PROMPT


def test_atools_headless_on_tmux_pty_passes_dash_p(tmp_path):
    fake = _make_fake_grok(tmp_path)
    res = _run_tmux_pty(
        fake,
        ["grok-4.7", PROMPT],
        {"ATOOLS_DETACHED": "1", "ATOOLS_HEADLESS": "1"},
    )
    argv = _argv(res)
    assert "-p" in argv and argv[argv.index("-p") + 1] == PROMPT


def test_bypass_permissions_on_tmux_pty_passes_dash_p(tmp_path):
    fake = _make_fake_grok(tmp_path)
    res = _run_tmux_pty(
        fake,
        ["grok-4.7", PROMPT],
        {"ATOOLS_DETACHED": "1", "ATOOLS_GROK_PERMISSION_MODE": "bypassPermissions"},
    )
    argv = _argv(res)
    assert "-p" in argv and argv[argv.index("-p") + 1] == PROMPT


def test_detached_tmux_pty_default_auto_stays_interactive(tmp_path):
    fake = _make_fake_grok(tmp_path)
    res = _run_tmux_pty(
        fake,
        ["grok-4.7", PROMPT],
        {"ATOOLS_DETACHED": "1"},
    )
    argv = _argv(res)
    assert "-p" not in argv
    assert argv[-1] == PROMPT
    assert "--permission-mode" in argv
    assert argv[argv.index("--permission-mode") + 1] == "auto"


def test_empty_prompt_worktree_mode_exits_64(tmp_path):
    fake = _make_fake_grok(tmp_path)
    res = subprocess.run(
        [str(GROK_SH), "grok-4.7"],
        env=_base_env(fake, {"ATOOLS_WORKTREE_MODE": "1"}),
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        check=False,
    )
    assert res.returncode == 64
