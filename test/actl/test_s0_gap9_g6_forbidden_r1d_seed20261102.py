# Authored-by: Grok (Cursor Auto), T1 R11, Reviewed-by: pending
"""T1 R11 r1d: killing tests for g6_forbidden mutants."""
from __future__ import annotations

import ast
import json
import subprocess
import time
import types
from pathlib import Path

import pytest

from actl.guards import g6_forbidden as g6mod
from actl.guards.g6_forbidden import _added_by_file, _ast_match_rule, run_g6
from actl.hashing import canonical_json
from actl.layout import Layout

TAG = "2026-11-02_s0gap9r1d"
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


def _g6_layout(tmp_path: Path, base_sha: str, scope: str = "ALLOW: src/**\n") -> Layout:
    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    sprint = layout.sprint_dir(TAG)
    (sprint / "scope.txt").write_text(scope, encoding="utf-8")
    (sprint / "contract-001.json").write_text(
        json.dumps({"base_sha": base_sha, "scope": {"path": "scope.txt"}}),
        encoding="utf-8",
    )
    state = {
        "active_contract": "contract-001.json",
        "repo": "target-repo",
        "sprint_tag": TAG,
        "seq": 1,
        "run_id": "run-gap9r1d-g6",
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


def _fake_clock() -> types.SimpleNamespace:
    n = {"c": 0}

    def monotonic() -> float:
        n["c"] += 1
        return 0.0 if n["c"] == 1 else 1.5

    return _mod_proxy(time, monotonic=monotonic)


def test_git_diff_nonzero_exit_still_scans_added_forbidden_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = tmp_path / "wt"
    _init_repo(wt)
    src = wt / "src"
    src.mkdir()
    (src / "notes.md").write_text("os.system('ls')\n", encoding="utf-8")
    _git(wt, "add", "src/notes.md")
    _git(wt, "commit", "-q", "-m", "f002 text")
    base_sha = _git(wt, "rev-parse", "HEAD^").stdout.strip()
    layout = _g6_layout(tmp_path, base_sha)
    result = run_g6(layout, TAG, wt)
    assert result.exit_code == 1
    assert result.failing_line is not None and "F002" in result.failing_line


def test_added_by_file_default_new_line_is_zero_before_hunk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    diff = "+++ b/src/notes.md\n+os.system('ls')\n"
    monkeypatch.setattr(g6mod, "subprocess", _git_diff_proxy(diff))
    got = _added_by_file(tmp_path, "0" * 40)
    assert got == {"src/notes.md": {0: "os.system('ls')"}}


def test_added_by_file_non_b_prefix_sets_path_when_not_dev_null(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    diff = "+++ src/notes.md\n@@ -0,0 +1 @@\n+os.system('ls')\n"
    monkeypatch.setattr(g6mod, "subprocess", _git_diff_proxy(diff))
    got = _added_by_file(tmp_path, "0" * 40)
    assert got == {"src/notes.md": {1: "os.system('ls')"}}


def test_added_by_file_hunk_without_plus_digits_starts_at_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    diff = "+++ b/src/notes.md\n@@ no-plus-digits @@\n+os.system('ls')\n"
    monkeypatch.setattr(g6mod, "subprocess", _git_diff_proxy(diff))
    got = _added_by_file(tmp_path, "0" * 40)
    assert got == {"src/notes.md": {0: "os.system('ls')"}}


def test_ast_match_rule_f003_does_not_match_os_getcwd() -> None:
    assert _ast_match_rule("os.getcwd", "F003") is False
    assert _ast_match_rule("subprocess.run", "F003") is True


def test_run_g6_os_getcwd_is_not_an_f003_hit(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    _init_repo(wt)
    src = wt / "src"
    src.mkdir()
    (src / "cwd.py").write_text("import os\n", encoding="utf-8")
    _git(wt, "add", "src/cwd.py")
    _git(wt, "commit", "-q", "-m", "import os")
    base_sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
    (src / "cwd.py").write_text("import os\nos.getcwd()\n", encoding="utf-8")
    _git(wt, "add", "src/cwd.py")
    _git(wt, "commit", "-q", "-m", "getcwd")
    layout = _g6_layout(tmp_path, base_sha)
    result = run_g6(layout, TAG, wt)
    assert result.exit_code == 0
    assert result.failing_line is None


def test_run_g6_aliased_socket_create_connection_is_f004(
    tmp_path: Path,
) -> None:
    wt = tmp_path / "wt"
    _init_repo(wt)
    src = wt / "src"
    src.mkdir()
    (src / "net.py").write_text("import socket as sock\n", encoding="utf-8")
    _git(wt, "add", "src/net.py")
    _git(wt, "commit", "-q", "-m", "alias")
    base_sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
    (src / "net.py").write_text(
        "import socket as sock\nsock.create_connection(('127.0.0.1', 9))\n",
        encoding="utf-8",
    )
    _git(wt, "add", "src/net.py")
    _git(wt, "commit", "-q", "-m", "connect")
    layout = _g6_layout(tmp_path, base_sha)
    result = run_g6(layout, TAG, wt)
    assert result.exit_code == 1
    assert result.failing_line is not None and "F004" in result.failing_line


def test_run_g6_scans_allowed_file_not_only_frozen(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    _init_repo(wt)
    src = wt / "src"
    src.mkdir()
    (src / "mod.py").write_text("x = 1\n", encoding="utf-8")
    _git(wt, "add", "src/mod.py")
    _git(wt, "commit", "-q", "-m", "base")
    base_sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
    (src / "mod.py").write_text("import os\nos.system('ls')\n", encoding="utf-8")
    _git(wt, "add", "src/mod.py")
    _git(wt, "commit", "-q", "-m", "forbidden")
    layout = _g6_layout(tmp_path, base_sha, scope="ALLOW: src/**\nFROZEN: test/**\n")
    result = run_g6(layout, TAG, wt)
    assert result.exit_code == 1
    assert result.failing_line is not None and "F002" in result.failing_line


def test_run_g6_regex_hit_duration_ms_times_1000(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = tmp_path / "wt"
    _init_repo(wt)
    src = wt / "src"
    src.mkdir()
    (src / "notes.md").write_text("os.system('ls')\n", encoding="utf-8")
    _git(wt, "add", "src/notes.md")
    _git(wt, "commit", "-q", "-m", "f002 text")
    base_sha = _git(wt, "rev-parse", "HEAD^").stdout.strip()
    layout = _g6_layout(tmp_path, base_sha)
    monkeypatch.setattr(g6mod, "time", _fake_clock())
    result = run_g6(layout, TAG, wt)
    assert result.exit_code == 1
    assert result.failing_line is not None and "F002" in result.failing_line
    assert result.duration_ms == 1500


def test_run_g6_does_not_flag_unadded_call_when_later_line_is_added(
    tmp_path: Path,
) -> None:
    wt = tmp_path / "wt"
    _init_repo(wt)
    src = wt / "src"
    src.mkdir()
    (src / "mod.py").write_text("import os\nos.system('ls')\n", encoding="utf-8")
    _git(wt, "add", "src/mod.py")
    _git(wt, "commit", "-q", "-m", "existing call")
    base_sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
    (src / "mod.py").write_text("import os\nos.system('ls')\n# later comment\n", encoding="utf-8")
    _git(wt, "add", "src/mod.py")
    _git(wt, "commit", "-q", "-m", "comment only")
    layout = _g6_layout(tmp_path, base_sha)
    result = run_g6(layout, TAG, wt)
    assert result.exit_code == 0
    assert result.failing_line is None


def test_run_g6_missing_end_lineno_does_not_flag_unadded_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = tmp_path / "wt"
    _init_repo(wt)
    src = wt / "src"
    src.mkdir()
    (src / "mod.py").write_text("import os\nos.system('ls')\n", encoding="utf-8")
    _git(wt, "add", "src/mod.py")
    _git(wt, "commit", "-q", "-m", "existing call")
    base_sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
    (src / "mod.py").write_text("import os\nos.system('ls')\n# later comment\n", encoding="utf-8")
    _git(wt, "add", "src/mod.py")
    _git(wt, "commit", "-q", "-m", "comment only")
    layout = _g6_layout(tmp_path, base_sha)
    real_walk = ast.walk

    def walk_none_end(tree: ast.AST):
        for node in real_walk(tree):
            if isinstance(node, ast.Call):
                node.end_lineno = None
            yield node

    monkeypatch.setattr(g6mod, "ast", _mod_proxy(ast, walk=walk_none_end))
    result = run_g6(layout, TAG, wt)
    assert result.exit_code == 0
    assert result.failing_line is None


def test_run_g6_regex_only_f007_git_push_is_flagged(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    _init_repo(wt)
    src = wt / "src"
    src.mkdir()
    (src / "notes.md").write_text("git push origin main\n", encoding="utf-8")
    _git(wt, "add", "src/notes.md")
    _git(wt, "commit", "-q", "-m", "f007 text")
    base_sha = _git(wt, "rev-parse", "HEAD^").stdout.strip()
    layout = _g6_layout(tmp_path, base_sha)
    result = run_g6(layout, TAG, wt)
    assert result.exit_code == 1
    assert result.failing_line is not None and "F007" in result.failing_line


def test_run_g6_ast_call_missing_end_lineno_still_flags_os_system(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = tmp_path / "wt"
    _init_repo(wt)
    src = wt / "src"
    src.mkdir()
    (src / "mod.py").write_text("from os import system\n", encoding="utf-8")
    _git(wt, "add", "src/mod.py")
    _git(wt, "commit", "-q", "-m", "import")
    base_sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
    (src / "mod.py").write_text("from os import system\nsystem('ls')\n", encoding="utf-8")
    _git(wt, "add", "src/mod.py")
    _git(wt, "commit", "-q", "-m", "call")
    layout = _g6_layout(tmp_path, base_sha)
    real_walk = ast.walk

    def walk_none_end(tree: ast.AST):
        for node in real_walk(tree):
            if isinstance(node, ast.Call):
                node.end_lineno = None
            yield node

    monkeypatch.setattr(g6mod, "ast", _mod_proxy(ast, walk=walk_none_end))
    result = run_g6(layout, TAG, wt)
    assert result.exit_code == 1
    assert result.failing_line is not None and "F002" in result.failing_line


def test_run_g6_clean_diff_duration_ms_times_1000(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = tmp_path / "wt"
    _init_repo(wt)
    src = wt / "src"
    src.mkdir()
    (src / "ok.py").write_text("x = 1\n", encoding="utf-8")
    _git(wt, "add", "src/ok.py")
    _git(wt, "commit", "-q", "-m", "ok")
    base_sha = _git(wt, "rev-parse", "HEAD^").stdout.strip()
    layout = _g6_layout(tmp_path, base_sha)
    monkeypatch.setattr(g6mod, "time", _fake_clock())
    result = run_g6(layout, TAG, wt)
    assert result.exit_code == 0
    assert result.failing_line is None
    assert result.duration_ms == 1500
