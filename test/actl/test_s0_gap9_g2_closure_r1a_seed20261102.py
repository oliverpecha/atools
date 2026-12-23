# Authored-by: Grok (Cursor Auto), T1 R11, Reviewed-by: pending
"""Killing tests for g2_closure duration_ms, exit_code, and slice/index mutants (r1a)."""
from __future__ import annotations

import hashlib
import json
import time as time_mod
import types
from pathlib import Path

import pytest

TAG = "2026-11-02_gap9-r1a"
EMPTY_SHA = hashlib.sha256(b"").hexdigest()
DELTA_S = 1.5
WANT_MS = 1500


def _full_module_proxy(mod: object, **overrides: object) -> types.SimpleNamespace:
    data = dict(mod.__dict__)
    data.update(overrides)
    return types.SimpleNamespace(**data)


def _patch_monotonic(monkeypatch: pytest.MonkeyPatch, module: object, *, later: float = DELTA_S) -> None:
    calls = {"n": 0}

    def monotonic() -> float:
        calls["n"] += 1
        return 0.0 if calls["n"] == 1 else later

    monkeypatch.setattr(module, "time", _full_module_proxy(time_mod, monotonic=monotonic))


def _layout(
    tmp_path: Path,
    *,
    closures: int = 2,
    min_attempts: int = 2,
    exposure: str = "full",
    coverage: str | None = "R1 -> proofs/01.sh\n",
    oracle_name: str = "oracle-001",
) -> object:
    from actl.layout import Layout

    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    sprint = layout.sprint_dir(TAG)
    oracle = sprint / oracle_name
    oracle.mkdir(parents=True, exist_ok=True)
    if coverage is not None:
        (oracle / "coverage.md").write_text(coverage, encoding="utf-8")
    layout.sprint_toml(TAG).write_text(
        f'repo = "target-repo"\n'
        f"min_attempts_before_block = {min_attempts}\n"
        f'solution_key_exposure = "{exposure}"\n',
        encoding="utf-8",
    )
    state = {
        "repo": "target-repo",
        "sprint_tag": TAG,
        "closures_submitted": closures,
        "active_oracle": oracle_name,
    }
    layout.state_file(TAG).write_text(json.dumps(state) + "\n", encoding="utf-8")
    return layout


def _sr(sid: str, code: int) -> object:
    from actl.schemas import StepResult

    return StepResult(id=sid, cmd="x", exit_code=code, output_sha256=EMPTY_SHA)


def _valid_closure(**updates: object) -> dict:
    body: dict = {
        "reason": "done",
        "blocking_step": None,
        "notes": [],
        "backlog": [],
        "solution_key_divergence": None,
    }
    body.update(updates)
    return body


def _write_closure(tmp_path: Path, obj: object) -> Path:
    p = tmp_path / "closure.json"
    if isinstance(obj, str):
        p.write_text(obj, encoding="utf-8")
    else:
        p.write_text(json.dumps(obj), encoding="utf-8")
    return p


def _guard_steps(*, blocking: str = "G3", o2: int = 0, g3: int | None = None, g4: int = 0, g5: int = 0, g6: int = 0) -> list:
    g3_code = g3 if g3 is not None else (1 if blocking == "G3" else 0)
    steps = [
        _sr("G3", g3_code),
        _sr("G4", g4),
        _sr("G5", g5),
        _sr("G6", g6),
        _sr("O2", o2),
    ]
    if blocking not in {"G3", "G4", "G5", "G6", "O2"}:
        steps.append(_sr(blocking, 1))
    return steps


# --- duration_ms * 1000 on each precheck return ---


