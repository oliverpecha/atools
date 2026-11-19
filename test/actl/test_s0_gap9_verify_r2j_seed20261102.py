# Authored-by: Gemini Neon (reviewer, R12 Round 2, at PS5-3 instruction), Reviewed-by: pending
"""R12 mutation-kill test for src/actl/verify.py:229 (or -> and, site_index=40).

Reclassified from waiver Row 1 to KILL in Round 2 review:
On valid production `str` inputs containing whitespace stripped by `str.strip()`
but not split by `shlex.split()` (e.g. form-feed "\x0c", vertical tab "\x0b",
NBSP "\u00a0"), the original guard at line 229 raises
`ValueError("empty repo_test_cmd")`, whereas the `or -> and` mutant bypasses
line 229 and hits line 238, raising
`ValueError("argv[0] must be python3 or pytest, got ...")`.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from actl import verify as verify_mod


@pytest.mark.parametrize("ws_cmd", ["\x0c", "\x0b", "\u00a0"])
def test_validate_o2_cmd_non_shlex_whitespace_kills_or_to_and(ws_cmd: str) -> None:
    """Direct kill for src/actl/verify.py:229 (or -> and, site_index=40)."""
    with pytest.raises(ValueError, match=r"^empty repo_test_cmd$"):
        verify_mod._validate_o2_cmd(ws_cmd)


def test_run_o2_non_shlex_whitespace_cmd_kills_or_to_and(tmp_path: Path) -> None:
    """Public-entry kill via run_o2 for src/actl/verify.py:229 (or -> and, site_index=40)."""
    wt = tmp_path / "wt"
    wt.mkdir()
    with pytest.raises(ValueError, match=r"^empty repo_test_cmd$"):
        verify_mod.run_o2(wt, repo_test_cmd="\x0c")
