"""Fail-closed oracle staging when the stage dir is missing or not removed."""
from __future__ import annotations

import hashlib
import re
import types
from pathlib import Path

import pytest

import actl.stage as stage_mod
from actl.stage import (
    OracleStageError,
    list_staged_scripts,
    stage_dir_for,
    stage_oracle_proofs,
)


def _full_proxy(mod: object, **overrides: object) -> types.SimpleNamespace:
    payload = {key: value for key, value in vars(mod).items() if not str(key).startswith("__")}
    payload.update(overrides)
    return types.SimpleNamespace(**payload)


def _oracle_with_proof(tmp_path: Path) -> tuple[Path, Path]:
    worktree = tmp_path / "wt"
    worktree.mkdir()
    oracle = tmp_path / "oracle"
    proofs = oracle / "proofs"
    proofs.mkdir(parents=True)
    (proofs / "01_public.sh").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    (oracle / "probe.sh").write_text("#!/bin/sh\necho probe\n", encoding="utf-8")
    return oracle, worktree


def test_list_staged_scripts_missing_dir_raises(tmp_path: Path) -> None:
    missing = tmp_path / "no-such-stage"
    with pytest.raises(OracleStageError, match=re.escape(str(missing))):
        list_staged_scripts(missing)


def test_list_staged_scripts_empty_dir_returns_empty(tmp_path: Path) -> None:
    stage_dir = tmp_path / "stage"
    stage_dir.mkdir()
    assert list_staged_scripts(stage_dir) == []


def test_list_staged_scripts_lexical_proofs_then_probe(tmp_path: Path) -> None:
    stage_dir = tmp_path / "stage"
    proofs = stage_dir / "proofs"
    proofs.mkdir(parents=True)
    (proofs / "b.sh").write_text("#!/bin/sh\necho b\n", encoding="utf-8")
    (proofs / "a.sh").write_text("#!/bin/sh\necho a\n", encoding="utf-8")
    (stage_dir / "probe.sh").write_text("#!/bin/sh\necho probe\n", encoding="utf-8")
    assert list_staged_scripts(stage_dir) == [
        proofs / "a.sh",
        proofs / "b.sh",
        stage_dir / "probe.sh",
    ]


def test_stage_oracle_proofs_raises_when_stale_dir_not_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    oracle, worktree = _oracle_with_proof(tmp_path)
    stage_dir = stage_dir_for(worktree)
    stage_dir.mkdir(parents=True)
    (stage_dir / "stale").write_text("old", encoding="utf-8")

    def noop_rmtree(*_args, **_kwargs):
        return None

    monkeypatch.setattr(stage_mod, "shutil", _full_proxy(stage_mod.shutil, rmtree=noop_rmtree))
    with pytest.raises(OracleStageError, match=re.escape(str(stage_dir))):
        stage_oracle_proofs(oracle, worktree)
    assert (stage_dir / "stale").is_file()


def test_stage_oracle_proofs_replaces_stale_dir(tmp_path: Path) -> None:
    oracle, worktree = _oracle_with_proof(tmp_path)
    stage_dir = stage_dir_for(worktree)
    stage_dir.mkdir(parents=True)
    (stage_dir / "stale").write_text("old", encoding="utf-8")
    out_dir = stage_oracle_proofs(oracle, worktree)
    assert out_dir == stage_dir
    assert not (out_dir / "stale").exists()
    assert (out_dir / "proofs" / "01_public.sh").is_file()
    assert (out_dir / "probe.sh").is_file()


def test_run_o1_oracle_stage_error_is_failing_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import actl.verify as verify_mod

    oracle = tmp_path / "oracle"
    oracle.mkdir()
    worktree = tmp_path / "wt"
    worktree.mkdir()

    def boom(*_args, **_kwargs):
        raise OracleStageError(f"missing {worktree}.oracle-stage")

    monkeypatch.setattr(verify_mod.oracle_stage, "staged_oracle", boom)
    results = verify_mod.run_o1(oracle, worktree)
    assert len(results) == 1
    step = results[0]
    assert step.id == "O1:stage"
    assert step.cmd == "stage"
    assert step.exit_code == 1
    assert step.output_sha256 == hashlib.sha256(b"").hexdigest()
    assert step.failing_line is not None
    assert step.failing_line.startswith("FAIL:")
    assert "oracle staging failed" in step.failing_line
