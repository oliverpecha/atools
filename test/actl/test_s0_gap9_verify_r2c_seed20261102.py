# Authored-by: Grok (Cursor Auto), T1 R12, Reviewed-by: pending
"""Killing tests for R12 r2c part 1 (verify.py lines 772, 774, 785, 788, 789, 791, 793, 801)."""
from __future__ import annotations

import hashlib
import json
import subprocess
import types
from pathlib import Path

import pytest

TAG = "2026-11-02_gap9-r2c"
EMPTY_SHA = hashlib.sha256(b"").hexdigest()


def _mod_proxy(mod: object, **overrides: object) -> types.SimpleNamespace:
    payload = {k: v for k, v in vars(mod).items() if not k.startswith("__")}
    payload.update(overrides)
    return types.SimpleNamespace(**payload)


def _ok_step(sid: str, code: int = 0) -> object:
    from actl.schemas import StepResult

    return StepResult(id=sid, cmd="x", exit_code=code, output_sha256=EMPTY_SHA)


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
            "Gap9",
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


def _sprint(tmp_path: Path, *, closures: int = 2) -> tuple[object, Path]:
    from actl.layout import Layout

    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    oracle = layout.sprint_dir(TAG) / "oracle-001"
    oracle.mkdir(parents=True, exist_ok=True)
    (oracle / "coverage.md").write_text("R1 -> proofs/01_ok.sh\n", encoding="utf-8")
    contract = {
        "base_sha": "0" * 40,
        "scope": {"path": "scope.txt"},
        "oracle": {"manifest_sha256": "ab" * 32},
    }
    sprint = layout.sprint_dir(TAG)
    (sprint / "contract-001.json").write_text(json.dumps(contract), encoding="utf-8")
    (sprint / "scope.txt").write_text("ALLOW: src/**\nFROZEN: test/**\n", encoding="utf-8")
    layout.sprint_toml(TAG).write_text(
        'repo = "target-repo"\n'
        "min_attempts_before_block = 2\n"
        'solution_key_exposure = "full"\n',
        encoding="utf-8",
    )
    state = {
        "run_id": "run-gap9-r2c",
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
    wt = tmp_path / "impl-wt"
    sha = _init_git(wt)
    doc = json.loads((sprint / "contract-001.json").read_text(encoding="utf-8"))
    doc["base_sha"] = sha
    (sprint / "contract-001.json").write_text(json.dumps(doc), encoding="utf-8")
    return layout, wt


def _stub_base_pipeline(monkeypatch: pytest.MonkeyPatch, verify_mod: object) -> None:
    monkeypatch.setattr(
        verify_mod,
        "run_selftests",
        lambda: [_ok_step(f"selftest:G{i}") for i in range(1, 7)],
    )
    monkeypatch.setattr(verify_mod, "run_g1", lambda *a, **k: _ok_step("G1"))


# 1. verify.py:772 not -> ''
def test_verify_g2_fail_fast_stops_before_g3_when_not_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    _stub_base_pipeline(monkeypatch, verify_mod)

    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": ["done"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    monkeypatch.setattr(
        verify_mod, "run_g2_precheck", lambda *a, **k: (_ok_step("G2", 1), dict(closure))
    )
    called_runners = []
    monkeypatch.setattr(
        verify_mod, "run_g3", lambda *a, **k: (called_runners.append("G3"), _ok_step("G3"))[1]
    )
    monkeypatch.setattr(
        verify_mod, "run_o1", lambda *a, **k: (called_runners.append("O1"), [_ok_step("O1")])[1]
    )
    monkeypatch.setattr(
        verify_mod, "run_o2", lambda *a, **k: (called_runners.append("O2"), [_ok_step("O2")])[1]
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])

    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt, fail_fast=True)
    assert "G3" not in called_runners
    assert res["failing_step"] == "G2"
    assert res["exit_code"] == 1


# 2. verify.py:774 and -> or
def test_verify_worktree_none_skips_g3_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, _ = _sprint(tmp_path, closures=0)
    _stub_base_pipeline(monkeypatch, verify_mod)

    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": ["done"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    monkeypatch.setattr(
        verify_mod, "run_g2_precheck", lambda *a, **k: (_ok_step("G2", 0), dict(closure))
    )
    called_runners = []
    monkeypatch.setattr(
        verify_mod, "run_g3", lambda *a, **k: (called_runners.append("G3"), _ok_step("G3"))[1]
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])
    monkeypatch.setattr(verify_mod, "_resolve_worktree", lambda *a, **k: None)

    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=None, fail_fast=True)
    assert "G3" not in called_runners
    assert res["exit_code"] == 0


