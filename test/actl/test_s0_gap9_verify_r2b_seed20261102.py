# Authored-by: Grok (Cursor Auto), T1 R12, Reviewed-by: pending
"""Hermetic killing tests for verify.py gap9 sites (r2b)."""
from __future__ import annotations

import inspect
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
import pytest

TAG = "2026-11-02_gap9-r2b"


def _full_mod_proxy(mod: object, **overrides: object) -> SimpleNamespace:
    """Module-local proxy from the full module dict (C1)."""
    ns = SimpleNamespace(**dict(vars(mod)))
    for key, val in overrides.items():
        setattr(ns, key, val)
    return ns


def _ok_step(sid: str, code: int = 0, failing_line: str | None = None) -> object:
    from actl.schemas import StepResult

    return StepResult(id=sid, cmd="x", exit_code=code, output_sha256="0" * 64, failing_line=failing_line)


def _git_env() -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_AUTHOR_NAME": "r2b",
        "GIT_AUTHOR_EMAIL": "r2b@example.test",
        "GIT_COMMITTER_NAME": "r2b",
        "GIT_COMMITTER_EMAIL": "r2b@example.test",
        "GIT_AUTHOR_DATE": "2026-11-02T00:00:00+0000",
        "GIT_COMMITTER_DATE": "2026-11-02T00:00:00+0000",
        "LC_ALL": "C",
    }


def _init_git(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "init", "-q", str(path)],
        env=_git_env(),
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            "config",
            "user.name",
            "r2b",
        ],
        env=_git_env(),
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            "config",
            "user.email",
            "r2b@example.test",
        ],
        env=_git_env(),
        check=True,
        capture_output=True,
    )
    (path / "README").write_text("base\n", encoding="utf-8")
    subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "core.hooksPath=/dev/null",
            "add",
            "README",
        ],
        env=_git_env(),
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-q",
            "-m",
            "init",
        ],
        env=_git_env(),
        check=True,
        capture_output=True,
    )
    sha = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        env=_git_env(),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return sha


def _setup_sprint(tmp_path: Path, *, closures: int = 0) -> tuple[object, Path]:
    from actl.layout import Layout

    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    oracle = layout.sprint_dir(TAG) / "oracle-001"
    oracle.mkdir(parents=True, exist_ok=True)
    (oracle / "coverage.md").write_text("R1 -> proofs/01_ok.sh\n", encoding="utf-8")
    sprint = layout.sprint_dir(TAG)
    layout.sprint_toml(TAG).write_text(
        'repo = "target-repo"\n'
        "min_attempts_before_block = 2\n"
        'solution_key_exposure = "full"\n',
        encoding="utf-8",
    )
    wt = tmp_path / "impl-wt"
    sha = _init_git(wt)

    contract = {
        "base_sha": sha,
        "scope": {"path": "scope.txt"},
        "oracle": {"manifest_sha256": "ab" * 32},
    }
    (sprint / "contract-001.json").write_text(json.dumps(contract), encoding="utf-8")
    (sprint / "scope.txt").write_text("ALLOW: src/**\nFROZEN: test/**\n", encoding="utf-8")

    state = {
        "run_id": "run-gap9-r2b",
        "sprint_tag": TAG,
        "repo": "target-repo",
        "seq": 1,
        "epoch": 1,
        "status": "running",
        "active_stage": "implementer",
        "active_spec": None,
        "active_solution_key": None,
        "active_oracle_draft": None,
        "active_oracle": "oracle-001",
        "active_contract": "contract-001.json",
        "attempts": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "closures_submitted": closures,
        "hard_caps_tripped": 0,
        "grants": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "tmux_sessions": [],
    }
    layout.state_file(TAG).write_text(json.dumps(state) + "\n", encoding="utf-8")
    return layout, wt


