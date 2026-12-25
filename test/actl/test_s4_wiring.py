"""ACTL_v2-S4-E1a: escalation, blocked gate, amend freeze, sandbox, Invariant F."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path

import pytest

from actl import cmd_sprint
from actl.escalation import (
    apply_resolution,
    emit_escalation,
    enforce_family_diversity,
    record_session_row,
    update_scope_fast_path,
)
from actl.layout import Layout
from actl.routing import route
from actl.seq import read_state
from actl.session import start_session
from actl.sprint import SESSIONS_HEADER

TAG = "2026-12-25_s4wire"
BASE = "a" * 40


def _sprint_toml(status: str = "frozen") -> str:
    live = 'live_run = "none"\n' if status == "frozen" else ""
    return (
        f'sprint_tag = "{TAG}"\n'
        f'base_sha = "{BASE}"\n'
        'repo = "target-repo"\n'
        f'status = "{status}"\n'
        'spec_source = "imported"\n'
        "after = []\n"
        f"{live}"
        'approval_live_run = "architect"\n'
        'solution_key_exposure = "hidden"\n'
        "owner_review_triggers = []\n"
        "min_attempts_before_block = 2\n"
        "max_epochs = 3\n"
        'repo_test_cmd = "true"\n'
        "\n[max_attempts]\noracle = 3\nimplementer = 2\nlive = 2\ncurator = 2\n"
        '\n[hard_cap.implementer]\nwall_clock = "45m"\n'
    )


def _state(**over: object) -> dict:
    doc = {
        "run_id": "run-s4wire00001",
        "sprint_tag": TAG,
        "repo": "target-repo",
        "seq": 5,
        "epoch": 1,
        "status": "running",
        "active_stage": "implementer",
        "active_spec": "spec-001.md",
        "active_solution_key": None,
        "active_oracle_draft": None,
        "active_oracle": "oracle-003",
        "active_contract": "contract-005.json",
        "attempts": {"oracle": 1, "implementer": 2, "live": 1, "curator": 0},
        "closures_submitted": 2,
        "hard_caps_tripped": 0,
        "grants": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "tmux_sessions": [],
    }
    doc.update(over)
    return doc


def _layout(tmp_path: Path, *, status: str = "frozen", **state_over: object) -> Layout:
    lay = Layout(tmp_path / "g")
    lay.ensure_sprint_tree(TAG)
    sdir = lay.sprint_dir(TAG)
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "sprint.toml").write_text(_sprint_toml(status), encoding="utf-8")
    (sdir / "spec-001.md").write_text("# spec\n", encoding="utf-8")
    oracle = sdir / "oracle-003"
    (oracle / "proofs").mkdir(parents=True)
    (oracle / "mutants").mkdir(parents=True)
    (oracle / "proofs" / "01.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (oracle / "probe.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (oracle / "mutants" / "m.patch").write_text("diff\n", encoding="utf-8")
    (oracle / "solution_key.patch").write_text("diff\n", encoding="utf-8")
    (oracle / "scope.txt").write_text("ALLOW: src/**\n", encoding="utf-8")
    (sdir / "qualification-004.json").write_text(
        json.dumps(
            {
                "kind": "qualification",
                "seq": 4,
                "parent": None,
                "id": "qualification-004",
                "oracle": "oracle-003",
                "spec": "spec-001.md",
                "base_sha": BASE,
                "manifest_sha256": "b" * 64,
                "null_base": True,
                "solution_key_guards": True,
                "solution_key_green": True,
                "solution_key_repo_test": True,
                "mutants": [],
                "diagnostic_case": "none",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (sdir / "contract-005.json").write_text(
        json.dumps({"kind": "contract", "seq": 5, "id": "contract-005", "base_sha": BASE}) + "\n",
        encoding="utf-8",
    )
    lay.state_file(TAG).write_text(json.dumps(_state(**state_over)) + "\n", encoding="utf-8")
    lay.sessions_file(TAG).write_text(SESSIONS_HEADER, encoding="utf-8")
    (lay.runs_dir(TAG) / "seq.highwater").write_text("5\n", encoding="utf-8")
    return lay


def test_grant_attempts_resolution(tmp_path: Path) -> None:
    lay = _layout(tmp_path)
    rec = emit_escalation(lay, TAG, "attempts_exhausted", "implementer")
    assert rec["trigger"] == "attempts_exhausted"
    assert "grant_attempts" in rec["legal_actions"]
    apply_resolution(
        lay,
        TAG,
        f"{rec['id']}.json",
        {"by": "architect", "action": "grant_attempts", "attempts_granted": {"stage": "implementer", "n": 2}},
    )
    st = read_state(lay, TAG)
    assert st["grants"]["implementer"] == 2
    assert st["status"] == "running"


def test_update_scope_fast_path_preserves_live_attempts(tmp_path: Path) -> None:
    lay = _layout(tmp_path)
    before_live = read_state(lay, TAG)["attempts"]["live"]
    rec = emit_escalation(lay, TAG, "blocked", "implementer")
    apply_resolution(
        lay,
        TAG,
        f"{rec['id']}.json",
        {"by": "architect", "action": "update_scope", "attempts_granted": None},
        new_scope_text="ALLOW: src/**\nALLOW: api/index.py\n",
    )
    st = read_state(lay, TAG)
    assert st["epoch"] == 2
    assert st["attempts"]["live"] == before_live
    assert st["attempts"]["implementer"] == 0
    minted = json.loads((lay.runs_dir(TAG) / f"{rec['id']}.json").read_text(encoding="utf-8"))
    assert minted["minted_contract"]
    new_oracle = lay.sprint_dir(TAG) / st["active_oracle"]
    assert (new_oracle / "scope.txt").read_text(encoding="utf-8").startswith("ALLOW: src/**")
    assert (new_oracle / "solution_key.patch").read_text(encoding="utf-8") == "diff\n"


def test_reopen_oracle_and_owner_review_triggers(tmp_path: Path) -> None:
    lay = _layout(tmp_path)
    rec = emit_escalation(lay, TAG, "attempts_exhausted", "implementer")
    apply_resolution(
        lay,
        TAG,
        f"{rec['id']}.json",
        {"by": "architect", "action": "reopen_oracle"},
    )
    st = read_state(lay, TAG)
    assert st["epoch"] == 2
    assert st["active_stage"] == "oracle"

    lay2 = _layout(tmp_path / "own", attempts={"oracle": 3, "implementer": 1, "live": 0, "curator": 0})
    (lay2.sprint_dir(TAG) / "sprint.toml").write_text(
        _sprint_toml("frozen").replace("owner_review_triggers = []", 'owner_review_triggers = ["waive_mutant"]'),
        encoding="utf-8",
    )
    rec2 = emit_escalation(lay2, TAG, "attempts_exhausted", "oracle")
    held = apply_resolution(
        lay2,
        TAG,
        f"{rec2['id']}.json",
        {"by": "architect", "action": "waive_mutant", "owner_countersign": None},
    )
    assert held["to"] == "owner"
    assert read_state(lay2, TAG)["status"] == "hold"


def test_blocked_claim_threshold(tmp_path: Path) -> None:
    sprint = {
        "min_attempts_before_block": 2,
        "max_epochs": 3,
        "max_attempts": {"implementer": 2},
        "owner_review_triggers": [],
    }
    low = route("blocked", "implementer", sprint, {"closures_submitted": 1, "epoch": 1})
    assert low.status == "running"
    assert low.legal_actions == ()
    high = route("blocked", "implementer", sprint, {"closures_submitted": 2, "epoch": 1})
    assert high.status == "hold"
    assert "update_scope" in high.legal_actions


def test_sprint_amend_frozen_guard(tmp_path: Path) -> None:
    lay = _layout(tmp_path, status="draft")
    args = argparse.Namespace(sprint_tag=TAG, sets=["min_attempts_before_block=3"], json=False)
    assert cmd_sprint.handler_amend(args, lay) == 0

    frozen = _layout(tmp_path / "fr", status="frozen")
    with pytest.raises(Exception):
        cmd_sprint.handler_amend(args, frozen)

    rec = emit_escalation(frozen, TAG, "blocked", "implementer")
    apply_resolution(
        frozen,
        TAG,
        f"{rec['id']}.json",
        {"by": "architect", "action": "update_scope"},
        new_scope_text="ALLOW: src/**\nALLOW: lib.py\n",
    )
    assert read_state(frozen, TAG)["epoch"] == 2
    assert cmd_sprint.handler_amend(args, frozen) == 0


def test_start_session_sandbox_and_session_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "g"
    ws = root / "sprints" / "target-repo" / TAG / "workspaces" / "implementer-001"
    inbox = root / "sprints" / "target-repo" / TAG / "mailboxes" / "implementer" / "inbox"
    outbox = root / "sprints" / "target-repo" / TAG / "mailboxes" / "implementer" / "outbox"
    profile = root / "profiles" / "implementer"
    for p in (ws, inbox, outbox, profile):
        p.mkdir(parents=True)
    seen: list[list[str]] = []
    seen_env: list[dict[str, str]] = []

    def fake_run(cmd, **kwargs):
        seen.append(list(cmd))
        seen_env.append(dict(kwargs.get("env") or {}))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr("shutil.which", lambda name: f"/fake/bin/{name}")
    monkeypatch.setattr("actl.session.subprocess.run", fake_run)
    monkeypatch.delenv("ATOOLS_SESSION_DIR", raising=False)
    rc = start_session("impl-s4wire-001", ws, "implement the feature", engine="")
    assert rc == 0
    cmd = seen[0]
    assert "--sandbox-deny" in cmd and str(root) in cmd
    assert "--sandbox-ro" in cmd and str(inbox) in cmd
    assert "--sandbox-rw" in cmd and str(ws) in cmd and str(outbox) in cmd
    assert "--profile-home" in cmd and str(profile) in cmd
    expected = root / "sprints" / "target-repo" / TAG / "runs-sessions" / "implementer"
    assert seen_env[0].get("ATOOLS_SESSION_DIR") == str(expected)


def test_sessions_tsv_and_invariant_f(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lay = _layout(tmp_path)
    ledger = lay.runs_dir(TAG).parent / "runs-sessions" / "implementer"
    ledger.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(ledger))
    (ledger / "impl-xai.json").write_text(
        json.dumps({"resolved_engine": "grok", "resolved_model": "grok-4", "resolved_family": "xai"}) + "\n",
        encoding="utf-8",
    )
    lay.sessions_file(TAG).write_text(
        SESSIONS_HEADER + "1\tch-1\tchallenger\tgemini\tgem\tgoogle\t\t\t\t\t0\t\t\n",
        encoding="utf-8",
    )
    row = record_session_row(lay, TAG, seq=2, session="impl-xai", role="implementer", exit_code=0)
    assert row["model_family"] == "xai"
    enforce_family_diversity(lay, TAG, "implementer", "xai")
    text = lay.sessions_file(TAG).read_text(encoding="utf-8")
    assert "impl-xai" in text and "xai" in text

    (ledger / "impl-g.json").write_text(
        json.dumps({"resolved_engine": "agy", "resolved_model": "gemini", "resolved_family": "google"}) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(Exception):
        enforce_family_diversity(lay, TAG, "implementer", "google")
