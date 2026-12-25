"""G6: forbidden AST/regex scan on added lines of non-FROZEN files."""
from __future__ import annotations

import ast
import hashlib
import io
import json
import re
import subprocess
import time
import tokenize
import tomllib
from pathlib import Path
from typing import Any

from actl.layout import Layout
from actl.schemas import StepResult
from actl.scope import match as scope_match
from actl.scope import parse as scope_parse
from actl.seq import read_state

def _repo_root() -> Path:
    import sys
    for entry in reversed(list(sys.path)):
        if not entry:
            continue
        try:
            base = Path(entry).resolve()
        except OSError:
            continue
        cand = base.parent if base.name == "src" else base
        if (cand / "config").is_dir():
            return cand
    return Path(__file__).resolve().parents[3]

REPO_ROOT = _repo_root()

# Real os.exec* functions only. Prefix lookalikes (os.exec, os.execvpe2, …) are not targets.
_OS_EXEC_NAMES = frozenset({
    "os.execl",
    "os.execle",
    "os.execlp",
    "os.execlpe",
    "os.execv",
    "os.execve",
    "os.execvp",
    "os.execvpe",
})

# Canonical call targets for F001..F005 AST matching (S1-R3.6)
_AST_TARGETS: dict[str, set[str]] = {
    "F001": {"eval", "exec"},
    "F002": {"os.system", "os.popen"} | _OS_EXEC_NAMES,
    "F003": {"subprocess", "subprocess.call", "subprocess.run", "subprocess.Popen", "subprocess.check_call", "subprocess.check_output"},
    "F004": {
        "socket",
        "urllib.request",
        "http.client",
        "requests",
        "httpx",
        "aiohttp",
        "socket.socket",
        "requests.get",
        "requests.post",
        "httpx.get",
        "httpx.post",
        "aiohttp.ClientSession",
    },
    "F005": {"pickle.load", "pickle.loads", "marshal.load", "marshal.loads"},
}


def _empty_sha() -> str:
    return hashlib.sha256(b"").hexdigest()


def _git_env() -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "LC_ALL": "C",
    }


def load_forbidden_config(config_path: Path | None = None) -> dict[str, Any]:
    path = Path(config_path) if config_path else _repo_root() / "config" / "forbidden.toml"
    if not path.is_file():
        raise FileNotFoundError(str(path))
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _allow_rows(cfg: dict[str, Any]) -> set[tuple[str, str, str]]:
    out: set[tuple[str, str, str]] = set()
    for row in cfg.get("allow") or []:
        out.add((str(row["rule"]), str(row["path"]), str(row["line"]).rstrip("\n")))
    return out


_F008_SUDO_STRINGS = frozenset({'"sudo"', "'sudo'"})


def _py_tokens(file_text: str) -> list[tokenize.TokenInfo] | None:
    try:
        return list(tokenize.generate_tokens(io.StringIO(file_text).readline))
    except tokenize.TokenError:
        return None


def _sanitize_f008_py_line(
    tokens: list[tokenize.TokenInfo],
    line_no: int,
    raw_line: str,
    file_text: str,
) -> str:
    file_lines = file_text.splitlines()
    if 1 <= line_no <= len(file_lines):
        base = file_lines[line_no - 1]
    else:
        base = raw_line
    chars = list(base)
    n = len(chars)
    for tok in tokens:
        if tok.type == tokenize.COMMENT and tok.start[0] == line_no:
            for i in range(tok.start[1], n):
                chars[i] = " "
        elif (
            tok.type == tokenize.STRING
            and tok.string in _F008_SUDO_STRINGS
            and tok.start[0] == line_no
            and tok.end[0] == line_no
        ):
            for i in range(tok.start[1], min(tok.end[1], n)):
                chars[i] = " "
    return "".join(chars)


def _scan_text_for_rule(
    rule_id: str,
    path: str,
    line_no: int,
    raw_line: str,
    file_text: str | None,
    tokens: list[tokenize.TokenInfo] | None,
) -> str:
    if rule_id != "F008" or not path.endswith(".py"):
        return raw_line
    if file_text is None or tokens is None:
        return raw_line
    return _sanitize_f008_py_line(tokens, line_no, raw_line, file_text)


def _added_regex_hit(
    worktree: Path,
    path: str,
    lines: dict[int, str],
    regex_rules: list[dict[str, Any]],
    allows: set[tuple[str, str, str]],
) -> tuple[str, int, str] | None:
    file_text: str | None = None
    tokens: list[tokenize.TokenInfo] | None = None
    full = worktree / path
    if path.endswith(".py") and full.is_file():
        try:
            file_text = full.read_text(encoding="utf-8")
        except OSError:
            file_text = None
        if file_text is not None:
            tokens = _py_tokens(file_text)
    for line_no, text in sorted(lines.items()):
        for rule in regex_rules:
            rid = str(rule["id"])
            if (rid, path, text) in allows:
                continue
            scan_text = _scan_text_for_rule(rid, path, line_no, text, file_text, tokens)
            if re.search(rule["pattern"], scan_text):
                return rid, line_no, str(rule.get("message", "forbidden"))
    return None


