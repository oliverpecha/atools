"""Diff-scoped AST mutants for Stage 3 Q5.

Generates mutmut-style AST mutations only on non-test Python lines added or
modified by solution_key.patch. Evaluation is hermetic: each mutant is written
into the qualification worktree and scored against frozen proofs/probe.sh.
mutmut's in-process pytest coverage tracker and @_mutmut_mutated trampolines
are not used.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

from actl.verify.runners import run_o1

MAX_MUTANTS = 64
PROOF_TIMEOUT_S = 30
MIN_AST_KILL_RATE = 0.80
AST_PREFIX = "ast:"
_GIT_ENV = {
    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
    "LC_ALL": "C",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "actl",
    "GIT_AUTHOR_EMAIL": "actl@example.test",
    "GIT_COMMITTER_NAME": "actl",
    "GIT_COMMITTER_EMAIL": "actl@example.test",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00+0000",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00+0000",
}
_TEST_PARTS = frozenset({"test", "tests"})


def is_test_path(path: str) -> bool:
    parts = Path(path).parts
    return bool(parts) and (parts[0] in _TEST_PARTS or any(p in _TEST_PARTS for p in parts))


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    cmd = ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", "-C", str(cwd), *args]
    return subprocess.run(cmd, env=_GIT_ENV, capture_output=True, check=check)


def added_python_lines(wt: Path, base: str) -> dict[str, set[int]]:
    """Return new-file line numbers added/modified vs base in non-test .py files."""
    proc = _git(wt, "diff", "-U0", "--no-renames", base, check=False)
    text = proc.stdout.decode("utf-8", errors="replace")
    by_file: dict[str, set[int]] = {}
    path = ""
    new_line = 0
    for line in text.splitlines():
        if line.startswith("+++ "):
            raw = line[4:]
            path = raw[2:] if raw.startswith("b/") else ("" if raw == "/dev/null" else raw)
            continue
        if line.startswith("@@"):
            match = re.search(r"\+(\d+)", line)
            new_line = int(match.group(1)) if match else 0
            continue
        if line.startswith("+") and not line.startswith("+++"):
            if path.endswith(".py") and not is_test_path(path):
                by_file.setdefault(path, set()).add(new_line)
            new_line += 1
    return {rel: lines for rel, lines in by_file.items() if lines and (wt / rel).is_file()}


@contextmanager
def _mutmut_env() -> Iterator[None]:
    tmp = Path(tempfile.mkdtemp(prefix="actl-mutmut-"))
    (tmp / "src").mkdir()
    (tmp / "setup.cfg").write_text("[mutmut]\nsource_paths=src\n", encoding="utf-8")
    try:
        old = os.getcwd()
    except OSError:
        old = None
    try:
        os.chdir(tmp)
        from mutmut.configuration import reset_config

        reset_config()
        yield
    finally:
        if old is not None:
            try:
                os.chdir(old)
            except OSError:
                try:
                    os.chdir(tempfile.gettempdir())
                except OSError:
                    pass
        try:
            from mutmut.configuration import reset_config

            reset_config()
        except Exception:
            pass
        shutil.rmtree(tmp, ignore_errors=True)


def _mutant_name(path: str, line: int, index: int) -> str:
    safe = path.replace("\\", "/").replace("/", ".")
    return f"{AST_PREFIX}{safe}:{line}:{index:03d}"


def generate_mutants(wt: Path, base: str, limit: int = MAX_MUTANTS) -> list[dict[str, Any]]:
    """Deterministic AST mutant inventory for solution_key diff lines."""
    if limit == 0:
        return []
    inventory: list[dict[str, Any]] = []
    added = added_python_lines(wt, base)
    with _mutmut_env():
        import libcst as cst
        from mutmut.mutation.file_mutation import create_mutations

        for path in sorted(added):
            source = (wt / path).read_text(encoding="utf-8")
            try:
                module, mutations, _ignored_c, _ignored_f = create_mutations(
                    path, source, covered_lines=added[path]
                )
            except Exception:
                continue
            ranked: list[tuple[int, int, int, Any, Any]] = []
            for mutation in mutations:
                span = mutation.source_span
                line = int(span.start_line) if span is not None else 0
                col = int(span.start_column) if span is not None else 0
                ranked.append((line, col, len(ranked), mutation, module))
            ranked.sort(key=lambda item: (item[0], item[1], item[2]))
            per_line: dict[int, int] = {}
            for line, _col, _ord, mutation, module in ranked:
                idx = per_line.get(line, 0)
                per_line[line] = idx + 1
                try:
                    mutated = _apply_one(cst, module, mutation)
                except Exception:
                    continue
                if mutated == source:
                    continue
                inventory.append(
                    {
                        "name": _mutant_name(path, line, idx),
                        "path": path,
                        "line": line,
                        "source": mutated,
                    }
                )
    inventory.sort(key=lambda row: row["name"])
    if 0 < limit < len(inventory):
        return [inventory[(i * len(inventory)) // limit] for i in range(limit)]
    return inventory


def _apply_one(cst: Any, module: Any, mutation: Any) -> str:
    target = mutation.original_node
    replacement = mutation.mutated_node

    class _Once(cst.CSTTransformer):
        def __init__(self) -> None:
            self.hits = 0

        def on_leave(self, original_node: Any, updated_node: Any) -> Any:
            if original_node is target:
                self.hits += 1
                return replacement
            return updated_node

    transformer = _Once()
    mutated = module.visit(transformer)
    if transformer.hits != 1:
        raise RuntimeError("mutation node identity missed")
    return mutated.code


def _oracle_scripts(draft: Path) -> list[str]:
    names: list[str] = []
    proofs = draft / "proofs"
    if proofs.is_dir():
        names.extend(sorted(p.name for p in proofs.glob("*.sh") if p.is_file()))
    if (draft / "probe.sh").is_file():
        names.append("probe.sh")
    return names


def _run_one_proof(
    draft: Path,
    wt: Path,
    name: str,
    target_cmd: str | None,
    timeout_s: int,
) -> list[Any]:
    with tempfile.TemporaryDirectory(prefix="actl-q5-ast-", dir="/tmp") as tmp:
        oracle = Path(tmp)
        (oracle / "proofs").mkdir()
        src = draft / "probe.sh" if name == "probe.sh" else draft / "proofs" / name
        dest = oracle / "probe.sh" if name == "probe.sh" else oracle / "proofs" / name
        shutil.copy(src, dest)
        return run_o1(oracle, wt, timeout_s=timeout_s, target_cmd=target_cmd)


def _killed_by_proofs(
    draft: Path,
    wt: Path,
    target_cmd: str | None,
    timeout_s: int,
) -> bool:
    for name in _oracle_scripts(draft):
        steps = _run_one_proof(draft, wt, name, target_cmd, timeout_s)
        if any(int(getattr(step, "exit_code", 0)) != 0 for step in steps):
            return True
    return False


def challenger_mutant_rows(
    wt: Path,
    base: str,
    key: Path,
    draft: Path,
    run: bool,
    coverage: dict[str, list[str]],
    apply_patch: Callable[[Path, Path], bool],
    run_mapped: Callable[..., list[Any]],
    target_cmd: str | None = None,
) -> list[dict[str, Any]]:
    mutant_dir = draft / "mutants"
    patches = sorted(mutant_dir.glob("*.patch")) if mutant_dir.is_dir() else []
    rows: list[dict[str, Any]] = []
    for patch in patches:
        row = {"name": patch.name, "killed": False, "apply_error": False}
        if run:
            _git(wt, "reset", "--hard", base)
            _git(wt, "clean", "-fd")
            if not (apply_patch(wt, key) and apply_patch(wt, patch)):
                row["apply_error"] = True
            elif coverage.get(patch.name):
                steps = run_mapped(draft, wt, coverage[patch.name], target_cmd=target_cmd)
                row["killed"] = any(int(getattr(step, "exit_code", 0)) == 1 for step in steps)
        rows.append(row)
    return rows


def ast_mutant_rows(
    wt: Path,
    base: str,
    key: Path,
    draft: Path,
    run: bool,
    apply_patch: Callable[[Path, Path], bool],
    target_cmd: str | None = None,
    timeout_s: int = PROOF_TIMEOUT_S,
    limit: int = MAX_MUTANTS,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        _git(wt, "reset", "--hard", base, check=False)
        _git(wt, "clean", "-fd", check=False)
        if not apply_patch(wt, key):
            return []
        inventory = generate_mutants(wt, base, limit=limit)
        for item in inventory:
            row = {"name": item["name"], "killed": False, "apply_error": False}
            if run:
                _git(wt, "reset", "--hard", base)
                _git(wt, "clean", "-fd")
                if not apply_patch(wt, key):
                    row["apply_error"] = True
                else:
                    dest = wt / str(item["path"])
                    try:
                        dest.write_text(str(item["source"]), encoding="utf-8")
                    except OSError:
                        row["apply_error"] = True
                    else:
                        row["killed"] = _killed_by_proofs(draft, wt, target_cmd, timeout_s)
            rows.append(row)
        return rows
    finally:
        _git(wt, "reset", "--hard", base, check=False)
        _git(wt, "clean", "-fd", check=False)


def q5_mutant_rows(
    wt: Path,
    base: str,
    key: Path,
    draft: Path,
    run: bool,
    coverage: dict[str, list[str]],
    apply_patch: Callable[[Path, Path], bool],
    run_mapped: Callable[..., list[Any]],
    target_cmd: str | None = None,
) -> list[dict[str, Any]]:
    challenger = challenger_mutant_rows(
        wt, base, key, draft, run, coverage, apply_patch, run_mapped, target_cmd=target_cmd
    )
    ast_rows = ast_mutant_rows(
        wt, base, key, draft, run, apply_patch, target_cmd=target_cmd
    )
    return challenger + ast_rows


def q5_passed(rows: list[dict[str, Any]], min_ast_kill_rate: float = MIN_AST_KILL_RATE) -> bool:
    """Return True iff Challenger mutants are fully killed and AST kill rate meets the floor."""
    challenger = [row for row in rows if str(row.get("name", "")).endswith(".patch")]
    ast_rows = [row for row in rows if str(row.get("name", "")).startswith(AST_PREFIX)]
    if not challenger and not ast_rows:
        return True
    if any(row.get("killed") is not True or row.get("apply_error") for row in challenger):
        return False
    if any(row.get("apply_error") for row in ast_rows):
        return False
    if ast_rows:
        killed = sum(1 for row in ast_rows if row.get("killed") is True)
        if killed / len(ast_rows) < min_ast_kill_rate:
            return False
    return True
