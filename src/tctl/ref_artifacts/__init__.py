"""Dogfood reference artifacts compiled through tctl.compiler."""
from __future__ import annotations

from pathlib import Path
from typing import Dict, Optional, Union

from tctl.compiler import CompileResult, compile_view

PACKAGE_DIR = Path(__file__).resolve().parent
DRIFT_BOARD_SOURCE = PACKAGE_DIR / "drift_board.tsx"
WATCHDOG_MATRIX_SOURCE = PACKAGE_DIR / "watchdog_matrix.tsx"

ARTIFACT_SOURCES: Dict[str, Path] = {
    "drift_board": DRIFT_BOARD_SOURCE,
    "watchdog_matrix": WATCHDOG_MATRIX_SOURCE,
}

__all__ = [
    "ARTIFACT_SOURCES",
    "DRIFT_BOARD_SOURCE",
    "WATCHDOG_MATRIX_SOURCE",
    "compile_reference_artifacts",
]


def compile_reference_artifacts(
    *,
    root: Optional[Union[str, Path]] = None,
) -> Dict[str, CompileResult]:
    results: Dict[str, CompileResult] = {}
    for aid, source in ARTIFACT_SOURCES.items():
        results[aid] = compile_view(aid, source, root=root)
    return results
