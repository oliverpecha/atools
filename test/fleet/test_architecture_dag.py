"""Architectural DAG and import-boundary regression gate."""

from __future__ import annotations

import ast
import pathlib

SRC = pathlib.Path("/root/atools/src")


def _imported_modules(py_file: pathlib.Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"))
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                mods.add(alias.name)
    return mods


def test_core_layer_has_no_upward_imports():
    for p in sorted((SRC / "core").rglob("*.py")):
        mods = _imported_modules(p)
        bad = [m for m in mods if m.split(".")[0] in ("router", "sessions", "actl", "fleet")]
        assert not bad, f"{p.relative_to(SRC)} imports higher layers: {bad}"


def test_router_process_has_no_notify_imports():
    mods = _imported_modules(SRC / "router/process.py")
    bad = [m for m in mods if "notify" in m]
    assert not bad, f"router/process.py must not import notify: {bad}"


def test_fleet_leaf_modules_do_not_import_router_notify():
    leaf_paths = [
        SRC / "router/fleet/core/contracts.py",
        SRC / "router/fleet/formatting.py",
        SRC / "router/fleet/cards.py",
        SRC / "router/fleet/notifiers/bark.py",
        SRC / "router/fleet/notifiers/push.py",
        SRC / "router/fleet/transports/base.py",
        SRC / "router/fleet/transports/telegram/api.py",
        SRC / "router/fleet/transports/telegram/attachments.py",
        SRC / "router/fleet/transports/telegram/ephemeral.py",
        SRC / "router/fleet/transports/telegram/keyboards.py",
        SRC / "router/fleet/transports/telegram/topic_store.py",
        SRC / "router/fleet/transports/telegram/topic_ledger.py",
        SRC / "router/fleet/transports/telegram/topics.py",
    ]
    for p in leaf_paths:
        assert p.is_file(), f"Missing expected module: {p}"
        mods = _imported_modules(p)
        bad = [m for m in mods if m == "router.notify" or m.startswith("router.notify.")]
        assert not bad, f"{p.relative_to(SRC)} must not import router.notify: {bad}"
