"""PR 2b unit and compatibility tests for Telegram Bot API wire-layer."""

from __future__ import annotations

import json
import urllib.error

from router import notify
from fleet.transports.telegram import api


def test_telegram_creds_and_message_id():
    assert api.telegram_creds({"telegram": {"bot_token": "tok", "chat_id": -1001}}) == ("tok", "-1001")
    assert api.telegram_creds({}) == ("", "")
    assert api.telegram_message_id(b'{"ok": true, "result": {"message_id": 42}}') == 42
    assert api.telegram_message_id(b"not-json") is None


def test_notify_facade_forwards_post_and_creds_monkeypatches(monkeypatch):
    monkeypatch.delenv("ATOOLS_NOTIFY_DISABLE", raising=False)
    calls = []

    def fake_post(url, body, headers, timeout=8.0):
        calls.append((url, json.loads(body.decode("utf-8"))))
        return b'{"ok": true, "result": {"message_id": 99}}'

    monkeypatch.setattr(notify, "_load_notify_cfg", lambda: {"telegram": {"bot_token": "T", "chat_id": "C"}})
    monkeypatch.setattr(notify, "_post", fake_post)
    monkeypatch.setattr(notify, "get_or_create_forum_topic", lambda s, cfg=None: 777)

    mid = notify.send_telegram("demo-sess", "abc123", "**hi**", extra={"mode": "turn", "keyboard": []})
    assert mid == 99
    assert calls[0][0].endswith("/sendMessage")
    assert calls[0][1]["message_thread_id"] == 777
    assert calls[0][1]["parse_mode"] == "HTML"

    assert notify.delete_telegram_message(99) is True
    assert calls[1][0].endswith("/deleteMessage")


def test_edit_reply_markup_sends_empty_inline_keyboard_to_strip_buttons():
    calls = []

    def fake_post(url, body, headers, timeout=5.0):
        calls.append((url, json.loads(body.decode("utf-8"))))
        return b'{"ok": true}'

    ok = api.edit_telegram_reply_markup(
        42,
        keyboard=[],
        cfg={"telegram": {"bot_token": "T", "chat_id": "C"}},
        cfg_loader=lambda: {},
        creds_fn=api.telegram_creds,
        post_fn=fake_post,
    )
    assert ok is True
    assert calls[0][0].endswith("/editMessageReplyMarkup")
    assert calls[0][1]["reply_markup"] == {"inline_keyboard": []}


def test_edit_reply_markup_not_modified_counts_as_success():
    def fake_post(url, body, headers, timeout=5.0):
        raise urllib.error.URLError("Bad Request: message is not modified")

    ok = api.edit_telegram_reply_markup(
        42,
        keyboard=None,
        cfg={"telegram": {"bot_token": "T", "chat_id": "C"}},
        cfg_loader=lambda: {},
        creds_fn=api.telegram_creds,
        post_fn=fake_post,
    )
    assert ok is True
