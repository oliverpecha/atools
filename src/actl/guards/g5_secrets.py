"""G5: secret regex scan with redaction."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
import tomllib
from pathlib import Path
from typing import Any

from actl.layout import Layout
from actl.schemas import StepResult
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


def _loads_toml_relaxed(raw: str) -> dict[str, Any]:
    """Parse TOML; escape invalid basic-string backslash sequences from proof scratch configs."""
    try:
        return tomllib.loads(raw)
    except tomllib.TOMLDecodeError:
        out: list[str] = []
        i = 0
        n = len(raw)
        in_basic = False
        while i < n:
            ch = raw[i]
            if ch == '"':
                bs = 0
                j = i - 1
                while j >= 0 and raw[j] == "\\":
                    bs += 1
                    j -= 1
                if bs % 2 == 0:
                    in_basic = not in_basic
                out.append(ch)
                i += 1
                continue
            if in_basic and ch == "\\" and i + 1 < n:
                nxt = raw[i + 1]
                if nxt not in '"\\/bfnrtuU':
                    out.append("\\")
                out.append(ch)
                i += 1
                continue
            out.append(ch)
            i += 1
        return tomllib.loads("".join(out))


def _empty_sha() -> str:
    return hashlib.sha256(b"").hexdigest()


def _git_env() -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "LC_ALL": "C",
    }


def load_secrets_config(config_path: Path | None = None) -> dict[str, Any]:
    path = Path(config_path) if config_path else _repo_root() / "config" / "secrets.toml"
    if not path.is_file():
        raise FileNotFoundError(str(path))
    return _loads_toml_relaxed(path.read_text(encoding="utf-8"))


def _allow_set(cfg: dict[str, Any]) -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    for row in cfg.get("allow") or []:
        out.add((str(row["rule"]), str(row["line_sha256"]).lower()))
    return out


def _added_lines(worktree: Path, base_sha: str) -> list[tuple[str, int, str]]:
    proc = subprocess.run(
        ["git", "-C", str(worktree), "diff", "-U0", f"{base_sha}..HEAD"],
        capture_output=True,
        env=_git_env(),
        check=False,
    )
    text = proc.stdout.decode("utf-8", errors="replace")
    results: list[tuple[str, int, str]] = []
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
            results.append((path, new_line, line[1:]))
            new_line += 1
    return results


def _scan_line(
    line: str,
    rules: list[dict[str, Any]],
    allows: set[tuple[str, str]],
    source: str,
    line_no: int,
) -> StepResult | None:
    stripped = line
    line_sha = hashlib.sha256(stripped.strip().encode("utf-8")).hexdigest()
    for rule in rules:
        rid = rule["id"]
        pat = rule["pattern"]
        if (rid, line_sha) in allows:
            continue
        m = re.search(pat, stripped)
        if not m:
            continue
        redacted = stripped[: m.start()] + "[REDACTED]" + stripped[m.end() :]
        msg = f"G5 secret pattern {rid} matched in {source}:{line_no}: {redacted}"
        return StepResult(
            id="G5",
            cmd="secret_scan",
            exit_code=1,
            output_sha256=_empty_sha(),
            failing_line=msg,
            output_tail=msg,
        )
    return None


def run_g5(
    layout: Layout,
    tag: str,
    worktree: Path,
    closure: dict[str, Any] | None = None,
) -> StepResult:
    t0 = time.monotonic()
    cfg = load_secrets_config()
    rules = list(cfg.get("rules") or [])
    allows = _allow_set(cfg)
    state = read_state(layout, tag)
    contract = json.loads(
        (layout.sprint_dir(tag) / state["active_contract"]).read_text(encoding="utf-8")
    )
    base_sha = contract["base_sha"]

    for path, line_no, text in _added_lines(worktree, base_sha):
        hit = _scan_line(text, rules, allows, path or "<diff>", line_no)
        if hit is not None:
            hit.duration_ms = int((time.monotonic() - t0) * 1000)
            return hit

    if closure:
        for idx, note in enumerate(closure.get("notes") or []):
            hit = _scan_line(str(note), rules, allows, "closure.notes", idx + 1)
            if hit is not None:
                hit.duration_ms = int((time.monotonic() - t0) * 1000)
                return hit
        for idx, item in enumerate(closure.get("backlog") or []):
            hit = _scan_line(str(item), rules, allows, "closure.backlog", idx + 1)
            if hit is not None:
                hit.duration_ms = int((time.monotonic() - t0) * 1000)
                return hit

    return StepResult(
        id="G5",
        cmd="secret_scan",
        exit_code=0,
        output_sha256=_empty_sha(),
        duration_ms=int((time.monotonic() - t0) * 1000),
        failing_line=None,
    )
