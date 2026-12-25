"""S4-L1: side-effect-free Stage 4 routing engine."""
from __future__ import annotations

import ast
import copy
from pathlib import Path

import pytest

from actl.routing import RouteDecision, project_state, route

REPO = Path(__file__).resolve().parents[2]
ROUTING_PY = REPO / "src" / "actl" / "routing.py"


def _sprint(**overrides):
    doc = {
        "sprint_tag": "2026-12-25_s4-l1",
        "base_sha": "a" * 40,
        "status": "frozen",
        "spec_source": "imported",
        "after": [],
        "live_run": "required",
        "approval_live_run": "architect",
        "solution_key_exposure": "full",
        "owner_review_triggers": [],
        "min_attempts_before_block": 2,
        "max_epochs": 3,
        "repo_test_cmd": "python3 -m pytest test -q -rf",
        "max_attempts": {"oracle": 3, "implementer": 2, "live": 2, "curator": 2},
        "hard_cap": {"implementer": {"wall_clock": "45m"}},
    }
    doc.update(overrides)
    return doc


def _state(**overrides):
    doc = {
        "run_id": "run-s4l1",
        "sprint_tag": "2026-12-25_s4-l1",
        "seq": 4,
        "epoch": 1,
        "status": "running",
        "active_stage": "implementer",
        "active_spec": "spec-001.md",
        "active_solution_key": "solution_key-002.patch",
        "active_oracle_draft": "oracle-draft-003",
        "active_oracle": "oracle-003",
        "active_contract": "contract-005.json",
        "attempts": {"oracle": 1, "implementer": 1, "live": 0, "curator": 0},
        "closures_submitted": 2,
        "hard_caps_tripped": 0,
        "grants": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "tmux_sessions": [],
        "oracle_review": {"failing_checks": [], "diagnostic_case": "pure_oracle_failure"},
    }
    doc.update(overrides)
    return doc


def _call(trigger, stage, sprint=None, state=None):
    return route(trigger, stage, sprint if sprint is not None else _sprint(), state if state is not None else _state())


MATRIX = [
    ("attempts_exhausted", "oracle", "architect", ("grant_attempts", "waive_mutant", "escalate_owner")),
    ("attempts_exhausted", "implementer", "architect", ("grant_attempts", "reopen_oracle", "escalate_owner")),
    ("attempts_exhausted", "curator", "owner", ("grant_attempts", "abort")),
    ("blocked", "implementer", "architect", ("update_scope", "reopen_oracle", "grant_attempts", "escalate_owner")),
    ("session_cap", "oracle", "architect", ("grant_attempts", "escalate_owner")),
    ("session_cap", "implementer", "architect", ("grant_attempts", "escalate_owner")),
    ("session_cap", "architect", "owner", ("grant_attempts", "escalate_owner")),
    ("session_cap", "curator", "owner", ("grant_attempts", "escalate_owner")),
    ("live_failed", "live", "architect", ("grant_attempts", "reopen_oracle", "retry_live")),
    ("halt", "actl", "owner", ("resume", "abort")),
]


@pytest.mark.parametrize("trigger,stage,to,actions", MATRIX)
def test_section_63_matrix(trigger, stage, to, actions):
    decision = _call(trigger, stage)
    assert isinstance(decision, RouteDecision)
    assert decision.to == to
    assert decision.legal_actions == actions
    assert decision.status == "hold"
    assert decision.trigger == trigger
    assert decision.stage == stage


def test_oracle_attempts_exhausted_omits_waive_when_failing_checks():
    state = _state(oracle_review={"failing_checks": ["Q5"], "diagnostic_case": "pure_oracle_failure"})
    decision = _call("attempts_exhausted", "oracle", state=state)
    assert decision.legal_actions == ("grant_attempts", "escalate_owner")
    assert "waive_mutant" not in decision.legal_actions


def test_live_failed_exhausted_routes_owner():
    state = _state(attempts={"oracle": 1, "implementer": 2, "live": 1, "curator": 0}, active_stage="live")
    decision = _call("live_failed", "live", state=state)
    assert decision.to == "owner"
    assert decision.status == "hold"
    assert decision.owner_alert is True
    assert decision.attempts_delta["live"] == 1


def test_live_failed_remaining_budget_alerts_owner_nonblocking_route():
    decision = _call("live_failed", "live", state=_state(active_stage="live"))
    assert decision.to == "architect"
    assert decision.owner_alert is True
    assert "retry_live" in decision.legal_actions


def test_session_cap_legal_actions_doc22_5():
    for stage in ("oracle", "implementer", "architect", "curator"):
        decision = _call("session_cap", stage)
        assert decision.legal_actions == ("grant_attempts", "escalate_owner")
        for banned in ("waive_mutant", "update_scope", "reopen_oracle", "retry_live"):
            assert banned not in decision.legal_actions
        assert decision.hard_caps_tripped_delta == 1
        assert decision.closures_submitted_delta == 0


