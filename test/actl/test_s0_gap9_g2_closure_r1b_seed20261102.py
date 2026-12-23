# Authored-by: Grok (Cursor Auto), T1 R11, Reviewed-by: pending
"""Killing tests for T1 R11 r1b g2_closure validation/postcheck sites."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

TAG = "2026-11-02_gap9-r1b"
EMPTY_SHA = hashlib.sha256(b"").hexdigest()


def _sr(sid: str, code: int) -> object:
    from actl.schemas import StepResult

    return StepResult(id=sid, cmd="x", exit_code=code, output_sha256=EMPTY_SHA)


def _write_state(layout: object, *, closures: int = 2) -> None:
    state = {
        "run_id": "run-gap9-r1b",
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
        "closures_submitted": closures,
        "hard_caps_tripped": 0,
        "grants": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "tmux_sessions": [],
    }
    layout.state_file(TAG).write_text(json.dumps(state) + "\n", encoding="utf-8")


def _layout(
    tmp_path: Path,
    *,
    coverage: str = "R1 -> proofs/01_ok.sh\n",
    exposure: str = "full",
    min_attempts: int = 2,
    closures: int = 2,
) -> object:
    from actl.layout import Layout

    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    oracle = layout.sprint_dir(TAG) / "oracle-001"
    oracle.mkdir(parents=True, exist_ok=True)
    (oracle / "coverage.md").write_text(coverage, encoding="utf-8")
    layout.sprint_toml(TAG).write_text(
        'repo = "target-repo"\n'
        f"min_attempts_before_block = {min_attempts}\n"
        f'solution_key_exposure = "{exposure}"\n',
        encoding="utf-8",
    )
    _write_state(layout, closures=closures)
    return layout


def test_g2_precheck_default_require_closure_false_passes_without_path(tmp_path: Path) -> None:
    """S1-R3.2 / docstring: check_guards path, require_closure defaults False, missing path is green."""
    from actl.guards.g2_closure import run_g2_precheck
    from actl.layout import Layout

    step, obj = run_g2_precheck(Layout(tmp_path / "graph"), TAG)
    assert obj is None
    assert step.exit_code == 0
    assert step.failing_line is None


def test_g2_precheck_missing_notes_keeps_notes_validator_message(tmp_path: Path) -> None:
    """Validator contract: missing notes is Missing required property: notes, not a reason rewrite."""
    from actl.guards.g2_closure import run_g2_precheck
    from actl.layout import Layout

    p = tmp_path / "closure.json"
    p.write_text(
        json.dumps(
            {
                "reason": "done",
                "blocking_step": None,
                "backlog": [],
                "solution_key_divergence": None,
            }
        ),
        encoding="utf-8",
    )
    step, obj = run_g2_precheck(Layout(tmp_path / "graph"), TAG, closure_path=p)
    assert obj is not None
    assert step.exit_code == 1
    assert step.failing_line == "Missing required property: notes"


def test_g2_precheck_extra_property_is_additional_property_failure(tmp_path: Path) -> None:
    """S1A-11: extra keys fail G2 with the additional-property validator outcome, reason present."""
    from actl.guards.g2_closure import run_g2_precheck
    from actl.layout import Layout

    p = tmp_path / "closure.json"
    p.write_text(
        json.dumps(
            {
                "reason": "done",
                "blocking_step": None,
                "notes": [],
                "backlog": [],
                "solution_key_divergence": None,
                "extra": 1,
            }
        ),
        encoding="utf-8",
    )
    step, obj = run_g2_precheck(Layout(tmp_path / "graph"), TAG, closure_path=p)
    assert obj is not None
    assert step.exit_code == 1
    assert step.failing_line == "Additional property not allowed: extra"


def test_g2_precheck_blocked_empty_notes_with_blocking_step_is_red(tmp_path: Path) -> None:
    """S1-R3.2: blocked with empty notes fails G2 even when blocking_step is set."""
    from actl.guards.g2_closure import run_g2_precheck
    from actl.layout import Layout

    p = tmp_path / "closure.json"
    p.write_text(
        json.dumps(
            {
                "reason": "blocked",
                "blocking_step": "G3",
                "notes": [],
                "backlog": [],
                "solution_key_divergence": None,
            }
        ),
        encoding="utf-8",
    )
    step, obj = run_g2_precheck(Layout(tmp_path / "graph"), TAG, closure_path=p)
    assert obj is not None
    assert obj["blocking_step"] == "G3"
    assert step.exit_code == 1
    assert step.failing_line == "Blocked closure requires non-empty blocking_step and notes"


def test_g2_blocked_postcheck_rejects_when_g4_failed(tmp_path: Path) -> None:
    """S1-R3.2 (2): G4 must have passed; a red G4 rejects the blocked claim."""
    from actl.guards.g2_closure import run_g2_blocked_postcheck

    layout = _layout(tmp_path, exposure="hidden")
    closure = {
        "reason": "blocked",
        "blocking_step": "G3",
        "notes": ["blocked on G3"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    steps = [
        _sr("G3", 1),
        _sr("G4", 1),
        _sr("G5", 0),
        _sr("G6", 0),
        _sr("O2", 0),
    ]
    res = run_g2_blocked_postcheck(layout, TAG, closure, steps)
    assert res.exit_code == 1
    assert res.failing_line == "Blocked claim rejected: G4 did not pass"


def test_g2_blocked_postcheck_rejects_when_named_blocking_step_passed(tmp_path: Path) -> None:
    """S1-R3.2 (4): blocking_step must actually have failed."""
    from actl.guards.g2_closure import run_g2_blocked_postcheck

    layout = _layout(tmp_path, exposure="hidden")
    closure = {
        "reason": "blocked",
        "blocking_step": "G3",
        "notes": ["claimed G3"],
        "backlog": [],
        "solution_key_divergence": None,
    }
    steps = [
        _sr("G3", 0),
        _sr("G4", 0),
        _sr("G5", 0),
        _sr("G6", 0),
        _sr("O2", 0),
    ]
    res = run_g2_blocked_postcheck(layout, TAG, closure, steps)
    assert res.exit_code == 1
    assert "did not fail" in (res.failing_line or "")


def test_g2_blocked_postcheck_rejects_empty_requirement_id_for_o1_full(tmp_path: Path) -> None:
    """S1-R3.2 (4): full exposure + O1 block requires a non-empty requirement_id."""
    from actl.guards.g2_closure import run_g2_blocked_postcheck

    layout = _layout(tmp_path, exposure="full")
    closure = {
        "reason": "blocked",
        "blocking_step": "O1:01_x.sh",
        "notes": ["blocked"],
        "backlog": [],
        "solution_key_divergence": {"requirement_id": "", "rationale": "empty id"},
    }
    steps = [
        _sr("G3", 0),
        _sr("G4", 0),
        _sr("G5", 0),
        _sr("G6", 0),
        _sr("O2", 0),
        _sr("O1:01_x.sh", 1),
    ]
    res = run_g2_blocked_postcheck(layout, TAG, closure, steps)
    assert res.exit_code == 1
    assert res.failing_line == "Blocked claim rejected: solution_key_divergence required for O1 block"