def _stub_pipeline(monkeypatch: pytest.MonkeyPatch, verify_mod: object) -> None:
    import actl.session as session_mod

    monkeypatch.setattr(
        verify_mod,
        "run_selftests",
        lambda: [_ok_step(f"selftest:G{i}") for i in range(1, 7)],
    )
    monkeypatch.setattr(verify_mod, "run_g1", lambda *a, **k: _ok_step("G1"))
    monkeypatch.setattr(verify_mod, "run_g3", lambda *a, **k: _ok_step("G3"))
    monkeypatch.setattr(verify_mod, "run_g4", lambda *a, **k: _ok_step("G4"))
    monkeypatch.setattr(verify_mod, "run_g5", lambda *a, **k: _ok_step("G5"))
    monkeypatch.setattr(verify_mod, "run_g6", lambda *a, **k: _ok_step("G6"))
    monkeypatch.setattr(verify_mod, "run_o1", lambda *a, **k: [_ok_step("O1:01.sh")])
    monkeypatch.setattr(verify_mod, "run_o2", lambda *a, **k: [_ok_step("O2")])
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])


def test_selftest_g6_requires_both_kind_and_id_f001(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills line 561 and->or (site 1)."""
    import actl.verify as v

    # Missing regex kind for F001 (it is "ast") and regex for F999
    cfg = {
        "rules": [
            {"kind": "regex", "id": "F999", "pattern": "forbidden_pattern"},
            {"kind": "ast", "id": "F001", "pattern": "other"},
        ]
    }
    import tomllib
    monkeypatch.setattr(
        v,
        "tomllib",
        _full_mod_proxy(tomllib, loads=lambda text: cfg),
    )
    monkeypatch.setattr(
        v,
        "_discover_repo_root",
        lambda: tmp_path,
    )
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "forbidden.toml").write_text('title = "test"\n', encoding="utf-8")
    (cfg_dir / "secrets.toml").write_text('title = "test"\n', encoding="utf-8")

    results = v.run_selftests()
    g6 = [r for r in results if r.id == "selftest:G6"][0]
    assert g6.exit_code == 3
    assert g6.failing_line == "F001 regex rule missing"


def test_selftest_g6_detects_false_positive_eval_pattern(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills line 566 or->and (site 1)."""
    import actl.verify as v

    cfg = {
        "rules": [
            {"kind": "regex", "id": "F001", "pattern": "eval|retrieval"},
        ]
    }
    import tomllib
    monkeypatch.setattr(
        v,
        "tomllib",
        _full_mod_proxy(tomllib, loads=lambda text: cfg),
    )
    monkeypatch.setattr(
        v,
        "_discover_repo_root",
        lambda: tmp_path,
    )
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "forbidden.toml").write_text('title = "test"\n', encoding="utf-8")
    (cfg_dir / "secrets.toml").write_text('title = "test"\n', encoding="utf-8")

    results = v.run_selftests()
    g6 = [r for r in results if r.id == "selftest:G6"][0]
    assert g6.exit_code == 3
    assert g6.failing_line == "selftest G6 pattern logic failed"


def test_resolve_worktree_missing_ws_root(tmp_path: Path) -> None:
    """Kills line 591 not-> (site 1)."""
    from actl.layout import Layout
    import actl.verify as v

    layout = Layout(tmp_path / "graph")
    res = v._resolve_worktree(layout, TAG, None)
    assert res is None


def test_resolve_worktree_ignores_unusable_gitless_dir(tmp_path: Path) -> None:
    """Kills line 603 and->or (site 1)."""
    from actl.layout import Layout
    import actl.verify as v

    layout = Layout(tmp_path / "graph")
    ws_root = layout.root / "sprints" / layout.repo / TAG / "workspaces"
    ws_root.mkdir(parents=True)

    # seq 5 has .git (usable), seq 10 is missing .git (unusable)
    w5 = ws_root / "implementer-005"
    w5.mkdir()
    (w5 / ".git").mkdir()

    w10 = ws_root / "implementer-010"
    w10.mkdir()

    res = v._resolve_worktree(layout, TAG, None)
    assert res == w5


