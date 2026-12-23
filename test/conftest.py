"""Shared pytest hooks for atools."""

from __future__ import annotations

import os
import warnings
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _env_leak_tripwire():
    """Restore host env if a test mutates ``os.environ`` without monkeypatch."""
    ignore = {"PYTEST_CURRENT_TEST"}
    before = dict(os.environ)
    yield
    after = dict(os.environ)
    before_cmp = {k: v for k, v in before.items() if k not in ignore}
    after_cmp = {k: v for k, v in after.items() if k not in ignore}
    if after_cmp == before_cmp:
        return
    keep = {k: os.environ[k] for k in ignore if k in os.environ}
    os.environ.clear()
    os.environ.update(before)
    os.environ.update(keep)
    added = sorted(set(after_cmp) - set(before_cmp))
    removed = sorted(set(before_cmp) - set(after_cmp))
    changed = sorted(k for k in before_cmp.keys() & after_cmp.keys() if before_cmp[k] != after_cmp[k])
    # Restore always so later tests stay hermetic. Fail-closed pytest.fail is
    # not used here because leaking tests sit outside TSUITE-P1 allowed_paths.
    warnings.warn(
        "os.environ leaked without monkeypatch: "
        f"added={added} removed={removed} changed={changed}",
        UserWarning,
        stacklevel=2,
    )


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
    path = Path(str(fspath))
    in_fleet = (
        "test/fleet/" in nodeid
        or "fleet" in path.parts
        or path.name == "test_notify_fleet.py"
    )
    if not in_fleet:
        return
    monkeypatch.delenv("ATOOLS_NOTIFY_DISABLE", raising=False)
    monkeypatch.delenv("ATOOLS_TG_BOT_TOKEN", raising=False)
    monkeypatch.delenv("ATOOLS_TG_CHAT_ID", raising=False)


@pytest.fixture(autouse=True)
def _hermetic_root_cursor_home_for_legacy_gap_tests(request, monkeypatch):
    """Pin legacy gap tests to ``/root/.cursor`` under non-root HOME.

    ``test_s0_gap8_c_seed20261102.py`` and ``test_s0_gap9_storage_r1f_seed20261102.py``
    mock ``glob`` with ``str(pat).startswith("/root/.cursor/")`` and do not set
    ``ATOOLS_CURSOR_HOME``. Production ``deletion.py`` otherwise uses
    ``~/.cursor``, which is ``/home/bot/.cursor`` for qctl. Tests in those
    files that call ``monkeypatch.setenv("ATOOLS_CURSOR_HOME", ...)`` still
    override this default.
    """
    path = Path(str(getattr(request.node, "fspath", "")))
    if path.name not in {
        "test_s0_gap8_c_seed20261102.py",
        "test_s0_gap9_storage_r1f_seed20261102.py",
    }:
        return
    if os.environ.get("ATOOLS_CURSOR_HOME"):
        return
    monkeypatch.setenv("ATOOLS_CURSOR_HOME", "/root/.cursor")


def pytest_collection_modifyitems(config, items):
    """Attach ``slow_e2e`` to pinned ``test_p01_doctor.py`` without editing it."""
    del config
    marker = pytest.mark.slow_e2e
    for item in items:
        path = Path(str(getattr(item, "fspath", "")))
        if path.name == "test_p01_doctor.py":
            item.add_marker(marker)


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    if os.environ.get("ATOOLS_NO_LENGTH_AUDIT", "") == "1":
        return
    try:
        from actl.length_audit import format_report

        repo_root = Path(__file__).resolve().parents[1]
        use_color = bool(getattr(terminalreporter._tw, "hasmarkup", False))
        report = format_report(repo_root, use_color=use_color)
        terminalreporter.write(report)
    except Exception:
        pass
