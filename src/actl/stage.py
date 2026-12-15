"""Out-of-tree oracle staging helpers for O1 (S1-R4)."""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import Iterator
from contextlib import contextmanager


class OracleStageError(RuntimeError):
    """Oracle staging directory is missing or was not removed."""


def stage_dir_for(worktree: Path) -> Path:
    worktree = Path(worktree)
    return worktree.parent / f"{worktree.name}.oracle-stage"


def stage_oracle_proofs(oracle_dir: Path, worktree: Path) -> Path:
    """Copy only proofs/*.sh and probe.sh into sibling staging dir; set modes."""
    oracle_dir = Path(oracle_dir)
    worktree = Path(worktree)
    stage_dir = stage_dir_for(worktree)
    if stage_dir.exists():
        shutil.rmtree(stage_dir, ignore_errors=True)
        if stage_dir.exists():
            raise OracleStageError(f"oracle staging dir not removed: {stage_dir}")
    stage_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(stage_dir, 0o750)

    proofs_src = oracle_dir / "proofs"
    proofs_dst = stage_dir / "proofs"
    proofs_dst.mkdir(parents=True, exist_ok=True)
    os.chmod(proofs_dst, 0o750)

    if proofs_src.is_dir():
        for script in sorted(proofs_src.glob("*.sh")):
            if not script.is_file():
                continue
            dest = proofs_dst / script.name
            shutil.copy2(script, dest)
            os.chmod(dest, 0o550)

    probe = oracle_dir / "probe.sh"
    if probe.is_file():
        dest = stage_dir / "probe.sh"
        shutil.copy2(probe, dest)
        os.chmod(dest, 0o550)

    return stage_dir


def cleanup_stage(stage_dir: Path | None, *extra_dirs: Path | None) -> None:
    if stage_dir is not None:
        shutil.rmtree(stage_dir, ignore_errors=True)
    for d in extra_dirs:
        if d is not None:
            shutil.rmtree(d, ignore_errors=True)


@contextmanager
def staged_oracle(oracle_dir: Path, worktree: Path) -> Iterator[tuple[Path, Path, Path]]:
    """Yield (stage_dir, throwaway_home, throwaway_tmpdir); always cleans up."""
    home = Path(tempfile.mkdtemp(prefix="actl-o1-home-"))
    tmp = Path(tempfile.mkdtemp(prefix="actl-o1-tmp-"))
    stage_dir: Path | None = None
    try:
        stage_dir = stage_oracle_proofs(oracle_dir, worktree)
        yield stage_dir, home, tmp
    finally:
        cleanup_stage(stage_dir, home, tmp)


def list_staged_scripts(stage_dir: Path) -> list[Path]:
    """Return proofs/*.sh in lexical order, then probe.sh if present."""
    if not stage_dir.is_dir():
        raise OracleStageError(f"oracle staging dir missing: {stage_dir}")
    scripts: list[Path] = []
    proofs = stage_dir / "proofs"
    if proofs.is_dir():
        scripts.extend(sorted(p for p in proofs.glob("*.sh") if p.is_file()))
    probe = stage_dir / "probe.sh"
    if probe.is_file():
        scripts.append(probe)
    return scripts
