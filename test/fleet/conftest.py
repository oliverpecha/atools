"""Fleet test guardrails: block accidental live tmux / arouter CLI side effects."""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

import pytest


def _first_cmd_name(args) -> str:
    if isinstance(args, (list, tuple)) and args:
        return Path(str(args[0])).name
    if isinstance(args, str) and args.strip():
        try:
            parts = shlex.split(args)
            if parts:
                return Path(parts[0]).name
        except ValueError:
            return Path(args.strip().split()[0]).name
    return ""


def _is_blocked_live_cmd(args) -> bool:
    if os.environ.get("ATOOLS_ALLOW_LIVE_TMUX") == "1":
        return False
    name = _first_cmd_name(args)
    return name in ("tmux", "arouter")


@pytest.fixture(autouse=True)
def _block_live_tmux_and_arouter_subprocess(monkeypatch):
    """Fail fast if a fleet unit test leaks into live tmux or arouter CLI."""
    orig_run = subprocess.run
    orig_popen = subprocess.Popen
    orig_check_output = subprocess.check_output
    orig_check_call = subprocess.check_call

    def guarded_run(args, *a, **kw):
        if _is_blocked_live_cmd(args):
            raise RuntimeError(f"Live subprocess call blocked under test/fleet pytest: {args!r}")
        return orig_run(args, *a, **kw)

    def guarded_popen(args, *a, **kw):
        if _is_blocked_live_cmd(args):
            raise RuntimeError(f"Live Popen call blocked under test/fleet pytest: {args!r}")
        return orig_popen(args, *a, **kw)

    def guarded_check_output(args, *a, **kw):
        if _is_blocked_live_cmd(args):
            raise RuntimeError(f"Live check_output call blocked under test/fleet pytest: {args!r}")
        return orig_check_output(args, *a, **kw)

    def guarded_check_call(args, *a, **kw):
        if _is_blocked_live_cmd(args):
            raise RuntimeError(f"Live check_call call blocked under test/fleet pytest: {args!r}")
        return orig_check_call(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", guarded_run)
    monkeypatch.setattr(subprocess, "Popen", guarded_popen)
    monkeypatch.setattr(subprocess, "check_output", guarded_check_output)
    monkeypatch.setattr(subprocess, "check_call", guarded_check_call)
