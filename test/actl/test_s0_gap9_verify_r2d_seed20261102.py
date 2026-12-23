# Authored-by: Grok (Cursor Auto), T1 R12, Reviewed-by: pending
"""Tests targeting verify.py mutations in lines 858-907 (seed20261102)."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import types
from pathlib import Path

import pytest

TAG = "2026-11-02_gap9-r2d"
EMPTY_SHA = hashlib.sha256(b"").hexdigest()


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


def _ok_step(sid: str, code: int = 0, failing_line: str | None = None) -> object:
    from actl.schemas import StepResult

    return StepResult(
        id=sid,
        cmd="x",
        exit_code=code,
        output_sha256=EMPTY_SHA,
        failing_line=failing_line,
    )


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


def _sprint(
    tmp_path: Path,
    *,
    closures: int = 2,
    min_attempts: int | None = 2,
    base_sha: str = "0" * 40,
) -> tuple[object, Path]:
    from actl.layout import Layout

    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    oracle = layout.sprint_dir(TAG) / "oracle-001"
    oracle.mkdir(parents=True, exist_ok=True)
    (oracle / "coverage.md").write_text("R1 -> proofs/01_ok.sh\n", encoding="utf-8")
    contract = {
        "base_sha": base_sha,
        "scope": {"path": "scope.txt"},
        "oracle": {"manifest_sha256": "ab" * 32},
    }
    sprint = layout.sprint_dir(TAG)
    (sprint / "contract-001.json").write_text(json.dumps(contract), encoding="utf-8")
    (sprint / "scope.txt").write_text("ALLOW: src/**\nFROZEN: test/**\n", encoding="utf-8")
    toml_content = 'repo = "target-repo"\nsolution_key_exposure = "full"\n'
    if min_attempts is not None:
        toml_content += f"min_attempts_before_block = {min_attempts}\n"
    layout.sprint_toml(TAG).write_text(toml_content, encoding="utf-8")
    state = {
        "run_id": "run-gap9-r2d",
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


def _stub_pipeline(monkeypatch: pytest.MonkeyPatch, verify_mod: object, *, g2_closure: dict) -> None:
    monkeypatch.setattr(
        verify_mod,
        "run_selftests",
        lambda: [_ok_step(f"selftest:G{i}") for i in range(1, 7)],
    )
    monkeypatch.setattr(verify_mod, "run_g1", lambda *a, **k: _ok_step("G1"))

    def _g2(*a, **k):
        return _ok_step("G2"), dict(g2_closure)

    monkeypatch.setattr(verify_mod, "run_g2_precheck", _g2)
    monkeypatch.setattr(verify_mod, "run_g3", lambda *a, **k: _ok_step("G3"))
    monkeypatch.setattr(verify_mod, "run_g4", lambda *a, **k: _ok_step("G4"))
    monkeypatch.setattr(verify_mod, "run_g5", lambda *a, **k: _ok_step("G5"))
    monkeypatch.setattr(verify_mod, "run_g6", lambda *a, **k: _ok_step("G6"))
    monkeypatch.setattr(verify_mod, "run_o1", lambda *a, **k: [_ok_step("O1:01.sh")])
    monkeypatch.setattr(verify_mod, "run_o2", lambda *a, **k: [_ok_step("O2")])


def test_halt_integrity_mismatch_identifies_failing_step_and_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill 858 (!= -> ==), 858 (0 -> 1), 860 (or -> and): halt step loop."""
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": [],
        "backlog": [],
        "solution_key_divergence": None,
    }
    _stub_pipeline(monkeypatch, verify_mod, g2_closure=closure)
    # G1 succeeds (exit_code 0), G3 fails with integrity_mismatch (exit_code 3)
    monkeypatch.setattr(
        verify_mod,
        "run_g3",
        lambda *a, **k: _ok_step("G3", 3, failing_line="error: integrity compromised"),
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt)
    assert res["exit_code"] is None
    assert res["failing_step"] == "G3"
    assert res["failing_line"] == "error: integrity compromised"


