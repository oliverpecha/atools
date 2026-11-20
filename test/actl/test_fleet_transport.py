"""Unit tests for Transport protocol, TelegramTransport, and transport-agnostic daemon loop."""

from __future__ import annotations

from typing import Any

from router.fleet.daemon import run_fleet
from router.fleet.transports import TelegramTransport, Transport, default_transports


class _DummyTransport:
    name = "dummy"

    def __init__(self) -> None:
        self.started = False
        self.polls = 0
        self.routed: list[dict[str, Any]] = []

    def start(self) -> None:
        self.started = True

    def poll_tick(self, timeout: int = 2) -> None:
        self.polls += 1

    def route_update(self, update: dict[str, Any]) -> str:
        self.routed.append(update)
        return "ok"


def test_telegram_transport_implements_protocol():
    t = TelegramTransport()
    assert isinstance(t, Transport)
    assert t.name == "telegram"
    defaults = default_transports()
    assert len(defaults) == 1
    assert isinstance(defaults[0], TelegramTransport)


def test_run_fleet_drives_multiple_transports_without_telegram(monkeypatch):
    import router.fleet as fleet_mod

    t1 = _DummyTransport()
    t2 = _DummyTransport()
    watch_calls = []
    reconcile_calls = []

    monkeypatch.setattr(fleet_mod, "watch_turns_once", lambda state=None: watch_calls.append(1) or [])
    monkeypatch.setattr(fleet_mod, "reconcile_forum_topics", lambda now=None, state=None: reconcile_calls.append(1) or {})
    monkeypatch.setattr(fleet_mod, "_fleet_log", lambda _msg: None)

    run_fleet(loop_sleep=0.0, transports=[t1, t2], max_ticks=2)

    assert t1.started is True
    assert t2.started is True
    assert t1.polls == 2
    assert t2.polls == 2
    assert len(watch_calls) == 2
    assert len(reconcile_calls) == 1