def test_session_cap_consumes_stage_attempt():
    decision = _call("session_cap", "implementer")
    assert decision.attempts_delta["implementer"] == 1
    assert decision.attempts_delta["oracle"] == 0


def test_blocked_rejected_below_min_attempts():
    state = _state(closures_submitted=1)
    decision = _call("blocked", "implementer", state=state)
    assert decision.to == "implementer"
    assert decision.status == "running"
    assert decision.legal_actions == ()
    assert "min_attempts_before_block" in decision.reason


def test_blocked_accepted_at_min_attempts():
    sprint = _sprint(min_attempts_before_block=2)
    state = _state(closures_submitted=2)
    decision = _call("blocked", "implementer", sprint=sprint, state=state)
    assert decision.to == "architect"
    assert "update_scope" in decision.legal_actions


def test_max_epochs_strips_epoch_actions_and_routes_owner():
    sprint = _sprint(max_epochs=3)
    state = _state(epoch=3)
    blocked = _call("blocked", "implementer", sprint=sprint, state=state)
    assert blocked.to == "owner"
    assert "update_scope" not in blocked.legal_actions
    assert "reopen_oracle" not in blocked.legal_actions
    exhausted = _call("attempts_exhausted", "implementer", sprint=sprint, state=state)
    assert exhausted.to == "owner"
    assert "reopen_oracle" not in exhausted.legal_actions


def test_max_attempts_boundary_with_grants():
    sprint = _sprint()
    state = _state(
        attempts={"oracle": 3, "implementer": 2, "live": 0, "curator": 0},
        grants={"oracle": 1, "implementer": 0, "live": 0, "curator": 0},
    )
    revise = _call("revise_oracle", "oracle", sprint=sprint, state=state)
    assert revise.to == "oracle"
    assert revise.attempts_delta["oracle"] == 1
    exhausted_state = _state(
        attempts={"oracle": 4, "implementer": 2, "live": 0, "curator": 0},
        grants={"oracle": 1, "implementer": 0, "live": 0, "curator": 0},
    )
    exhausted = _call("revise_oracle", "oracle", sprint=sprint, state=exhausted_state)
    assert exhausted.trigger == "attempts_exhausted" or exhausted.to == "architect"
    assert exhausted.to == "architect"
    assert "grant_attempts" in exhausted.legal_actions


def test_doc22_3_lock_oracle_requal_failure_before_exhaustion():
    state = _state(
        attempts={"oracle": 3, "implementer": 0, "live": 0, "curator": 0},
        diagnostic_case="solution_key_conflict",
        active_stage="oracle",
    )
    decision = _call("lock_oracle", "oracle", state=state)
    assert decision.to == "architect"
    assert decision.active_stage == "oracle"
    assert decision.attempts_delta["oracle"] == 0
    assert decision.status == "running"
    assert "architect_review" in decision.reason
    assert decision.legal_actions == ("lock_oracle", "revise_oracle")


def test_lock_oracle_success_routes_implementer():
    state = _state(diagnostic_case="none", active_stage="oracle")
    decision = _call("lock_oracle", "oracle", state=state)
    assert decision.to == "implementer"
    assert decision.active_stage == "implementer"
    assert decision.attempts_delta["oracle"] == 0


def test_doc22_6_live_attempts_survive_epoch_reset():
    state = _state(
        epoch=1,
        attempts={"oracle": 2, "implementer": 2, "live": 1, "curator": 0},
        closures_submitted=2,
        resolution={"action": "update_scope"},
    )
    decision = _call("update_scope", "implementer", state=state)
    assert decision.epoch_delta == 1
    assert decision.attempts_delta["live"] == 0
    assert decision.attempts_delta["implementer"] == -2
    assert decision.attempts_delta["oracle"] == -2
    projected = project_state(state, decision)
    assert projected["epoch"] == 2
    assert projected["attempts"]["live"] == 1
    assert projected["attempts"]["implementer"] == 0
    assert projected["closures_submitted"] == 0
    reopen = _call(
        "reopen_oracle",
        "implementer",
        state=_state(
            attempts={"oracle": 3, "implementer": 1, "live": 2, "curator": 1},
            resolution={"action": "reopen_oracle"},
        ),
    )
    projected_reopen = project_state(
        _state(attempts={"oracle": 3, "implementer": 1, "live": 2, "curator": 1}),
        reopen,
    )
    assert projected_reopen["attempts"]["live"] == 2
    assert projected_reopen["attempts"]["curator"] == 0


