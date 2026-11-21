"""Compatibility alias forwarding fleet.engines.tmux_io -> router.engines.tmux_io."""

import importlib
import sys

_mod = importlib.import_module("router.engines.tmux_io")
sys.modules[__name__] = _mod
