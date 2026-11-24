"""Verbatim Sessions picker & panel TTL tests restored from 8fa9892 / c69688f5afad."""
from __future__ import annotations

import pytest

from fleet import notify as notify_mod
from fleet.core import commands


def test_sessions_card_skips_empty_active_and_numbers_picks(monkeypatch):
    monkeypatch.setattr("fleet.transports.telegram._configured_chat_id", lambda: "-1001234567890")
    catalog = {
        "main": [],
        "sub": [],
        "history": [
            {
                "session": "year-cheap",
                "sha": "4e23a96f",
                "query": "what year is it?",
                "tier": "cheap",
                "when": "4s",
                "thread_id": 0,
                "open": False,
                "live": False,
            },
            {
                "session": "rhino",
                "sha": "2dd82b32",
                "query": "are rhinos insects?",
                "tier": "cheap",
                "when": "1m",
                "thread_id": 1863,
                "open": True,
                "live": True,
            },
        ],
    }
    text, kb = commands.format_sessions_card(catalog, page=0, needle="")
    assert "🟢 **Main**" not in text
    assert "🧩 **Subs**" not in text
    assert "📜 **History**" in text
    assert "1️⃣ **year-cheap**" in text
    assert "what year is it?" in text
    assert kb[0][0]["text"] == "1"
    assert kb[0][0]["callback_data"] == "go:1"
    assert kb[0][1]["callback_data"] == "go:2"
    assert "url" not in kb[0][1]
    assert kb[-1][-1]["callback_data"] == "sessions:all"

    catalog["main"] = [
        {
            "session": "rats",
            "sha": "abcd",
            "query": "are rats insects?",
            "tier": "cheap",
            "when": "12s",
            "thread_id": 1900,
            "open": True,
            "live": True,
            "entry": {"session": "rats", "label": "rats"},
        }
    ]
    text, _kb = commands.format_sessions_card(catalog, page=0, needle="")
    assert "🟢 **Main**" in text
    assert "1️⃣ **rats**" in text

    hist = [
        {
            "session": f"old-{i}",
            "sha": str(i),
            "query": f"q{i}",
            "tier": "cheap",
            "when": "1s",
            "thread_id": 0,
            "open": False,
            "live": False,
        }
        for i in range(12)
    ]
    paged, kb_p = commands.format_sessions_card(
        {"main": [], "sub": [], "history": hist}, page=0, needle=""
    )
    assert "1–10 of 12" in paged
    assert sum(1 for row in kb_p for b in row if str(b.get("text") or "").isdigit()) == 10
    nav = kb_p[-1]
    assert nav[-1]["callback_data"] == "sessions:next"
    assert nav[-1]["text"] == "next ➡️"

    paged2, kb_p2 = commands.format_sessions_card(
        {
            "main": [
                {
                    "session": "flys",
                    "sha": "x",
                    "query": "q",
                    "tier": "cheap",
                    "when": "1s",
                    "thread_id": 1,
                    "open": True,
                    "live": True,
                    "entry": {"session": "flys", "label": "flys"},
                }
            ],
            "sub": [],
            "history": hist,
        },
        page=1,
        needle="",
    )
    assert "🟢 **Main**" not in paged2
    assert "🧩 **Subs**" not in paged2
    assert "📜 **History**" in paged2
    assert "flys" not in paged2
    assert any(b.get("callback_data") == "sessions:prev" for row in kb_p2 for b in row)

    filtered, _kbf = commands.format_sessions_card(
        {"main": [], "sub": [], "history": hist}, page=0, needle="old-6"
    )
    assert "1️⃣ **old-6**" in filtered
    assert "old-0" not in filtered


def test_sessions_pick_reopens_closed(monkeypatch):
    resumed = []
    monkeypatch.setattr("fleet.transports.telegram._configured_chat_id", lambda: "-1001")
    monkeypatch.setattr(commands, "_send_telegram", lambda *_a, **_k: True)
    monkeypatch.setattr(commands, "get_running_sessions", lambda: [])
    fake_resume = lambda sha, text, **_k: resumed.append((sha, text)) or True
    monkeypatch.setattr(commands, "spawn_resume_reply", fake_resume)
    monkeypatch.setattr("fleet.spawn_resume_reply", fake_resume, raising=False)
    monkeypatch.setattr(notify_mod, "cancel_kill_autoclose", lambda *_a, **_k: None)
    monkeypatch.setattr(notify_mod, "upsert_topic_record", lambda *_a, **_k: None)
    monkeypatch.setattr(notify_mod, "reopen_forum_topic", lambda *_a, **_k: True)
    monkeypatch.setattr(notify_mod, "get_or_create_forum_topic", lambda *_a, **_k: 55)
    monkeypatch.setattr(notify_mod, "update_forum_topic_status", lambda *_a, **_k: True)
    commands._SESSIONS_PICKS = [
        {
            "session": "year-cheap",
            "sha": "4e23a96f",
            "thread_id": 0,
            "open": False,
            "live": False,
        }
    ]
    assert commands.handle_sessions_pick(1) == "go-reopen"
    assert resumed == []  # Silent reopen awaits user follow-up


def test_sessions_panel_ttl_and_safety_retire(tmp_path, monkeypatch):
    deleted = []
    monkeypatch.setattr(notify_mod, "_session_meta_dir", lambda: tmp_path)
    monkeypatch.setattr(
        notify_mod,
        "delete_telegram_message",
        lambda mid, cfg=None: deleted.append(int(mid)) or True,
    )
    notify_mod.note_sessions_panel(101, ttl_s=60.0, now=0.0)
    notify_mod.note_sessions_panel(102, ttl_s=60.0, now=0.0)
    assert notify_mod.finalize_ephemeral_messages(now=59.0) == []
    notify_mod.retire_sessions_panels(delay_s=2.0, now=59.0)
    gone = notify_mod.finalize_ephemeral_messages(now=61.5)
    assert 101 in gone and 102 in gone
    assert deleted == [101, 102]
    notify_mod.note_sessions_panel(103, ttl_s=60.0, now=100.0)
    assert notify_mod.finalize_ephemeral_messages(now=160.0) == [103]


def test_sessions_card_bottom_history_index_line():
    history = [
        {"session": f"s-{i}", "sha": f"{i:08x}", "tier": "cheap", "when": f"{i}m", "query": f"q{i}", "section": "history"}
        for i in range(1, 25)
    ]
    text, _kb = commands.format_sessions_card(catalog={"main": [], "sub": [], "history": history}, page=0, needle="")
    assert text.count("📜 **History** · 1–10 of 24") == 2
    assert text.rfind("📜 **History** · 1–10 of 24") < text.rfind("Tap a number")