# 3. verify.py:785 3 -> 4
def test_verify_g3_exit_code_3_triggers_integrity_mismatch_halt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    _stub_base_pipeline(monkeypatch, verify_mod)

    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": ["done"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    monkeypatch.setattr(
        verify_mod, "run_g2_precheck", lambda *a, **k: (_ok_step("G2", 0), dict(closure))
    )
    monkeypatch.setattr(verify_mod, "run_g3", lambda *a, **k: _ok_step("G3", 3))
    called_runners = []
    monkeypatch.setattr(
        verify_mod, "run_g4", lambda *a, **k: (called_runners.append("G4"), _ok_step("G4"))[1]
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])

    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt, fail_fast=True)
    assert res["exit_code"] is None
    assert res["halt"] == {"reason": "integrity_mismatch"}
    st = verify_mod.read_state(layout, TAG)
    assert st["status"] == "hold"
    assert "G4" not in called_runners


# 4 & 6. verify.py:788 != -> == and and -> or
def test_verify_g3_green_does_not_stop_early_under_fail_fast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    _stub_base_pipeline(monkeypatch, verify_mod)

    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": ["done"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    monkeypatch.setattr(
        verify_mod, "run_g2_precheck", lambda *a, **k: (_ok_step("G2", 0), dict(closure))
    )
    monkeypatch.setattr(verify_mod, "run_g3", lambda *a, **k: _ok_step("G3", 0))
    called_runners = []
    monkeypatch.setattr(
        verify_mod, "run_g4", lambda *a, **k: (called_runners.append("G4"), _ok_step("G4", 0))[1]
    )
    monkeypatch.setattr(
        verify_mod, "run_g5", lambda *a, **k: (called_runners.append("G5"), _ok_step("G5", 0))[1]
    )
    monkeypatch.setattr(
        verify_mod, "run_g6", lambda *a, **k: (called_runners.append("G6"), _ok_step("G6", 0))[1]
    )
    monkeypatch.setattr(
        verify_mod, "run_o1", lambda *a, **k: (called_runners.append("O1"), [_ok_step("O1", 0)])[1]
    )
    monkeypatch.setattr(
        verify_mod, "run_o2", lambda *a, **k: (called_runners.append("O2"), [_ok_step("O2", 0)])[1]
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])

    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt, fail_fast=True)
    assert res["exit_code"] == 0
    assert "G4" in called_runners
    assert "G5" in called_runners
    assert "G6" in called_runners
    assert "O1" in called_runners


# 5. verify.py:788 0 -> 1
def test_verify_g3_exit_code_1_stops_early_under_fail_fast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    _stub_base_pipeline(monkeypatch, verify_mod)

    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": ["done"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    monkeypatch.setattr(
        verify_mod, "run_g2_precheck", lambda *a, **k: (_ok_step("G2", 0), dict(closure))
    )
    monkeypatch.setattr(verify_mod, "run_g3", lambda *a, **k: _ok_step("G3", 1))
    called_runners = []
    monkeypatch.setattr(
        verify_mod, "run_g4", lambda *a, **k: (called_runners.append("G4"), _ok_step("G4", 0))[1]
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])

    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt, fail_fast=True)
    assert res["exit_code"] == 1
    assert res["failing_step"] == "G3"
    assert "G4" not in called_runners


# 7. verify.py:789 True -> False
def test_verify_g3_failed_sets_stop_early_true_under_fail_fast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    _stub_base_pipeline(monkeypatch, verify_mod)

    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": ["done"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    monkeypatch.setattr(
        verify_mod, "run_g2_precheck", lambda *a, **k: (_ok_step("G2", 0), dict(closure))
    )
    monkeypatch.setattr(verify_mod, "run_g3", lambda *a, **k: _ok_step("G3", 2))
    called_runners = []
    monkeypatch.setattr(
        verify_mod, "run_g4", lambda *a, **k: (called_runners.append("G4"), _ok_step("G4", 0))[1]
    )
    monkeypatch.setattr(
        verify_mod, "run_o1", lambda *a, **k: (called_runners.append("O1"), [_ok_step("O1", 0)])[1]
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])

    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt, fail_fast=True)
    assert res["exit_code"] == 1
    assert res["failing_step"] == "G3"
    assert "G4" not in called_runners
    assert "O1" not in called_runners


