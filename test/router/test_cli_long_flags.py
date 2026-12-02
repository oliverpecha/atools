import os
import subprocess
import sys
from pathlib import Path
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BIN_AROUTER = REPO_ROOT / "bin" / "arouter"


@pytest.mark.parametrize(
    "args,expected_hint",
    [
        (["-d", "cheap", "hi"], "--detach"),
        (["-l", "my-lbl", "cheap", "hi"], "--label"),
        (["-l=my-lbl", "cheap", "hi"], "--label"),
        (["-n", "my-lbl", "cheap", "hi"], "--name"),
        (["-t", "5m", "cheap", "hi"], "--timeout"),
        (["-e", "goose", "cheap", "hi"], "--engine"),
        (["-e=goose", "cheap", "hi"], "--engine"),
        (["-a", "10", "cheap", "hi"], "--actions"),
        (["-h"], "--help"),
        (["-s"], "--show"),
        (["-f", "cheap", "hi"], "--follow"),
        (["-S", "cheap", "hi"], "--stream"),
    ],
)
def test_bin_arouter_rejects_short_flags(args, expected_hint):
    res = subprocess.run(
        ["bash", str(BIN_AROUTER), *args],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 2
    assert expected_hint in res.stderr


@pytest.mark.parametrize(
    "cli_args,expected_hint",
    [
        (["-h"], "--help"),
        (["-s"], "--show"),
        (["attach", "sess1", "-S"], "--stream"),
        (["attach", "sess1", "-t"], "--tmux"),
        (["logs", "sess1", "-f"], "--follow"),
        (["config", "-e", "goose"], "--engine"),
        (["resume", "-d", "sess1"], "--detach"),
        (["resume", "-l", "sess1"], "--label"),
        (["resume", "-n", "sess1"], "--name"),
        (["resume", "-t", "5m", "sess1"], "--timeout"),
        (["resume", "-e", "goose", "sess1"], "--engine"),
    ],
)
def test_router_cli_rejects_short_flags(cli_args, expected_hint):
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")}
    res = subprocess.run(
        [sys.executable, "-m", "router.cli", *cli_args],
        capture_output=True,
        text=True,
        env=env,
    )
    assert res.returncode == 2
    assert expected_hint in res.stderr


def test_bin_arouter_rejects_unknown_long_flag():
    res = subprocess.run(
        ["bash", str(BIN_AROUTER), "--engine", "goose", "--tier", "cheap", "--nope", "hi"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 2
    assert "Unknown flag '--nope'" in res.stderr


def test_bin_arouter_tier_flag_not_leaked_into_prompt_dry_run():
    env = {**os.environ, "ATOOLS_DRY_RUN_FLAGS": "1", "ATOOLS_NOTIFY_DISABLE": "1"}
    res = subprocess.run(
        [
            "bash",
            str(BIN_AROUTER),
            "--engine",
            "goose",
            "--model",
            "google:gemini-3.8-flash",
            "--tier",
            "cheap",
            "--label",
            "tier-flag-L1",
            "Reply with ok",
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    assert res.returncode == 0, res.stderr
    assert "MAX_TURNS_VAL=" in res.stdout


def test_bin_arouter_help_long_flag_succeeds():
    res = subprocess.run(
        ["bash", str(BIN_AROUTER), "--help"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    assert "--detach" in res.stdout
    assert "-d," not in res.stdout
