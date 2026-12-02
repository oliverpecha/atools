"""Unit tests for router.fleet.reconciler (PR 3 / BUG B ledger self-healing)."""

from __future__ import annotations

from router.fleet.core.reconciler import (
    _session_name_from_topic_title,
    reconcile_inbound_topic,
)
from router.notify import load_topics_registry, resolve_session_by_topic


def test_session_name_from_topic_title():
    assert _session_name_from_topic_title("🟢 cp1-cur-195921 · VPS") == "cp1-cur-195921"
    assert _session_name_from_topic_title("⏳ my_sess-1 · Ready") == "my_sess-1"
    assert _session_name_from_topic_title("General") == "General"
    assert _session_name_from_topic_title("") is None


def test_reconcile_inbound_topic_self_heals_orphan(tmp_path, monkeypatch):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path))
    msg = {
        "message_id": 101,
        "message_thread_id": 7777,
        "forum_topic_created": {"name": "🟢 orphan-sess-1 · VPS"},
    }
    assert resolve_session_by_topic(7777) is None
    healed = reconcile_inbound_topic(msg, chat_id="-100123456")
    assert healed == "orphan-sess-1"
    assert resolve_session_by_topic(7777) == "orphan-sess-1"
    reg = load_topics_registry().get("topics") or {}
    assert reg["orphan-sess-1"]["thread_id"] == 7777
