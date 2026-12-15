"""G2 requirement-id matching stops at token boundaries (WI-ACTL_S3W0-CLOSURE-2)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

TAG = "2026-12-15_s3w0-g2-boundary"
EMPTY_SHA = hashlib.sha256(b"").hexdigest()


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


@pytest.mark.parametrize(
    ("req_id", "text", "expected"),
    [
        ("R1", "R1", True),
        ("R1", "R1: x", True),
        ("R1", "R1 | x", True),
        ("R1", "R1. x", True),
        ("R1", "R1.", True),
        ("R1", "R10", False),
        ("R1", "R12: x", False),
        ("R1", "R1-2", False),
        ("R1", "R1.2", False),
        ("R1", "R1_a", False),
        ("S1-R3", "S1-R3.6", False),
        ("S1-R3.6", "S1-R3.6 x", True),
        ("R1", "r1", False),
        ("", "R1", False),
        ("", "", False),
    ],
)
def test_req_id_at_start_token_boundary(req_id: str, text: str, expected: bool) -> None:
    from actl.guards.g2_closure import _req_id_at_start

    assert _req_id_at_start(text, req_id) is expected


@pytest.mark.parametrize(
    "coverage",
    [
        "R10 -> x",
        "R1-2 -> x",
        "R1.2 | x",
        "R12: x",
    ],
)
def test_o1_block_rejects_longer_ids_that_share_prefix(tmp_path: Path, coverage: str) -> None:
    from actl.guards.g2_closure import run_g2_blocked_postcheck

    layout = _layout(tmp_path, coverage=coverage)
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
    assert res.exit_code == 1
    assert "not on coverage.md LHS" in (res.failing_line or "")


@pytest.mark.parametrize(
    "coverage",
    [
        "R1 -> x",
        "R1: x",
        "R1 | x",
    ],
)
def test_o1_block_accepts_exact_requirement_id_on_lhs(tmp_path: Path, coverage: str) -> None:
    from actl.guards.g2_closure import run_g2_blocked_postcheck

    layout = _layout(tmp_path, coverage=coverage)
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
