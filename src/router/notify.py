"""Compatibility alias forwarding router.notify -> fleet.notify for legacy callers & frozen tests."""

from __future__ import annotations

import importlib
import sys

_fleet_notify = importlib.import_module("fleet.notify")

if __name__ == "__main__":
    raise SystemExit(_fleet_notify.main())

sys.modules[__name__] = _fleet_notify
