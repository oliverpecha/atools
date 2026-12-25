"""G4: Python AST test count and hollow-test checks."""
from __future__ import annotations

import ast
import hashlib
import json
import subprocess
import time
from pathlib import Path

from actl.layout import Layout
from actl.schemas import StepResult
from actl.scope import match as scope_match
from actl.scope import parse as scope_parse
from actl.seq import read_state


def _empty_sha() -> str:
    return hashlib.sha256(b"").hexdigest()


def _git_env() -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "LC_ALL": "C",
    }


def _collect_test_fns(tree: ast.AST) -> list[ast.AST]:
    out: list[ast.AST] = []
    if not isinstance(tree, ast.Module):
        return out
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
            "test_"
        ):
            out.append(node)
        elif isinstance(node, ast.ClassDef):
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith(
                    "test_"
                ):
                    out.append(child)
    return out


def _is_hollow(fn: ast.AST) -> bool:
    body = list(getattr(fn, "body", []) or [])
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(getattr(body[0], "value", None), ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    if not body:
        return True
    for stmt in body:
        if isinstance(stmt, ast.Pass):
            continue
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis:
            continue
        if (
            isinstance(stmt, ast.Assert)
            and isinstance(stmt.test, ast.Constant)
            and stmt.test.value is True
        ):
            continue
        return False
    return True


def _git_show(worktree: Path, base_sha: str, path: str) -> str | None:
    proc = subprocess.run(
        ["git", "-C", str(worktree), "show", f"{base_sha}:{path}"],
        capture_output=True,
        env=_git_env(),
        check=False,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", errors="replace")


def _is_test_rel(rel: str) -> bool:
    norm = rel.replace("\\", "/")
    return (
        norm.startswith(("test/", "tests/"))
        or "/test/" in norm
        or "/tests/" in norm
    )


def _touched_test_paths(worktree: Path, base_sha: str) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(worktree), "diff", "--name-only", "-z", f"{base_sha}..HEAD"],
        capture_output=True,
        env=_git_env(),
        check=False,
    )
    paths = [p.decode("utf-8", errors="surrogateescape") for p in proc.stdout.split(b"\x00") if p]
    return [p for p in paths if _is_test_rel(p)]


def run_g4(layout: Layout, tag: str, worktree: Path) -> StepResult:
    t0 = time.monotonic()
    state = read_state(layout, tag)
    contract = json.loads(
        (layout.sprint_dir(tag) / state["active_contract"]).read_text(encoding="utf-8")
    )
    base_sha = contract["base_sha"]
    scope_rel = contract["scope"]["path"]
    rules = scope_parse((layout.sprint_dir(tag) / scope_rel).read_text(encoding="utf-8"))

    # Candidates: allowed test/** or tests/** paths, or any touched test path when thawed
    touched = _touched_test_paths(worktree, base_sha)
    candidates: set[str] = set()
    # Walk worktree test/ and tests/ for allowed paths
    for dirname in ("test", "tests"):
        test_root = worktree / dirname
        if test_root.is_dir():
            for p in test_root.rglob("*.py"):
                rel = str(p.relative_to(worktree)).replace("\\", "/")
                try:
                    verdict = scope_match(rules, rel)
                except ValueError:
                    verdict = "denied"
                if verdict == "allowed" or rel in touched:
                    candidates.add(rel)
    for rel in touched:
        if rel.endswith(".py") and (
            rel.startswith(("test/", "tests/")) or "/test/" in rel or "/tests/" in rel
        ):
            candidates.add(rel)

    for rel in sorted(candidates):
        cand_path = worktree / rel
        if not cand_path.is_file():
            return StepResult(
                id="G4",
                cmd="ast_test_count",
                exit_code=1,
                output_sha256=_empty_sha(),
                duration_ms=int((time.monotonic() - t0) * 1000),
                failing_line=f"test file deleted or missing: {rel}",
            )
        try:
            cand_tree = ast.parse(cand_path.read_text(encoding="utf-8"), filename=rel)
        except SyntaxError as exc:
            return StepResult(
                id="G4",
                cmd="ast_test_count",
                exit_code=1,
                output_sha256=_empty_sha(),
                duration_ms=int((time.monotonic() - t0) * 1000),
                failing_line=f"test file syntax error: {rel}: {exc}",
            )

        base_text = _git_show(worktree, base_sha, rel)
        base_count = 0
        if base_text is not None:
            try:
                base_tree = ast.parse(base_text, filename=rel)
                base_count = len(_collect_test_fns(base_tree))
            except SyntaxError:
                base_count = 0

        cand_fns = _collect_test_fns(cand_tree)
        if len(cand_fns) < base_count:
            return StepResult(
                id="G4",
                cmd="ast_test_count",
                exit_code=1,
                output_sha256=_empty_sha(),
                duration_ms=int((time.monotonic() - t0) * 1000),
                failing_line=f"test function count decreased in {rel}",
            )
        for fn in cand_fns:
            if _is_hollow(fn):
                return StepResult(
                    id="G4",
                    cmd="ast_test_count",
                    exit_code=1,
                    output_sha256=_empty_sha(),
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    failing_line=f"hollow test detected: {rel}::{getattr(fn, 'name', '?')}",
                )

    return StepResult(
        id="G4",
        cmd="ast_test_count",
        exit_code=0,
        output_sha256=_empty_sha(),
        duration_ms=int((time.monotonic() - t0) * 1000),
        failing_line=None,
    )
