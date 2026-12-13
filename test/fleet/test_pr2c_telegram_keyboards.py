"""PR 2c unit tests for Telegram inline-keyboard builders."""

from __future__ import annotations

from router import notify
from fleet.transports.telegram import keyboards


def test_keyboards_and_notify_reexports():
    assert notify.build_purged_topic_keyboard is keyboards.build_purged_topic_keyboard
    assert notify.build_context_keyboard is keyboards.build_context_keyboard

    assert keyboards.build_context_keyboard("s1", "abc", mode="spawn")[0][0]["callback_data"] == "opts:s1:abc"
    assert keyboards.build_context_keyboard("s1", "abc", mode="system") == []
    assert keyboards.build_context_keyboard("arouter-fleet", "-", mode="ps")[0][0]["callback_data"] == "sessions:all"
    assert len(keyboards.build_ready_options_menu("s1", "abc")[0]) == 3
    mkb = keyboards.build_max_turns_keyboard("s1", "abc")
    assert len(mkb[0]) == 1
    assert len(mkb[1]) == 2
