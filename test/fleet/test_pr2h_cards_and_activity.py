"""Phase 2 unit tests for fleet cards, TUI chrome stripping, and session activity."""

from __future__ import annotations

from router import notify
from router.fleet import cards, state


def test_cards_and_chrome_strippers():
    assert cards.strip_tui_chrome_lines("hello\n────────\nworld") == "hello\nworld"
    assert cards.is_usable_turn_text("ok") is True
    assert cards.is_usable_turn_text("────────") is False
    assert cards.format_turn_message_first("answer", "footer", header="head").startswith("head\n──────")
    assert "VPS" in notify.format_launch_card("demo", "run tests")
    assert notify.strip_tui_chrome_lines is cards.strip_tui_chrome_lines


def test_session_last_activity_ts_reads_turn_stamp(tmp_path):
    stamp = tmp_path / "sess-x.turn_stamp"
    stamp.write_text("abc\n", encoding="utf-8")
    ts = state.session_last_activity_ts("sess-x", meta_dir_fn=lambda: tmp_path)
    assert ts > 0
