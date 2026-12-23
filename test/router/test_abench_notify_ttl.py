"""Unit tests for abench Telegram extra: category, general_group, and pre-48h ttl_s."""
from __future__ import annotations

import sys
import types

from bench.notify import notify_telegram_best_effort


def _install_fake_send(monkeypatch, send_fn):
    fake_fleet_notify = types.ModuleType("fleet.notify")
    fake_fleet_notify.send_telegram = send_fn  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fleet.notify", fake_fleet_notify)


def test_notify_disabled_returns_false_without_send(monkeypatch) -> None:
    calls = []

    def _fake_send(*args, **kwargs):
        calls.append((args, kwargs))
        return True

    _install_fake_send(monkeypatch, _fake_send)
    monkeypatch.setenv("ATOOLS_NOTIFY_DISABLE", "1")

    assert notify_telegram_best_effort("hello", suite_id="s1") is False
    assert calls == []


def test_notify_passes_lifecycle_category_bench_group_and_ttl(monkeypatch) -> None:
    sent = []

    def _fake_send(session_name, sha_tag, message, extra=None):
        sent.append(
            {
                "session_name": session_name,
                "sha_tag": sha_tag,
                "message": message,
                "extra": extra,
            }
        )
        return True

    _install_fake_send(monkeypatch, _fake_send)
    monkeypatch.delenv("ATOOLS_NOTIFY_DISABLE", raising=False)

    assert notify_telegram_best_effort("alert msg", suite_id="s1") is True
    assert len(sent) == 1
    extra = sent[0]["extra"]
    assert extra["mode"] == "system"
    assert extra["category"] == "lifecycle_controls"
    assert extra["general_group"] == "bench_alert"
    assert extra["ttl_s"] == 129600


def test_notify_catches_send_telegram_exceptions(monkeypatch) -> None:
    def _boom(*args, **kwargs):
        raise RuntimeError("telegram down")

    _install_fake_send(monkeypatch, _boom)
    monkeypatch.delenv("ATOOLS_NOTIFY_DISABLE", raising=False)

    assert notify_telegram_best_effort("alert msg", suite_id="s1") is False