def test_owner_review_triggers_route_resolution_to_owner():
    sprint = _sprint(owner_review_triggers=["waive_mutant"])
    pending = _state(resolution={"action": "waive_mutant", "owner_countersign": None})
    held = _call("resolution", "oracle", sprint=sprint, state=pending)
    assert held.to == "owner"
    assert held.status == "hold"
    assert held.owner_review_required is True
    signed = _state(
        resolution={"action": "waive_mutant", "owner_countersign": {"by": "owner"}},
        oracle_review={"failing_checks": []},
    )
    applied = _call("waive_mutant", "oracle", sprint=sprint, state=signed)
    assert applied.to == "implementer"
    assert applied.owner_review_required is False
    architect_only = _call(
        "attempts_exhausted",
        "oracle",
        sprint=_sprint(owner_review_triggers=["waive_mutant"]),
    )
    assert architect_only.to == "architect"


def test_resolution_escalate_owner_and_halt_resume():
    esc = _call("escalate_owner", "implementer", state=_state(resolution={"action": "escalate_owner"}))
    assert esc.to == "owner"
    assert esc.status == "hold"
    resumed = _call("resume", "actl", state=_state(status="hold", active_stage="implementer"))
    assert resumed.status == "running"
    aborted = _call("abort", "curator")
    assert aborted.status == "aborted"


def test_grant_attempts_and_retry_live_resolution():
    grant = _call(
        "grant_attempts",
        "implementer",
        state=_state(resolution={"action": "grant_attempts", "attempts_granted": {"stage": "implementer", "n": 2}}),
    )
    assert grant.to == "implementer"
    assert grant.status == "running"
    retry = _call("retry_live", "live")
    assert retry.to == "live"
    assert retry.active_stage == "live"


def test_input_dicts_unmutated_and_idempotent():
    sprint = _sprint(owner_review_triggers=["update_scope"])
    state = _state(attempts={"oracle": 3, "implementer": 2, "live": 1, "curator": 0})
    sprint_before = copy.deepcopy(sprint)
    state_before = copy.deepcopy(state)
    first = route("blocked", "implementer", sprint, state)
    second = route("blocked", "implementer", sprint, state)
    assert sprint == sprint_before
    assert state == state_before
    assert first == second
    nested = route("session_cap", "implementer", sprint, state)
    assert sprint == sprint_before
    assert state["attempts"]["implementer"] == 2
    assert nested == route("session_cap", "implementer", sprint, state)


def test_zero_filesystem_io(monkeypatch, tmp_path):
    source = ROUTING_PY.read_text(encoding="utf-8")

    def boom(*_a, **_k):
        raise AssertionError("routing must not touch the filesystem")

    monkeypatch.setattr("builtins.open", boom)
    monkeypatch.chdir(tmp_path)
    decision = route("halt", "actl", _sprint(), _state(halt_reason="integrity_mismatch"))
    assert decision.to == "owner"
    tree = ast.parse(source)
    banned_attrs = {"open", "read_text", "write_text", "read_bytes", "write_bytes"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "open":
            raise AssertionError("routing.py calls open()")
        if isinstance(node, ast.Attribute) and node.attr in banned_attrs:
            raise AssertionError(f"routing.py uses {node.attr}")
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".", 1)[0] not in {"router", "fleet", "sessions", "bench"}
        if isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".", 1)[0] not in {"router", "fleet", "sessions", "bench"}
    assert "Path(" not in source
    assert list(tmp_path.iterdir()) == []


def test_unknown_trigger_and_stage_fail_closed():
    with pytest.raises(ValueError):
        route("not_a_trigger", "implementer", _sprint(), _state())
    with pytest.raises(ValueError):
        route("blocked", "oracle", _sprint(), _state())
    with pytest.raises(ValueError):
        route("", "implementer", _sprint(), _state())


def test_halt_reasons_and_line_budget():
    for reason in ("integrity_mismatch", "wrapper_rejected", "unsupported_cap", "architect_unavailable"):
        decision = _call("halt", "actl", state=_state(halt_reason=reason))
        assert decision.to == "owner"
        assert reason in decision.reason
    routing_lines = ROUTING_PY.read_text(encoding="utf-8").count("\n") + 1
    test_lines = Path(__file__).read_text(encoding="utf-8").count("\n") + 1
    assert routing_lines < 600
    assert test_lines < 600


def test_project_state_does_not_mutate_input():
    state = _state()
    before = copy.deepcopy(state)
    decision = route("session_cap", "oracle", _sprint(), state)
    projected = project_state(state, decision)
    assert state == before
    assert projected["hard_caps_tripped"] == 1
    assert projected["attempts"]["oracle"] == 2
    assert projected is not state
