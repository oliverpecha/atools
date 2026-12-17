"""Grok pane thoughts post as milestone cards and hold the topic off vibing."""
from __future__ import annotations

from fleet.core import watcher
from fleet.core.watcher import loop as loop_mod


def test_open_thought_posts_as_milestone_when_it_leaves_the_pane(monkeypatch) -> None:
    posted = []

    def fake_card(session, excerpt, sess_state, telemetry, kind, event_id):
        posted.append((excerpt, kind, event_id))
        return True

    monkeypatch.setattr(watcher, "_emit_status_card", fake_card)
    state: dict = {}
    telemetry = {"sha": "abcd1234", "user_turns": 2}
    open_pane = (
        "Thinking...\n"
        "The cutover branch is on f8219f2 and follow-ups stay queued.\n"
        "│ ❯ │\n"
    )
    assert watcher._emit_grok_pane_milestones("sess", open_pane, state, telemetry) is False
    assert "f8219f2" in state["grok_open_thought"]
    assert posted == []

    gone = (
        "◆ Thought for 1.1s\n"
        "The final answer is ready.\n"
        "Worked for 2s\n"
        "│ ❯ │\n"
    )
    assert watcher._emit_grok_pane_milestones("sess", gone, state, telemetry) is True
    assert len(posted) == 1
    excerpt, kind, event_id = posted[0]
    assert kind == "milestone"
    assert event_id.startswith("milestone:abcd1234:2:grok:")
    assert "f8219f2" in excerpt
    assert "final answer" not in excerpt
    assert "grok_open_thought" not in state


def test_grok_busy_tick_holds_milestone_instead_of_vibing(monkeypatch) -> None:
    phases = []
    monkeypatch.setattr(watcher, "_emit_kind_feedback", lambda _s, _st, _ts, kind: phases.append(kind))
    monkeypatch.setattr(watcher, "_emit_processing_feedback", lambda *_a, **_k: phases.append("vibing"))
    monkeypatch.setattr(watcher, "_emit_native_thoughts", lambda *_a, **_k: False)
    monkeypatch.setattr(watcher, "_emit_plan_status", lambda *_a, **_k: False)
    monkeypatch.setattr(watcher, "_emit_grok_pane_milestones", lambda *_a, **_k: False)
    monkeypatch.setattr(watcher, "_emit_approval_status", lambda *_a, **_k: False)
    monkeypatch.setattr(watcher, "_emit_question_status", lambda *_a, **_k: False)

    state = {
        "topic_ready": True,
        "grok_milestone_fps": ["abc"],
        "grok_milestone_turn": 1,
    }
    loop_mod._busy_tick("sess", state, {"user_turns": 1}, "pane", "", 0.0, engine="grok")
    assert phases == ["milestone"]

    phases.clear()
    state["grok_milestone_fps"] = []
    loop_mod._busy_tick("sess", state, {"user_turns": 1}, "pane", "", 1.0, engine="grok")
    assert phases == ["vibing"]


def test_swipe_reply_types_into_busy_grok_composer(monkeypatch) -> None:
    import fleet
    from fleet.core import commands

    pane = (
        "⠙ Reading the router  1.2s\n"
        "╭──────────────────────────────────────╮\n"
        "│ ❯                                      │\n"
        "╰──────────────── Grok 4.7 · auto-review ─╯\n"
    )
    injected = []
    monkeypatch.setattr(commands, "_is_goose_session", lambda _s, _p="": False)
    monkeypatch.setattr(commands, "_session_engine", lambda _s: "grok")
    monkeypatch.setattr(commands, "_set_topic_phase", lambda *_a, **_k: None)
    monkeypatch.setattr(fleet, "_session_alive_for_inject", lambda _s: True, raising=False)
    monkeypatch.setattr(fleet, "capture_pane", lambda _s: pane, raising=False)
    monkeypatch.setattr(fleet, "inject_live_reply", lambda _s, text: injected.append(text) or True, raising=False)
    monkeypatch.setattr(fleet, "_set_topic_phase", lambda *_a, **_k: None, raising=False)
    monkeypatch.setattr("fleet.state.remember_user_prompt", lambda *_a, **_k: None)
    monkeypatch.setattr("fleet.notify.upsert_topic_record", lambda *_a, **_k: None)
    monkeypatch.setattr("fleet.notify.clear_awaiting_prompt_card", lambda *_a, **_k: None)
    monkeypatch.setattr("fleet.notify.react_to_message", lambda *_a, **_k: None)
    monkeypatch.setattr("fleet.notify.send_chat_action", lambda *_a, **_k: None)

    result = commands.handle_swipe_reply("grok-sess", "abcd1234", "continue from telegram")
    assert result == "live"
    assert injected == ["continue from telegram"]
