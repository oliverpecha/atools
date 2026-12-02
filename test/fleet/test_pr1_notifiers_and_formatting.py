"""PR 1 unit and compatibility tests for labels, formatting, and one-way notifiers."""

from __future__ import annotations

import json
import pathlib

import pytest

from core.labels import label_depth_level
from router import notify
from fleet.formatting import (
    chunk_text,
    excerpt,
    html_esc,
    markdown_to_telegram_html,
    split_utf16,
    utf16_len,
)
from fleet.notifiers.bark import bark_url, send_bark
from fleet.notifiers.push import send_push


def test_label_depth_level_and_sessions_decoupled():
    assert label_depth_level("feat-L0") == 0
    assert label_depth_level("feat-L2") == 2
    assert label_depth_level("plain-session") is None
    assert notify.label_depth_level("x-L3") == 3

    sessions_cli = (pathlib.Path(__file__).resolve().parents[2] / "src" / "sessions" / "cli.py").read_text(encoding="utf-8")
    assert "from router.notify import" not in sessions_cli


def test_formatting_helpers():
    assert html_esc("a < b & c > d") == "a &lt; b &amp; c &gt; d"
    assert markdown_to_telegram_html("**bold** and `x < y`") == "<b>bold</b> and <code>x &lt; y</code>"
    assert utf16_len("😀") == 2
    assert split_utf16("😀😀", 2) == ["😀", "😀"]
    assert chunk_text("line1\nline2", max_chars=20) == ["line1\nline2"]
    assert excerpt("hello", limit=10) == "hello"


def test_bark_and_push_direct_di(monkeypatch):
    monkeypatch.delenv("ATOOLS_NOTIFY_DISABLE", raising=False)
    calls = []

    def fake_post(url, body, headers):
        calls.append((url, body, headers))
        return b"ok"

    assert bark_url({"url": "https://api.day.app", "device_key": "abc"}) == "https://api.day.app/abc"
    assert send_bark(
        "Done",
        "All green",
        cfg_loader=lambda: {"bark": {"url": "https://api.day.app/abc", "sound": "bell"}},
        post_fn=fake_post,
    )
    assert calls[-1][0] == "https://api.day.app/abc"
    payload = json.loads(calls[-1][1].decode("utf-8"))
    assert payload["title"] == "Done"
    assert payload["sound"] == "bell"

    assert send_push(
        "Done",
        "Body",
        cfg_loader=lambda: {"url": "https://ntfy.sh/topic", "token": "tok"},
        post_fn=fake_post,
    )
    assert calls[-1][0] == "https://ntfy.sh/topic"
    assert calls[-1][2]["Authorization"] == "Bearer tok"


def test_notify_facade_forwards_monkeypatches(monkeypatch):
    monkeypatch.delenv("ATOOLS_NOTIFY_DISABLE", raising=False)
    posted = []

    monkeypatch.setattr(notify, "_load_notify_cfg", lambda: {
        "bark": "https://api.day.app/k1",
        "url": "https://ntfy.sh/t1",
    })
    monkeypatch.setattr(notify, "_post", lambda url, body, headers: posted.append(url) or b"ok")

    assert notify.send_bark("T", "M") is True
    assert notify.send_push("T", "M") is True
    assert posted == ["https://api.day.app/k1", "https://ntfy.sh/t1"]
