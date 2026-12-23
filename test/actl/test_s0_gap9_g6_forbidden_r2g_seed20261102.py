# Authored-by: Grok (Cursor Auto), T1 R12, Reviewed-by: pending
"""Killing tests for g6_forbidden census mutants (seed 20261102, agent r2g)."""
from __future__ import annotations

import json
import subprocess
import types
from pathlib import Path

import pytest

from actl.guards import g6_forbidden as g6mod
from actl.hashing import canonical_json
from actl.layout import Layout

TAG = "2026-11-02_s0gap9r2g"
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
        "run_id": "run-gap9r2g-g6",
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


def test_ast_match_rule_f002_matches_os_system_target() -> None:
    # Kills guards/g6_forbidden.py:162 True -> False (F002 target match)
    assert g6mod._ast_match_rule("os.system", "F002") is True
    assert g6mod._ast_match_rule("os.popen", "F002") is True


def test_run_g6_ast_call_rules_filter_kind_properly(tmp_path: Path) -> None:
    # Kills guards/g6_forbidden.py:188 == -> != (ast_rules kind check)
    wt = tmp_path / "wt"
    _init_repo(wt)
    src = wt / "src"
    src.mkdir()
    (src / "net.py").write_text("import requests\n", encoding="utf-8")
    _git(wt, "add", "src/net.py")
    _git(wt, "commit", "-q", "-m", "import requests")
    base_sha = _git(wt, "rev-parse", "HEAD").stdout.strip()
    (src / "net.py").write_text("import requests\nrequests.get('https://example.com')\n", encoding="utf-8")
    _git(wt, "add", "src/net.py")
    _git(wt, "commit", "-q", "-m", "call get")
    layout = _g6_layout(tmp_path, base_sha)
    result = g6mod.run_g6(layout, TAG, wt)
    assert result.exit_code == 1
    assert result.failing_line is not None and "F004" in result.failing_line
