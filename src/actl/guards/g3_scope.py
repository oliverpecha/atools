"""G3: git diff mode and scope.match checks."""
from __future__ import annotations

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


def _diff_raw_paths(worktree: Path, base_sha: str) -> list[tuple[str, str, str]]:
    """Return list of (status, new_mode, path) from git diff --raw -z --no-renames."""
    proc = subprocess.run(
        [
            "git",
            "-C",
            str(worktree),
            "diff",
            "--raw",
            "-z",
            "--no-renames",
            f"{base_sha}..HEAD",
        ],
        capture_output=True,
        env=_git_env(),
        check=False,
    )
    raw = proc.stdout
    if not raw:
        return []
    # Format: :oldmode newmode oldsha newsha status\0path\0
    entries: list[tuple[str, str, str]] = []
    parts = raw.split(b"\x00")
    i = 0
    while i < len(parts):
        meta = parts[i]
        if not meta:
            i += 1
            continue
        if not meta.startswith(b":"):
            i += 1
            continue
        fields = meta[1:].split()
        if len(fields) < 5:
            i += 1
            continue
        new_mode = fields[1].decode("ascii", errors="replace")
        status = fields[4].decode("ascii", errors="replace")
        if i + 1 >= len(parts):
            break
        path = parts[i + 1].decode("utf-8", errors="surrogateescape")
        entries.append((status, new_mode, path))
        i += 2
    return entries


def run_g3(layout: Layout, tag: str, worktree: Path) -> StepResult:
    t0 = time.monotonic()
    state = read_state(layout, tag)
    contract = json.loads(
        (layout.sprint_dir(tag) / state["active_contract"]).read_text(encoding="utf-8")
    )
    base_sha = contract["base_sha"]
    scope_rel = contract["scope"]["path"]
    scope_path = layout.sprint_dir(tag) / scope_rel
    rules = scope_parse(scope_path.read_text(encoding="utf-8"))

    allowed_modes = {"100644", "100755", "000000"}
    for _status, new_mode, path in _diff_raw_paths(worktree, base_sha):
        if new_mode not in allowed_modes:
            return StepResult(
                id="G3",
                cmd="scope_match",
                exit_code=1,
                output_sha256=_empty_sha(),
                duration_ms=int((time.monotonic() - t0) * 1000),
                failing_line=f"Scope violation (denied): disallowed mode {new_mode} for {path}",
            )
        try:
            verdict = scope_match(rules, path)
        except ValueError as exc:
            return StepResult(
                id="G3",
                cmd="scope_match",
                exit_code=1,
                output_sha256=_empty_sha(),
                duration_ms=int((time.monotonic() - t0) * 1000),
                failing_line=f"Scope violation (denied): {path}",
                output_tail=str(exc),
            )
        if verdict in ("denied", "frozen"):
            return StepResult(
                id="G3",
                cmd="scope_match",
                exit_code=1,
                output_sha256=_empty_sha(),
                duration_ms=int((time.monotonic() - t0) * 1000),
                failing_line=f"Scope violation ({verdict}): {path}",
            )

    return StepResult(
        id="G3",
        cmd="scope_match",
        exit_code=0,
        output_sha256=_empty_sha(),
        duration_ms=int((time.monotonic() - t0) * 1000),
        failing_line=None,
    )
