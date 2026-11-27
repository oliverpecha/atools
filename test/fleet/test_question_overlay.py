"""Cursor AskQuestion overlay parse + fleet card emission."""
from __future__ import annotations

from router.engines.pane import (
    goose_initial_prompt_ready,
    goose_tui_idle_composer,
    parse_askquestion_tool_input,
    parse_cursor_question,
    resolve_question_inject_target,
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

BOXED_Q2 = """
 ┌──────────────────────────────────────────────────────────────────────────────────────────────────┐
 │ Telegram card round 2                                                                            │
 │                                                                                                  │
 │ Question 2 of 3                                                                                  │
 │                                                                                                  │
 │ Write something on this question.                                                                │
 │                                                                                                  │
 │   › [ ] Skip                                                                                     │
 │     [ ] Still wrong                                                                              │
 │     [ ] Other: (type to answer)                                                                  │
 │                                                                                                  │
 │ ↑/↓ option · ←/→ question · Space select · Enter next/submit · Esc to skip                       │
 └──────────────────────────────────────────────────────────────────────────────────────────────────┘
"""

BOXED_LIVE_QUESTION = """
 ┌──────────────────────────────────────────────────────────────────────────────────────────────────┐
 │ Telegram card round 2                                                                            │
 │                                                                                                  │
 │ Question 1 of 1                                                                                  │
 │                                                                                                  │
 │ 1. If a Question card shows up in Telegram within a few seconds, pick Continue.                  │
 │                                                                                                  │
 │   › [ ] Continue                                                                                 │
 │     [ ] Card missing or still late                                                               │
 │     [ ] Other: (type to answer)                                                                  │
 │                                                                                                  │
 │ ↑/↓ option · ←/→ question · Space select · Enter next/submit · Esc to skip                       │
 └──────────────────────────────────────────────────────────────────────────────────────────────────┘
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
    assert snippet.startswith("❓ Live probes vs remaining work")
    assert "1. [" not in snippet
    kb = build_question_keyboard("feat-verifs-L1", parsed["options"])
    assert kb[0][0]["callback_data"].startswith("qst:0:feat-verifs-L1")
    assert all("Other" not in row[0]["text"] for row in kb)
    assert len(kb) == 3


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
    assert sent and sent[0][3].get("footer") == ""
    assert sent[0][2].startswith("❓")
    assert sent[0][3].get("header") == ""
    assert sent[0][3]["category"] == "error_approval"
    assert sent[0][3]["keyboard"]
    assert sess_state["question_msg_id"] == 99
    assert watcher._emit_question_status("sess-q", LIVE_QUESTION, sess_state, tel) is False
    assert len(sent) == 1
    assert watcher._emit_question_status("sess-q", ANSWERED_QUESTION, sess_state, tel) is False


def test_parse_askquestion_calldynamic_payload():
    parsed = parse_askquestion_tool_input(
        {
            "namespace": "cursor",
            "toolName": "AskQuestion",
            "arguments": {
                "title": "Telegram Question card test",
                "questions": [
                    {
                        "prompt": "Pick next.",
                        "options": [
                            {"id": "a", "label": "Milestones"},
                            {"id": "b", "label": "Single-shot"},
                        ],
                    }
                ],
            },
        }
    )
    assert parsed is not None
    assert parsed["title"] == "Telegram Question card test"
    assert parsed["prompt"] == "Pick next."
    assert [o["label"] for o in parsed["options"]] == ["Milestones", "Single-shot"]


def test_jsonl_question_events_do_not_emit_late_card(monkeypatch, tmp_path):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path))
    sent = []

    def fake_send_telegram(session, sha, text, extra=None):
        sent.append((session, sha, text, dict(extra or {})))
        return 7

    monkeypatch.setattr("fleet.notify.send_telegram", fake_send_telegram)
    tel = {
        "sha": "deadbeef",
        "user_turns": 3,
        "question_events": [
            {
                "title": "Telegram Question card test",
                "prompt": "This overlay is the live test.",
                "options": [
                    {"selected": False, "label": "Milestones"},
                    {"selected": False, "label": "Single-shot"},
                ],
            }
        ],
    }
    sess_state = {}
    assert watcher._emit_question_status("sess-jsonl", "Working...\n→ Add a follow-up", sess_state, tel) is False
    assert sent == []


def test_parse_and_emit_boxed_live_question(monkeypatch, tmp_path):
    parsed = parse_cursor_question(BOXED_LIVE_QUESTION)
    assert parsed is not None
    assert parsed["title"] == "Telegram card round 2"
    assert "pick Continue" in parsed["prompt"]
    assert [o["label"] for o in parsed["options"]][:2] == [
        "Continue",
        "Card missing or still late",
    ]
    assert parsed["options"][-1]["label"].startswith("Other")
    assert parsed["live_form"] is True
    assert _question_overlay_live(BOXED_LIVE_QUESTION) is True

    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path))
    sent = []

    def fake_send_telegram(session, sha, text, extra=None):
        sent.append((session, sha, text, dict(extra or {})))
        return 8

    monkeypatch.setattr("fleet.notify.send_telegram", fake_send_telegram)
    sess_state = {}
    tel = {"sha": "cafef00d", "user_turns": 4}
    assert watcher._emit_question_status("sess-box", BOXED_LIVE_QUESTION, sess_state, tel) is True
    assert sent and "Continue" in sent[0][2]
    assert sent[0][2].startswith("❓ Telegram card round 2")
    assert sent[0][3].get("header") == ""
    assert sent[0][3].get("footer") == ""
    assert "1. If a Question card" not in sent[0][2]
    assert sent[0][3]["keyboard"][0][0]["callback_data"].startswith("qst:0:sess-box")
    noisy = BOXED_LIVE_QUESTION + "\n  Grok 4.6 Medium · 34.2%\n"
    assert watcher._emit_question_status("sess-box", noisy, sess_state, tel) is False
    assert len(sent) == 1
    stripped = []

    def fake_edit(message_id, keyboard=None):
        stripped.append((message_id, keyboard))
        return True

    monkeypatch.setattr("fleet.notify.edit_telegram_reply_markup", fake_edit)
    assert watcher._emit_question_status("sess-box", BOXED_Q2, sess_state, tel) is True
    assert len(sent) == 2
    assert sent[1][2].startswith("❓ Telegram card round 2 (2/3)")
    assert stripped and stripped[0][1] == []


def test_resolve_inject_uses_one_based_and_other():
    parsed = parse_cursor_question(BOXED_LIVE_QUESTION)
    assert resolve_question_inject_target(parsed, "Continue") == {"idx": 0, "free": ""}
    assert resolve_question_inject_target(parsed, "1") == {"idx": 0, "free": ""}
    assert resolve_question_inject_target(parsed, "2") == {"idx": 1, "free": ""}
    other = resolve_question_inject_target(parsed, "Improve the formatting with a header")
    assert other["idx"] == 2
    assert other["free"].startswith("Improve the formatting")


def test_parse_current_question_not_only_last_header():
    parsed = parse_cursor_question(BOXED_Q2)
    assert parsed["question_index"] == 2
    assert parsed["question_count"] == 3
    assert parsed["options"][0]["label"] == "Skip"
    from router.engines.pane import format_question_telegram

    formatted = format_question_telegram(parsed)
    assert formatted["header"] == "❓ Telegram card round 2 (2/3)"


def _boxed_focus(focus: int, typed: str = "", selected: int | None = None) -> str:
    labels = ["Continue", "Card missing or still late", "Other: (type to answer)"]
    if typed:
        labels[2] = f"Other: {typed}"
    rows = []
    for i, lab in enumerate(labels):
        box = "[x]" if selected == i else "[ ]"
        mark = f"› {box}" if i == focus else f"  {box}"
        rows.append(f" │   {mark} {lab}")
    return f"""
 ┌──────────────────────────────────────────────────────────────────────────────────────────────────┐
 │ Telegram card round 2                                                                            │
 │                                                                                                  │
 │ Question 1 of 1                                                                                  │
 │                                                                                                  │
 │ 1. If a Question card shows up in Telegram within a few seconds, pick Continue.                  │
 │                                                                                                  │
{chr(10).join(rows)}
 │                                                                                                  │
 │ ↑/↓ option · ←/→ question · Space select · Enter next/submit · Esc to skip                       │
 └──────────────────────────────────────────────────────────────────────────────────────────────────┘
"""


def test_inject_free_text_targets_other_not_continue(monkeypatch):
    from router.engines import tmux_io

    calls = []
    st = {"focus": 0, "typed": "", "selected": None}

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        keys = cmd[4:]
        if keys[-3:] == ["1b", "5b", "42"] or "Down" in keys:
            st["focus"] = min(st["focus"] + 1, 2)
        if keys[-3:] == ["1b", "5b", "41"] or "Up" in keys:
            st["focus"] = max(st["focus"] - 1, 0)
        if "-l" in keys:
            st["typed"] = str(keys[-1])
        if "Space" in keys:
            st["selected"] = st["focus"]

        class R:
            returncode = 0

        return R()

    def fake_capture(_s):
        return _boxed_focus(st["focus"], st["typed"], st["selected"])

    monkeypatch.setattr(tmux_io.shutil, "which", lambda _n: "/usr/bin/tmux")
    monkeypatch.setattr(tmux_io, "_tg_hook", lambda _n, default: default)
    monkeypatch.setattr(tmux_io, "capture_pane", fake_capture)
    monkeypatch.setattr("fleet.capture_pane", fake_capture)
    monkeypatch.setattr(tmux_io.subprocess, "run", fake_run)
    assert tmux_io.inject_question_overlay("sess-q", "Improve the formatting with a header") is True
    keys = [c[4:] for c in calls]
    assert any("-l" in c and "Improve the formatting with a header" in c for c in calls)
    assert sum(1 for c in calls if c[-3:] == ["1b", "5b", "42"] or "Down" in c) == 2
    assert not any("Space" in k for k in keys)
    assert any(k == ["C-m"] for k in keys)


def test_inject_continue_selects_first_option(monkeypatch):
    from router.engines import tmux_io

    calls = []
    st = {"focus": 0, "typed": "", "selected": None}

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        keys = cmd[4:]
        if "Space" in keys:
            st["selected"] = st["focus"]

        class R:
            returncode = 0

        return R()

    monkeypatch.setattr(tmux_io.shutil, "which", lambda _n: "/usr/bin/tmux")
    monkeypatch.setattr(tmux_io, "_tg_hook", lambda _n, default: default)
    monkeypatch.setattr(tmux_io, "capture_pane", lambda _s: _boxed_focus(st["focus"], st["typed"], st["selected"]))
    monkeypatch.setattr(tmux_io.subprocess, "run", fake_run)
    assert tmux_io.inject_question_overlay("sess-q", "1") is True
    keys = [c[4:] for c in calls]
    assert not any(c[-3:] == ["1b", "5b", "42"] for c in calls)
    assert any(k == ["Space"] for k in keys)
    assert any(k == ["C-m"] for k in keys)


def test_inject_second_option_arrows_then_selects(monkeypatch):
    from router.engines import tmux_io

    calls = []
    st = {"focus": 0, "typed": "", "selected": None}

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        keys = cmd[4:]
        if keys[-3:] == ["1b", "5b", "42"] or "Down" in keys:
            st["focus"] = min(st["focus"] + 1, 2)
        if "Space" in keys:
            st["selected"] = st["focus"]

        class R:
            returncode = 0

        return R()

    monkeypatch.setattr(tmux_io.shutil, "which", lambda _n: "/usr/bin/tmux")
    monkeypatch.setattr(tmux_io, "_tg_hook", lambda _n, default: default)
    monkeypatch.setattr(tmux_io, "capture_pane", lambda _s: _boxed_focus(st["focus"], st["typed"], st["selected"]))
    monkeypatch.setattr(tmux_io.subprocess, "run", fake_run)
    assert tmux_io.inject_question_overlay("sess-q", "Card missing or still late") is True
    assert any(c[-3:] == ["1b", "5b", "42"] for c in calls)
    assert any(c[4:] == ["Space"] for c in calls)
    assert st["focus"] == 1
    assert st["selected"] == 1


def test_goose_initial_prompt_ready_waits_for_extensions():
    assert goose_tui_idle_composer(GOOSE_BEFORE_READY) is True
    assert goose_initial_prompt_ready(GOOSE_BEFORE_READY) is False
    assert goose_initial_prompt_ready(GOOSE_AFTER_READY) is True
    assert goose_tui_idle_composer(GOOSE_AFTER_READY) is True
    assert goose_initial_prompt_ready(GOOSE_EXITING) is False
    assert goose_tui_idle_composer(GOOSE_EXITING) is False
