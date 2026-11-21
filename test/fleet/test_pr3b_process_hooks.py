"""Phase 3b tests: router.process decoupling and lifecycle hooks."""

from __future__ import annotations

import ast
import pathlib

from router import hooks


def test_process_py_has_zero_notify_imports():
    src = pathlib.Path("/root/atools/src/router/process.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert "notify" not in node.module, f"Forbidden import: {node.module}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert "notify" not in alias.name, f"Forbidden import: {alias.name}"


def test_hooks_dispatch_to_registered_listeners(monkeypatch):
    monkeypatch.delenv("ATOOLS_NOTIFY_DISABLE", raising=False)
    seen = []
    hooks.clear_hooks()
    try:
        hooks.register_hook("session_started", lambda p: seen.append(("started", p)))
        hooks.register_hook("user_turn", lambda p: seen.append(("user_turn", p)))
        hooks.register_hook("session_finished", lambda p: seen.append(("finished", p)))

        hooks.emit_session_started("s1", "hi", origin="vps")
        hooks.emit_user_turn("s1", "next", sha="abc")
        hooks.emit_session_finished("s1")

        assert [k for k, _ in seen] == ["started", "user_turn", "finished"]
        assert seen[0][1]["session"] == "s1"
        assert seen[1][1]["sha"] == "abc"
    finally:
        hooks.clear_hooks()
