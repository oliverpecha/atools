# Authored-by: PS5-3 (AI assistant), T1 R12 gate follow-up, Reviewed-by: pending
"""Killing test for verify.py:628 check=False -> True (seed 20261102, r2k)."""
from __future__ import annotations

import subprocess
from pathlib import Path

_GIT_ENV = {
    "PATH": "/usr/bin:/bin",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_AUTHOR_NAME": "Gap9",
    "GIT_AUTHOR_EMAIL": "gap9@example.test",
    "GIT_COMMITTER_NAME": "Gap9",
    "GIT_COMMITTER_EMAIL": "gap9@example.test",
    "LC_ALL": "C",
}


def _git(wt: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(wt), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
        env=_GIT_ENV,
        check=True,
        capture_output=True,
    )


def _init_repo(wt: Path) -> None:
    wt.mkdir()
    _git(wt, "init", "-q")
    (wt / "a.txt").write_text("one\n", encoding="utf-8")
    _git(wt, "add", "a.txt")
    _git(wt, "commit", "-q", "-m", "init")


def test_verify_git_diff_unknown_base_sha_returns_empty_text(tmp_path: Path) -> None:
    """Line 628: git exits 128 for an unknown base; check=False must still return empty text."""
    from actl import verify as v

    wt = tmp_path / "wt"
    _init_repo(wt)
    assert v._git_diff(wt, "0" * 40) == ""
