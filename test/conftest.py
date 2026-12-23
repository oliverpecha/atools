"""Shared pytest hooks for atools."""

from __future__ import annotations

import os
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _hermetic_fleet_notify_env(request, monkeypatch):
    """Drop host notify switches for fleet tests only.

    abash and launchkit export ``ATOOLS_NOTIFY_DISABLE=1``, which makes
    ``fleet.notify`` / ``send_telegram`` return before a mocked ``_post``.
    Test-body ``monkeypatch.setenv`` still runs after this fixture, so a test
    can opt back into the disable path. Host Telegram credentials are removed
    as well so a forgotten ``_load_notify_cfg`` mock cannot reach the network.
    """
    nodeid = str(getattr(request.node, "nodeid", "")).replace("\\", "/")
    fspath = getattr(request.node, "fspath", "")
    in_fleet = "test/fleet/" in nodeid or "fleet" in Path(str(fspath)).parts
    if not in_fleet:
        return
    monkeypatch.delenv("ATOOLS_NOTIFY_DISABLE", raising=False)
    monkeypatch.delenv("ATOOLS_TG_BOT_TOKEN", raising=False)
    monkeypatch.delenv("ATOOLS_TG_CHAT_ID", raising=False)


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
