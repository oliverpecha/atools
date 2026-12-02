"""Pytest configuration for abench unit tests."""
from __future__ import annotations

import os
import sys
from pathlib import Path

SRC_DIR = str(Path(__file__).resolve().parents[2] / "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import pytest

@pytest.fixture(autouse=True)
def _disable_bench_notifications(monkeypatch):
    """Disable notifications only for bench tests without polluting sibling suites."""
    monkeypatch.setenv("ATOOLS_NOTIFY_DISABLE", "1")
