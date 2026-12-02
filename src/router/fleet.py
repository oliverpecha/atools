"""Compatibility alias forwarding router.fleet.* -> top-level fleet.* for frozen tests."""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import sys


class _RouterFleetAliasLoader(importlib.abc.Loader):
    def __init__(self, target_name: str) -> None:
        self._target_name = target_name

    def create_module(self, spec: importlib.machinery.ModuleSpec):
        mod = importlib.import_module(self._target_name)
        sys.modules[spec.name] = mod
        return mod

    def exec_module(self, module) -> None:
        return None


class _RouterFleetAliasFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname: str, path=None, target=None):
        if fullname == "router.fleet" or fullname.startswith("router.fleet."):
            target_name = "fleet" + fullname[len("router.fleet") :]
            target_spec = importlib.util.find_spec(target_name)
            if target_spec is None:
                return None
            return importlib.machinery.ModuleSpec(
                fullname,
                _RouterFleetAliasLoader(target_name),
                is_package=target_spec.submodule_search_locations is not None,
            )
        return None


if not any(isinstance(f, _RouterFleetAliasFinder) for f in sys.meta_path):
    sys.meta_path.insert(0, _RouterFleetAliasFinder())

_fleet_pkg = importlib.import_module("fleet")
sys.modules[__name__] = _fleet_pkg