def test_g2_lost_session_duration_ms_is_1500_not_1501(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g2_closure as g2
    from actl.layout import Layout

    _patch_monotonic(monkeypatch, g2)
    step, obj = g2.run_g2_precheck(Layout(tmp_path / "graph"), TAG, session_info={"lost": True})
    assert obj is None
    assert step.exit_code == 1
    assert step.duration_ms == WANT_MS


def test_g2_hard_cap_duration_ms_is_1500_not_1501(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g2_closure as g2
    from actl.layout import Layout

    _patch_monotonic(monkeypatch, g2)
    step, obj = g2.run_g2_precheck(Layout(tmp_path / "graph"), TAG, session_info={"hard_cap": True})
    assert obj is None
    assert step.exit_code == 1
    assert step.duration_ms == WANT_MS


def test_g2_missing_required_closure_duration_ms_is_1500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g2_closure as g2
    from actl.layout import Layout

    _patch_monotonic(monkeypatch, g2)
    step, obj = g2.run_g2_precheck(Layout(tmp_path / "graph"), TAG, require_closure=True)
    assert obj is None
    assert step.exit_code == 1
    assert step.duration_ms == WANT_MS


def test_g2_optional_missing_closure_pass_duration_ms_is_1500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g2_closure as g2
    from actl.layout import Layout

    _patch_monotonic(monkeypatch, g2)
    step, obj = g2.run_g2_precheck(Layout(tmp_path / "graph"), TAG)
    assert obj is None
    assert step.exit_code == 0
    assert step.duration_ms == WANT_MS


def test_g2_closure_path_not_file_duration_ms_is_1500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g2_closure as g2
    from actl.layout import Layout

    missing = tmp_path / "no-such-closure.json"
    _patch_monotonic(monkeypatch, g2)
    step, obj = g2.run_g2_precheck(Layout(tmp_path / "graph"), TAG, closure_path=missing)
    assert obj is None
    assert step.exit_code == 1
    assert step.duration_ms == WANT_MS


def test_g2_malformed_json_duration_ms_is_1500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g2_closure as g2
    from actl.layout import Layout

    p = _write_closure(tmp_path, "{not-json")
    _patch_monotonic(monkeypatch, g2)
    step, obj = g2.run_g2_precheck(Layout(tmp_path / "graph"), TAG, closure_path=p)
    assert obj is None
    assert step.exit_code == 1
    assert step.duration_ms == WANT_MS


def test_g2_missing_reason_is_red_exit_1(tmp_path: Path) -> None:
    from actl.guards.g2_closure import run_g2_precheck
    from actl.layout import Layout

    body = _valid_closure()
    del body["reason"]
    p = _write_closure(tmp_path, body)
    step, obj = run_g2_precheck(Layout(tmp_path / "graph"), TAG, closure_path=p)
    assert obj is not None
    assert step.exit_code == 1
    assert "reason" in (step.failing_line or "")


def test_g2_schema_invalid_duration_ms_is_1500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g2_closure as g2
    from actl.layout import Layout

    p = _write_closure(tmp_path, _valid_closure(reason="done", extra_field=1))
    _patch_monotonic(monkeypatch, g2)
    step, obj = g2.run_g2_precheck(Layout(tmp_path / "graph"), TAG, closure_path=p)
    assert obj is not None
    assert step.exit_code == 1
    assert step.duration_ms == WANT_MS


def test_g2_valid_done_closure_duration_ms_is_1500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g2_closure as g2
    from actl.layout import Layout

    p = _write_closure(tmp_path, _valid_closure())
    _patch_monotonic(monkeypatch, g2)
    step, obj = g2.run_g2_precheck(Layout(tmp_path / "graph"), TAG, closure_path=p)
    assert obj is not None
    assert step.exit_code == 0
    assert step.duration_ms == WANT_MS


# --- precheck exit_code 1 (red), not 2 ---


def test_g2_lost_session_exit_code_is_1(tmp_path: Path) -> None:
    from actl.guards.g2_closure import run_g2_precheck
    from actl.layout import Layout

    step, obj = run_g2_precheck(Layout(tmp_path / "graph"), TAG, session_info={"lost": True})
    assert obj is None
    assert step.exit_code == 1
    assert step.failing_line == "Session lost or terminated unexpectedly"


def test_g2_hard_cap_exit_code_is_1(tmp_path: Path) -> None:
    from actl.guards.g2_closure import run_g2_precheck
    from actl.layout import Layout

    step, obj = run_g2_precheck(Layout(tmp_path / "graph"), TAG, session_info={"hard_cap": True})
    assert obj is None
    assert step.exit_code == 1
    assert step.failing_line == "Session hit watchdog hard cap"


def test_g2_missing_required_closure_exit_code_is_1(tmp_path: Path) -> None:
    from actl.guards.g2_closure import run_g2_precheck
    from actl.layout import Layout

    step, obj = run_g2_precheck(Layout(tmp_path / "graph"), TAG, require_closure=True)
    assert obj is None
    assert step.exit_code == 1
    assert step.failing_line == "Missing implementer closure"


def test_g2_closure_path_not_file_exit_code_is_1(tmp_path: Path) -> None:
    from actl.guards.g2_closure import run_g2_precheck
    from actl.layout import Layout

    step, obj = run_g2_precheck(Layout(tmp_path / "graph"), TAG, closure_path=tmp_path / "absent.json")
    assert obj is None
    assert step.exit_code == 1
    assert "not a readable file" in (step.failing_line or "")


def test_g2_malformed_json_exit_code_is_1(tmp_path: Path) -> None:
    from actl.guards.g2_closure import run_g2_precheck
    from actl.layout import Layout

    p = _write_closure(tmp_path, "{")
    step, obj = run_g2_precheck(Layout(tmp_path / "graph"), TAG, closure_path=p)
    assert obj is None
    assert step.exit_code == 1
    assert "Malformed closure JSON" in (step.failing_line or "")


# --- postcheck duration_ms * 1000 on each return ---


def test_g2_postcheck_too_few_closures_duration_ms_is_1500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g2_closure as g2

    layout = _layout(tmp_path, closures=0, min_attempts=2)
    _patch_monotonic(monkeypatch, g2)
    res = g2.run_g2_blocked_postcheck(layout, TAG, _valid_closure(reason="blocked", blocking_step="G3", notes=["n"]), _guard_steps())
    assert res.exit_code == 1
    assert res.duration_ms == WANT_MS


def test_g2_postcheck_g4_fail_duration_ms_is_1500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g2_closure as g2

    layout = _layout(tmp_path, closures=2)
    _patch_monotonic(monkeypatch, g2)
    res = g2.run_g2_blocked_postcheck(
        layout,
        TAG,
        _valid_closure(reason="blocked", blocking_step="G3", notes=["n"]),
        _guard_steps(g4=1),
    )
    assert res.exit_code == 1
    assert "G4 did not pass" in (res.failing_line or "")
    assert res.duration_ms == WANT_MS


def test_g2_postcheck_g3_fail_duration_ms_is_1500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g2_closure as g2

    layout = _layout(tmp_path, closures=2)
    _patch_monotonic(monkeypatch, g2)
    res = g2.run_g2_blocked_postcheck(
        layout,
        TAG,
        _valid_closure(reason="blocked", blocking_step="O2", notes=["n"]),
        _guard_steps(blocking="O2", g3=1, o2=1),
    )
    assert res.exit_code == 1
    assert "G3 did not pass" in (res.failing_line or "")
    assert res.duration_ms == WANT_MS


def test_g2_postcheck_o2_fail_duration_ms_is_1500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g2_closure as g2

    layout = _layout(tmp_path, closures=2)
    _patch_monotonic(monkeypatch, g2)
    res = g2.run_g2_blocked_postcheck(
        layout,
        TAG,
        _valid_closure(reason="blocked", blocking_step="G3", notes=["n"]),
        _guard_steps(blocking="G3", o2=1),
    )
    assert res.exit_code == 1
    assert "O2 did not pass" in (res.failing_line or "")
    assert res.duration_ms == WANT_MS


def test_g2_postcheck_blocking_did_not_fail_duration_ms_is_1500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g2_closure as g2

    layout = _layout(tmp_path, closures=2)
    _patch_monotonic(monkeypatch, g2)
    res = g2.run_g2_blocked_postcheck(
        layout,
        TAG,
        _valid_closure(reason="blocked", blocking_step="G3", notes=["n"]),
        [_sr("G3", 0), _sr("G4", 0), _sr("G5", 0), _sr("G6", 0), _sr("O2", 0)],
    )
    assert res.exit_code == 1
    assert "did not fail" in (res.failing_line or "")
    assert res.duration_ms == WANT_MS


def test_g2_postcheck_missing_skd_duration_ms_is_1500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g2_closure as g2

    layout = _layout(tmp_path, closures=2, exposure="full")
    _patch_monotonic(monkeypatch, g2)
    res = g2.run_g2_blocked_postcheck(
        layout,
        TAG,
        _valid_closure(reason="blocked", blocking_step="O1:01.sh", notes=["n"], solution_key_divergence=None),
        _guard_steps(blocking="O1:01.sh"),
    )
    assert res.exit_code == 1
    assert "solution_key_divergence required" in (res.failing_line or "")
    assert res.duration_ms == WANT_MS


def test_g2_postcheck_missing_coverage_duration_ms_is_1500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g2_closure as g2

    layout = _layout(tmp_path, closures=2, coverage=None)
    cov = layout.sprint_dir(TAG) / "oracle-001" / "coverage.md"
    if cov.exists():
        cov.unlink()
    _patch_monotonic(monkeypatch, g2)
    res = g2.run_g2_blocked_postcheck(
        layout,
        TAG,
        _valid_closure(
            reason="blocked",
            blocking_step="O1:01.sh",
            notes=["n"],
            solution_key_divergence={"requirement_id": "R1", "rationale": "x"},
        ),
        _guard_steps(blocking="O1:01.sh"),
    )
    assert res.exit_code == 1
    assert "coverage.md missing" in (res.failing_line or "")
    assert res.duration_ms == WANT_MS


def test_g2_postcheck_req_not_on_lhs_duration_ms_is_1500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g2_closure as g2

    layout = _layout(tmp_path, closures=2, coverage="R2 -> proofs/02.sh\n")
    _patch_monotonic(monkeypatch, g2)
    res = g2.run_g2_blocked_postcheck(
        layout,
        TAG,
        _valid_closure(
            reason="blocked",
            blocking_step="O1:01.sh",
            notes=["n"],
            solution_key_divergence={"requirement_id": "R1", "rationale": "x"},
        ),
        _guard_steps(blocking="O1:01.sh"),
    )
    assert res.exit_code == 1
    assert "not on coverage.md LHS" in (res.failing_line or "")
    assert res.duration_ms == WANT_MS


def test_g2_postcheck_o1_coverage_arrow_match_is_green(tmp_path: Path) -> None:
    from actl.guards.g2_closure import run_g2_blocked_postcheck

    layout = _layout(tmp_path, closures=2, coverage="R1 -> proofs/01.sh\n")
    res = run_g2_blocked_postcheck(
        layout,
        TAG,
        _valid_closure(
            reason="blocked",
            blocking_step="O1:01.sh",
            notes=["n"],
            solution_key_divergence={"requirement_id": "R1", "rationale": "x"},
        ),
        _guard_steps(blocking="O1:01.sh"),
    )
    assert res.exit_code == 0
    assert res.failing_line is None


def test_g2_postcheck_o1_coverage_double_arrow_still_matches_lhs(tmp_path: Path) -> None:
    from actl.guards.g2_closure import run_g2_blocked_postcheck

    layout = _layout(tmp_path, closures=2, coverage="R1 -> extra -> proofs/01.sh\n")
    res = run_g2_blocked_postcheck(
        layout,
        TAG,
        _valid_closure(
            reason="blocked",
            blocking_step="O1:01.sh",
            notes=["n"],
            solution_key_divergence={"requirement_id": "R1", "rationale": "x"},
        ),
        _guard_steps(blocking="O1:01.sh"),
    )
    assert res.exit_code == 0
    assert res.failing_line is None


def test_g2_postcheck_confirmed_block_duration_ms_is_1500(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from actl.guards import g2_closure as g2

    layout = _layout(tmp_path, closures=2)
    _patch_monotonic(monkeypatch, g2)
    res = g2.run_g2_blocked_postcheck(
        layout,
        TAG,
        _valid_closure(reason="blocked", blocking_step="G3", notes=["n"]),
        _guard_steps(blocking="G3"),
    )
    assert res.exit_code == 0
    assert res.failing_line is None
    assert res.duration_ms == WANT_MS


# --- postcheck exit_code 1 (red), not 2 ---


def test_g2_postcheck_too_few_closures_exit_code_is_1(tmp_path: Path) -> None:
    from actl.guards.g2_closure import run_g2_blocked_postcheck

    layout = _layout(tmp_path, closures=1, min_attempts=2)
    res = run_g2_blocked_postcheck(
        layout,
        TAG,
        _valid_closure(reason="blocked", blocking_step="G3", notes=["n"]),
        _guard_steps(),
    )
    assert res.exit_code == 1
    assert "closures_submitted=1 < min_attempts_before_block=2" in (res.failing_line or "")


def test_g2_postcheck_g5_fail_exit_code_is_1(tmp_path: Path) -> None:
    from actl.guards.g2_closure import run_g2_blocked_postcheck

    layout = _layout(tmp_path, closures=2)
    res = run_g2_blocked_postcheck(
        layout,
        TAG,
        _valid_closure(reason="blocked", blocking_step="G3", notes=["n"]),
        _guard_steps(g5=1),
    )
    assert res.exit_code == 1
    assert "G5 did not pass" in (res.failing_line or "")


def test_g2_postcheck_g3_fail_when_not_the_blocker_exit_code_is_1(tmp_path: Path) -> None:
    from actl.guards.g2_closure import run_g2_blocked_postcheck

    layout = _layout(tmp_path, closures=2)
    res = run_g2_blocked_postcheck(
        layout,
        TAG,
        _valid_closure(reason="blocked", blocking_step="O2", notes=["n"]),
        _guard_steps(blocking="O2", g3=1, o2=1),
    )
    assert res.exit_code == 1
    assert res.failing_line == "Blocked claim rejected: G3 did not pass"


def test_g2_postcheck_blocking_green_exit_code_is_1(tmp_path: Path) -> None:
    from actl.guards.g2_closure import run_g2_blocked_postcheck

    layout = _layout(tmp_path, closures=2)
    res = run_g2_blocked_postcheck(
        layout,
        TAG,
        _valid_closure(reason="blocked", blocking_step="G3", notes=["n"]),
        [_sr("G3", 0), _sr("G4", 0), _sr("G5", 0), _sr("G6", 0), _sr("O2", 0)],
    )
    assert res.exit_code == 1
    assert "did not fail" in (res.failing_line or "")


def test_g2_postcheck_missing_skd_exit_code_is_1(tmp_path: Path) -> None:
    from actl.guards.g2_closure import run_g2_blocked_postcheck

    layout = _layout(tmp_path, closures=2, exposure="full")
    res = run_g2_blocked_postcheck(
        layout,
        TAG,
        _valid_closure(reason="blocked", blocking_step="O1:01.sh", notes=["n"], solution_key_divergence=None),
        _guard_steps(blocking="O1:01.sh"),
    )
    assert res.exit_code == 1
    assert "solution_key_divergence required for O1 block" in (res.failing_line or "")
