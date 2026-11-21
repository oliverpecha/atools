"""Compatibility alias forwarding fleet.engines.pane -> router.engines.pane."""

import importlib
import sys

_mod = importlib.import_module("router.engines.pane")
sys.modules[__name__] = _mod
