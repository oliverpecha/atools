"""Phase 3b tests: router.process decoupling and lifecycle hooks."""

from __future__ import annotations

import ast
import pathlib

from fleet.daemon import register_fleet_hooks
from router import hooks

ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_process_py_has_zero_notify_imports():
    proc_dir = ROOT / "src" / "router" / "process"
    proc_files = sorted(proc_dir.glob("*.py")) if proc_dir.is_dir() else [ROOT / "src" / "router" / "process.py"]
    assert proc_files, "Expected router.process source files"
    for p in proc_files:
        src = p.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(p))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert "notify" not in node.module, f"Forbidden import in {p.name}: {node.module}"
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    assert "notify" not in alias.name, f"Forbidden import in {p.name}: {alias.name}"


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


def test_hooks_multiple_listeners_and_throwing_listener(monkeypatch):
    monkeypatch.delenv("ATOOLS_NOTIFY_DISABLE", raising=False)
    seen = []
    hooks.clear_hooks()
    try:
        def boom(_payload):
            raise RuntimeError("listener boom")

        hooks.register_hook("session_started", boom)
        hooks.register_hook("session_started", lambda p: seen.append(p["session"]))
        hooks.register_hook("session_finished", boom)
        hooks.register_hook("session_finished", lambda p: seen.append(f"fin:{p['session']}"))

        hooks.emit_session_started("s2", "hello")
        hooks.emit_session_finished("s2")

        assert seen == ["s2", "fin:s2"]
    finally:
        hooks.clear_hooks()


def test_hooks_notify_disable_suppresses_all_events(monkeypatch):
    monkeypatch.setenv("ATOOLS_NOTIFY_DISABLE", "1")
    seen = []
    hooks.clear_hooks()
    try:
        hooks.register_hook("session_started", lambda p: seen.append(("started", p)))
        hooks.register_hook("user_turn", lambda p: seen.append(("user_turn", p)))
        hooks.register_hook("session_finished", lambda p: seen.append(("finished", p)))

        hooks.emit_session_started("s3", "hi")
        hooks.emit_user_turn("s3", "next")
        hooks.emit_session_finished("s3")

        assert seen == []
    finally:
        hooks.clear_hooks()


def test_register_fleet_hooks_is_idempotent(monkeypatch):
    monkeypatch.delenv("ATOOLS_NOTIFY_DISABLE", raising=False)
    calls = []
    import fleet.notify as fn_mod

    monkeypatch.setattr(fn_mod, "announce_session_started", lambda *a, **k: calls.append(("started", a[0])))
    monkeypatch.setattr(fn_mod, "mirror_user_turn_if_needed", lambda *a, **k: calls.append(("user_turn", a[0])))
    monkeypatch.setattr(fn_mod, "notify_session_finished", lambda *a, **k: calls.append(("finished", a[0])))

    hooks.clear_hooks()
    try:
        register_fleet_hooks()
        register_fleet_hooks()
        register_fleet_hooks()

        assert len(hooks._HOOKS["session_started"]) == 1
        assert len(hooks._HOOKS["user_turn"]) == 1
        assert len(hooks._HOOKS["session_finished"]) == 1

        hooks.emit_session_started("s4", "go")
        hooks.emit_user_turn("s4", "follow")
        hooks.emit_session_finished("s4")

        assert calls == [("started", "s4"), ("user_turn", "s4"), ("finished", "s4")]
    finally:
        hooks.clear_hooks()
