# Authored-by: Grok (Cursor Auto), T1 R11, Reviewed-by: pending
"""Killing tests for verify.py duration, Popen kwargs, rmtree flags, mkdir, mode (r1h)."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest


def _full_mod_proxy(mod: object, **overrides: object) -> SimpleNamespace:
    """Module-local proxy from the full module dict (C1)."""
    ns = SimpleNamespace(**dict(vars(mod)))
    for key, val in overrides.items():
        setattr(ns, key, val)
    return ns


def _clock(monkeypatch: pytest.MonkeyPatch, verify_mod: object, start: float = 10.0, end: float = 11.5) -> None:
    ticks = iter([start, end])
    monkeypatch.setattr(
        verify_mod,
        "time",
        _full_mod_proxy(time, monotonic=lambda: next(ticks)),
    )


class _FakeProc:
    pid = 4242
    returncode = 0

    def __init__(self, out: bytes = b"ok\n", rc: int = 0, timeout_first: bool = False) -> None:
        self._out = out
        self.returncode = rc
        self._timeout_first = timeout_first
        self._n = 0

    def communicate(self, timeout: object = None) -> tuple[bytes, bytes]:
        self._n += 1
        if self._timeout_first and self._n == 1:
            raise subprocess.TimeoutExpired(cmd="fake", timeout=timeout)
        return self._out, b""

    def kill(self) -> None:
        return None


def _install_popen(
    monkeypatch: pytest.MonkeyPatch,
    verify_mod: object,
    proc: _FakeProc | None = None,
    popen=None,
    captured: dict | None = None,
) -> dict:
    sink: dict = captured if captured is not None else {}
    inner = proc if proc is not None else _FakeProc()

    def _popen(*_a, **kwargs):
        sink.clear()
        sink.update(kwargs)
        if popen is not None:
            return popen(*_a, **kwargs)
        return inner

    monkeypatch.setattr(
        verify_mod,
        "subprocess",
        _full_mod_proxy(subprocess, Popen=_popen),
    )
    return sink


def _install_killpg(monkeypatch: pytest.MonkeyPatch, verify_mod: object) -> None:
    monkeypatch.setattr(
        verify_mod,
        "os",
        _full_mod_proxy(os, killpg=lambda *_a, **_k: None),
    )


def _o1_dirs(tmp_path: Path) -> tuple[Path, Path]:
    oracle = tmp_path / "oracle"
    (oracle / "proofs").mkdir(parents=True)
    (oracle / "proofs" / "01.sh").write_text("#!/bin/bash\necho ok\n", encoding="utf-8")
    worktree = tmp_path / "wt"
    worktree.mkdir()
    return oracle, worktree


def _git_env() -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_AUTHOR_NAME": "r1h",
        "GIT_AUTHOR_EMAIL": "r1h@example.test",
        "GIT_COMMITTER_NAME": "r1h",
        "GIT_COMMITTER_EMAIL": "r1h@example.test",
        "GIT_AUTHOR_DATE": "2026-11-02T00:00:00+0000",
        "GIT_COMMITTER_DATE": "2026-11-02T00:00:00+0000",
    }


def _init_git_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    env = _git_env()
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "init", "-q"],
        cwd=path,
        check=True,
        env=env,
    )
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "config", "user.name", "r1h"],
        cwd=path,
        check=True,
        env=env,
    )
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "config", "user.email", "r1h@example.test"],
        cwd=path,
        check=True,
        env=env,
    )
    (path / "README").write_text("base\n", encoding="utf-8")
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "add", "README"],
        cwd=path,
        check=True,
        env=env,
    )
    subprocess.run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-q",
            "-m",
            "init",
        ],
        cwd=path,
        check=True,
        env=env,
    )
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"],
        cwd=path,
        text=True,
        env=env,
    ).strip()


def _ok(id_: str, cmd: str = "cmd") -> object:
    from actl.schemas import StepResult

    return StepResult(id=id_, cmd=cmd, exit_code=0, output_sha256="0" * 64)


def _layout_red(tmp_path: Path):
    from actl.layout import Layout
    from actl.seq import reconstruct

    layout = Layout(tmp_path / "actl-root")
    tag = "2026-11-02_r1h"
    layout.ensure_sprint_tree(tag)
    (layout.sprint_dir(tag) / "sprint.toml").write_text(
        'repo = "target-repo"\n',
        encoding="utf-8",
    )
    (layout.sprint_dir(tag) / "oracle-003").mkdir()
    (layout.sprint_dir(tag) / "contract-005.json").write_text(
        json.dumps({"base_sha": "a" * 40, "epoch": 1}),
        encoding="utf-8",
    )
    reconstruct(layout, tag)
    return layout, tag


def _stub_g2_red(monkeypatch: pytest.MonkeyPatch, verify_mod: object) -> None:
    from actl.schemas import StepResult

    monkeypatch.setattr(
        verify_mod,
        "run_selftests",
        lambda: [_ok(f"selftest:G{n}") for n in range(1, 7)],
    )
    monkeypatch.setattr(verify_mod, "run_g1", lambda *_a, **_k: _ok("G1", "manifest_sha256"))
    monkeypatch.setattr(
        verify_mod,
        "run_g2_precheck",
        lambda *_a, **_k: (
            StepResult(
                id="G2",
                cmd="closure",
                exit_code=1,
                output_sha256="0" * 64,
                failing_line="Missing implementer closure",
            ),
            None,
        ),
    )


def test_run_o1_start_new_session_true_kills_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    oracle, worktree = _o1_dirs(tmp_path)
    captured: dict = {}
    _install_popen(monkeypatch, verify_mod, captured=captured)
    results = verify_mod.run_o1(oracle, worktree)
    assert results[0].exit_code == 0
    assert captured.get("start_new_session") is True


def test_run_o1_timeout_duration_ms_times_1000_kills_1001(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    oracle, worktree = _o1_dirs(tmp_path)
    _clock(monkeypatch, verify_mod)
    _install_killpg(monkeypatch, verify_mod)
    _install_popen(monkeypatch, verify_mod, proc=_FakeProc(timeout_first=True))
    results = verify_mod.run_o1(oracle, worktree, timeout_s=60)
    assert results[0].exit_code == 124
    assert results[0].duration_ms == 1500


def test_run_o1_oserror_duration_ms_times_1000_kills_1001(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    oracle, worktree = _o1_dirs(tmp_path)
    _clock(monkeypatch, verify_mod)

    def boom(*_a, **_k):
        raise OSError("exec failed")

    _install_popen(monkeypatch, verify_mod, popen=boom)
    results = verify_mod.run_o1(oracle, worktree)
    assert results[0].exit_code == 1
    assert results[0].duration_ms == 1500


def test_run_o2_start_new_session_true_kills_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    wt = tmp_path / "wt"
    (wt / "test").mkdir(parents=True)
    captured: dict = {}
    _install_popen(monkeypatch, verify_mod, captured=captured)
    results = verify_mod.run_o2(wt, repo_test_cmd="python3 -m pytest test -q")
    assert results[0].exit_code == 0
    assert captured.get("start_new_session") is True


def test_run_o2_timeout_duration_ms_times_1000_kills_1001(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    wt = tmp_path / "wt"
    (wt / "test").mkdir(parents=True)
    _clock(monkeypatch, verify_mod)
    _install_killpg(monkeypatch, verify_mod)
    _install_popen(monkeypatch, verify_mod, proc=_FakeProc(timeout_first=True))
    results = verify_mod.run_o2(wt, repo_test_cmd="python3 -m pytest test -q", timeout_s=120)
    assert results[0].exit_code == 124
    assert results[0].duration_ms == 1500


def test_run_o2_oserror_duration_ms_times_1000_kills_1001(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    wt = tmp_path / "wt"
    (wt / "test").mkdir(parents=True)
    _clock(monkeypatch, verify_mod)

    def boom(*_a, **_k):
        raise OSError("exec failed")

    _install_popen(monkeypatch, verify_mod, popen=boom)
    results = verify_mod.run_o2(wt, repo_test_cmd="python3 -m pytest test -q")
    assert results[0].exit_code == 1
    assert results[0].duration_ms == 1500


def test_run_o2_pass_duration_ms_times_1000_kills_1001(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    wt = tmp_path / "wt"
    (wt / "test").mkdir(parents=True)
    _clock(monkeypatch, verify_mod)
    _install_popen(monkeypatch, verify_mod, proc=_FakeProc(rc=0, out=b""))
    results = verify_mod.run_o2(wt, repo_test_cmd="python3 -m pytest test -q")
    assert results[0].exit_code == 0
    assert results[0].duration_ms == 1500


def test_run_o2_fail_duration_ms_times_1000_kills_1001(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    wt = tmp_path / "wt"
    (wt / "test").mkdir(parents=True)
    _clock(monkeypatch, verify_mod)
    _install_popen(monkeypatch, verify_mod, proc=_FakeProc(rc=1, out=b"FAIL boom\n"))
    results = verify_mod.run_o2(wt, repo_test_cmd="python3 -m pytest test -q")
    assert results[0].exit_code == 1
    assert results[0].duration_ms == 1500


def test_run_o2_home_rmtree_ignore_errors_true_kills_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HOME may already be gone (tmp cleaner / child unlink). ignore_errors hides FileNotFoundError; run_o2 must still return the StepResult."""
    import actl.verify as verify_mod

    wt = tmp_path / "wt"
    (wt / "test").mkdir(parents=True)

    def popen(*_a, **kwargs):
        home = Path(kwargs["env"]["HOME"])
        # Reachable: the throwaway HOME directory is removed before finally.
        if home.exists():
            import shutil

            shutil.rmtree(home)
        return _FakeProc(rc=0, out=b"")

    _install_popen(monkeypatch, verify_mod, popen=popen)
    results = verify_mod.run_o2(wt, repo_test_cmd="python3 -m pytest test -q")
    assert results[0].exit_code == 0
    assert results[0].id == "O2"