# 8 & 9. verify.py:791 and -> or (site 1 and site 2)
def test_verify_stop_early_skips_o1_when_worktree_and_closure_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    _stub_base_pipeline(monkeypatch, verify_mod)

    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": ["done"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    # G2 succeeds, G3 fails with exit_code=1, fail_fast=True -> stop_early is True, halt is None
    monkeypatch.setattr(
        verify_mod, "run_g2_precheck", lambda *a, **k: (_ok_step("G2", 0), dict(closure))
    )
    monkeypatch.setattr(verify_mod, "run_g3", lambda *a, **k: _ok_step("G3", 1))
    called_runners = []
    monkeypatch.setattr(
        verify_mod, "run_o1", lambda *a, **k: (called_runners.append("O1"), [_ok_step("O1", 0)])[1]
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])

    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt, fail_fast=True)
    assert "O1" not in called_runners
    assert res["exit_code"] == 1
    assert res["failing_step"] == "G3"


# 10. verify.py:791 and -> or (site 3)
def test_verify_worktree_none_skips_o1_even_with_closure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, _ = _sprint(tmp_path, closures=0)
    _stub_base_pipeline(monkeypatch, verify_mod)

    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": ["done"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    monkeypatch.setattr(
        verify_mod, "run_g2_precheck", lambda *a, **k: (_ok_step("G2", 0), dict(closure))
    )
    called_runners = []
    monkeypatch.setattr(
        verify_mod, "run_o1", lambda *a, **k: (called_runners.append("O1"), [_ok_step("O1", 0)])[1]
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])
    monkeypatch.setattr(verify_mod, "_resolve_worktree", lambda *a, **k: None)

    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=None, fail_fast=False)
    assert "O1" not in called_runners
    assert res["exit_code"] == 0


# 11. verify.py:793 True -> False
def test_verify_unblocked_runs_o1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    _stub_base_pipeline(monkeypatch, verify_mod)

    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": ["done"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    monkeypatch.setattr(
        verify_mod, "run_g2_precheck", lambda *a, **k: (_ok_step("G2", 0), dict(closure))
    )
    monkeypatch.setattr(verify_mod, "run_g3", lambda *a, **k: _ok_step("G3", 0))
    monkeypatch.setattr(verify_mod, "run_g4", lambda *a, **k: _ok_step("G4", 0))
    monkeypatch.setattr(verify_mod, "run_g5", lambda *a, **k: _ok_step("G5", 0))
    monkeypatch.setattr(verify_mod, "run_g6", lambda *a, **k: _ok_step("G6", 0))
    called_runners = []
    monkeypatch.setattr(
        verify_mod, "run_o1", lambda *a, **k: (called_runners.append("O1"), [_ok_step("O1:01.sh", 0)])[1]
    )
    monkeypatch.setattr(
        verify_mod, "run_o2", lambda *a, **k: (called_runners.append("O2"), [_ok_step("O2", 0)])[1]
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])

    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt, fail_fast=True)
    assert "O1" in called_runners
    assert res["exit_code"] == 0
    step_ids = [s["id"] for s in res["steps"]]
    assert "O1:01.sh" in step_ids


# 12 & 14. verify.py:801 != -> == and and -> or
def test_verify_o1_green_step_does_not_break_or_stop_early(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    _stub_base_pipeline(monkeypatch, verify_mod)

    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": ["done"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    monkeypatch.setattr(
        verify_mod, "run_g2_precheck", lambda *a, **k: (_ok_step("G2", 0), dict(closure))
    )
    monkeypatch.setattr(verify_mod, "run_g3", lambda *a, **k: _ok_step("G3", 0))
    monkeypatch.setattr(verify_mod, "run_g4", lambda *a, **k: _ok_step("G4", 0))
    monkeypatch.setattr(verify_mod, "run_g5", lambda *a, **k: _ok_step("G5", 0))
    monkeypatch.setattr(verify_mod, "run_g6", lambda *a, **k: _ok_step("G6", 0))
    monkeypatch.setattr(
        verify_mod,
        "run_o1",
        lambda *a, **k: [_ok_step("O1:01.sh", 0), _ok_step("O1:02.sh", 0)],
    )
    called_runners = []
    monkeypatch.setattr(
        verify_mod, "run_o2", lambda *a, **k: (called_runners.append("O2"), [_ok_step("O2", 0)])[1]
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])

    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt, fail_fast=True)
    assert res["exit_code"] == 0
    step_ids = [s["id"] for s in res["steps"]]
    assert "O1:01.sh" in step_ids
    assert "O1:02.sh" in step_ids
    assert "O2" in called_runners