def test_halt_with_empty_failing_line_kills_860_or_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill 860 (or -> and) when s.failing_line is whitespace."""
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": [],
        "backlog": [],
        "solution_key_divergence": None,
    }
    _stub_pipeline(monkeypatch, verify_mod, g2_closure=closure)
    monkeypatch.setattr(
        verify_mod,
        "run_g3",
        lambda *a, **k: _ok_step("G3", 3, failing_line="   "),
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt)
    assert res["exit_code"] is None
    assert res["failing_step"] == "G3"
    assert res["failing_line"] == ""


def test_blocked_confirmation_kills_877(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill 877 (True -> False)."""
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=1, min_attempts=2)
    closure = {
        "reason": "blocked",
        "blocking_step": "O1:01.sh",
        "notes": ["blocked by missing spec"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    _stub_pipeline(monkeypatch, verify_mod, g2_closure=closure)
    monkeypatch.setattr(
        verify_mod,
        "run_o1",
        lambda *a, **k: [
            _ok_step("O1:00.sh", 1, failing_line="earlier failure"),
            _ok_step("O1:01.sh", 1, failing_line="failed assertion in 01.sh"),
        ],
    )
    monkeypatch.setattr(
        verify_mod,
        "run_g2_blocked_postcheck",
        lambda *a, **k: _ok_step("G2", 0),
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt)
    assert res["exit_code"] == 1
    assert res["stage"] == "blocked_check"
    assert res["failing_step"] == "O1:01.sh"
    assert res["failing_line"] == "failed assertion in 01.sh"


def test_blocked_with_whitespace_failing_line_kills_881_or_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill 881 (or -> and) when matched[0].failing_line is whitespace."""
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=1, min_attempts=2)
    closure = {
        "reason": "blocked",
        "blocking_step": "O1:01.sh",
        "notes": ["blocked"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    _stub_pipeline(monkeypatch, verify_mod, g2_closure=closure)
    monkeypatch.setattr(
        verify_mod,
        "run_o1",
        lambda *a, **k: [
            _ok_step("O1:00.sh", 1, failing_line="earlier failure"),
            _ok_step("O1:01.sh", 1, failing_line="   \t   "),
        ],
    )
    monkeypatch.setattr(
        verify_mod,
        "run_g2_blocked_postcheck",
        lambda *a, **k: _ok_step("G2", 0),
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt)
    assert res["exit_code"] == 1
    assert res["stage"] == "blocked_check"
    assert res["failing_step"] == "O1:01.sh"
    assert res["failing_line"] == ""


def test_blocked_when_g1_fails_kills_866_comparison_flip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill 866 (== -> !=) when earlier non-G2 step failed."""
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=1, min_attempts=2)
    closure = {
        "reason": "blocked",
        "blocking_step": "O1:01.sh",
        "notes": ["blocked"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    _stub_pipeline(monkeypatch, verify_mod, g2_closure=closure)
    # G1 fails with exit_code 1
    monkeypatch.setattr(verify_mod, "run_g1", lambda *a, **k: _ok_step("G1", 1, failing_line="g1 fail"))
    monkeypatch.setattr(
        verify_mod,
        "run_o1",
        lambda *a, **k: [_ok_step("O1:01.sh", 1, failing_line="o1 fail")],
    )
    monkeypatch.setattr(
        verify_mod,
        "run_g2_blocked_postcheck",
        lambda *a, **k: _ok_step("G2", 0),
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt)
    assert res["exit_code"] == 1
    assert res["stage"] == "blocked_check"
    assert res["failing_step"] == "O1:01.sh"


def test_blocked_when_g2_fails_kills_867_and_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill 867 (and -> or) when G2 step failed with non-zero exit_code."""
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=1, min_attempts=2)
    closure = {
        "reason": "blocked",
        "blocking_step": "O1:01.sh",
        "notes": ["blocked"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    _stub_pipeline(monkeypatch, verify_mod, g2_closure=closure)
    # G2 returns exit_code 1
    monkeypatch.setattr(
        verify_mod,
        "run_g2_precheck",
        lambda *a, **k: (_ok_step("G2", 1, failing_line="g2 fail"), dict(closure)),
    )
    monkeypatch.setattr(
        verify_mod,
        "run_o1",
        lambda *a, **k: [_ok_step("O1:01.sh", 1, failing_line="o1 fail")],
    )
    monkeypatch.setattr(
        verify_mod,
        "run_g2_blocked_postcheck",
        lambda *a, **k: _ok_step("G2", 1),
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt)
    assert res["exit_code"] == 1
    assert res["failing_step"] == "G2"


def test_blocked_missing_blocking_step_kills_872_and_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill 872 (and -> or) when blocking_step does not match any executed step."""
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=1, min_attempts=2)
    closure = {
        "reason": "blocked",
        "blocking_step": "O1:missing.sh",
        "notes": ["blocked"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    _stub_pipeline(monkeypatch, verify_mod, g2_closure=closure)
    monkeypatch.setattr(
        verify_mod,
        "run_o1",
        lambda *a, **k: [_ok_step("O1:01.sh", 1, failing_line="o1 fail")],
    )
    monkeypatch.setattr(
        verify_mod,
        "run_g2_blocked_postcheck",
        lambda *a, **k: _ok_step("G2", 0),
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt)
    assert res["exit_code"] == 1
    assert res["failing_step"] == "O1:01.sh"


def test_blocked_default_min_attempts_before_block_kills_875_constant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill 875 (2 -> 3) when min_attempts_before_block is omitted from sprint config."""
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=1, min_attempts=None)
    closure = {
        "reason": "blocked",
        "blocking_step": "O1:01.sh",
        "notes": ["blocked"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    _stub_pipeline(monkeypatch, verify_mod, g2_closure=closure)
    monkeypatch.setattr(
        verify_mod,
        "run_o1",
        lambda *a, **k: [
            _ok_step("O1:00.sh", 1, failing_line="earlier failure"),
            _ok_step("O1:01.sh", 1, failing_line="o1 fail"),
        ],
    )
    monkeypatch.setattr(
        verify_mod,
        "run_g2_blocked_postcheck",
        lambda *a, **k: _ok_step("G2", 0),
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt)
    assert res["exit_code"] == 1
    assert res["stage"] == "blocked_check"
    assert res["failing_step"] == "O1:01.sh"


def test_strict_tripwire_on_red_failing_step_none_kills_902_sites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill 902 (== -> !=) and 902 (0 -> 1) when exit_code != 0 and failing_step has been set."""
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": [],
        "backlog": [],
        "solution_key_divergence": None,
    }
    _stub_pipeline(monkeypatch, verify_mod, g2_closure=closure)
    monkeypatch.setattr(
        verify_mod,
        "run_g3",
        lambda *a, **k: _ok_step("G3", 1, failing_line="fail line"),
    )
    monkeypatch.setattr(
        session_mod,
        "scan_tripwires",
        lambda *a, **k: [
            {"source": "log", "line_no": 1, "pattern": "key-leak", "excerpt": "leaked key"}
        ],
    )
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(
        layout, TAG, closure_path=cpath, worktree=wt, strict_tripwire=True
    )
    assert res["exit_code"] == 1
    assert res["failing_step"] == "G3"
    assert res["failing_line"] == "fail line"


def test_strict_tripwire_red_step_retains_step_id_kills_907_and_914_sites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill 907 (and -> or site 1, 2, 3) and 914 (0 -> 1, == -> !=).
    
    When strict_tripwire is True, tripwires is non-empty, and an earlier step
    failed (exit_code != 0 and failing_step is 'G1'), the failing_step must
    remain 'G1' and not be overwritten with 'tripwire'.
    """
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": [],
        "backlog": [],
        "solution_key_divergence": None,
    }
    _stub_pipeline(monkeypatch, verify_mod, g2_closure=closure)
    monkeypatch.setattr(
        verify_mod,
        "run_g1",
        lambda *a, **k: _ok_step("G1", 1, failing_line="g1 failed"),
    )
    monkeypatch.setattr(
        session_mod,
        "scan_tripwires",
        lambda *a, **k: [
            {"source": "log", "line_no": 1, "pattern": "key-leak", "excerpt": "leaked key"}
        ],
    )
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(
        layout, TAG, closure_path=cpath, worktree=wt, strict_tripwire=True
    )
    assert res["exit_code"] == 1
    assert res["failing_step"] == "G1"
    assert res["failing_line"] == "g1 failed"


def test_verify_session_hard_cap_default_false_kills_938(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill 938 (False -> True): session_info without hard_cap defaults to False."""
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": [],
        "backlog": [],
        "solution_key_divergence": None,
    }
    _stub_pipeline(monkeypatch, verify_mod, g2_closure=closure)
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    sinfo = {"name": "sess-001", "exit_code": 0}
    res = verify_mod.verify_impl(
        layout, TAG, closure_path=cpath, worktree=wt, session_info=sinfo
    )
    assert res["session"] is not None
    assert res["session"]["hard_cap"] is False


def test_verify_session_lost_default_false_kills_939(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill 939 (False -> True): session_info without lost defaults to False."""
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": [],
        "backlog": [],
        "solution_key_divergence": None,
    }
    _stub_pipeline(monkeypatch, verify_mod, g2_closure=closure)
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    sinfo = {"name": "sess-001", "exit_code": 0}
    res = verify_mod.verify_impl(
        layout, TAG, closure_path=cpath, worktree=wt, session_info=sinfo
    )
    assert res["session"] is not None
    assert res["session"]["lost"] is False


def test_verify_steps_excludes_selftest_kills_953(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill 953 (not -> (deleted)): verification steps excludes selftest: steps."""
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": [],
        "backlog": [],
        "solution_key_divergence": None,
    }
    _stub_pipeline(monkeypatch, verify_mod, g2_closure=closure)
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt)
    step_ids = [s["id"] for s in res["steps"]]
    assert not any(sid.startswith("selftest:") for sid in step_ids)
    assert "G1" in step_ids


def test_verify_halt_selftest_failed_clears_steps_kills_969(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill 969 (== -> !=): halt selftest_failed empties verification steps, other halts retain steps."""
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": [],
        "backlog": [],
        "solution_key_divergence": None,
    }
    _stub_pipeline(monkeypatch, verify_mod, g2_closure=closure)
    # G3 exit code 3 triggers halt with reason 'integrity_mismatch'
    monkeypatch.setattr(
        verify_mod,
        "run_g3",
        lambda *a, **k: _ok_step("G3", 3, failing_line="bad integrity"),
    )
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt)
    assert res["halt"] == {"reason": "integrity_mismatch"}
    assert len(res["steps"]) > 0
    assert any(s["id"] == "G1" for s in res["steps"])


def test_verify_prior_attempt_unlink_on_zero_exit_code_kills_999(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kill 999 (0 -> 1, == -> !=): prior_attempt.json unlinked when exit_code == 0."""
    import actl.session as session_mod
    import actl.verify as verify_mod

    layout, wt = _sprint(tmp_path, closures=0)
    closure = {
        "reason": "done",
        "blocking_step": None,
        "notes": [],
        "backlog": [],
        "solution_key_divergence": None,
    }
    _stub_pipeline(monkeypatch, verify_mod, g2_closure=closure)
    monkeypatch.setattr(session_mod, "scan_tripwires", lambda *a, **k: [])
    cpath = tmp_path / "closure.json"
    cpath.write_text(json.dumps(closure), encoding="utf-8")

    inbox = layout.inbox(TAG, "implementer")
    prior_path = inbox / "prior_attempt.json"
    prior_path.write_text('{"dummy": true}\n', encoding="utf-8")
    assert prior_path.is_file()

    res = verify_mod.verify_impl(layout, TAG, closure_path=cpath, worktree=wt)
    assert res["exit_code"] == 0
    assert not prior_path.is_file()
