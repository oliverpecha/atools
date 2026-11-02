# Authored-by: Grok (Cursor Auto), R7, Reviewed-by: pending (independent GPT/Claude review required)
"""Hermetic tests that pass on the unmutated merged tree and fail under listed mutants."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

_SAVED_PATH = list(sys.path)
_SRC = str(Path(__file__).resolve().parents[2] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from actl.envelope import FileBlock, Hunk, PatchBlock  # noqa: E402
from actl.layout import Layout  # noqa: E402
from actl.next_rules import phase12, phase3  # noqa: E402
from actl import patchsynth, repair, replay, turns  # noqa: E402

sys.path[:] = _SAVED_PATH

TAG = "2026-01-02_gap7c"


def _layout(tmp_path: Path) -> Layout:
    lay = Layout(tmp_path / "g")
    lay.ensure_sprint_tree(TAG)
    return lay


def _write_state(lay: Layout, **extra: object) -> None:
    zero = {"curator": 0, "implementer": 0, "live": 0, "oracle": 0}
    st = {
        "active_contract": None,
        "active_oracle": None,
        "active_oracle_draft": None,
        "active_solution_key": None,
        "active_spec": None,
        "active_stage": None,
        "attempts": dict(zero),
        "closures_submitted": 0,
        "epoch": 1,
        "grants": dict(zero),
        "hard_caps_tripped": 0,
        "repo": lay.repo,
        "run_id": "run-gap7c000001",
        "seq": 0,
        "sprint_tag": TAG,
        "status": "draft",
        "tmux_sessions": [],
    }
    st.update(extra)
    lay.state_file(TAG).write_text(json.dumps(st) + "\n", encoding="utf-8")


def _review_state(lay: Layout) -> None:
    _write_state(
        lay,
        active_spec="spec-001.md",
        active_solution_key="solution_key-002.patch",
        active_oracle_draft="oracle-draft-003",
        active_oracle=None,
        active_contract=None,
    )
    (lay.sprint_dir(TAG) / "qualification-004.json").write_text("{}\n", encoding="utf-8")


def test_gap7_phase12_and_fresh_draft_guard_does_not_demote_partial_key_intake(tmp_path):
    """Kills phase12.py:169 and->or (also 172 not-del on the same gate)."""
    lay = _layout(tmp_path)
    _write_state(lay, active_spec="spec-001.md", active_solution_key=None)
    (lay.sprint_dir(TAG) / "sprint.toml").write_text(
        'spec_source = "imported"\n', encoding="utf-8"
    )
    out = lay.outbox(TAG, "architect")
    (out / "solution_key.patch").write_text("diff\n", encoding="utf-8")
    got = phase12.evaluate(lay, TAG)
    assert got is not None
    assert got["action"] == "promote_architect"


def test_gap7_phase12_eq_requires_architect_review_purpose_not_intake(tmp_path):
    """Kills phase12.py:250 ==->!=."""
    lay = _layout(tmp_path)
    _review_state(lay)
    t1 = lay.turns_dir(TAG) / "architect-1"
    t1.mkdir()
    (t1 / "bundle.json").write_text(
        json.dumps({"purpose": "architect-intake"}), encoding="utf-8"
    )
    got = phase12.evaluate(lay, TAG)
    assert got is not None
    assert got["action"] == "bundle_architect_review"


def test_gap7_phase12_not_deleted_skips_nondirs_when_scanning_review_turns(tmp_path):
    """Kills phase12.py:245 not->(deleted)."""
    lay = _layout(tmp_path)
    _review_state(lay)
    turns_dir = lay.turns_dir(TAG)
    (turns_dir / "architect-1").write_text("not-a-dir\n", encoding="utf-8")
    for n in (2, 3):
        td = turns_dir / f"architect-{n}"
        td.mkdir()
        (td / "bundle.json").write_text(
            json.dumps({"purpose": "architect-review"}), encoding="utf-8"
        )
    got = phase12.evaluate(lay, TAG)
    assert got is not None
    assert got["action"] == "unpack_architect_review"


def test_gap7_phase12_const_picks_latest_review_turn_not_second_to_last(tmp_path):
    """Kills phase12.py:254 1->2 (review_turns[-1])."""
    lay = _layout(tmp_path)
    _review_state(lay)
    t1 = lay.turns_dir(TAG) / "architect-1"
    t1.mkdir()
    (t1 / "bundle.json").write_text(
        json.dumps({"purpose": "architect-review"}), encoding="utf-8"
    )
    (t1 / "unpack.json").write_text(json.dumps({"ok": True}), encoding="utf-8")
    t2 = lay.turns_dir(TAG) / "architect-2"
    t2.mkdir()
    (t2 / "bundle.json").write_text(
        json.dumps({"purpose": "architect-review"}), encoding="utf-8"
    )
    got = phase12.evaluate(lay, TAG)
    assert got is not None
    assert got["action"] == "unpack_architect_review"


def test_gap7_phase3_and_skips_unparsed_implementer_workspace_names(tmp_path):
    """Kills phase3.py:43 and->or in _last_ws_seq."""
    lay = _layout(tmp_path)
    ws = lay.root / "sprints" / lay.repo / TAG / "workspaces"
    (ws / "implementer-010").mkdir()
    (ws / "implementer-not-a-seq").mkdir()
    assert phase3._last_ws_seq(lay, TAG) == 10


def test_gap7_phase3_lost_session_probe_returns_false_not_true():
    """Kills phase3.py:53 False->True when info['lost'] is set."""
    assert phase3._session_running("sess-gap7", lambda _n: {"lost": True}) is False


def test_gap7_phase3_red_exit_code_one_retries_not_initial_dispatch(tmp_path):
    """Kills phase3.py:219 1->2 (exit_code == 1)."""
    lay = _layout(tmp_path)
    (lay.sprint_dir(TAG) / "sprint.toml").write_text(
        "[max_attempts]\nimplementer = 4\n", encoding="utf-8"
    )
    _write_state(
        lay,
        active_stage="implementer",
        status="running",
        attempts={"curator": 0, "implementer": 1, "live": 0, "oracle": 0},
        tmux_sessions=[],
    )
    runs = lay.runs_dir(TAG)
    (runs / "verification-007.json").write_text(
        json.dumps(
            {
                "kind": "verification",
                "seq": 7,
                "parent": "closure-006.json",
                "exit_code": 1,
                "failing_step": "G3",
                "stage": "offline",
            }
        ),
        encoding="utf-8",
    )
    got = phase3.evaluate(lay, TAG, session_probe=lambda _n: False)
    assert got is not None
    assert got["action"] == "dispatch"
    assert got["reason"] == "Retry implementer attempt after red verification"


def test_gap7_patchsynth_subseq_end_line_is_k_minus_one():
    """Kills patchsynth.py:193 1->2 (end_line = k - 1)."""
    hay = "aaa\nbbb\nccc\nddd\n"
    needle = "aaa\nccc\n"
    spans = patchsynth._line_subseq_spans(hay, needle)
    assert spans == [(0, 12)]
    start, end = spans[0]
    assert hay[start:end] == "aaa\nbbb\nccc\n"


def test_gap7_patchsynth_or_marks_proofs_sh_executable_without_oracle_prefix(tmp_path):
    """Kills patchsynth.py:316 or->and in FILE mode heuristic."""
    staging = tmp_path / "stg"
    err = patchsynth.synthesize(
        target_repo=tmp_path / "repo",
        sprint_dir=tmp_path / "sprint",
        base_sha="0" * 40,
        solution_key_sha256=None,
        file_blocks=[FileBlock(path="x/proofs/run.sh", body="#!/bin/sh\n", mode_exec=False)],
        patch_blocks=[],
        staging=staging,
    )
    assert err == []
    dest = staging / "x/proofs/run.sh"
    assert dest.is_file()
    assert stat.S_IMODE(dest.stat().st_mode) == 0o755


def _cp(args, rc=0, out="", err=""):
    return subprocess.CompletedProcess(list(args), rc, out, err)


def test_gap7_patchsynth_file_mutant_commit_uses_check_false(tmp_path, monkeypatch):
    """Kills patchsynth.py:373 False->True on solution_key baseline commit."""
    work = tmp_path / "work"

    def clone(_repo, _sha):
        work.mkdir(exist_ok=True)
        return work

    def git(_cwd, *args, check=True):
        if args and args[0] == "commit":
            if check:
                raise subprocess.CalledProcessError(1, ["git", *args], stderr="commit-fail")
            return _cp(args, rc=1, err="commit-fail")
        return _cp(args, rc=0)

    monkeypatch.setattr(patchsynth, "_clone_at", clone)
    monkeypatch.setattr(patchsynth, "_git", git)
    monkeypatch.setattr(patchsynth, "_git_apply_check", lambda *_a, **_k: _cp(["git"], rc=0))
    monkeypatch.setattr(patchsynth, "_find_solution_key", lambda *_a, **_k: tmp_path / "k.patch")
    err = patchsynth.synthesize(
        target_repo=tmp_path / "repo",
        sprint_dir=tmp_path / "sprint",
        base_sha="0" * 40,
        solution_key_sha256="ab" * 32,
        file_blocks=[
            FileBlock(path="oracle-draft/mutants/x.patch", body="diff --git a/a b/a\n")
        ],
        patch_blocks=[],
        staging=tmp_path / "stg",
    )
    assert err == []


def test_gap7_patchsynth_patch_mutant_commit_uses_check_false(tmp_path, monkeypatch):
    """Kills patchsynth.py:441 False->True on PATCH-path solution_key commit."""
    n = {"i": 0}

    def clone(_repo, _sha):
        n["i"] += 1
        w = tmp_path / f"clone-{n['i']}"
        w.mkdir()
        (w / "a.txt").write_text("hello\n", encoding="utf-8")
        return w

    def git(_cwd, *args, check=True):
        if args and args[0] == "commit":
            if check:
                raise subprocess.CalledProcessError(1, ["git", *args], stderr="commit-fail")
            return _cp(args, rc=1, err="commit-fail")
        return _cp(args, rc=0)

    monkeypatch.setattr(patchsynth, "_clone_at", clone)
    monkeypatch.setattr(patchsynth, "_git", git)
    monkeypatch.setattr(patchsynth, "_git_diff", lambda _w: "diff --git a/a.txt b/a.txt\n")
    monkeypatch.setattr(patchsynth, "_git_apply_check", lambda *_a, **_k: _cp(["git"], rc=0))
    monkeypatch.setattr(patchsynth, "_check_symlink_segments", lambda *_a, **_k: None)
    monkeypatch.setattr(patchsynth, "_find_solution_key", lambda *_a, **_k: tmp_path / "k.patch")
    err = patchsynth.synthesize(
        target_repo=tmp_path / "repo",
        sprint_dir=tmp_path / "sprint",
        base_sha="0" * 40,
        solution_key_sha256="ab" * 32,
        file_blocks=[],
        patch_blocks=[
            PatchBlock(
                out="oracle-draft/mutants/x.patch",
                file="a.txt",
                hunks=[Hunk(search="hello\n", replace="hello world\n")],
            )
        ],
        staging=tmp_path / "stg",
    )
    assert err == []


def test_gap7_repair_bundle_sha_prefix_is_eight_hex_chars():
    """Kills repair.py:15 8->9."""
    text = repair.build_repair_prompt(
        "architect-1", "architect-intake", TAG, "0123456789abcdef" * 4, []
    )
    assert '<<<END_RESPONSE bundle="01234567">>>' in text
    assert 'bundle="012345678"' not in text


def test_gap7_repair_error_enumeration_starts_at_one_not_two():
    """Kills repair.py:22 1->2."""
    text = repair.build_repair_prompt(
        "architect-1",
        "architect-intake",
        TAG,
        "aa" * 32,
        [{"code": "E_TOML", "path": "x", "message": "bad"}],
    )
    assert "1. E_TOML" in text
    assert "2. E_TOML" not in text


def test_gap7_repair_and_omits_detail_when_detail_is_none():
    """Kills repair.py:30 and->or (None or str(None) would emit 'None')."""
    text = repair.build_repair_prompt(
        "architect-1",
        "architect-intake",
        TAG,
        "aa" * 32,
        [{"code": "E_TOML", "path": "x", "message": "bad", "detail": None}],
    )
    assert "\nNone\n" not in text
    assert "detail:" not in text


def test_gap7_repair_not_in_search_emits_placeholder_when_detail_lacks_search():
    """Kills repair.py:40 not->(deleted)."""
    text = repair.build_repair_prompt(
        "architect-1",
        "architect-intake",
        TAG,
        "aa" * 32,
        [
            {
                "code": "E_SEARCH_NOMATCH",
                "path": "api/users.py",
                "message": "no match",
                "detail": "nearest line 4",
            }
        ],
    )
    assert "SEARCH:" in text
    assert "(see detail)" in text


def test_gap7_replay_executable_default_is_false_not_true():
    """Kills replay.py:76 False->True default for missing executable."""
    stored = [{"path": "a", "sha256": "b", "executable": False}]
    replayed = [{"path": "a", "sha256": "b"}]
    assert replay._cmp_outputs(stored, replayed) == []


def test_gap7_turns_or_rejects_non_string_or_invalid_tag():
    """Kills turns.py:27 or->and in _check_tag."""
    with pytest.raises(ValueError, match="Invalid sprint tag"):
        turns._check_tag("not-a-tag")
    with pytest.raises(ValueError, match="Invalid sprint tag"):
        turns._check_tag(None)  # type: ignore[arg-type]


def test_gap7_turns_mkdir_exist_ok_true_when_turns_dir_already_present(tmp_path):
    """Kills turns.py:53 True->False (exist_ok)."""
    lay = _layout(tmp_path)
    assert lay.turns_dir(TAG).is_dir()
    n, path = turns.allocate_turn(lay, TAG, "architect")
    assert n == 1
    assert path == lay.turns_dir(TAG) / "architect-1"
    assert path.is_dir()
