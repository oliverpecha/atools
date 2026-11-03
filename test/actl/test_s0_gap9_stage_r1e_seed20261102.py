# Authored-by: Grok (Cursor Auto), T1 R11, Reviewed-by: pending
"""Gap9 killing tests for actl.stage mutants (agent r1e, seed 20261102)."""
from __future__ import annotations

import shutil
import types
from pathlib import Path

import pytest

from actl.stage import cleanup_stage, stage_dir_for, stage_oracle_proofs
import actl.stage as stage_mod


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
    script = proofs / "01_public.sh"
    script.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    (oracle / "probe.sh").write_text("#!/bin/sh\necho probe\n", encoding="utf-8")
    return oracle, worktree


def test_cleanup_stage_still_removes_extra_when_stage_rmtree_is_noisy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # stage.py:51 site 1/1 ignore_errors=True -> False
    stage_dir = tmp_path / "stage"
    stage_dir.mkdir()
    (stage_dir / "stale").write_text("old", encoding="utf-8")
    extra = tmp_path / "home"
    extra.mkdir()
    (extra / "f").write_text("x", encoding="utf-8")
    real_rmtree = shutil.rmtree

    def fake_rmtree(path, ignore_errors=False, **kwargs):
        if not ignore_errors:
            raise OSError("simulated rmtree failure")
        real_rmtree(path, ignore_errors=True, **kwargs)

    monkeypatch.setattr(stage_mod, "shutil", _full_proxy(stage_mod.shutil, rmtree=fake_rmtree))
    cleanup_stage(stage_dir, extra)
    assert not extra.exists()
    assert not stage_dir.exists()


def test_stage_oracle_proofs_completes_when_worktree_parent_exists(tmp_path: Path) -> None:
    oracle, worktree = _oracle_with_proof(tmp_path)
    stage_dir = stage_oracle_proofs(oracle, worktree)
    assert stage_dir == stage_dir_for(worktree)
    assert (stage_dir / "proofs" / "01_public.sh").is_file()
    assert (stage_dir / "probe.sh").is_file()
    assert worktree.parent.is_dir()
