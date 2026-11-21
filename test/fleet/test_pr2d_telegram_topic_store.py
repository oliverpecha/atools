"""PR 2d unit and compatibility tests for Telegram topic_store."""

from __future__ import annotations

from router import notify
from router.fleet.transports.telegram import topic_store


def test_topic_registry_and_message_records_di(tmp_path):
    meta_fn = lambda: tmp_path

    rec = topic_store.upsert_topic_record("sess-a", meta_dir_fn=meta_fn, thread_id=42, state="working")
    assert rec["thread_id"] == 42
    assert topic_store.dedicated_topic_id("sess-a", meta_dir_fn=meta_fn) == 42
    assert (tmp_path / "sess-a.tg_topic").read_text(encoding="utf-8").strip() == "42"

    topic_store.remember_topic_message("sess-a", 101, thread_id=42, meta_dir_fn=meta_fn)
    topic_store.remember_topic_message("sess-a", 102, thread_id=42, meta_dir_fn=meta_fn)
    assert topic_store.load_topic_message_ids("sess-a", meta_dir_fn=meta_fn) == [101, 102]


def test_notify_facade_forwards_topic_store_monkeypatches(tmp_path, monkeypatch):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path))
    monkeypatch.setattr(notify, "dedicated_topic_id", lambda s: 999 if s == "sess-b" else None)

    assert notify._is_dedicated_topic("sess-b", 999) is True
    assert notify._is_dedicated_topic("sess-b", 123) is False
