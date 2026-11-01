"""G1: oracle manifest integrity."""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from actl.hashing import manifest_sha256
from actl.layout import Layout
from actl.schemas import StepResult
from actl.seq import read_state


def _empty_sha() -> str:
    return hashlib.sha256(b"").hexdigest()


def run_g1(layout: Layout, tag: str) -> StepResult:
    t0 = time.monotonic()
    state = read_state(layout, tag)
    contract_name = state["active_contract"]
    oracle_name = state["active_oracle"]
    contract_path = layout.sprint_dir(tag) / contract_name
    oracle_dir = layout.sprint_dir(tag) / oracle_name
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    expected = contract["oracle"]["manifest_sha256"]
    actual = manifest_sha256(oracle_dir)
    duration_ms = int((time.monotonic() - t0) * 1000)
    if actual != expected:
        return StepResult(
            id="G1",
            cmd="manifest_sha256",
            exit_code=3,
            output_sha256=_empty_sha(),
            duration_ms=duration_ms,
            failing_line="Oracle manifest digest mismatch: integrity_mismatch",
        )
    return StepResult(
        id="G1",
        cmd="manifest_sha256",
        exit_code=0,
        output_sha256=hashlib.sha256(actual.encode()).hexdigest(),
        duration_ms=duration_ms,
        failing_line=None,
    )
