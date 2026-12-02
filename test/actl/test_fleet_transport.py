"""Unit tests for Transport protocol, TelegramTransport, and multi-transport broadcast."""

from __future__ import annotations

from typing import Any, Dict, Optional

from router.fleet.daemon import run_fleet
from router.fleet.transports import (
    TelegramTransport,
    Transport,
    broadcast_message,
    broadcast_mirror_user_turn,
    broadcast_status,
    broadcast_turn_ready,
    broadcast_typing,
    default_transports,
    set_active_transports,
)


class _DummyTransport:
    name = "dummy"

    def __init__(self) -> None:
        self.started = False
        self.polls = 0
        self.routed: list[dict[str, Any]] = []
        self.messages: list[tuple[str, str, str]] = []
        self.ready_turns: list[tuple[str, Dict[str, Any]]] = []
        self.mirrors: list[tuple[str, str]] = []
        self.statuses: list[tuple[str, str, str]] = []
        self.typings: list[str] = []

    def start(self) -> None:
        self.started = True

    def poll_tick(self, timeout: int = 2) -> None:
        self.polls += 1

    def route_update(self, update: dict[str, Any]) -> str:
        self.routed.append(update)
        return "ok"

    def send_message(
        self,
        session: str,
        sha: str,
        text: str,
        extra: Optional[Dict[str, Any]] = None,
    ) -> bool:
        self.messages.append((session, sha, text))
        return True

    def notify_turn_ready(self, session: str, telemetry: Dict[str, Any]) -> bool:
        self.ready_turns.append((session, telemetry))
        return True

    def mirror_user_turn(
        self,
        session: str,
        user_text: str,
        sha: str = "",
        skip_text: Optional[str] = None,
    ) -> bool:
        self.mirrors.append((session, user_text))
        return True

    def update_status(self, session: str, icon: str = "", suffix: str = "") -> bool:
        self.statuses.append((session, icon, suffix))
        return True

    def send_typing(self, session: str) -> None:
        self.typings.append(session)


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

    try:
        run_fleet(loop_sleep=0.0, transports=[t1, t2], max_ticks=2)
    finally:
        set_active_transports(None)

    assert t1.started is True
    assert t2.started is True
    assert t1.polls == 2
    assert t2.polls == 2
    assert len(watch_calls) == 2
    assert len(reconcile_calls) == 1


def test_outbound_broadcast_reaches_all_active_transports():
    t1 = _DummyTransport()
    t2 = _DummyTransport()
    set_active_transports([t1, t2])
    try:
        assert broadcast_message("s1", "abcd1234", "hello") is True
        assert broadcast_turn_ready("s1", {"last_msg": "done"}) is True
        assert broadcast_mirror_user_turn("s1", "user prompt", sha="abcd1234") is True
        assert broadcast_status("s1", icon="⏳", suffix="Processing") is True
        broadcast_typing("s1")
    finally:
        set_active_transports(None)

    for t in (t1, t2):
        assert t.messages == [("s1", "abcd1234", "hello")]
        assert t.ready_turns == [("s1", {"last_msg": "done"})]
        assert t.mirrors == [("s1", "user prompt")]
        assert t.statuses == [("s1", "⏳", "Processing")]
        assert t.typings == ["s1"]
