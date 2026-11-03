# Authored-by: Grok (Cursor Auto), T1 R11, Reviewed-by: pending
"""Killing tests for G4 census mutants (seed 20261102, agent r1c)."""
from __future__ import annotations

import hashlib
import json
import subprocess
import time
import types
from pathlib import Path

import pytest

TAG = "2026-11-02_gap9-r1c"
THAW_ONE = "ALLOW: src/**\nALLOW: test/test_keep.py\nFROZEN: test/**\n"
FROZEN_ONLY = "ALLOW: src/**\nFROZEN: test/**\n"
REAL_TEST = "def test_ok():\n    assert 1 == 1\n"
HOLLOW_TEST = "def test_ok():\n    pass\n"
DOC_THEN_REAL = 'def test_ok():\n    """doc"""\n    assert 1 == 1\n'
CLASS_HELPER = (
    "class Suite:\n"
    "    def helper(self):\n"
    "        pass\n"
    "    def test_ok(self):\n"
    "        assert 1 == 1\n"
)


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


def _commit_all(wt: Path, msg: str) -> None:
    _git(wt, "add", "-A")
    _git(wt, "commit", "-q", "-m", msg)


def _install_fake_clock(monkeypatch: pytest.MonkeyPatch, mod: object) -> None:
    n = {"c": 0}

    def monotonic() -> float:
        n["c"] += 1
        return 0.0 if n["c"] == 1 else 1.5

    monkeypatch.setattr(mod, "time", _full_proxy(time, monotonic=monotonic))


def _layout(tmp_path: Path, *, base_sha: str, scope: str = THAW_ONE) -> object:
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


def _write_test(wt: Path, name: str, text: str) -> Path:
    testdir = wt / "test"
    testdir.mkdir(parents=True, exist_ok=True)
    path = testdir / name
    path.write_text(text, encoding="utf-8")
    return path


def test_g4_class_helper_named_without_test_prefix_is_not_a_test(tmp_path: Path) -> None:
    from actl.guards import g4_tests as g4

    wt = tmp_path / "wt"
    _init_repo(wt)
    _write_test(wt, "test_keep.py", CLASS_HELPER)
    _commit_all(wt, "class helper")
    sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
    layout = _layout(tmp_path, base_sha=sha)
    res = g4.run_g4(layout, TAG, wt)
    assert res.exit_code == 0
    assert res.failing_line is None


def test_g4_leading_docstring_strip_keeps_following_real_assert(tmp_path: Path) -> None:
    from actl.guards import g4_tests as g4

    wt = tmp_path / "wt"
    _init_repo(wt)
    _write_test(wt, "test_keep.py", DOC_THEN_REAL)
    _commit_all(wt, "doc then real")
    sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
    layout = _layout(tmp_path, base_sha=sha)
    res = g4.run_g4(layout, TAG, wt)
    assert res.exit_code == 0
    assert res.failing_line is None


def test_g4_new_test_file_absent_at_base_is_green(tmp_path: Path) -> None:
    from actl.guards import g4_tests as g4

    wt = tmp_path / "wt"
    base = _init_repo(wt)
    _write_test(wt, "test_keep.py", REAL_TEST)
    _commit_all(wt, "new test")
    layout = _layout(tmp_path, base_sha=base)
    res = g4.run_g4(layout, TAG, wt)
    assert res.exit_code == 0
    assert res.failing_line is None


def test_g4_unknown_base_sha_still_inspects_allowed_on_disk_tests(tmp_path: Path) -> None:
    from actl.guards import g4_tests as g4

    wt = tmp_path / "wt"
    _init_repo(wt)
    _write_test(wt, "test_keep.py", REAL_TEST)
    _commit_all(wt, "present")
    layout = _layout(tmp_path, base_sha="0" * 40)
    res = g4.run_g4(layout, TAG, wt)
    assert res.exit_code == 0
    assert res.failing_line is None


def test_g4_untouched_frozen_hollow_file_does_not_fail_g4(tmp_path: Path) -> None:
    from actl.guards import g4_tests as g4

    wt = tmp_path / "wt"
    _init_repo(wt)
    _write_test(wt, "test_frozen.py", HOLLOW_TEST)
    _commit_all(wt, "frozen hollow")
    sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
    layout = _layout(tmp_path, base_sha=sha, scope=FROZEN_ONLY)
    res = g4.run_g4(layout, TAG, wt)
    assert res.exit_code == 0
    assert res.failing_line is None


