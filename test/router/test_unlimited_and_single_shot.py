"""Unit tests for unlimited turn budgets and arouter --single-shot mode."""
from __future__ import annotations

import os
import stat
import subprocess
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BIN_AROUTER = REPO_ROOT / "bin" / "arouter"


def _make_fake_goose(tmp_path: Path) -> tuple[Path, Path]:
    import uuid
    args_log = tmp_path / "goose_argv.bin"
    exec_dir = Path("/var/tmp") if Path("/var/tmp").is_dir() else tmp_path
    fake_bin = exec_dir / f"atools_fake_goose_{uuid.uuid4().hex[:12]}.sh"
    fake_bin.write_text(
        f"""#!/usr/bin/env bash
printf '%s\\0' "$@" > "{args_log}"
echo "SINGLE_SHOT_OK_RESPONSE"
exit "${{FAKE_GOOSE_EXIT:-0}}"
""",
        encoding="utf-8",
    )
    fake_bin.chmod(0o755)
    return fake_bin, args_log


@pytest.mark.parametrize("turn_arg", ["unlimited", "UNLIMITED", "0"])
def test_arouter_turns_unlimited_and_zero_dry_run(turn_arg):
    env = {
        **os.environ,
        "ATOOLS_DRY_RUN_FLAGS": "1",
        "ATOOLS_NOTIFY_DISABLE": "1",
    }
    res = subprocess.run(
        [
            "bash",
            str(BIN_AROUTER),
            "--engine",
            "goose",
            "--model",
            "google:gemini-3.8-flash",
            "--turns",
            turn_arg,
            "--label",
            "test-unlim-L1",
            "hello",
        ],
        input="",
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "MAX_TURNS_VAL=unlimited" in res.stdout
    assert "UNLIMITED_TURNS=true" in res.stdout
    assert "MAX_TURNS_FLAGS=none" in res.stdout


def test_arouter_actions_zero_l2_dry_run():
    env = {
        **os.environ,
        "ATOOLS_DRY_RUN_FLAGS": "1",
        "ATOOLS_NOTIFY_DISABLE": "1",
    }
    res = subprocess.run(
        [
            "bash",
            str(BIN_AROUTER),
            "--engine",
            "goose",
            "--model",
            "google:gemini-3.8-flash",
            "--actions",
            "0",
            "--label",
            "test-unlim-L2",
            "hello",
        ],
        input="",
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "MAX_TURNS_VAL=unlimited" in res.stdout
    assert "UNLIMITED_TURNS=true" in res.stdout
    assert "IS_SUBWORKER=true" in res.stdout


@pytest.mark.parametrize(
    ("label", "turns", "expected_val"),
    [
        ("clamp-L1", "250", "100"),
        ("clamp-L1", "30", "30"),
        ("clamp-L2", "99", "25"),
        ("clamp-L2", "12", "12"),
    ],
)
def test_positive_turn_clamping_preserved(label, turns, expected_val):
    env = {
        **os.environ,
        "ATOOLS_DRY_RUN_FLAGS": "1",
        "ATOOLS_NOTIFY_DISABLE": "1",
    }
    res = subprocess.run(
        [
            "bash",
            str(BIN_AROUTER),
            "--engine",
            "goose",
            "--model",
            "google:gemini-3.8-flash",
            "--turns",
            turns,
            "--label",
            label,
            "hello",
        ],
        input="",
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert f"MAX_TURNS_VAL={expected_val}" in res.stdout
    assert "UNLIMITED_TURNS=false" in res.stdout
    assert f"MAX_TURNS_FLAGS=--max-turns {expected_val}" in res.stdout


def test_single_shot_dry_run_flags(tmp_path):
    instr = tmp_path / "big_prompt.txt"
    instr.write_text("X" * 350_000, encoding="utf-8")
    env = {
        **os.environ,
        "ATOOLS_DRY_RUN_FLAGS": "1",
        "ATOOLS_NOTIFY_DISABLE": "1",
    }
    res = subprocess.run(
        [
            "bash",
            str(BIN_AROUTER),
            "--engine",
            "goose",
            "--model",
            "google:gemini-3.8-flash",
            "--single-shot",
            "--instructions",
            str(instr),
            "--label",
            "ss-dry-L2",
        ],
        input="",
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "SINGLE_SHOT=true" in res.stdout
    assert f"INSTRUCTIONS_FILE={instr.resolve()}" in res.stdout


@pytest.mark.parametrize("label", ["ss-standalone-L1", "ss-worker-L2"])
def test_single_shot_execution_large_instructions_and_canonical_exit(tmp_path, label):
    fake_goose, args_log = _make_fake_goose(tmp_path)
    sessions_root = tmp_path / "sessions"
    sessions_root.mkdir()
    instr = tmp_path / "context_340kb.txt"
    payload = "FULL_CONTEXT_HEADER\n" + ("A" * 340_000) + "\nEND_MARKER"
    instr.write_text(payload, encoding="utf-8")

    env = {
        **os.environ,
        "PYTHONPATH": str(REPO_ROOT / "src"),
        "ATOOLS_TEST_MODE": "1",
        "ATOOLS_TEST_GOOSE_BIN": str(fake_goose),
        "ATOOLS_TEST_API_KEY": "dummy-key",
        "GOOGLE_API_KEY": "dummy-key",
        "ATOOLS_SESSIONS_ROOT": str(sessions_root),
        "ATOOLS_NOTIFY_DISABLE": "1",
        "ATOOLS_REASONING_EFFORT": "high",
    }
    res = subprocess.run(
        [
            "bash",
            str(BIN_AROUTER),
            "--engine",
            "goose",
            "--model",
            "google:gemini-3.8-flash",
            "--single-shot",
            "--instructions",
            str(instr),
            "--label",
            label,
        ],
        input="",
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "SINGLE_SHOT_OK_RESPONSE" in res.stdout

    argv_lines = [x for x in args_log.read_bytes().decode("utf-8").split("\0") if x != ""]
    assert argv_lines[0] == "run"
    assert "--no-session" in argv_lines
    assert "--no-profile" in argv_lines
    assert "--max-turns" in argv_lines
    assert argv_lines[argv_lines.index("--max-turns") + 1] == "1"
    assert "--instructions" in argv_lines
    passed_instr = Path(argv_lines[argv_lines.index("--instructions") + 1])
    assert passed_instr.read_text(encoding="utf-8") == payload
    assert "-q" in argv_lines
    assert "--system" in argv_lines
    sys_prompt = argv_lines[argv_lines.index("--system") + 1]
    assert "SINGLE-PASS ONLY" in sys_prompt

    exit_files = list(sessions_root.glob("*/exit.code"))
    assert len(exit_files) == 1
    assert exit_files[0].read_text(encoding="utf-8").strip() == "0"
    console_log = exit_files[0].parent / "console.log"
    assert console_log.is_file()
    assert "SINGLE_SHOT_OK_RESPONSE" in console_log.read_text(encoding="utf-8")


def test_single_shot_piped_stdin_detach_persists_instructions(tmp_path):
    fake_goose, args_log = _make_fake_goose(tmp_path)
    sessions_root = tmp_path / "sessions"
    sessions_root.mkdir()
    label = f"ss-pipe-detach-{os.getpid()}"
    payload = "PIPED_DETACH_MARKER\nkeep this across tmux spawn\n"

    env = {
        **os.environ,
        "PYTHONPATH": str(REPO_ROOT / "src"),
        "ATOOLS_TEST_MODE": "1",
        "ATOOLS_TEST_GOOSE_BIN": str(fake_goose),
        "ATOOLS_TEST_API_KEY": "dummy-key",
        "GOOGLE_API_KEY": "dummy-key",
        "ATOOLS_SESSIONS_ROOT": str(sessions_root),
        "ATOOLS_NOTIFY_DISABLE": "1",
    }
    for drop in (
        "TMUX",
        "TMUX_PANE",
        "ATOOLS_CANONICAL_ID",
        "ATOOLS_SESSION_LABEL",
        "ATOOLS_SESSION_NAME",
        "ATOOLS_INSTRUCTIONS_FILE",
    ):
        env.pop(drop, None)

    res = subprocess.run(
        [
            "bash",
            str(BIN_AROUTER),
            "--engine",
            "goose",
            "--model",
            "google:gemini-3.8-flash",
            "--single-shot",
            "--detach",
            "--label",
            label,
            "--timeout",
            "30s",
        ],
        input=payload,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert res.returncode == 0, res.stderr + res.stdout
    assert "spawned" in res.stdout.lower() or "Detached session" in res.stdout

    exit_path = None
    for _ in range(80):
        exits = list(sessions_root.glob("*/exit.code"))
        if exits:
            exit_path = exits[0]
            if exit_path.read_text(encoding="utf-8").strip() != "":
                break
        time.sleep(0.25)
    assert exit_path is not None, f"detached single-shot never wrote exit.code\nstdout={res.stdout}\nstderr={res.stderr}"
    assert exit_path.read_text(encoding="utf-8").strip() == "0"

    argv_lines = [x for x in args_log.read_bytes().decode("utf-8").split("\0") if x != ""]
    assert "--instructions" in argv_lines
    passed_instr = Path(argv_lines[argv_lines.index("--instructions") + 1])
    assert payload.strip() in passed_instr.read_text(encoding="utf-8")


def test_single_shot_records_nonzero_exit_code(tmp_path):
    fake_goose, _ = _make_fake_goose(tmp_path)
    sessions_root = tmp_path / "sessions"
    sessions_root.mkdir()
    instr = tmp_path / "fail_prompt.txt"
    instr.write_text("Trigger failure", encoding="utf-8")

    env = {
        **os.environ,
        "PYTHONPATH": str(REPO_ROOT / "src"),
        "ATOOLS_TEST_MODE": "1",
        "ATOOLS_TEST_GOOSE_BIN": str(fake_goose),
        "FAKE_GOOSE_EXIT": "42",
        "GOOGLE_API_KEY": "dummy-key",
        "ATOOLS_SESSIONS_ROOT": str(sessions_root),
        "ATOOLS_NOTIFY_DISABLE": "1",
    }
    res = subprocess.run(
        [
            "bash",
            str(BIN_AROUTER),
            "--engine",
            "goose",
            "--model",
            "google:gemini-3.8-flash",
            "--single-shot",
            "--instructions",
            str(instr),
            "--label",
            "ss-fail-L2",
        ],
        input="",
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert res.returncode == 42
    exit_files = list(sessions_root.glob("*/exit.code"))
    assert len(exit_files) == 1
    assert exit_files[0].read_text(encoding="utf-8").strip() == "42"