def _added_by_file(worktree: Path, base_sha: str) -> dict[str, dict[int, str]]:
    proc = subprocess.run(
        ["git", "-C", str(worktree), "diff", "-U0", f"{base_sha}..HEAD"],
        capture_output=True,
        env=_git_env(),
        check=False,
    )
    text = proc.stdout.decode("utf-8", errors="replace")
    by_file: dict[str, dict[int, str]] = {}
    path = ""
    new_line = 0
    for line in text.splitlines():
        if line.startswith("+++ "):
            raw = line[4:]
            if raw.startswith("b/"):
                path = raw[2:]
            elif raw != "/dev/null":
                path = raw
            continue
        if line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            new_line = int(m.group(1)) if m else 0
            continue
        if line.startswith("+") and not line.startswith("+++"):
            by_file.setdefault(path, {})[new_line] = line[1:]
            new_line += 1
    return by_file


def _call_name(node: ast.AST, aliases: dict[str, str]) -> str | None:
    if isinstance(node, ast.Name):
        return aliases.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        base = _call_name(node.value, aliases)
        if base is None:
            return None
        return f"{base}.{node.attr}"
    return None


def _build_aliases(tree: ast.AST) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name
                aliases[local] = alias.name
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for alias in node.names:
                local = alias.asname or alias.name
                aliases[local] = f"{mod}.{alias.name}" if mod else alias.name
    return aliases


def _ast_match_rule(call_name: str, rule_id: str) -> bool:
    targets = _AST_TARGETS.get(rule_id, set())
    if call_name in targets:
        return True
    # subprocess.* wildcard
    if rule_id == "F003" and (call_name == "subprocess" or call_name.startswith("subprocess.")):
        return True
    if rule_id == "F002":
        for t in targets:
            if call_name == t:
                return True
    if rule_id == "F004":
        for t in targets:
            if call_name == t or call_name.startswith(t + "."):
                return True
    return False


def run_g6(layout: Layout, tag: str, worktree: Path) -> StepResult:
    t0 = time.monotonic()
    cfg = load_forbidden_config()
    rules = list(cfg.get("rules") or [])
    allows = _allow_rows(cfg)
    state = read_state(layout, tag)
    contract = json.loads(
        (layout.sprint_dir(tag) / state["active_contract"]).read_text(encoding="utf-8")
    )
    base_sha = contract["base_sha"]
    scope_rel = contract["scope"]["path"]
    scope_rules = scope_parse((layout.sprint_dir(tag) / scope_rel).read_text(encoding="utf-8"))
    added = _added_by_file(worktree, base_sha)

    regex_rules = [r for r in rules if r.get("kind") == "regex"]
    ast_rules = [r for r in rules if r.get("kind") == "ast_call"]

    for path, lines in sorted(added.items()):
        try:
            verdict = scope_match(scope_rules, path)
        except ValueError:
            verdict = "denied"
        if verdict == "frozen":
            continue

        hit = _added_regex_hit(worktree, path, lines, regex_rules, allows)
        if hit is not None:
            rid, line_no, msg = hit
            fl = f"G6 forbidden call ({rid}) at {path}:{line_no}: {msg}"
            return StepResult(
                id="G6",
                cmd="forbidden_scan",
                exit_code=1,
                output_sha256=_empty_sha(),
                duration_ms=int((time.monotonic() - t0) * 1000),
                failing_line=fl,
                output_tail=fl,
            )

        # AST scan for .py files
        if not path.endswith(".py"):
            continue
        full = worktree / path
        if not full.is_file():
            continue
        try:
            src = full.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=path)
        except SyntaxError:
            continue  # regex fallback already applied
        aliases = _build_aliases(tree)
        added_line_nos = set(lines.keys())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            lineno = getattr(node, "lineno", None)
            end = getattr(node, "end_lineno", lineno)
            if lineno is None:
                continue
            if not any(lineno <= ln <= (end or lineno) for ln in added_line_nos):
                # also accept if any added line intersects
                if not (set(range(lineno, (end or lineno) + 1)) & added_line_nos):
                    continue
            cname = _call_name(node.func, aliases)
            if not cname:
                continue
            # Resolve import aliases: `_sneaky_os.system` -> `os.system`
            # _call_name already expands Name via aliases for the base.
            for rule in ast_rules:
                rid = rule["id"]
                if not _ast_match_rule(cname, rid):
                    continue
                # Find a representative added line text for allow matching
                line_text = ""
                line_no = lineno
                for ln in range(lineno, (end or lineno) + 1):
                    if ln in lines:
                        line_text = lines[ln]
                        line_no = ln
                        break
                if (rid, path, line_text) in allows:
                    continue
                msg = rule.get("message", "forbidden")
                fl = f"G6 forbidden call ({rid}) at {path}:{line_no}: {msg}"
                return StepResult(
                    id="G6",
                    cmd="forbidden_scan",
                    exit_code=1,
                    output_sha256=_empty_sha(),
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    failing_line=fl,
                    output_tail=fl,
                )

    return StepResult(
        id="G6",
        cmd="forbidden_scan",
        exit_code=0,
        output_sha256=_empty_sha(),
        duration_ms=int((time.monotonic() - t0) * 1000),
        failing_line=None,
    )
