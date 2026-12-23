# Authored-by: Grok (Cursor Auto), T1 R11, Reviewed-by: pending
"""Killing tests for promote.py CENSUS mutants (seed 20261102, agent r1f)."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from actl.hashing import canonical_json, file_sha256
from actl.layout import Layout
from actl.promote import (
    _copy_tree_modes,
    _stage_file,
    _write_sprint_toml,
    promote_role,
)
from actl.sprint import load_sprint_toml

TAG = "2026-11-02_r1f-prom"


def _state(**over: object) -> dict:
    doc: dict = {
        "run_id": "run-r1fpromote01",
        "sprint_tag": TAG,
        "repo": "target-repo",
        "seq": 0,
        "epoch": 1,
        "status": "draft",
        "active_stage": None,
        "active_spec": None,
        "active_solution_key": None,
        "active_oracle_draft": None,
        "active_oracle": None,
        "active_contract": None,
        "attempts": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "closures_submitted": 0,
        "hard_caps_tripped": 0,
        "grants": {"oracle": 0, "implementer": 0, "live": 0, "curator": 0},
        "tmux_sessions": [],
    }
    doc.update(over)
    return doc


def _sprint_toml_text() -> str:
    return (
        f'sprint_tag = "{TAG}"\n'
        'base_sha = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"\n'
        'repo = "target-repo"\n'
        'status = "draft"\n'
        'spec_source = "architect_qna"\n'
        "after = []\n"
        'approval_live_run = "owner"\n'
        'solution_key_exposure = "full"\n'
        "owner_review_triggers = []\n"
        "min_attempts_before_block = 2\n"
        "max_epochs = 3\n"
        'repo_test_cmd = "pytest -q"\n'
        "\n"
        "[max_attempts]\n"
        "oracle = 2\n"
        "implementer = 3\n"
        "live = 1\n"
        "curator = 1\n"
        "\n"
        "[hard_cap.implementer]\n"
        'wall_clock = "45m"\n'
        "turns = 60\n"
    )


def _layout(tmp_path: Path) -> Layout:
    layout = Layout(tmp_path / "graph")
    layout.ensure_sprint_tree(TAG)
    layout.state_file(TAG).write_bytes(canonical_json(_state()) + b"\n")
    layout.sprint_toml(TAG).write_text(_sprint_toml_text(), encoding="utf-8")
    return layout


def _write_oracle_draft(dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "probe.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (dest / "scope.txt").write_text("ALLOW: src/**\n", encoding="utf-8")
    proofs = dest / "proofs"
    proofs.mkdir()
    (proofs / "01.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")


def test_write_sprint_toml_emits_ordered_present_keys(tmp_path: Path) -> None:
    path = tmp_path / "sprint.toml"
    _write_sprint_toml(
        path,
        {"sprint_tag": TAG, "status": "draft", "max_epochs": 9, "zz_extra": True},
    )
    text = path.read_text(encoding="utf-8")
    assert 'sprint_tag = "2026-11-02_r1f-prom"' in text
    assert 'status = "draft"' in text
    assert "max_epochs = 9" in text
    assert "zz_extra = true" in text


def test_write_sprint_toml_emits_hard_cap_table_sections(tmp_path: Path) -> None:
    path = tmp_path / "sprint.toml"
    _write_sprint_toml(
        path,
        {
            "sprint_tag": TAG,
            "hard_cap": {
                "implementer": {"turns": 60, "wall_clock": "45m"},
            },
        },
    )
    text = path.read_text(encoding="utf-8")
    assert "[hard_cap.implementer]" in text
    assert "turns = 60" in text
    assert 'wall_clock = "45m"' in text
    assert "[hard_cap.skip_me]" not in text


def test_stage_file_replaces_dangling_symlink_with_regular_copy(tmp_path: Path) -> None:
    src = tmp_path / "src.md"
    src.write_text("# spec\n", encoding="utf-8")
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    dst = inbox / "spec-001.md"
    dst.symlink_to(tmp_path / "missing-target.md")
    _stage_file(src, dst, 0o440)
    assert dst.is_file()
    assert not dst.is_symlink()
    assert dst.read_text(encoding="utf-8") == "# spec\n"
    assert stat.S_IMODE(os.lstat(dst).st_mode) == 0o440
    assert not (tmp_path / "missing-target.md").exists()


def test_stage_file_creates_missing_parent_directories(tmp_path: Path) -> None:
    src = tmp_path / "src.md"
    src.write_text("body\n", encoding="utf-8")
    dst = tmp_path / "nested" / "inbox" / "spec-001.md"
    _stage_file(src, dst, 0o440)
    assert dst.is_file()
    assert dst.read_text(encoding="utf-8") == "body\n"


def test_promote_proposal_merges_new_nested_policy_table(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    outbox = layout.outbox(TAG, "architect")
    (outbox / "sprint-proposal.toml").write_text(
        "max_epochs = 99\n\n[extra_policy]\nfoo = \"bar\"\n",
        encoding="utf-8",
    )
    promote_role(layout, TAG, "architect")
    merged = load_sprint_toml(layout, TAG)
    assert merged["max_epochs"] == 99
    assert merged["repo"] == "target-repo"
    text = layout.sprint_toml(TAG).read_text(encoding="utf-8")
    assert "max_epochs = 99" in text


def test_promote_new_spec_mode_is_0o440_and_reused_false(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    spec = layout.outbox(TAG, "architect") / "spec-draft.md"
    spec.write_text("# Spec R1\n", encoding="utf-8")
    result = promote_role(layout, TAG, "architect")
    dest = layout.sprint_dir(TAG) / "spec-001.md"
    assert dest.is_file()
    assert dest.read_text(encoding="utf-8") == "# Spec R1\n"
    assert stat.S_IMODE(os.lstat(dest).st_mode) == 0o440
    spec_items = [p for p in result["promoted"] if p["kind"] == "spec"]
    assert spec_items[0]["reused"] is False
    assert spec_items[0]["id"] == "spec-001.md"
    meta = json.loads(
        (layout.sprint_dir(TAG) / "spec-001.md.meta.json").read_text(encoding="utf-8")
    )
    assert meta["sha256"] == file_sha256(spec)
    assert meta["parent"] is None


def test_promote_duplicate_spec_reused_true_same_seq(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    spec = layout.outbox(TAG, "architect") / "spec-draft.md"
    spec.write_text("# Spec same\n", encoding="utf-8")
    first = promote_role(layout, TAG, "architect")
    second = promote_role(layout, TAG, "architect")
    assert first["promoted"][0]["reused"] is False
    spec_items = [p for p in second["promoted"] if p["kind"] == "spec"]
    assert spec_items[0]["reused"] is True
    assert spec_items[0]["id"] == "spec-001.md"
    assert spec_items[0]["seq"] == 1
    assert second["active_spec"] == "spec-001.md"


def test_promote_new_solution_key_mode_0o440_reused_false(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    out = layout.outbox(TAG, "architect")
    (out / "spec-draft.md").write_text("# Spec\n", encoding="utf-8")
    (out / "solution_key.patch").write_text("diff --git a/x b/x\n", encoding="utf-8")
    result = promote_role(layout, TAG, "architect")
    dest = layout.sprint_dir(TAG) / "solution_key-002.patch"
    assert dest.is_file()
    assert dest.read_text(encoding="utf-8") == "diff --git a/x b/x\n"
    assert stat.S_IMODE(os.lstat(dest).st_mode) == 0o440
    key_items = [p for p in result["promoted"] if p["kind"] == "solution_key"]
    assert key_items[0]["reused"] is False
    assert result["active_solution_key"] == "solution_key-002.patch"


def test_promote_duplicate_solution_key_reused_true(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    out = layout.outbox(TAG, "architect")
    (out / "spec-draft.md").write_text("# Spec\n", encoding="utf-8")
    (out / "solution_key.patch").write_text("diff --git a/y b/y\n", encoding="utf-8")
    promote_role(layout, TAG, "architect")
    second = promote_role(layout, TAG, "architect")
    key_items = [p for p in second["promoted"] if p["kind"] == "solution_key"]
    assert key_items[0]["reused"] is True
    assert key_items[0]["id"] == "solution_key-002.patch"
    assert second["active_solution_key"] == "solution_key-002.patch"


def test_promote_new_oracle_draft_reused_false_and_modes(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    (layout.outbox(TAG, "architect") / "spec-draft.md").write_text("# S\n", encoding="utf-8")
    promote_role(layout, TAG, "architect")
    _write_oracle_draft(layout.outbox(TAG, "challenger") / "oracle-draft")
    result = promote_role(layout, TAG, "challenger")
    draft_items = [p for p in result["promoted"] if p["kind"] == "oracle-draft"]
    assert draft_items[0]["reused"] is False
    dest = layout.sprint_dir(TAG) / "oracle-draft-002"
    assert dest.is_dir()
    assert result["staged_to"] == str(dest)
    assert result["active_oracle_draft"] == "oracle-draft-002"
    assert stat.S_IMODE(os.lstat(dest / "probe.sh").st_mode) == 0o550
    assert stat.S_IMODE(os.lstat(dest / "scope.txt").st_mode) == 0o440
    assert stat.S_IMODE(os.lstat(dest / "proofs" / "01.sh").st_mode) == 0o550


def test_promote_duplicate_oracle_draft_reused_true(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    (layout.outbox(TAG, "architect") / "spec-draft.md").write_text("# S\n", encoding="utf-8")
    promote_role(layout, TAG, "architect")
    _write_oracle_draft(layout.outbox(TAG, "challenger") / "oracle-draft")
    promote_role(layout, TAG, "challenger")
    second = promote_role(layout, TAG, "challenger")
    draft_items = [p for p in second["promoted"] if p["kind"] == "oracle-draft"]
    assert draft_items[0]["reused"] is True
    assert draft_items[0]["id"] == "oracle-draft-002"
    assert second["active_oracle_draft"] == "oracle-draft-002"
    assert second["staged_to"] == str(layout.sprint_dir(TAG) / "oracle-draft-002")


def test_copy_tree_modes_regular_tree_probe_and_scope_modes(tmp_path: Path) -> None:
    src = tmp_path / "src"
    _write_oracle_draft(src)
    dst = tmp_path / "dst"
    _copy_tree_modes(src, dst)
    assert (dst / "scope.txt").read_text(encoding="utf-8") == "ALLOW: src/**\n"
    assert stat.S_IMODE(os.lstat(dst / "probe.sh").st_mode) == 0o550
    assert stat.S_IMODE(os.lstat(dst / "scope.txt").st_mode) == 0o440
