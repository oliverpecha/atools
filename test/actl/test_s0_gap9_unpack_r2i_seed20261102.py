# Authored-by: Grok (Cursor Auto), T1 R12, Reviewed-by: pending
"""Killing tests for unpack.py CENSUS rows assigned to r2i (seed 20261102).

Specifically kills:
- src/actl/unpack.py:431 (or -> and, site_index=98):
  EnvelopeError('E_SHELL_SYNTAX', ..., detail=chk.stderr or default)
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from actl.layout import Layout
from actl.seq import reconstruct
from actl.unpack import _postparse, unpack

TAG = "2026-11-02_r2i"


def _sprint(tmp_path: Path) -> tuple[Layout, str]:
    layout = Layout(tmp_path / "actl-root")
    layout.ensure_sprint_tree(TAG)
    reconstruct(layout, TAG)
    return layout, TAG


def _bundle_doc(purpose: str, turn_id: str, prefix: str = "abcd1234") -> dict[str, Any]:
    return {
        "turn_id": turn_id,
        "role": "challenger" if purpose == "challenger" else "architect",
        "purpose": purpose,
        "base_sha": "0" * 40,
        "solution_key_sha256": None,
        "files": [],
        "bundle_sha256": prefix + ("0" * 56),
    }


def test_unpack_shell_syntax_error_detail_kills_unpack_431_or_to_and(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills unpack.py:431 (or -> and, site_index=98).

    Line 431: detail=chk.stderr or default
    Mutant:   detail=chk.stderr and default

    When bash -n detects invalid parameter-expansion syntax, chk.stderr contains
    bash's error output (e.g. 'syntax error near then').
    Under Python boolean semantics, `chk.stderr or default` evaluates to chk.stderr,
    preserving the shell diagnostic message.
    Under the mutant `chk.stderr and default`, it evaluates to `default` ('if [[ then'),
    completely dropping bash's diagnostic error text.

    Tested via public unpack() entry point as requested in prompt.
    """
    monkeypatch.setenv("LC_ALL", "C")
    layout, tag = _sprint(tmp_path)
    tid = "t_bad_sh"
    turn_dir = layout.turns_dir(tag) / tid
    turn_dir.mkdir(parents=True, exist_ok=True)
    meta = _bundle_doc("challenger", tid, "abcd1234")
    (turn_dir / "bundle.json").write_text(json.dumps(meta), encoding="utf-8")

    prefix = meta["bundle_sha256"][:8]
    payload = f"""<<<FILE path="oracle-draft/proofs/01_test.sh">>>
#!/usr/bin/env bash
set -euo pipefail
echo ${{X:-if [[ then}}
<<<END_FILE>>>
<<<END_RESPONSE bundle="{prefix}">>>
"""
    input_file = tmp_path / "response.txt"
    input_file.write_text(payload, encoding="utf-8")

    doc = unpack(layout, tag, "challenger", turn_id=tid, file_path=str(input_file))
    assert doc["ok"] is False
    assert len(doc["errors"]) == 1
    err = doc["errors"][0]
    assert err["code"] == "E_SHELL_SYNTAX"
    assert err["path"] == "oracle-draft/proofs/01_test.sh"
    assert err["message"] == "bash -n failed on parameter-expansion default"

    # Mutant assertion: under the mutant, detail is literally "if [[ then"
    assert err["detail"] != "if [[ then"
    # Original assertion: detail contains bash diagnostic message
    assert "syntax error" in err["detail"].lower() or "unexpected" in err["detail"].lower()


def test_unpack_shell_syntax_valid_parameter_expansion_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Documents the unchanged side: valid parameter expansion causes no E_SHELL_SYNTAX."""
    monkeypatch.setenv("LC_ALL", "C")
    layout, tag = _sprint(tmp_path)
    tid = "t_valid_sh"
    turn_dir = layout.turns_dir(tag) / tid
    turn_dir.mkdir(parents=True, exist_ok=True)
    meta = _bundle_doc("challenger", tid, "bcde2345")
    (turn_dir / "bundle.json").write_text(json.dumps(meta), encoding="utf-8")

    prefix = meta["bundle_sha256"][:8]
    payload = f"""<<<FILE path="oracle-draft/proofs/01_test.sh">>>
#!/usr/bin/env bash
set -euo pipefail
echo ${{X:-default_val}}
<<<END_FILE>>>
<<<END_RESPONSE bundle="{prefix}">>>
"""
    input_file = tmp_path / "valid_response.txt"
    input_file.write_text(payload, encoding="utf-8")

    doc = unpack(layout, tag, "challenger", turn_id=tid, file_path=str(input_file))
    assert not any(e["code"] == "E_SHELL_SYNTAX" for e in doc.get("errors", []))
