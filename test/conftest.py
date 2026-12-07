"""Shared pytest hooks for atools."""

from __future__ import annotations

import os


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    if os.environ.get("ATOOLS_NO_LENGTH_AUDIT", "") == "1":
        return
    try:
        from pathlib import Path
        from actl.length_audit import format_report

        repo_root = Path(__file__).resolve().parents[1]
        use_color = bool(getattr(terminalreporter._tw, "hasmarkup", False))
        report = format_report(repo_root, use_color=use_color)
        terminalreporter.write(report)
    except Exception:
        pass
