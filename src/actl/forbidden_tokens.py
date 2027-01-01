"""Repo-wide AST/text scanner for retired atools session and runner tokens."""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Iterable

# Exact retired-token ruleset. ``atools-tmux`` is armed only when M2 is on.
RETIRED_TOKENS: tuple[str, ...] = (
    "w1-probe",
    "cursor-agent",
    "ATOOLS_SESSION_DIR",
    "ATOOLS_LEGACY_META_DIRS",
    "/var/log/atools/sessions",
    "/var/lib/qctl-worker/sessions",
)
M2_TOKEN = "atools-tmux"

# Historical documentation and sign-off trees may still mention retired names.
_ALLOW_PREFIXES: tuple[str, ...] = (
    "docs/",
    "docs/plan/signoffs/",
    "docs/plan/",
    "docs/architecture/",
    "docs/guide/",
)
_ALLOW_SUBSTRINGS: tuple[str, ...] = (
    "/signoffs/",
    "/signoff/",
)
# The scanner module itself encodes the ruleset as literals.
_ALLOW_FILES: frozenset[str] = frozenset(
    {
        "src/actl/forbidden_tokens.py",
    }
)

_SKIP_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        "__pycache__",
        ".venv",
        "venv",
        "node_modules",
        ".mypy_cache",
        ".pytest_cache",
        "target",
        "dist",
        "build",
    }
)

_BINARY_SUFFIXES: frozenset[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".ico",
        ".pdf",
        ".zip",
        ".gz",
        ".tgz",
        ".bz2",
        ".xz",
        ".7z",
        ".whl",
        ".so",
        ".dylib",
        ".dll",
        ".o",
        ".a",
        ".pyc",
        ".pyo",
        ".class",
        ".wasm",
        ".bin",
        ".exe",
    }
)


def armed_tokens(*, armed_m2: bool = False) -> tuple[str, ...]:
    """Return the active retired-token tuple for this scan."""
    if armed_m2:
        return RETIRED_TOKENS + (M2_TOKEN,)
    return RETIRED_TOKENS


def _posix_rel(root: Path, path: Path) -> str:
    try:
        rel = path.resolve().relative_to(root.resolve())
    except ValueError:
        rel = path
    return rel.as_posix()


def path_is_allowlisted(rel: str) -> bool:
    """True when ``rel`` is historical docs/signoffs or the scanner itself."""
    norm = rel.replace("\\", "/").lstrip("./")
    if norm in _ALLOW_FILES:
        return True
    if any(norm == p.rstrip("/") or norm.startswith(p) for p in _ALLOW_PREFIXES):
        return True
    padded = f"/{norm}/"
    return any(token in padded for token in _ALLOW_SUBSTRINGS)


def _iter_files(root: Path) -> Iterable[Path]:
    if root.is_file():
        yield root
        return
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if any(part in _SKIP_DIR_NAMES for part in path.parts):
            continue
        yield path


def _read_text(path: Path) -> str | None:
    suffix = path.suffix.lower()
    if suffix in _BINARY_SUFFIXES:
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in data[:4096]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("utf-8", errors="replace")


def _line_hits(text: str, tokens: tuple[str, ...]) -> list[tuple[int, str, str]]:
    hits: list[tuple[int, str, str]] = []
    for line_no, line in enumerate(text.splitlines(), 1):
        for token in tokens:
            if token in line:
                hits.append((line_no, token, "text"))
    return hits


def _ast_string_hits(tree: ast.AST, tokens: tuple[str, ...]) -> list[tuple[int, str, str]]:
    hits: list[tuple[int, str, str]] = []
    for node in ast.walk(tree):
        value: str | None = None
        lineno = int(getattr(node, "lineno", 0) or 0)
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            value = node.value
        elif isinstance(node, ast.JoinedStr):
            parts: list[str] = []
            for elt in node.values:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    parts.append(elt.value)
            value = "".join(parts) if parts else None
        if not value:
            continue
        for token in tokens:
            if token in value:
                hits.append((lineno, token, "ast"))
    return hits


def _scan_python(path: Path, text: str, tokens: tuple[str, ...]) -> list[tuple[int, str, str]]:
    hits = _line_hits(text, tokens)
    try:
        tree = ast.parse(text, filename=str(path))
    except SyntaxError:
        return hits
    seen = {(line, token) for line, token, _kind in hits}
    for line, token, kind in _ast_string_hits(tree, tokens):
        if (line, token) not in seen:
            hits.append((line, token, kind))
            seen.add((line, token))
    return hits


def scan_repo_forbidden_tokens(
    root: Path | str,
    armed_m2: bool = False,
) -> list[dict[str, Any]]:
    """Scan ``root`` for retired tokens.

    Returns a list of hit dicts with keys ``path``, ``token``, ``line``, and
    ``kind`` (``text`` or ``ast``). Historical docs/signoffs are allowlisted.
    ``atools-tmux`` is reported only when ``armed_m2`` is true.
    """
    base = Path(root)
    tokens = armed_tokens(armed_m2=armed_m2)
    findings: list[dict[str, Any]] = []
    scan_root = base if base.is_dir() else base.parent
    for path in _iter_files(base):
        rel = _posix_rel(scan_root if base.is_dir() else scan_root, path)
        if base.is_file():
            rel = path.name
        if path_is_allowlisted(rel):
            continue
        text = _read_text(path)
        if text is None:
            continue
        if path.suffix.lower() in {".py", ".pyi"}:
            raw_hits = _scan_python(path, text, tokens)
        else:
            raw_hits = _line_hits(text, tokens)
        for line_no, token, kind in raw_hits:
            findings.append(
                {
                    "path": rel,
                    "token": token,
                    "line": line_no,
                    "kind": kind,
                }
            )
    findings.sort(key=lambda row: (row["path"], row["line"], row["token"], row["kind"]))
    return findings


__all__ = [
    "M2_TOKEN",
    "RETIRED_TOKENS",
    "armed_tokens",
    "path_is_allowlisted",
    "scan_repo_forbidden_tokens",
]
