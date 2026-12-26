"""Pytest wrapper so the hermetic G0.5 Rust drift suite runs under pytest."""

from __future__ import annotations

import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SUITE = REPO_ROOT / "tests" / "bash" / "test_abash_rust_drift.sh"


def test_abash_rust_drift_suite() -> None:
    proc = subprocess.run(
        ["bash", str(SUITE)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "0 Failed" in proc.stdout
