"""Architectural DAG and import-boundary regression gate.

Resolves static imports, relative imports, dynamic literal imports
(importlib.import_module / __import__), and compatibility aliases.
"""

from __future__ import annotations

import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "src"

ROUTER_FLEET_EXCEPTIONS = {
    "router/fleet.py",
    "router/notify.py",
    "router/cli.py",
}

COMPAT_ALIASES = {
    "router.fleet": "fleet",
    "router.notify": "fleet.notify",
}


def _module_name_for_path(py_file: pathlib.Path) -> str:
    rel = py_file.relative_to(SRC).with_suffix("")
    parts = list(rel.parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _resolve_relative(current_mod: str, is_pkg: bool, level: int, module: str | None) -> str:
    pkg_parts = current_mod.split(".") if is_pkg else current_mod.split(".")[:-1]
    drop = max(0, level - 1)
    base = pkg_parts[: len(pkg_parts) - drop] if drop else pkg_parts
    if module:
        return ".".join([*base, module])
    return ".".join(base)


def _expand_alias(mod: str) -> str:
    for prefix, target in COMPAT_ALIASES.items():
        if mod == prefix:
            return target
        if mod.startswith(prefix + "."):
            return target + mod[len(prefix) :]
    return mod


def _imported_modules(py_file: pathlib.Path, *, resolve_aliases: bool = True) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    current_mod = _module_name_for_path(py_file)
    is_pkg = py_file.name == "__init__.py"
    mods: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                base = _resolve_relative(current_mod, is_pkg, node.level, node.module)
            else:
                base = node.module or ""
            if base:
                mods.add(base)
            for alias in node.names:
                if alias.name != "*":
                    mods.add(f"{base}.{alias.name}" if base else alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                mods.add(alias.name)
        elif isinstance(node, ast.Call):
            fn = node.func
            is_dyn = (
                (isinstance(fn, ast.Name) and fn.id in ("__import__", "import_module"))
                or (isinstance(fn, ast.Attribute) and fn.attr == "import_module")
            )
            if is_dyn and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                mods.add(node.args[0].value)

    if resolve_aliases:
        expanded = set(mods)
        for m in mods:
            expanded.add(_expand_alias(m))
        return expanded
    return mods


def test_core_layer_has_no_upward_imports():
    for p in sorted((SRC / "core").rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        mods = _imported_modules(p)
        bad = [m for m in mods if m.split(".")[0] in ("router", "sessions", "actl", "fleet")]
        assert not bad, f"{p.relative_to(SRC)} imports higher layers: {bad}"


def test_router_package_cannot_import_or_alias_fleet():
    for p in sorted((SRC / "router").rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        rel = p.relative_to(SRC).as_posix()
        if rel in ROUTER_FLEET_EXCEPTIONS:
            continue
        mods = _imported_modules(p, resolve_aliases=True)
        bad = [m for m in mods if m == "fleet" or m.startswith("fleet.")]
        assert not bad, f"{rel} must not import or resolve to fleet: {bad}"


def test_router_hooks_has_no_notify_or_fleet_dependency():
    mods = _imported_modules(SRC / "router/hooks.py", resolve_aliases=True)
    bad = [m for m in mods if "notify" in m or m == "fleet" or m.startswith("fleet.")]
    assert not bad, f"router/hooks.py must not import notify or fleet: {bad}"


def test_router_process_has_no_notify_or_fleet_imports():
    proc_dir = SRC / "router/process"
    proc_files = sorted(proc_dir.glob("*.py")) if proc_dir.is_dir() else [SRC / "router/process.py"]
    assert proc_files, "Expected router.process source files"
    for p in proc_files:
        mods = _imported_modules(p, resolve_aliases=True)
        bad = [m for m in mods if "notify" in m or m == "fleet" or m.startswith("fleet.")]
        assert not bad, f"{p.relative_to(SRC)} must not import notify or fleet: {bad}"


def test_router_empty_turn_guard_has_no_notify_or_fleet_imports():
    mods = _imported_modules(SRC / "router/empty_turn_guard.py", resolve_aliases=True)
    bad = [m for m in mods if "notify" in m or m == "fleet" or m.startswith("fleet.")]
    assert not bad, f"router/empty_turn_guard.py must not import notify or fleet: {bad}"


def test_fleet_package_has_no_router_notify_imports():
    py_files = [p for p in sorted((SRC / "fleet").rglob("*.py")) if "__pycache__" not in p.parts]
    assert py_files, "Expected Python modules under src/fleet/"
    for p in py_files:
        mods = _imported_modules(p, resolve_aliases=False)
        bad = [m for m in mods if m == "router.notify" or m.startswith("router.notify.")]
        assert not bad, f"{p.relative_to(SRC)} must not import router.notify: {bad}"
