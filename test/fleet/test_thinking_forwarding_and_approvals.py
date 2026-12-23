"""Tests for Goose/JSONL thinking extraction, silent thought cards, 2-tier toggle,
non-redundant approval/max-turns UI, and .md log dumps with emoji milestones."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from unittest import mock

from fleet import cards, debrief, notify
from fleet.core import commands, watcher
from fleet.transports.telegram import api as tg_api, keyboards
from router.engines.pane import build_approval_keyboard
from sessions import audit as sess_audit, reader as sess_reader, storage as sess_storage


def _make_goose_db(db_path: Path) -> None:
    con = sqlite3.connect(str(db_path))
    con.execute(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            name TEXT,
            session_type TEXT,
            working_dir TEXT,
            created_at TEXT,
            updated_at TEXT,
            provider_name TEXT,
            model_config_json TEXT,
            input_tokens INTEGER,
            output_tokens INTEGER,
            cache_read_tokens INTEGER,
            total_tokens INTEGER,
            accumulated_input_tokens INTEGER,
            accumulated_output_tokens INTEGER,
            accumulated_cache_read_tokens INTEGER,
            accumulated_total_tokens INTEGER,
            accumulated_cost REAL
        )
        """
    )
    con.execute(
        """
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            role TEXT,
            content_json TEXT,
            metadata_json TEXT,
            created_timestamp INTEGER
        )
        """
    )
    con.execute(
        """
        INSERT INTO sessions VALUES (
            '20261128_9', 'sess-goose-think', 'user', '/tmp/work',
            '2026-11-28 00:02:08', '2026-11-28 00:02:23', 'google',
            '{"model_name":"gemini-3.8-flash","request_params":{"thinking_effort":"high"}}',
            100, 50, 0, 150, 100, 50, 0, 150, 0.004
        )
        """
    )
    rows = [
        ("20261128_9", "user", json.dumps([{"type": "text", "text": "Fix the lock"}]), "{}", 1000),
        (
            "20261128_9",
            "assistant",
            json.dumps([
                {"type": "thinking", "thinking": "**Diagnosing lock**\nFound stale flock handle blocking pytest."},
                {"type": "text", "text": "📍 **Plan**\nInspecting stale lock directory."},
                {"type": "toolRequest", "toolCall": {"value": {"name": "shell", "arguments": {"command": "ls /tmp/lock"}}}},
            ]),
            "{}",
            1001,
        ),
        (
            "20261128_9",
            "assistant",
            json.dumps([
                {"type": "thinking", "thinking": "**Tool-only reasoning**\nRunning cleanup command next."},
                {"type": "toolRequest", "toolCall": {"value": {"name": "shell", "arguments": {"command": "rm -rf /tmp/lock"}}}},
            ]),
            "{}",
            1002,
        ),
        (
            "20261128_9",
            "assistant",
            json.dumps([
                {"type": "text", "text": "Cleaned stale lock and tests pass."},
            ]),
            "{}",
            1003,
        ),
        ("20261128_9", "user", json.dumps([{"type": "text", "text": "Now verify"}]), "{}", 1004),
        (
            "20261128_9",
            "assistant",
            json.dumps([
                {"type": "thinking", "thinking": "**Verifying**\nRe-running suite to confirm green."},
                {"type": "toolRequest", "toolCall": {"value": {"name": "shell", "arguments": {"command": "pytest -q"}}}},
            ]),
            "{}",
            1005,
        ),
    ]
    con.executemany(
        "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp) VALUES (?, ?, ?, ?, ?)",
        rows,
    )
    con.commit()
    con.close()


def test_goose_reader_extracts_turn_and_prev_thoughts_without_polluting_prose(tmp_path, monkeypatch):
    db = tmp_path / "sessions.db"
    _make_goose_db(db)
    monkeypatch.setenv("GOOSE_SESSIONS_DB", str(db))
    sess_reader._GOOSE_SESSIONS_CACHE.clear()

    sessions = sess_reader.get_goose_sessions()
    assert len(sessions) == 1
    g = sessions[0]

    # Current turn has 1 thought (tool-only row), previous turn kept its 2 thoughts
    assert len(g["turn_thoughts"]) == 1
    assert "Re-running suite" in g["turn_thoughts"][0]
    assert len(g["prev_turn_thoughts"]) == 2
    assert "Found stale flock handle" in g["prev_turn_thoughts"][0]
    assert "Tool-only reasoning" in g["prev_turn_thoughts"][1]

    # Zero context-window bloat: thoughts NEVER leak into last_msg, turn_bubbles, or dialogue_pairs
    assert g["last_msg"] is None
    assert g["turn_bubbles"] == []
    for pair in g["dialogue_pairs"]:
        assert "Found stale flock handle" not in pair["text"]
        assert "Tool-only reasoning" not in pair["text"]
        assert "Re-running suite" not in pair["text"]