def test_g4_untouched_allowed_hollow_file_fails_g4(tmp_path: Path) -> None:
    from actl.guards import g4_tests as g4

    wt = tmp_path / "wt"
    _init_repo(wt)
    _write_test(wt, "test_keep.py", HOLLOW_TEST)
    _commit_all(wt, "allowed hollow")
    sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
    layout = _layout(tmp_path, base_sha=sha)
    res = g4.run_g4(layout, TAG, wt)
    assert res.exit_code == 1
    assert "hollow test" in (res.failing_line or "")


def test_g4_touched_non_python_under_test_is_ignored(tmp_path: Path) -> None:
    from actl.guards import g4_tests as g4

    wt = tmp_path / "wt"
    base = _init_repo(wt)
    testdir = wt / "test"
    testdir.mkdir()
    (testdir / "note.md").write_text("{% not python %}\n", encoding="utf-8")
    _commit_all(wt, "md")
    layout = _layout(tmp_path, base_sha=base, scope=FROZEN_ONLY)
    res = g4.run_g4(layout, TAG, wt)
    assert res.exit_code == 0
    assert res.failing_line is None


def test_g4_missing_touched_test_duration_ms_is_1500(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from actl.guards import g4_tests as g4

    wt = tmp_path / "wt"
    _init_repo(wt)
    _write_test(wt, "test_keep.py", REAL_TEST)
    _commit_all(wt, "add")
    sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
    (wt / "test" / "test_keep.py").unlink()
    _commit_all(wt, "delete")
    layout = _layout(tmp_path, base_sha=sha)
    _install_fake_clock(monkeypatch, g4)
    res = g4.run_g4(layout, TAG, wt)
    assert res.exit_code == 1
    assert "deleted or missing" in (res.failing_line or "")
    assert res.duration_ms == 1500


def test_g4_new_empty_test_module_does_not_count_as_decrease(tmp_path: Path) -> None:
    from actl.guards import g4_tests as g4

    wt = tmp_path / "wt"
    base = _init_repo(wt)
    _write_test(wt, "test_keep.py", "# no tests\n")
    _commit_all(wt, "empty")
    layout = _layout(tmp_path, base_sha=base)
    res = g4.run_g4(layout, TAG, wt)
    assert res.exit_code == 0
    assert res.failing_line is None


def test_g4_unparsable_base_revision_counts_as_zero_tests(tmp_path: Path) -> None:
    from actl.guards import g4_tests as g4

    wt = tmp_path / "wt"
    _init_repo(wt)
    _write_test(wt, "test_keep.py", "def test_ok(:\n")
    _commit_all(wt, "syntax base")
    sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
    _write_test(wt, "test_keep.py", "# repaired empty\n")
    _commit_all(wt, "empty head")
    layout = _layout(tmp_path, base_sha=sha)
    res = g4.run_g4(layout, TAG, wt)
    assert res.exit_code == 0
    assert res.failing_line is None


def test_g4_hollow_duration_ms_is_1500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g4_tests as g4

    wt = tmp_path / "wt"
    _init_repo(wt)
    _write_test(wt, "test_keep.py", HOLLOW_TEST)
    _commit_all(wt, "hollow")
    sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
    layout = _layout(tmp_path, base_sha=sha)
    _install_fake_clock(monkeypatch, g4)
    res = g4.run_g4(layout, TAG, wt)
    assert res.exit_code == 1
    assert "hollow test" in (res.failing_line or "")
    assert res.duration_ms == 1500


def test_g4_success_duration_ms_is_1500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g4_tests as g4

    wt = tmp_path / "wt"
    _init_repo(wt)
    _write_test(wt, "test_keep.py", REAL_TEST)
    _commit_all(wt, "ok")
    sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
    layout = _layout(tmp_path, base_sha=sha)
    _install_fake_clock(monkeypatch, g4)
    res = g4.run_g4(layout, TAG, wt)
    assert res.exit_code == 0
    assert res.failing_line is None
    assert res.duration_ms == 1500