def test_resolve_worktree_requires_child_to_be_usable(tmp_path: Path) -> None:
    """Kills line 603 not-> (site 1)."""
    from actl.layout import Layout
    import actl.verify as v

    layout = Layout(tmp_path / "graph")
    ws_root = layout.root / "sprints" / layout.repo / TAG / "workspaces"
    ws_root.mkdir(parents=True)

    # Only one child with seq 5, but it has no .git (unusable).
    # Original: _usable(child) is not None is False -> best remains None.
    # Mutant: _usable(child) is None is True -> best becomes child!
    w5 = ws_root / "implementer-0000000005"
    w5.mkdir()

    res = v._resolve_worktree(layout, TAG, None)
    assert res is None


def test_verify_impl_fail_fast_default_true(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills line 695 True->False (site 1)."""
    import actl.verify as v

    sig = inspect.signature(v.verify_impl)
    assert sig.parameters["fail_fast"].default is True

    layout, wt = _setup_sprint(tmp_path)
    _stub_pipeline(monkeypatch, v)
    monkeypatch.setattr(
        v,
        "run_g2_precheck",
        lambda *a, **k: (_ok_step("G2", 1, "failed"), {"reason": "done"}),
    )
    g3_called = []
    monkeypatch.setattr(v, "run_g3", lambda *a, **k: g3_called.append(True) or _ok_step("G3"))

    res = v.verify_impl(layout, TAG, worktree=wt)
    assert len(g3_called) == 0
    assert res["exit_code"] != 0


def test_verify_impl_blocked_forces_effective_ff_false(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills line 746 False->True (site 1)."""
    import actl.verify as v

    layout, wt = _setup_sprint(tmp_path)
    _stub_pipeline(monkeypatch, v)
    # G2 returns exit_code=0, but G3 fails (exit_code=1)
    monkeypatch.setattr(
        v,
        "run_g2_precheck",
        lambda *a, **k: (_ok_step("G2", 0), {"reason": "blocked"}),
    )
    monkeypatch.setattr(v, "run_g3", lambda *a, **k: _ok_step("G3", 1, "g3 fail"))
    g4_called = []
    monkeypatch.setattr(v, "run_g4", lambda *a, **k: g4_called.append(True) or _ok_step("G4"))

    v.verify_impl(layout, TAG, worktree=wt, fail_fast=True)
    assert len(g4_called) == 1


def test_verify_impl_stamps_only_when_closure_path_present(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills line 749 and->or (site 1)."""
    from actl.seq import read_state
    import actl.verify as v

    layout, wt = _setup_sprint(tmp_path, closures=0)
    _stub_pipeline(monkeypatch, v)
    # closure_path is None, but closure_obj is returned by run_g2_precheck
    monkeypatch.setattr(
        v,
        "run_g2_precheck",
        lambda *a, **k: (_ok_step("G2", 0), {"reason": "done"}),
    )

    reserve_kinds: list[str] = []
    orig_reserve = v.reserve

    def mock_reserve(lay: object, t: str, kind: str) -> int:
        reserve_kinds.append(kind)
        return orig_reserve(lay, t, kind)

    monkeypatch.setattr(v, "reserve", mock_reserve)

    # When closure_path is None, "closure" must NOT be reserved or stamped
    v.verify_impl(layout, TAG, closure_path=None, fail_fast=False)
    assert "closure" not in reserve_kinds
    st = read_state(layout, TAG)
    assert st.get("closures_submitted", 0) == 0


def test_verify_impl_hard_cap_tripped_increments_only_when_g2_fails(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills line 761 !=->== (site 1), line 761 0->1 (site 1), line 761 and->or (site 2)."""
    from actl.seq import read_state
    import actl.verify as v

    layout, wt = _setup_sprint(tmp_path)
    _stub_pipeline(monkeypatch, v)
    monkeypatch.setattr(
        v,
        "run_g2_precheck",
        lambda *a, **k: (_ok_step("G2", 0), {"reason": "done"}),
    )

    s_info = {"hard_cap": True}
    v.verify_impl(layout, TAG, session_info=s_info, fail_fast=False)
    st = read_state(layout, TAG)
    assert st.get("hard_caps_tripped", 0) == 0


def test_verify_impl_hard_cap_tripped_requires_hard_cap_in_session(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills line 761 and->or (site 1)."""
    from actl.seq import read_state
    import actl.verify as v

    layout, wt = _setup_sprint(tmp_path)
    _stub_pipeline(monkeypatch, v)
    monkeypatch.setattr(
        v,
        "run_g2_precheck",
        lambda *a, **k: (_ok_step("G2", 1, "err"), {"reason": "done"}),
    )

    s_info = {"other": 123}
    v.verify_impl(layout, TAG, session_info=s_info, fail_fast=False)
    st = read_state(layout, TAG)
    assert st.get("hard_caps_tripped", 0) == 0


def test_verify_impl_hard_cap_tripped_increments_by_one(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills line 766 0->1 (site 1) and line 766 1->2 (site 1)."""
    from actl.seq import read_state
    import actl.verify as v

    layout, wt = _setup_sprint(tmp_path)
    _stub_pipeline(monkeypatch, v)
    monkeypatch.setattr(
        v,
        "run_g2_precheck",
        lambda *a, **k: (_ok_step("G2", 1, "cap"), {"reason": "done"}),
    )

    s_info = {"hard_cap": True}
    v.verify_impl(layout, TAG, session_info=s_info, fail_fast=False)
    st = read_state(layout, TAG)
    assert st.get("hard_caps_tripped") == 1


def test_verify_impl_stops_early_when_g2_fails_with_fail_fast(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills line 772 !=->== (site 1), line 772 0->1 (site 1), line 772 and->or (site 1)."""
    import actl.verify as v

    layout, wt = _setup_sprint(tmp_path)
    _stub_pipeline(monkeypatch, v)
    # G2 passes (exit_code == 0), fail_fast=True, not blocked
    monkeypatch.setattr(
        v,
        "run_g2_precheck",
        lambda *a, **k: (_ok_step("G2", 0), {"reason": "done"}),
    )
    g3_called = []
    monkeypatch.setattr(v, "run_g3", lambda *a, **k: g3_called.append(True) or _ok_step("G3"))

    v.verify_impl(layout, TAG, worktree=wt, fail_fast=True)
    assert len(g3_called) == 1


def test_verify_impl_does_not_stop_early_when_fail_fast_false(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills line 772 and->or (site 2)."""
    import actl.verify as v

    layout, wt = _setup_sprint(tmp_path)
    _stub_pipeline(monkeypatch, v)
    # G2 passes (exit_code == 0), not blocked, but fail_fast=False
    monkeypatch.setattr(
        v,
        "run_g2_precheck",
        lambda *a, **k: (_ok_step("G2", 0), {"reason": "done"}),
    )
    g3_called = []
    monkeypatch.setattr(v, "run_g3", lambda *a, **k: g3_called.append(True) or _ok_step("G3"))

    v.verify_impl(layout, TAG, worktree=wt, fail_fast=False)
    assert len(g3_called) == 1



def test_verify_impl_closures_submitted_default_zero(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills line 757 0->1 (site 1)."""
    from actl.seq import read_state
    import actl.verify as v

    layout, wt = _setup_sprint(tmp_path)
    # Remove closures_submitted from state completely
    st = read_state(layout, TAG)
    del st["closures_submitted"]
    layout.state_file(TAG).write_text(json.dumps(st) + chr(10), encoding="utf-8")

    _stub_pipeline(monkeypatch, v)
    c_path = tmp_path / "closure.json"
    c_path.write_text(json.dumps({"reason": "done"}), encoding="utf-8")
    monkeypatch.setattr(
        v,
        "run_g2_precheck",
        lambda *a, **k: (_ok_step("G2", 0), {"reason": "done"}),
    )

    v.verify_impl(layout, TAG, closure_path=c_path, worktree=wt, fail_fast=False)
    st = read_state(layout, TAG)
    assert st.get("closures_submitted") == 1