def test_run_o2_tmp_rmtree_ignore_errors_true_kills_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TMPDIR may already be gone. ignore_errors hides FileNotFoundError; run_o2 must still return the StepResult afterwards."""
    import actl.verify as verify_mod

    wt = tmp_path / "wt"
    (wt / "test").mkdir(parents=True)

    def popen(*_a, **kwargs):
        tmp = Path(kwargs["env"]["TMPDIR"])
        if tmp.exists():
            import shutil

            shutil.rmtree(tmp)
        return _FakeProc(rc=0, out=b"")

    _install_popen(monkeypatch, verify_mod, popen=popen)
    results = verify_mod.run_o2(wt, repo_test_cmd="python3 -m pytest test -q")
    assert results[0].exit_code == 0
    assert results[0].id == "O2"


def test_git_diff_check_false_returns_nonzero_diff_kills_true(tmp_path: Path) -> None:
    from actl.verify import _git_diff

    repo = tmp_path / "repo"
    base = _init_git_repo(repo)
    env = _git_env()
    (repo / "added.txt").write_text("unique-r1h-diff-line\n", encoding="utf-8")
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "add", "added.txt"],
        cwd=repo,
        check=True,
        env=env,
    )
    subprocess.run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-q",
            "-m",
            "change",
        ],
        cwd=repo,
        check=True,
        env=env,
    )
    diff = _git_diff(repo, base)
    assert "unique-r1h-diff-line" in diff


def test_atomic_write_verification_mkdir_parents_true_kills_false(tmp_path: Path) -> None:
    """runs_dir parent can validly be absent for the helper (fresh dest). exist_ok is a separate token."""
    from actl.verify import _atomic_write_verification

    runs = tmp_path / "missing-parent" / "nested" / "runs"
    dest = runs / "verification-001.json"
    payload = b'{"ok": true}\n'
    _atomic_write_verification(runs, dest, payload)
    assert dest.is_file()
    assert dest.read_bytes() == payload


def test_prior_attempt_mode_0o440_kills_0o441(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    layout, tag = _layout_red(tmp_path)
    _stub_g2_red(monkeypatch, verify_mod)
    res = verify_mod.verify_impl(layout, tag, closure_path=None, worktree=None)
    assert res.get("exit_code") == 1
    prior = layout.inbox(tag, "implementer") / "prior_attempt.json"
    assert prior.is_file()
    assert stat.S_IMODE(os.lstat(prior).st_mode) == 0o440
