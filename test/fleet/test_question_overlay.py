"""Cursor AskQuestion overlay parse + fleet card emission."""
from __future__ import annotations

from router.engines.pane import (
    goose_initial_prompt_ready,
    goose_tui_idle_composer,
    parse_cursor_question,
    _question_overlay_live,
    _question_snippet,
    build_question_keyboard,
)
from fleet.core import watcher


LIVE_QUESTION = """
  $ python3 -c 'print(1)'
    AskQuestion Live probes vs remaining work (1)
    1. Prompt injection is confirmed from existing session logs. What
    should I do next?
      [ ] Fix Goose L1 prompt injection first
      [ ] Keep going with offline pytest
      [ ] Allow a short live Goose cheap smoke
      [ ] Other: type a custom answer
  Grok 4.6 Medium · 33.3%                                                                Auto-review
"""

ANSWERED_QUESTION = """
    AskQuestion Live probes vs remaining work (1)
    1. What should I do next?
      [ ] Fix Goose L1 prompt injection first
      [x] Other: all of the above. spawning L2 should be considered
  → Add a follow-up                                                                   ctrl+c to stop
  Grok 4.6 Medium · 33.3%                                                                Auto-review
"""

GOOSE_BEFORE_READY = """
  goose is ready
  ⏳ loading extensions in background...
> Enter to send · Ctrl+J newline
"""

GOOSE_AFTER_READY = """
  goose is ready
  ⏳ loading extensions in background...
  ✓ extensions ready
> Enter to send · Ctrl+J newline
"""

GOOSE_EXITING = """
  ✓ extensions ready
> Press Ctrl+C again to exit, or type new instructions to continue
  ● session closed · 20261127_13
"""


def test_parse_live_askquestion_and_overlay_flag():
    parsed = parse_cursor_question(LIVE_QUESTION)
    assert parsed is not None
    assert parsed["title"] == "Live probes vs remaining work"
    assert "What should I do next?" in parsed["prompt"]
    assert len(parsed["options"]) == 4
    assert parsed["options"][0]["label"].startswith("Fix Goose L1")
    assert parsed["options"][0]["selected"] is False
    assert _question_overlay_live(LIVE_QUESTION) is True
    snippet = _question_snippet(LIVE_QUESTION)
    assert snippet.startswith("AskQuestion Live probes vs remaining work")
    kb = build_question_keyboard("feat-verifs-L1", parsed["options"])
    assert kb[0][0]["callback_data"].startswith("qst:0:feat-verifs-L1")


def test_answered_askquestion_is_not_live():
    parsed = parse_cursor_question(ANSWERED_QUESTION)
    assert parsed is not None
    assert any(opt["selected"] for opt in parsed["options"])
    assert _question_overlay_live(ANSWERED_QUESTION) is False


def test_emit_question_status_card(monkeypatch, tmp_path):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path))
    sent = []

    def fake_send_telegram(session, sha, text, extra=None):
        sent.append((session, sha, text, dict(extra or {})))
        return 99

    monkeypatch.setattr("fleet.notify.send_telegram", fake_send_telegram)
    sess_state = {}
    tel = {"sha": "abc12345", "user_turns": 1}
    assert watcher._emit_question_status("sess-q", LIVE_QUESTION, sess_state, tel) is True
    assert sent and sent[0][3]["footer"] == "❓ Question"
    assert sent[0][3]["category"] == "error_approval"
    assert sent[0][3]["keyboard"]
    assert sess_state["question_msg_id"] == 99
    assert watcher._emit_question_status("sess-q", LIVE_QUESTION, sess_state, tel) is False
    assert len(sent) == 1
    assert watcher._emit_question_status("sess-q", ANSWERED_QUESTION, sess_state, tel) is False


def test_goose_initial_prompt_ready_waits_for_extensions():
    assert goose_tui_idle_composer(GOOSE_BEFORE_READY) is True
    assert goose_initial_prompt_ready(GOOSE_BEFORE_READY) is False
    assert goose_initial_prompt_ready(GOOSE_AFTER_READY) is True
    assert goose_tui_idle_composer(GOOSE_AFTER_READY) is True
    assert goose_initial_prompt_ready(GOOSE_EXITING) is False
    assert goose_tui_idle_composer(GOOSE_EXITING) is False
