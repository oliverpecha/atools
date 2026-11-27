"""Unit tests for **Plan**, **Finding**, and **Pivot** milestone bubble forwarding."""
from __future__ import annotations

import pytest

from fleet.core import watcher
from fleet.state import outbox_has, outbox_record


@pytest.mark.parametrize(
    "prefix",
    ["**Plan**", "**Finding**", "**Pivot**", "  **plan**", "  **finding**", "  **pivot**"],
)
def test_plan_finding_pivot_treated_equally_initial_and_mid_turn(monkeypatch, tmp_path, prefix):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path))
    sent_cards = []

    def fake_send_telegram(session, sha, text, extra=None):
        sent_cards.append((session, sha, text, dict(extra or {})))
        return True

    monkeypatch.setattr("fleet.notify.send_telegram", fake_send_telegram)
    monkeypatch.setattr("fleet.state.turn_already_notified", lambda *a, **kw: False)

    sess_state = {}
    first_body = f"{prefix} Step 1 details."
    tel1 = {
        "sha": "abc12345",
        "user_turns": 1,
        "last_role": "assistant",
        "turn_bubbles": [first_body],
    }
    assert watcher._emit_plan_status("sess-eq", sess_state, tel1, user_prompt="audit repo") is True
    assert len(sent_cards) == 1
    assert sent_cards[0][2] == first_body.strip()
    assert sent_cards[0][3]["category"] == "cognition"
    assert sent_cards[0][3]["footer"] == "📍 Milestone"

    # Re-polling the same bubble deduplicates cleanly
    assert watcher._emit_plan_status("sess-eq", sess_state, tel1, user_prompt="audit repo") is False
    assert len(sent_cards) == 1

    # Post-tool bubble with the same prefix also emits 📍 Milestone once
    second_body = f"{prefix} Step 2 post-tool details."
    tel2 = {
        "sha": "abc12345",
        "user_turns": 1,
        "last_role": "assistant",
        "turn_bubbles": [first_body, second_body],
    }
    assert watcher._emit_plan_status("sess-eq", sess_state, tel2, user_prompt="audit repo") is True
    assert len(sent_cards) == 2
    assert sent_cards[1][2] == second_body.strip()
    assert sent_cards[1][3]["category"] == "cognition"
    assert sent_cards[1][3]["footer"] == "📍 Milestone"

    # Blank-SHA fresh state deduplicates against recorded milestone outbox entry
    fresh_state = {"plan_user_turns": 1, "plan_bubble_idx": 0}
    assert watcher._emit_plan_status("sess-eq", fresh_state, dict(tel2, sha=""), user_prompt="audit repo") is False
    assert len(sent_cards) == 2


def test_unprefixed_initial_emits_thought_and_mid_turn_suppressed(monkeypatch, tmp_path):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path))
    sent_cards = []

    def fake_send_telegram(session, sha, text, extra=None):
        sent_cards.append((session, sha, text, dict(extra or {})))
        return True

    monkeypatch.setattr("fleet.notify.send_telegram", fake_send_telegram)
    monkeypatch.setattr("fleet.state.turn_already_notified", lambda *a, **kw: False)

    sess_state = {}
    tel1 = {
        "sha": "11122233",
        "user_turns": 1,
        "last_role": "assistant",
        "turn_bubbles": ["Initial unprefixed thought."],
    }
    assert watcher._emit_plan_status("sess-plain", sess_state, tel1, user_prompt="hello") is True
    assert len(sent_cards) == 1
    assert sent_cards[0][3]["footer"] == "💭 Thought"

    tel2 = {
        "sha": "11122233",
        "user_turns": 1,
        "last_role": "assistant",
        "turn_bubbles": [
            "Initial unprefixed thought.",
            "Now reading another file without milestone prefix.",
        ],
    }
    assert watcher._emit_plan_status("sess-plain", sess_state, tel2, user_prompt="hello") is False
    assert len(sent_cards) == 1


def test_outbox_has_milestone_sha_normalization(monkeypatch, tmp_path):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path))
    outbox_record("sess-ob", "milestone:abc123:1:2:deadbeef12345678")
    assert outbox_has("sess-ob", "milestone:abc123:1:2:deadbeef12345678") is True
    assert outbox_has("sess-ob", "milestone::1:2:deadbeef12345678") is True
    assert outbox_has("sess-ob", "milestone:abc123:1:3:deadbeef12345678") is False
