"""PR 2f unit and compatibility tests for Telegram Forum Topic lifecycle."""

from __future__ import annotations

import json

from router import notify
from router.fleet.transports.telegram import topics


def test_topic_title_and_close_disabled():
    assert topics.forum_topic_title("feat-a", suffix="vibing", display_label_fn=lambda s: s) == "feat-a · vibing"
    assert topics.close_forum_topic("feat-a") is False


def test_notify_facade_forwards_topic_create_and_resolve(tmp_path, monkeypatch):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path))
    calls = []

    def fake_post(url, body, headers, timeout=8.0):
        calls.append((url, json.loads(body.decode("utf-8"))))
        if url.endswith("/createForumTopic"):
            return b'{"ok": true, "result": {"message_thread_id": 321}}'
        return b'{"ok": true, "result": []}'

    monkeypatch.setattr(notify, "_load_notify_cfg", lambda: {
        "telegram": {"bot_token": "T", "chat_id": "-1001", "auto_topics": True}
    })
    monkeypatch.setattr(notify, "_post", fake_post)
    monkeypatch.setattr(notify, "_forum_icon_id_cache", {})

    tid = notify.get_or_create_forum_topic("demo-topic")
    assert tid == 321
    assert notify.resolve_session_by_topic(321) == "demo-topic"
    assert any(u.endswith("/createForumTopic") for u, _ in calls)