def test_canonical_export_and_markdown_dump_preserve_thoughts_and_emoji_milestones(tmp_path):
    db = tmp_path / "sessions.db"
    _make_goose_db(db)
    jsonl_out = tmp_path / "canonical.jsonl"

    ok = sess_storage.export_goose_sqlite_to_transcript_jsonl(
        db,
        "20261128_9",
        jsonl_out,
        canonical_id="canon-123",
        provenance_source=str(db),
    )
    assert ok is True
    raw_lines = [json.loads(ln) for ln in jsonl_out.read_text(encoding="utf-8").splitlines() if ln.strip()]
    block_types = [b["type"] for entry in raw_lines for b in entry["message"]["content"]]
    assert "thinking" in block_types

    # Markdown audit from canonical JSONL renders both thoughts and emoji-prefixed Milestones distinctly
    audit = sess_audit._load_session_audit(str(jsonl_out), "canon-123")
    roles = [item[0] for item in audit["dialogue"]]
    assert "MILESTONE" in roles
    assert "THOUGHT" in roles
    assert "AGENT" in roles

    md = sess_audit.format_session_markdown(audit)
    assert "## 📝 Plan" in md
    assert "## 🧠 Mulling: Diagnosing lock" in md
    assert "## 🧠 Mulling: Tool-only reasoning" in md
    assert "## ✅ Ready" in md


def test_two_tier_thinking_toggle_precedence(tmp_path, monkeypatch):
    monkeypatch.delenv("ATOOLS_FLEET_FORWARD_THINKING", raising=False)
    monkeypatch.setattr(notify, "_session_meta_dir", lambda: tmp_path)
    monkeypatch.setattr(notify, "_load_notify_cfg", lambda: {"telegram": {"bot_token": "T", "chat_id": "-1001"}})

    # Default is ON
    assert notify.global_forward_thinking_enabled() is True
    assert notify.forward_thinking_enabled("sess-a") is True

    # Global toggle OFF affects inheriting topics
    notify.set_global_forward_thinking(False)
    assert notify.global_forward_thinking_enabled() is False
    assert notify.forward_thinking_enabled("sess-a") is False

    # Per-topic override ON supersedes global OFF for sess-a only
    notify.set_topic_forward_thinking("sess-a", True)
    assert notify.forward_thinking_enabled("sess-a") is True
    assert notify.forward_thinking_enabled("sess-b") is False

    # Clearing override returns sess-a to inheriting global OFF
    notify.set_topic_forward_thinking("sess-a", None)
    assert notify.forward_thinking_enabled("sess-a") is False

    # Env override wins for global default
    monkeypatch.setenv("ATOOLS_FLEET_FORWARD_THINKING", "1")
    assert notify.global_forward_thinking_enabled() is True
    assert notify.forward_thinking_enabled("sess-b") is True


