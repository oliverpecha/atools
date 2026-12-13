"""Telegram inline-keyboard callback router for fleet commands."""

from __future__ import annotations
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from fleet.engines.pane import (
    _approval_overlay_live,
    _followup_composer_visible,
    _question_overlay_live,
    composer_ready_for_inject,
    composer_ready_for_steer,
    extract_pane_answer,
    pane_looks_idle_at_followup,
    parse_cursor_question,
)
from fleet.core.reconciler import reconcile_forum_topics
from fleet.supervisor import FLEET_SESSION_NAME, _fleet_log
from fleet.transports import broadcast_message
from fleet.engines.tmux_io import (
    _session_alive_for_inject,
    _tmux_send_hex,
    capture_pane,
    clear_live_composer,
    inject_live_reply,
    inject_question_overlay,
    inject_steer_reply,
)
from fleet.core.watcher import (
    _WATCH_STATE,
    _get_telemetry,
    _is_goose_session,
    _session_engine,
    _set_topic_phase,
    fingerprint_turn,
)
from router.process import (
    get_running_sessions,
    kill_session,
    list_active_tmux_sessions,
    load_session_metadata,
)
from fleet.timeouts import DEFAULT_TIMEOUTS as _FLEET_TIMEOUTS, load_fleet_timeouts

def _commands_facade():
    mod = sys.modules.get("fleet.core.commands")
    if mod is None:
        import fleet.core.commands as mod
    return mod


from fleet.core.commands.callbacks_session import _handle_session_callback
from fleet.core.commands.callbacks_wizard import _handle_wizard_and_fleet_callback


def handle_approval_callback(session_name: str, action: str, message_id: Optional[int] = None) -> str:
    """Executes y, tab, or n on a live Cursor DecisionSurface from Telegram callback."""
    pane = _commands_facade()._tg_hook("capture_pane", _commands_facade().capture_pane)(session_name)
    from fleet.notify import edit_telegram_reply_markup
    if _commands_facade()._followup_composer_visible(pane) or not _commands_facade()._approval_overlay_live(pane):
        if message_id:
            edit_telegram_reply_markup(message_id, keyboard=[])
        return "approval:already_resolved"

    act = (action or "").strip().lower()
    low_pane = (pane or "").lower()
    is_goose_radio = (
        "goose would like to call the above tool" in low_pane
        or "allow (allow the tool call once)" in low_pane
    )
    send_hex = _commands_facade()._tg_hook("_tmux_send_hex", _commands_facade()._tmux_send_hex)
    if is_goose_radio:
        # Goose 1.61 interactive radio menu: 0=Allow, 1=Always Allow, 2=Deny, 3=Cancel
        if act == "y":
            send_hex(session_name, ["0d"])
        elif act == "tab":
            send_hex(session_name, ["1b", "5b", "42"])
            _commands_facade().time.sleep(0.06)
            send_hex(session_name, ["0d"])
        elif act == "n":
            send_hex(session_name, ["1b", "5b", "42"])
            _commands_facade().time.sleep(0.06)
            send_hex(session_name, ["1b", "5b", "42"])
            _commands_facade().time.sleep(0.06)
            send_hex(session_name, ["0d"])
    elif (
        "no, reject (type to add feedback)" in low_pane
        or "yes, and don't ask again for anything" in low_pane
        or ("tab:next option" in low_pane and "yes, proceed" in low_pane)
    ):
        # Grok 2.0.21 [unified] radio menu: (●) Yes, proceed | No, reject | Never allow | Yes, always
        is_grok_radio = True
        if is_grok_radio and act == "y":
            send_hex(session_name, ["0d"])
        elif is_grok_radio and act == "tab":
            for _ in range(3):
                send_hex(session_name, ["09"])
                _commands_facade().time.sleep(0.06)
            send_hex(session_name, ["0d"])
        elif is_grok_radio and act == "n":
            send_hex(session_name, ["1b", "5b", "42"])
            _commands_facade().time.sleep(0.06)
            send_hex(session_name, ["0d"])
    elif act == "y":
        send_hex(session_name, ["79"])
    elif act == "tab":
        send_hex(session_name, ["09"])
    elif act == "n":
        send_hex(session_name, ["6e"])
        _commands_facade().time.sleep(0.12)
        after_pane = _commands_facade()._tg_hook("capture_pane", _commands_facade().capture_pane)(session_name)
        if "tell the agent what to do instead" in (after_pane or "").lower():
            send_hex(session_name, ["0d"])

    if message_id:
        edit_telegram_reply_markup(message_id, keyboard=[])
    _commands_facade()._WATCH_STATE.get(session_name, {}).pop("approval_notice_open", None)
    notice_map = {
        "y": "✅ Approved (once).",
        "tab": "✅ Approved (always for session).",
        "n": "❌ Denied.",
    }
    notice_txt = notice_map.get(act)
    if notice_txt:
        _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
            session_name,
            "-",
            notice_txt,
            extra={"mode": "status", "category": "lifecycle_controls", "disable_notification": True, "keyboard": []},
        )
    return f"approval:{act}"

def handle_question_callback(session_name: str, action: str, message_id: Optional[int] = None) -> str:
    """Submit a Cursor AskQuestion option from Telegram (index or Other text)."""
    pane = _commands_facade()._tg_hook("capture_pane", _commands_facade().capture_pane)(session_name)
    from fleet.notify import edit_telegram_reply_markup
    parsed = _commands_facade().parse_cursor_question(pane) or {}
    if not _commands_facade()._question_overlay_live(pane):
        if message_id:
            edit_telegram_reply_markup(message_id, keyboard=[])
        return "question:already_resolved"
    from router.engines.pane import _question_choice_options

    stored = (_commands_facade()._WATCH_STATE.get(session_name) or {}).get("question_choices")
    if isinstance(stored, list) and stored:
        options = [{"label": str(x)} for x in stored]
    else:
        options = list(_question_choice_options(parsed))
    act = (action or "").strip()
    answer = act
    if act.isdigit():
        idx = int(act)
        if 0 <= idx < len(options):
            answer = str(options[idx].get("label") or "").strip()
    if not answer:
        return "question:empty"
    if not _commands_facade()._tg_hook("inject_question_overlay", _commands_facade().inject_question_overlay)(session_name, answer):
        return "question:inject_failed"
    if message_id:
        edit_telegram_reply_markup(message_id, keyboard=[])
    _commands_facade()._WATCH_STATE.get(session_name, {}).pop("question_notice_open", None)
    return f"question:{act}"


def handle_callback(data: str, message_id: Optional[int] = None, thread_id: Optional[int] = None) -> str:
    raw = (data or "").strip()
    if not raw:
        return "empty"
    res = _handle_wizard_and_fleet_callback(data, message_id, thread_id)
    if res is not None:
        return res
    res = _handle_session_callback(data, message_id, thread_id)
    if res is not None:
        return res
    return "unknown"
