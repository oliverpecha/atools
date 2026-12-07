from __future__ import annotations
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import tempfile
import time
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from actl.guards.g1_oracle_hash import run_g1
from actl.guards.g2_closure import run_g2_blocked_postcheck, run_g2_precheck
from actl.guards.g3_scope import run_g3
from actl.guards.g4_tests import run_g4
from actl.guards.g5_secrets import run_g5
from actl.guards.g6_forbidden import run_g6
from actl.hashing import file_sha256
from actl.ids import format_artifact_filename, parse_seq_from_name
from actl.layout import Layout
from actl.schemas import StepResult, validate
from actl.seq import read_state, reserve, update_state
from actl import stage as oracle_stage
from actl.sprint import load_sprint_toml
import sys

def _verify_facade():
    mod = sys.modules.get("actl.verify")
    if mod is None:
        import actl.verify as mod
    return mod


def _discover_repo_root() -> Path:
    """Prefer the last sys.path src whose parent has config/ (P-S1-08 scratch overlay)."""
    import sys
    for entry in reversed(list(sys.path)):
        if not entry:
            continue
        try:
            base = Path(entry).resolve()
        except OSError:
            continue
        cand = base.parent if base.name == "src" else base
        if (cand / "config").is_dir() and (
            (cand / "config" / "secrets.toml").exists()
            or (cand / "config" / "forbidden.toml").exists()
        ):
            return cand
    return Path(__file__).resolve().parents[3]

REPO_ROOT = _discover_repo_root()

_CSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")

def _scrub_secrets(text: str) -> str:
    """Redact secret pattern matches for prior_attempt / verification emission."""
    try:
        from actl.guards.g5_secrets import load_secrets_config
        cfg = load_secrets_config()
    except Exception:
        return text
    import re as _re
    out = text
    for rule in cfg.get("rules") or []:
        pat = rule.get("pattern")
        if not pat:
            continue
        try:
            out = _re.sub(pat, "[REDACTED]", out)
        except _re.error:
            continue
    return out

def sanitize_failing_line(text: str) -> str:
    """O-8 / S1-R1.7 failing_line sanitization."""
    if text is None:
        return ""
    s = _verify_facade()._OSC_RE.sub("", text)
    s = _verify_facade()._CSI_RE.sub("", s)
    out: list[str] = []
    for ch in s:
        o = ord(ch)
        if ch in ("\r", "\n", "\t"):
            out.append(" ")
        elif o < 0x20 or o == 0x7F or ch == "\x1b":
            out.append("?")
        else:
            out.append(ch)
    cleaned = "".join(out)
    cleaned = _verify_facade().re.sub(r" +", " ", cleaned).strip()
    return cleaned[:300]

def _empty_sha() -> str:
    return _verify_facade().hashlib.sha256(b"").hexdigest()

def _sha_bytes(data: bytes) -> str:
    return _verify_facade().hashlib.sha256(data).hexdigest()

def _allowlisted_env(home: Path, tmpdir: Path, target_cmd: str | None) -> dict[str, str]:
    return {
        "PATH": _verify_facade().os.environ.get("PATH", "/usr/bin:/bin"),
        "LANG": "C.UTF-8",
        "HOME": str(home),
        "TMPDIR": str(tmpdir),
        "ACTL_TARGET_CMD": target_cmd
        if target_cmd is not None
        else _verify_facade().os.environ.get("ACTL_TARGET_CMD", "python3 -m api.cli"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }

def _failing_line_from_output(raw: bytes, script_name: str | None = None) -> str | None:
    text = raw.decode("utf-8", errors="replace")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return None
    fail_lines = [ln for ln in lines if ln.startswith("FAIL")]
    chosen = fail_lines[-1] if fail_lines else lines[-1]
    return _verify_facade().sanitize_failing_line(chosen)
