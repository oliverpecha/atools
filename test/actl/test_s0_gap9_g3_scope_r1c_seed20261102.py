# Authored-by: Grok (Cursor Auto), T1 R11, Reviewed-by: pending
"""Killing tests for G3 census mutants (seed 20261102, agent r1c)."""
from __future__ import annotations

import hashlib
import json
import subprocess
import time
import types
from pathlib import Path

import pytest

TAG = "2026-11-02_gap9-r1c"
EMPTY_SHA = hashlib.sha256(b"").hexdigest()
SCOPE_DEFAULT = "ALLOW: src/**\nFROZEN: test/**\n"


def _full_proxy(mod: object, **overrides: object) -> types.SimpleNamespace:
    merged = dict(vars(mod))
    merged.update(overrides)
    return types.SimpleNamespace(**merged)


def _git_env() -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_AUTHOR_NAME": "Gap9",
        "GIT_AUTHOR_EMAIL": "gap9@example.test",
        "GIT_COMMITTER_NAME": "Gap9",
        "GIT_COMMITTER_EMAIL": "gap9@example.test",
        "GIT_AUTHOR_DATE": "2026-11-02T00:00:00+0000",
        "GIT_COMMITTER_DATE": "2026-11-02T00:00:00+0000",
        "LC_ALL": "C",
    }


def _git(wt: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(wt), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
        env=_git_env(),
        check=check,
        capture_output=True,
        text=True,
    )


def _init_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "init", "-q", str(path)],
        env=_git_env(),
        check=True,
        capture_output=True,
    )
    _git(path, "config", "user.name", "Gap9")
    _git(path, "config", "user.email", "gap9@example.test")
    (path / "README").write_text("base\n", encoding="utf-8")
    _git(path, "add", "README")
    _git(path, "commit", "-q", "-m", "init")
    return _git(path, "rev-parse", "HEAD").stdout.strip()


def _install_fake_clock(monkeypatch: pytest.MonkeyPatch, mod: object) -> None:
    n = {"c": 0}

    def monotonic() -> float:
        n["c"] += 1
        return 0.0 if n["c"] == 1 else 1.5

    monkeypatch.setattr(mod, "time", _full_proxy(time, monotonic=monotonic))


def _layout(tmp_path: Path, *, base_sha: str, scope: str = SCOPE_DEFAULT) -> object:
    from actl.hashing import manifest_sha256
    from actl.layout import Layout

    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    oracle = layout.sprint_dir(TAG) / "oracle-001"
    oracle.mkdir(parents=True, exist_ok=True)
    (oracle / "coverage.md").write_text("R1 -> proofs/01_ok.sh\n", encoding="utf-8")
    contract = {
        "base_sha": base_sha,
        "scope": {"path": "scope.txt"},
        "oracle": {"manifest_sha256": manifest_sha256(oracle)},
    }
    sprint = layout.sprint_dir(TAG)
    (sprint / "contract-001.json").write_text(json.dumps(contract), encoding="utf-8")
    (sprint / "scope.txt").write_text(scope, encoding="utf-8")
    layout.sprint_toml(TAG).write_text(
        'repo = "target-repo"\nmin_attempts_before_block = 2\nsolution_key_exposure = "full"\n',
        encoding="utf-8",
    )
    state = {
        "run_id": "run-gap9-r1c",
        "sprint_tag": TAG,
        "repo": "target-repo",
        "seq": 1,
        "epoch": 1,
        "status": "draft",
        "active_stage": None,
        "active_spec": None,
        "active_solution_key": None,
        "active_oracle_draft": None,
        "active_oracle": "oracle-001",
        "active_contract": "contract-001.json",
        "attempts": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "closures_submitted": 2,
        "hard_caps_tripped": 0,
        "grants": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "tmux_sessions": [],
    }
    layout.state_file(TAG).write_text(json.dumps(state) + "\n", encoding="utf-8")
    return layout


def _raw_entry(path: str, mode: str = "100644") -> bytes:
    return (
        b":100644 "
        + mode.encode()
        + b" "
        + b"0" * 40
        + b" "
        + b"1" * 40
        + b" M\x00"
        + path.encode()
        + b"\x00"
    )


def _install_raw_stdout(monkeypatch: pytest.MonkeyPatch, mod: object, stdout: bytes, returncode: int = 0) -> None:
    def run(*_a, **kwargs):
        proc = types.SimpleNamespace(stdout=stdout, stderr=b"", returncode=returncode)
        if kwargs.get("check") and returncode != 0:
            raise subprocess.CalledProcessError(returncode, ["git"])
        return proc

    monkeypatch.setattr(mod, "subprocess", _full_proxy(subprocess, run=run))


def test_g3_git_diff_nonzero_still_yields_empty_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from actl.guards import g3_scope as g3

    wt = tmp_path / "wt"
    _init_repo(wt)
    _install_raw_stdout(monkeypatch, g3, b"", returncode=128)
    assert g3._diff_raw_paths(wt, "0" * 40) == []


def test_g3_unknown_base_sha_is_empty_diff_not_a_crash(tmp_path: Path) -> None:
    from actl.guards import g3_scope as g3

    wt = tmp_path / "wt"
    _init_repo(wt)
    layout = _layout(tmp_path, base_sha="0" * 40)
    res = g3.run_g3(layout, TAG, wt)
    assert res.exit_code == 0
    assert res.failing_line is None


def test_g3_non_colon_meta_skips_one_part_and_keeps_next_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from actl.guards import g3_scope as g3

    payload = b"junk\x00" + _raw_entry("src/kept.py")
    _install_raw_stdout(monkeypatch, g3, payload)
    out = g3._diff_raw_paths(tmp_path, "deadbeef")
    assert out == [("M", "100644", "src/kept.py")]


def test_g3_short_meta_skips_one_part_and_keeps_next_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from actl.guards import g3_scope as g3

    short = b":100644 100644 abc\x00"
    payload = short + _raw_entry("src/kept.py")
    _install_raw_stdout(monkeypatch, g3, payload)
    out = g3._diff_raw_paths(tmp_path, "deadbeef")
    assert out == [("M", "100644", "src/kept.py")]


def test_g3_valueerror_path_duration_ms_is_1500(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from actl.guards import g3_scope as g3

    wt = tmp_path / "wt"
    sha = _init_repo(wt)
    layout = _layout(tmp_path, base_sha=sha)
    _install_fake_clock(monkeypatch, g3)
    _install_raw_stdout(monkeypatch, g3, _raw_entry("bad\\slash.py"))
    res = g3.run_g3(layout, TAG, wt)
    assert res.exit_code == 1
    assert res.duration_ms == 1500
    assert "bad" in (res.failing_line or "")
