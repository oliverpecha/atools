"""PR 2e unit and compatibility tests for Telegram topic_ledger."""

from __future__ import annotations

from router import notify
from router.fleet.transports.telegram import topic_ledger


def test_ledger_append_and_load_unclosed(tmp_path, monkeypatch):
    ledger_file = tmp_path / "ledger.jsonl"
    monkeypatch.setenv("ATOOLS_TOPIC_LEDGER_PATH", str(ledger_file))

    topic_ledger.append_topic_ledger(
        "created",
        "-1001",
        55,
        "sess-1",
        title="Demo",
        is_pytest_fn=lambda: False,
        meta_dir_fn=lambda: tmp_path,
        topic_ledger_path=ledger_file,
        router_config_path=tmp_path / "router.json",
    )
    unclosed = topic_ledger.load_unclosed_ledger_topics(chat_id="-1001", topic_ledger_path=ledger_file)
    assert 55 in unclosed
    assert unclosed[55]["session"] == "sess-1"

    topic_ledger.append_topic_ledger(
        "deleted",
        "-1001",
        55,
        "sess-1",
        is_pytest_fn=lambda: False,
        meta_dir_fn=lambda: tmp_path,
        topic_ledger_path=ledger_file,
        router_config_path=tmp_path / "router.json",
    )
    assert topic_ledger.load_unclosed_ledger_topics(chat_id="-1001", topic_ledger_path=ledger_file) == {}


def test_notify_facade_forwards_ledger_purge_monkeypatches(tmp_path, monkeypatch):
    ledger_file = tmp_path / "ledger.jsonl"
    monkeypatch.setenv("ATOOLS_TOPIC_LEDGER_PATH", str(ledger_file))
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path))

    posted = []
    monkeypatch.setattr(notify, "_load_notify_cfg", lambda: {"telegram": {"bot_token": "T", "chat_id": "-1001"}})
    monkeypatch.setattr(notify, "_post", lambda url, body, headers, timeout=8.0: posted.append(url) or b'{"ok": true}')
    monkeypatch.setattr(notify.time, "sleep", lambda _s: None)

    notify._append_topic_ledger("created", "-1001", 88, "sess-purge")
    purged = notify.purge_unclosed_ledger_topics(pace_seconds=0.1)
    assert purged == [88]
    assert len(posted) == 1
    assert posted[0].endswith("/deleteForumTopic")
