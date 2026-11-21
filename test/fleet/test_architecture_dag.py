"""Architectural DAG and import-boundary regression gate."""

from __future__ import annotations

import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "src"

# Narrowly documented compatibility shims / optional CLI entrypoint permitted to touch fleet.
ROUTER_FLEET_EXCEPTIONS = {
    "router/fleet.py",
    "router/notify.py",
    "router/cli.py",
}


def _imported_modules(py_file: pathlib.Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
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
        if "__pycache__" in p.parts:
            continue
        mods = _imported_modules(p)
        bad = [m for m in mods if m.split(".")[0] in ("router", "sessions", "actl", "fleet")]
        assert not bad, f"{p.relative_to(SRC)} imports higher layers: {bad}"


def test_router_package_cannot_import_fleet():
    for p in sorted((SRC / "router").rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        rel = p.relative_to(SRC).as_posix()
        if rel in ROUTER_FLEET_EXCEPTIONS:
            continue
        mods = _imported_modules(p)
        bad = [m for m in mods if m == "fleet" or m.startswith("fleet.")]
        assert not bad, f"{rel} must not import fleet: {bad}"


def test_router_process_has_no_notify_or_fleet_imports():
    mods = _imported_modules(SRC / "router/process.py")
    bad = [m for m in mods if "notify" in m or m == "fleet" or m.startswith("fleet.")]
    assert not bad, f"router/process.py must not import notify or fleet: {bad}"


def test_fleet_package_has_no_router_notify_imports():
    py_files = [p for p in sorted((SRC / "fleet").rglob("*.py")) if "__pycache__" not in p.parts]
    assert py_files, "Expected Python modules under src/fleet/"
    for p in py_files:
        mods = _imported_modules(p)
        bad = [m for m in mods if m == "router.notify" or m.startswith("router.notify.")]
        assert not bad, f"{p.relative_to(SRC)} must not import router.notify: {bad}"
