"""Print `docs/guide/<tool>_{guide,readme}.md` for --guide / --readme."""

from __future__ import annotations

import sys
from pathlib import Path


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def guide_path(tool: str, kind: str) -> Path:
    k = (kind or "").strip().lower().lstrip("-")
    k = k.replace("-", "")
    if k in ("hguide", "sguide", "helpguide", "hsgguide"):
        k = "guide"
    if k not in ("guide", "readme"):
        k = "guide"
    return repo_root() / "docs" / "guide" / f"{tool}_{k}.md"


def print_tool_doc(tool: str, kind: str) -> int:
    path = guide_path(tool, kind)
    if not path.is_file():
        sys.stderr.write(f"{kind} not found: {path}\n")
        return 1
    text = path.read_text(encoding="utf-8")
    sys.stdout.write(text)
    if text and not text.endswith("\n"):
        sys.stdout.write("\n")
    return 0
