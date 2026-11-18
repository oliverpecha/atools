# Authored-by: Grok (Cursor Auto), T1 R12, Reviewed-by: pending
"""Killing tests for actl.stage census mutants (seed 20261102, agent r2g)."""
from __future__ import annotations

import shutil
import types
from pathlib import Path

import pytest

from actl.stage import stage_oracle_proofs, stage_dir_for
import actl.stage as stage_mod


def _full_proxy(mod: object, **overrides: object) -> types.SimpleNamespace:
    payload = {key: value for key, value in vars(mod).items() if not str(key).startswith("__")}
    payload.update(overrides)
    return types.SimpleNamespace(**payload)


def test_stage_oracle_proofs_rmtree_ignores_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # stage.py:23 ignore_errors=True -> False
    worktree = tmp_path / "wt"
    worktree.mkdir()
    stage_dir = stage_dir_for(worktree)
    stage_dir.mkdir(parents=True)
    oracle = tmp_path / "oracle"
    proofs = oracle / "proofs"
    proofs.mkdir(parents=True)
    (proofs / "01_public.sh").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    (oracle / "probe.sh").write_text("#!/bin/sh\necho probe\n", encoding="utf-8")

    real_rmtree = shutil.rmtree

    def fake_rmtree(path, ignore_errors=False, **kwargs):
        if not ignore_errors:
            raise OSError("simulated rmtree permission failure")
        real_rmtree(path, ignore_errors=True, **kwargs)

    monkeypatch.setattr(stage_mod, "shutil", _full_proxy(stage_mod.shutil, rmtree=fake_rmtree))
    out_dir = stage_oracle_proofs(oracle, worktree)
    assert out_dir == stage_dir
    assert (out_dir / "proofs" / "01_public.sh").is_file()