# 13. verify.py:801 0 -> 1
def test_verify_o1_exit_code_1_stops_early_skipping_o2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    _stub_base_pipeline(monkeypatch, verify_mod)

    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": ["done"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    monkeypatch.setattr(
        verify_mod, "run_g2_precheck", lambda *a, **k: (_ok_step("G2", 0), dict(closure))
    )
    monkeypatch.setattr(verify_mod, "run_g3", lambda *a, **k: _ok_step("G3", 0))
    monkeypatch.setattr(verify_mod, "run_g4", lambda *a, **k: _ok_step("G4", 0))
    monkeypatch.setattr(verify_mod, "run_g5", lambda *a, **k: _ok_step("G5", 0))
    monkeypatch.setattr(verify_mod, "run_g6", lambda *a, **k: _ok_step("G6", 0))
    monkeypatch.setattr(
        verify_mod,
        "run_o1",
        lambda *a, **k: [_ok_step("O1:01.sh", 1), _ok_step("O1:02.sh", 0)],
    )
    called_runners = []
    monkeypatch.setattr(
        verify_mod, "run_o2", lambda *a, **k: (called_runners.append("O2"), [_ok_step("O2", 0)])[1]
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])

    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt, fail_fast=True)
    assert res["exit_code"] == 1
    assert res["failing_step"] == "O1:01.sh"
    step_ids = [s["id"] for s in res["steps"]]
    assert "O1:01.sh" in step_ids
    assert "O1:02.sh" not in step_ids
    assert "O2" not in called_runners


# --- Part 2 Tests ---

# 12. verify.py:805 and -> or (site 2)
def test_verify_o2_skips_when_worktree_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    _stub_base_pipeline(monkeypatch, verify_mod)

    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": ["done"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    monkeypatch.setattr(
        verify_mod, "run_g2_precheck", lambda *a, **k: (_ok_step("G2", 0), dict(closure))
    )
    called = []
    monkeypatch.setattr(
        verify_mod, "run_o2", lambda *a, **k: (called.append("O2"), [_ok_step("O2", 0)])[1]
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=None, fail_fast=False)
    assert "O2" not in called


# 13. verify.py:805 and -> or (site 3)
def test_verify_o2_skips_when_closure_path_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    _stub_base_pipeline(monkeypatch, verify_mod)

    monkeypatch.setattr(
        verify_mod, "run_g2_precheck", lambda *a, **k: (_ok_step("G2", 0), {})
    )
    called = []
    monkeypatch.setattr(
        verify_mod, "run_o2", lambda *a, **k: (called.append("O2"), [_ok_step("O2", 0)])[1]
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])

    res = verify_mod.verify_impl(layout, TAG, closure_path=None, worktree=wt, fail_fast=False)
    assert "O2" not in called


# 14. verify.py:805 not -> '' (site 1, 2, 3)
def test_verify_o2_runs_when_not_stop_early_with_worktree_and_closure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    _stub_base_pipeline(monkeypatch, verify_mod)

    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": ["done"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    monkeypatch.setattr(
        verify_mod, "run_g2_precheck", lambda *a, **k: (_ok_step("G2", 0), dict(closure))
    )
    monkeypatch.setattr(verify_mod, "run_g3", lambda *a, **k: _ok_step("G3", 0))
    monkeypatch.setattr(verify_mod, "run_g4", lambda *a, **k: _ok_step("G4", 0))
    monkeypatch.setattr(verify_mod, "run_g5", lambda *a, **k: _ok_step("G5", 0))
    monkeypatch.setattr(verify_mod, "run_g6", lambda *a, **k: _ok_step("G6", 0))
    monkeypatch.setattr(verify_mod, "run_o1", lambda *a, **k: [_ok_step("O1:01.sh", 0)])
    called = []
    monkeypatch.setattr(
        verify_mod, "run_o2", lambda *a, **k: (called.append("O2"), [_ok_step("O2", 0)])[1]
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt, fail_fast=True)
    assert "O2" in called
    step_ids = [s["id"] for s in res["steps"]]
    assert "O2" in step_ids


