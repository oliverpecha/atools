# Authored-by: Grok (Cursor Auto), T1 R11, Reviewed-by: pending
"""T1 R11 r1d: killing tests for g5_secrets logic mutants."""
from __future__ import annotations

import json
import subprocess
import types
from pathlib import Path

import pytest

from actl.guards import g5_secrets as g5
from actl.hashing import canonical_json
from actl.layout import Layout

TAG = "2026-11-02_s0gap9r1d"
AWS = "AKIAIOSFODNN7EXAMPLE"
GIT_ENV = {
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


def _mod_proxy(mod: object, **overrides: object) -> types.SimpleNamespace:
    merged = dict(vars(mod))
    merged.update(overrides)
    return types.SimpleNamespace(**merged)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), "-c", "core.hooksPath=/dev/null", *args],
        env=GIT_ENV,
        check=True,
        capture_output=True,
        text=True,
    )


def _init_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "init", "-q", str(path)],
        env=GIT_ENV,
        check=True,
        capture_output=True,
    )
    _git(path, "config", "user.name", "Gap9")
    _git(path, "config", "user.email", "gap9@example.test")
    _git(path, "config", "commit.gpgsign", "false")
    (path / "README").write_text("base\n", encoding="utf-8")
    _git(path, "add", "README")
    _git(path, "commit", "-q", "-m", "init")
    return _git(path, "rev-parse", "HEAD").stdout.strip()


def _commit_all(wt: Path, msg: str) -> str:
    _git(wt, "add", "-A")
    _git(wt, "commit", "-q", "-m", msg)
    return _git(wt, "rev-parse", "HEAD").stdout.strip()


def _patch_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_path = Path(__file__).resolve().parents[2] / "config" / "secrets.toml"

    def load(_config_path: Path | None = None) -> dict:
        return g5._loads_toml_relaxed(cfg_path.read_text(encoding="utf-8"))

    monkeypatch.setattr(g5, "load_secrets_config", load)


def _g5_layout(tmp_path: Path, base_sha: str) -> Layout:
    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    sprint = layout.sprint_dir(TAG)
    (sprint / "scope.txt").write_text("ALLOW: src/**\n", encoding="utf-8")
    (sprint / "contract-001.json").write_text(
        json.dumps({"base_sha": base_sha, "scope": {"path": "scope.txt"}}),
        encoding="utf-8",
    )
    state = {
        "active_contract": "contract-001.json",
        "repo": "target-repo",
        "sprint_tag": TAG,
        "seq": 1,
        "run_id": "run-gap9r1d-g5",
        "epoch": 1,
        "status": "running",
        "active_stage": "implementer",
        "active_spec": None,
        "active_solution_key": None,
        "active_oracle_draft": None,
        "active_oracle": None,
        "attempts": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "closures_submitted": 0,
        "hard_caps_tripped": 0,
        "grants": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "tmux_sessions": [],
    }
    layout.state_file(TAG).write_bytes(canonical_json(state) + b"\n")
    return layout


def _git_diff_proxy(stdout: str, returncode: int = 0) -> types.SimpleNamespace:
    out = stdout.encode("utf-8")

    def run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        cp = subprocess.CompletedProcess(
            args[0] if args else [],
            returncode,
            stdout=out,
            stderr=b"",
        )
        if kwargs.get("check") and returncode:
            raise subprocess.CalledProcessError(returncode, cp.args, output=out)
        return cp

    return _mod_proxy(subprocess, run=run)


def test_relaxed_toml_odd_backslash_before_quote_keeps_escaped_quote() -> None:
    # Line 52 bs += 1: a single escaped quote plus an invalid \q must still parse.
    got = g5._loads_toml_relaxed('x = "a\\"b\\q"\n')
    assert got == {"x": 'a"b\\q'}


def test_added_lines_default_new_line_is_zero_before_hunk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    diff = f"+++ b/src/leak.py\n+{AWS}\n"
    monkeypatch.setattr(g5, "subprocess", _git_diff_proxy(diff))
    rows = g5._added_lines(tmp_path, "0" * 40)
    assert rows == [("src/leak.py", 0, AWS)]


def test_added_lines_non_b_prefix_sets_path_when_not_dev_null(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    diff = f"+++ src/leak.py\n@@ -0,0 +1 @@\n+{AWS}\n"
    monkeypatch.setattr(g5, "subprocess", _git_diff_proxy(diff))
    rows = g5._added_lines(tmp_path, "0" * 40)
    assert rows == [("src/leak.py", 1, AWS)]


def test_added_lines_hunk_without_plus_digits_starts_at_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    diff = f"+++ b/src/leak.py\n@@ no-plus-digits @@\n+{AWS}\n"
    monkeypatch.setattr(g5, "subprocess", _git_diff_proxy(diff))
    rows = g5._added_lines(tmp_path, "0" * 40)
    assert rows == [("src/leak.py", 0, AWS)]


def test_added_lines_header_named_like_secret_is_not_an_added_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    diff = (
        f"diff --git a/{AWS} b/{AWS}\n"
        f"--- a/{AWS}\n"
        f"+++ b/{AWS}\n"
        "@@ -0,0 +1 @@\n"
        "+print('ok')\n"
    )
    monkeypatch.setattr(g5, "subprocess", _git_diff_proxy(diff))
    rows = g5._added_lines(tmp_path, "0" * 40)
    assert rows == [(AWS, 1, "print('ok')")]


def test_added_lines_increments_new_line_by_one_per_added_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    diff = f"+++ b/src/leak.py\n@@ -0,0 +1,2 @@\n+safe\n+{AWS}\n"
    monkeypatch.setattr(g5, "subprocess", _git_diff_proxy(diff))
    rows = g5._added_lines(tmp_path, "0" * 40)
    assert rows == [("src/leak.py", 1, "safe"), ("src/leak.py", 2, AWS)]


def test_run_g5_scans_closure_notes_as_or_empty_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = tmp_path / "wt"
    sha = _init_repo(wt)
    layout = _g5_layout(tmp_path, sha)
    _patch_secrets(monkeypatch)
    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": [AWS],
        "backlog": [],
        "solution_key_divergence": None,
    }
    res = g5.run_g5(layout, TAG, wt, closure=closure)
    assert res.exit_code == 1
    assert "closure.notes:1:" in (res.failing_line or "")
    assert "[REDACTED]" in (res.failing_line or "")
    assert AWS not in (res.failing_line or "")


def test_run_g5_closure_backlog_line_numbers_are_one_based(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = tmp_path / "wt"
    sha = _init_repo(wt)
    layout = _g5_layout(tmp_path, sha)
    _patch_secrets(monkeypatch)
    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": [],
        "backlog": [AWS],
        "solution_key_divergence": None,
    }
    res = g5.run_g5(layout, TAG, wt, closure=closure)
    assert res.exit_code == 1
    assert "closure.backlog:1:" in (res.failing_line or "")
    assert "[REDACTED]" in (res.failing_line or "")