def test_silent_thought_card_uses_disable_notification_and_skips_topic_rename(tmp_path, monkeypatch):
    from fleet import state as fleet_state

    monkeypatch.delenv("ATOOLS_FLEET_FORWARD_THINKING", raising=False)
    monkeypatch.delenv("ATOOLS_NOTIFY_DISABLE", raising=False)
    monkeypatch.setattr(notify, "_session_meta_dir", lambda: tmp_path)
    seen_outbox = set()
    monkeypatch.setattr(fleet_state, "outbox_has", lambda s, eid, **_k: (s, eid) in seen_outbox)
    monkeypatch.setattr(fleet_state, "outbox_record", lambda s, eid, **_k: seen_outbox.add((s, eid)))
    monkeypatch.setattr(fleet_state, "turn_already_notified", lambda *_a, **_k: False)

    posted_payloads = []
    topic_renames = []

    def fake_post(url, body, headers):
        posted_payloads.append((url, json.loads(body.decode("utf-8"))))
        return json.dumps({"ok": True, "result": {"message_id": 700 + len(posted_payloads)}}).encode("utf-8")

    monkeypatch.setattr(notify, "_load_notify_cfg", lambda: {"telegram": {"bot_token": "T", "chat_id": "-1001"}})
    monkeypatch.setattr(notify, "telegram_transmit_allowed", lambda _s: True)
    monkeypatch.setattr(notify, "get_or_create_forum_topic", lambda _s, cfg=None: 42)
    monkeypatch.setattr(notify, "remember_topic_message", lambda *a, **k: None)
    monkeypatch.setattr(notify, "_post", fake_post)
    monkeypatch.setattr(watcher, "_emit_kind_feedback", lambda *a, **k: topic_renames.append(a))

    sess_state = {}
    telemetry = {
        "sha": "abcd1234",
        "user_turns": 1,
        "turn_thoughts": ["**Analyzing lock**\nChecking stale directory before deletion."],
    }

    # Enabled by default -> posts silently, zero topic renames, includes mute button
    ok = watcher._emit_native_thoughts("sess-1", sess_state, telemetry)
    assert ok is True
    assert len(posted_payloads) == 1
    assert len(topic_renames) == 1 and topic_renames[0][-1] == "thought"
    url, payload = posted_payloads[0]
    assert url.endswith("/sendMessage")
    assert payload.get("disable_notification") is True
    kb_data = payload["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    assert kb_data == "think:off:sess-1"
    assert sess_state["emitted_thought_count"] == 1

    # Mute this topic -> next thought is NOT emitted
    notify.set_topic_forward_thinking("sess-1", False)
    telemetry["turn_thoughts"].append("**Second thought**\nShould stay muted.")
    ok2 = watcher._emit_native_thoughts("sess-1", sess_state, telemetry)
    assert ok2 is False
    assert len(posted_payloads) == 1
    assert sess_state["emitted_thought_count"] == 1


def test_approval_card_deduplicates_when_thoughts_on_and_shows_trajectory_when_off(tmp_path, monkeypatch):
    monkeypatch.delenv("ATOOLS_FLEET_FORWARD_THINKING", raising=False)
    monkeypatch.setattr(notify, "_session_meta_dir", lambda: tmp_path)
    monkeypatch.setattr(notify, "_load_notify_cfg", lambda: {"telegram": {"bot_token": "T", "chat_id": "-1001"}})

    event = {"id": "t1", "tool": "shell", "kind": "waiting", "snippet": "rm -rf /tmp/lock"}
    telemetry = {
        "sha": "deadbeef",
        "user_turns": 2,
        "turn_thoughts": [
            "**Checking path**\nConfirmed /tmp/lock is safe.",
        ],
        "prev_turn_thoughts": [
            "**Diagnosing failure**\nPytest hung on stale lock.",
        ],
    }

    # Case 1: Topic thoughts ON & all thoughts already emitted -> NO redundant reasoning dump
    notify.set_topic_forward_thinking("sess-on", True)
    msg_on_caught_up = watcher._approval_notice_from_event(
        event,
        telemetry=telemetry,
        sess_state={"emitted_thought_turn": 2, "emitted_thought_count": 1},
        session="sess-on",
    )
    assert "Permission Required" in msg_on_caught_up
    assert "Agent Reasoning" not in msg_on_caught_up
    assert "Latest thought" not in msg_on_caught_up

    # Case 2: Topic thoughts ON, 1 unposted trailing thought -> shows only Latest thought
    msg_on_trailing = watcher._approval_notice_from_event(
        event,
        telemetry=telemetry,
        sess_state={"emitted_thought_turn": 2, "emitted_thought_count": 0},
        session="sess-on",
    )
    assert "Latest thought" in msg_on_trailing
    assert "Checking path" in msg_on_trailing
    assert "Prior turn context" not in msg_on_trailing

    # Case 3: Topic thoughts OFF -> shows structured trajectory + prior turn fallback
    notify.set_topic_forward_thinking("sess-off", False)
    msg_off = watcher._approval_notice_from_event(
        event,
        telemetry=telemetry,
        sess_state={},
        session="sess-off",
    )
    assert "Agent Reasoning" in msg_off
    assert "Prior turn context" in msg_off
    assert "Diagnosing failure" in msg_off
    assert "1. **Checking path**" in msg_off

    # Approval keyboard preserves decision row + adds log/live row
    kb = build_approval_keyboard("sess-off", sha="deadbeef")
    assert len(kb) == 2
    assert [b["text"] for b in kb[0]] == ["allow (y)", "always (tab)", "reject (n)"]
    assert kb[1][0]["callback_data"] == "log:sess-off:deadbeef"
    assert kb[1][1]["callback_data"] == "screen:sess-off:deadbeef"


def test_max_turns_pause_card_respects_thought_toggle_and_log_button(tmp_path, monkeypatch):
    monkeypatch.delenv("ATOOLS_FLEET_FORWARD_THINKING", raising=False)
    monkeypatch.setattr(notify, "_session_meta_dir", lambda: tmp_path)
    monkeypatch.setattr(notify, "_load_notify_cfg", lambda: {"telegram": {"bot_token": "T", "chat_id": "-1001"}})

    tel = {
        "sha": "cafe1234",
        "user_turns": 1,
        "batch_tool_calls": 5,
        "total_tool_calls": 5,
        "recent_tools": ["shell: pytest -q"],
        "turn_bubbles": ["Working through test fix."],
        "turn_thoughts": [
            "**Step A**\nFound off-by-one bug.",
            "**Step B**\nPatched loop bounds and running tests.",
        ],
        "prev_turn_thoughts": [],
    }
    notify.set_topic_forward_thinking("sess-mt", False)
    card_off = debrief.format_max_turns_pause_card("sess-mt", tel)
    assert "Agent Reasoning" in card_off
    assert "1. **Step A**" in card_off
    assert "2. **Step B**" in card_off

    notify.set_topic_forward_thinking("sess-mt", True)
    watcher._WATCH_STATE["sess-mt"] = {"emitted_thought_turn": 1, "emitted_thought_count": 2}
    try:
        card_on = debrief.format_max_turns_pause_card("sess-mt", tel)
        assert "Agent Reasoning" not in card_on
        assert "Latest thought" not in card_on
    finally:
        watcher._WATCH_STATE.pop("sess-mt", None)

    mkb = keyboards.build_max_turns_keyboard("sess-mt", "cafe1234")
    assert len(mkb[0]) == 1
    assert mkb[1][0]["callback_data"] == "log:sess-mt:cafe1234"


def test_general_and_topic_toggle_callbacks_and_slash_commands(tmp_path, monkeypatch):
    monkeypatch.delenv("ATOOLS_FLEET_FORWARD_THINKING", raising=False)
    monkeypatch.setattr(notify, "_session_meta_dir", lambda: tmp_path)
    monkeypatch.setattr(notify, "_load_notify_cfg", lambda: {"telegram": {"bot_token": "T", "chat_id": "-1001"}})

    sent = []
    edited_kb = []
    edited_msg = []
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: sent.append((a, k)) or 900, raising=False)
    monkeypatch.setattr(notify, "edit_telegram_reply_markup", lambda mid, keyboard=None: edited_kb.append((mid, keyboard)) or True)
    monkeypatch.setattr(notify, "edit_telegram_message", lambda mid, txt, keyboard=None: edited_msg.append((mid, txt, keyboard)) or True)
    monkeypatch.setattr(notify, "register_ephemeral_bar", lambda *a, **k: None)
    monkeypatch.setattr(notify, "resolve_session_by_topic", lambda tid: "sess-xyz" if tid == 77 else None)

    # #General options toggle flips global ON -> OFF
    res_g = commands.handle_callback("fleetopt:toggle_thoughts", message_id=501)
    assert res_g == "fleetopt:toggle_thoughts:off"
    assert notify.global_forward_thinking_enabled() is False
    assert edited_msg and "🔔 unmute thoughts (global)" in edited_msg[-1][2][-2][0]["text"]

    # Topic card button flips sess-xyz ON individually
    res_t = commands.handle_callback("think:on:sess-xyz", message_id=601)
    assert res_t == "think:on"
    assert notify.forward_thinking_enabled("sess-xyz") is True
    assert notify.global_forward_thinking_enabled() is False
    assert edited_kb and edited_kb[-1][1][0][0]["callback_data"] == "think:off:sess-xyz"
    assert sent[-1][1]["extra"].get("disable_notification") is True

    # Topic /thoughts default resets override back to inheriting global OFF
    res_cmd = commands.handle_slash("/thoughts", "default", thread_id=77)
    assert res_cmd == "thoughts:topic:off"
    assert notify.topic_forward_thinking_override("sess-xyz") is None
    assert notify.forward_thinking_enabled("sess-xyz") is False