# 15. verify.py:822 == -> !=
def test_verify_g2_post_replaces_g2_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    _stub_base_pipeline(monkeypatch, verify_mod)

    closure = {
        "reason": "blocked",
        "blocking_step": "G3",
        "notes": ["blocked"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    monkeypatch.setattr(
        verify_mod, "run_g2_precheck", lambda *a, **k: (_ok_step("G2", 0), dict(closure))
    )
    monkeypatch.setattr(
        verify_mod,
        "run_g2_blocked_postcheck",
        lambda *a, **k: _ok_step("G2", 1),
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt, fail_fast=True)
    assert res["exit_code"] == 1
    g2_steps = [s for s in res["steps"] if s["id"] == "G2"]
    assert len(g2_steps) == 1
    assert g2_steps[0]["exit_code"] == 1


# 16. verify.py:832 or -> and
def test_verify_attempts_increments_existing_implementer_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    _stub_base_pipeline(monkeypatch, verify_mod)

    st = json.loads(layout.state_file(TAG).read_text(encoding="utf-8"))
    st["attempts"]["implementer"] = 1
    layout.state_file(TAG).write_text(json.dumps(st) + "\n", encoding="utf-8")

    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": ["done"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    monkeypatch.setattr(
        verify_mod, "run_g2_precheck", lambda *a, **k: (_ok_step("G2", 0), dict(closure))
    )
    monkeypatch.setattr(verify_mod, "run_g3", lambda *a, **k: _ok_step("G3", 0))
    monkeypatch.setattr(verify_mod, "run_g4", lambda *a, **k: _ok_step("G4", 0))
    monkeypatch.setattr(verify_mod, "run_g5", lambda *a, **k: _ok_step("G5", 0))
    monkeypatch.setattr(verify_mod, "run_g6", lambda *a, **k: _ok_step("G6", 0))
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt, fail_fast=False)
    new_st = json.loads(layout.state_file(TAG).read_text(encoding="utf-8"))
    assert new_st["attempts"]["implementer"] == 2


# 17. verify.py:843 1 -> 2 and or -> and
def test_verify_tripwire_defaults_to_seq_guess_1_when_worktree_name_unparseable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    _stub_base_pipeline(monkeypatch, verify_mod)

    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": ["done"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    monkeypatch.setattr(
        verify_mod, "run_g2_precheck", lambda *a, **k: (_ok_step("G2", 0), dict(closure))
    )
    monkeypatch.setattr(verify_mod, "run_g3", lambda *a, **k: _ok_step("G3", 0))
    monkeypatch.setattr(verify_mod, "run_g4", lambda *a, **k: _ok_step("G4", 0))
    monkeypatch.setattr(verify_mod, "run_g5", lambda *a, **k: _ok_step("G5", 0))
    monkeypatch.setattr(verify_mod, "run_g6", lambda *a, **k: _ok_step("G6", 0))

    scanned_seq = []
    monkeypatch.setattr(
        session_mod,
        "scan_tripwires",
        lambda lay, tg, seq: (scanned_seq.append(seq), [])[1],
    )

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt, fail_fast=False)
    assert scanned_seq == [1]


# 18. verify.py:843 not -> ''
def test_verify_tripwire_seq_guess_from_implementer_worktree_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, _ = _sprint(tmp_path, closures=0)
    _stub_base_pipeline(monkeypatch, verify_mod)

    # create a worktree named implementer-005
    wt = tmp_path / "implementer-005"
    _init_git(wt)

    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": ["done"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    monkeypatch.setattr(
        verify_mod, "run_g2_precheck", lambda *a, **k: (_ok_step("G2", 0), dict(closure))
    )
    monkeypatch.setattr(verify_mod, "run_g3", lambda *a, **k: _ok_step("G3", 0))
    monkeypatch.setattr(verify_mod, "run_g4", lambda *a, **k: _ok_step("G4", 0))
    monkeypatch.setattr(verify_mod, "run_g5", lambda *a, **k: _ok_step("G5", 0))
    monkeypatch.setattr(verify_mod, "run_g6", lambda *a, **k: _ok_step("G6", 0))

    scanned_seq = []
    monkeypatch.setattr(
        session_mod,
        "scan_tripwires",
        lambda lay, tg, seq: (scanned_seq.append(seq), [])[1],
    )

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt, fail_fast=False)
    assert scanned_seq == [5]

