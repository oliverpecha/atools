"""Informational 4-tier file & function length reporter for human/agent review.

Stigmergic hygiene signal: always exits 0 and never fails tests.
File Tiers:
  > 1200 lines : RED
  > 1000 lines : YELLOW
  >  800 lines : ORANGE
  >  600 lines : BLACK
Function Hotspots (Python AST):
  > 120 lines  : Flagged for rotational extraction when touched
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

CODE_EXTS = {".py", ".sh"}
PROD_PREFIXES = ("src/", "bin/", "engines/", "proof/", "audit/", "install.sh")
TEST_PREFIXES = ("test/", "tests/")

TIERS: Tuple[Tuple[int, str, str], ...] = (
    (1200, "RED", "\033[1;31m"),
    (1000, "YELLOW", "\033[1;33m"),
    (800, "ORANGE", "\033[38;5;208m"),
    (600, "BLACK", "\033[1;30m"),
)
FUNC_WARN_LINES = 120
RESET = "\033[0m"
BOLD = "\033[1m"


def classify_lines(n_lines: int) -> Optional[Tuple[int, str, str]]:
    for threshold, label, ansi in TIERS:
        if n_lines > threshold:
            return (threshold, label, ansi)
    return None


def _iter_repo_files(repo_root: Path) -> Iterable[str]:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(repo_root), "ls-files"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
        return [ln for ln in out.splitlines() if ln]
    except Exception:
        rels: List[str] = []
        for root, dirs, files in os.walk(repo_root):
            dirs[:] = [
                d
                for d in dirs
                if d not in {".git", "__pycache__", ".pytest_cache", ".venv", "venv"}
            ]
            for fn in files:
                full = Path(root) / fn
                rels.append(full.relative_to(repo_root).as_posix())
        return sorted(rels)


def _python_function_hotspots(fp: Path, rel: str) -> List[Tuple[int, str]]:
    try:
        src = fp.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src, filename=rel)
    except Exception:
        return []
    hotspots: List[Tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            end_ln = getattr(node, "end_lineno", node.lineno)
            span = end_ln - node.lineno + 1
            if span > FUNC_WARN_LINES:
                hotspots.append((span, f"{rel}:{node.lineno} {node.name}()"))
    return hotspots


def scan_repo_tiers(
    repo_root: Path,
) -> Tuple[
    List[Tuple[int, int, str, str, str]],
    List[Tuple[int, int, str, str, str]],
    List[Tuple[int, str]],
]:
    prod_rows: List[Tuple[int, int, str, str, str]] = []
    test_rows: List[Tuple[int, int, str, str, str]] = []
    fn_hotspots: List[Tuple[int, str]] = []

    for rel in _iter_repo_files(repo_root):
        ext = os.path.splitext(rel)[1]
        if ext not in CODE_EXTS and not rel.startswith("bin/"):
            continue
        is_prod = rel.startswith(PROD_PREFIXES)
        is_test = rel.startswith(TEST_PREFIXES)
        if not (is_prod or is_test):
            continue
        fp = repo_root / rel
        if not fp.is_file():
            continue
        try:
            with fp.open("r", encoding="utf-8", errors="replace") as f:
                n_lines = sum(1 for _ in f)
        except OSError:
            continue

        if is_prod and ext == ".py":
            fn_hotspots.extend(_python_function_hotspots(fp, rel))

        tier = classify_lines(n_lines)
        if tier is None:
            continue
        threshold, label, ansi = tier
        row = (n_lines, threshold, label, ansi, rel)
        if is_prod:
            prod_rows.append(row)
        else:
            test_rows.append(row)

    prod_rows.sort(key=lambda r: (-r[0], r[4]))
    test_rows.sort(key=lambda r: (-r[0], r[4]))
    fn_hotspots.sort(key=lambda r: (-r[0], r[1]))
    return prod_rows, test_rows, fn_hotspots[:8]


def format_report(repo_root: Path, use_color: bool = True) -> str:
    prod_rows, test_rows, fn_hotspots = scan_repo_tiers(repo_root)
    b_on = BOLD if use_color else ""
    b_off = RESET if use_color else ""

    lines: List[str] = [
        "",
        f"{b_on}=== Length Audit (Informational Stigmergic Signal — Non-Blocking) ==={b_off}",
        "Tiers: >600 BLACK | >800 ORANGE | >1000 YELLOW | >1200 RED",
    ]

    def append_section(title: str, rows: List[Tuple[int, int, str, str, str]]) -> None:
        lines.append(f"\n{b_on}[{title}] ({len(rows)} files > 600L){b_off}")
        if not rows:
            lines.append("  (none)")
            return
        for n_lines, threshold, label, ansi, rel in rows:
            c_on = ansi if use_color else ""
            c_off = RESET if use_color else ""
            tag = f"{label:<6} (>{threshold:4d})"
            lines.append(f"  {c_on}{n_lines:5d}L  {tag}  {rel}{c_off}")

    append_section("Production / Tooling Files", prod_rows)
    append_section("Test Suites (test/ & tests/)", test_rows)

    if fn_hotspots:
        lines.append(f"\n{b_on}[Top Production Function Hotspots (> {FUNC_WARN_LINES}L)]{b_off}")
        for span, label in fn_hotspots:
            ansi = "\033[1;31m" if span > 250 else "\033[1;33m"
            c_on = ansi if use_color else ""
            c_off = RESET if use_color else ""
            lines.append(f"  {c_on}{span:5d}L  {label}{c_off}")

    lines.append(
        f"\n{b_on}Hint:{b_off} If your diff modifies a >600L Python file outside a freeze "
        "(e.g., not src/qctl/ or bin/qctl during freeze), extract a <pkg>/<slice>.py package "
        "(<=600L/slice) with __init__.py facade re-exports in the same WI. See rules/modular-hygiene.md."
    )
    lines.append(
        f"\n{b_on}Hint:{b_off} If your diff modifies a >600L Python file outside a freeze "
        "(e.g., not src/qctl/ or bin/qctl during freeze), extract a <pkg>/<slice>.py package "
        "(<=600L/slice) with __init__.py facade re-exports in the same WI. See rules/modular-hygiene.md."
    )
    return "\n".join(lines) + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    if os.environ.get("ATOOLS_NO_LENGTH_AUDIT", "") == "1":
        return 0
    args = argv if argv is not None else sys.argv[1:]
    root = Path(args[0]).resolve() if args else Path(__file__).resolve().parents[2]
    force_color = os.environ.get("ATOOLS_LENGTH_COLOR", "")
    if force_color == "1":
        use_color = True
    elif force_color == "0":
        use_color = False
    else:
        use_color = sys.stdout.isatty()
    sys.stdout.write(format_report(root, use_color=use_color))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
