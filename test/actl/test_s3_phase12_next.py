"""Stage 3-D regression tests for phase12 qualify/lock CLI commands (S3-R3)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

import actl.next_rules.phase12 as phase12
from actl.next import decide_next
from actl.seq import update_state


def _load_create_draft_sprint():
    helper_path = Path(__file__).with_name("test_s2_next_rules.py")
    spec = importlib.util.spec_from_file_location("_s2_next_rules_helper", helper_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod._create_draft_sprint


def test_s3d_phase12_emits_qualify_and_lock_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ACTL_TODAY", "2026-12-25")
    create_draft_sprint = _load_create_draft_sprint()
    layout, tag = create_draft_sprint(tmp_path)
    update_state(layout, tag, {
        "active_spec": "spec-001.md",
        "active_solution_key": "solution_key-002.patch",
        "active_oracle_draft": "oracle-draft-003",
    })

    r_qual = phase12.evaluate(layout, tag)
    assert r_qual is not None
    assert r_qual["action"] == "ready_for_qualification"
    assert r_qual["command"] == f"actl qualify --sprint {tag}"
    assert decide_next(layout, tag)["command"] == f"actl qualify --sprint {tag}"

    (layout.sprint_dir(tag) / "qualification-004.json").write_text("{}", encoding="utf-8")
    arch_out = layout.outbox(tag, "architect")
    arch_out.mkdir(parents=True, exist_ok=True)
    (arch_out / "oracle-decision.json").write_text(
        json.dumps({"decision": "lock_oracle", "feedback": None}),
        encoding="utf-8",
    )
    r_lock = phase12.evaluate(layout, tag)
    assert r_lock is not None
    assert r_lock["action"] == "qualify_lock"
    assert r_lock["command"] == f"actl lock --sprint {tag}"
    assert decide_next(layout, tag)["command"] == f"actl lock --sprint {tag}"
