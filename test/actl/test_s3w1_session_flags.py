"""Hermetic checks that start_session builds arouter argv with long flags."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from actl.session import start_session

SESSION = "impl-s3w1-001"
INSTRUCTION = "implement the feature"
TIER = "balanced"
WALL = "45m"
FAKE_AROUTER = "/fake/bin/arouter"
SHORT_FLAGS = ("-n", "-t", "-d")


def _which(name: str) -> str:
    return f"/fake/bin/{name}"


def _capture(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    seen: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        seen.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("shutil.which", _which)
    monkeypatch.setattr("subprocess.run", fake_run)
    return seen


def _expected(engine: str | None, *, detach: bool) -> list[str]:
    cmd = [FAKE_AROUTER, "--label", SESSION]
    if engine:
        cmd.extend(["--engine", engine])
    cmd.extend(["--timeout", WALL, "--worktree-mode"])
    if detach:
        cmd.append("--detach")
    cmd.extend([TIER, INSTRUCTION])
    return cmd


def test_start_session_detach_argv_is_long_flags(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture(monkeypatch)
    rc = start_session(
        SESSION,
        tmp_path,
        INSTRUCTION,
        mode="detach",
        tier=TIER,
        engine="cursor",
        wall_clock=WALL,
    )
    assert rc == 0
    assert seen[0] == _expected("cursor", detach=True)
    assert "--detach" in seen[0]
    assert "--worktree-mode" in seen[0]


def test_start_session_foreground_argv_omits_detach(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture(monkeypatch)
    rc = start_session(
        SESSION,
        tmp_path,
        INSTRUCTION,
        mode="foreground",
        tier=TIER,
        engine="cursor",
        wall_clock=WALL,
    )
    assert rc == 0
    assert seen[0] == _expected("cursor", detach=False)
    assert "--detach" not in seen[0]
    assert "--worktree-mode" in seen[0]


def test_start_session_argv_has_no_short_flags(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture(monkeypatch)
    start_session(SESSION, tmp_path, INSTRUCTION, mode="detach", engine="cursor", wall_clock=WALL)
    start_session(SESSION, tmp_path, INSTRUCTION, mode="foreground", engine="grok", wall_clock=WALL)
    for cmd in seen:
        for flag in SHORT_FLAGS:
            assert flag not in cmd


def test_start_session_passes_the_engine_value_it_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _capture(monkeypatch)
    start_session(SESSION, tmp_path, INSTRUCTION, mode="detach", engine="cursor", wall_clock=WALL)
    start_session(SESSION, tmp_path, INSTRUCTION, mode="foreground", engine="grok", wall_clock=WALL)
    for cmd, engine in ((seen[0], "cursor"), (seen[1], "grok")):
        assert "--engine" in cmd
        assert cmd[cmd.index("--engine") + 1] == engine


def test_start_session_omits_engine_when_empty_or_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _capture(monkeypatch)
    start_session(SESSION, tmp_path, INSTRUCTION, mode="detach", engine="", wall_clock=WALL)
    start_session(SESSION, tmp_path, INSTRUCTION, mode="foreground", engine="default", wall_clock=WALL)
    assert seen[0] == _expected(None, detach=True)
    assert seen[1] == _expected(None, detach=False)
    for cmd in seen:
        assert "--engine" not in cmd
        assert "--worktree-mode" in cmd
