"""Phase 2 unit tests for fleet debrief and max-turns pause card renderers."""

from __future__ import annotations

from router import notify
from router.fleet import debrief


def test_debrief_reexports_and_git_dirty_count(tmp_path):
    assert notify.format_session_debrief is debrief.format_session_debrief
    assert notify.format_max_turns_pause_card is debrief.format_max_turns_pause_card
    assert notify.session_user_and_ready_excerpts is debrief.session_user_and_ready_excerpts
    assert debrief._git_dirty_count(str(tmp_path)) == 0
