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


def handle_approval_callback(session_name: str, action: str, message_id: Optional[int] = None) -> str:
    """Executes y, tab, or n on a live Cursor DecisionSurface from Telegram callback."""
    pane = _commands_facade()._tg_hook("capture_pane", _commands_facade().capture_pane)(session_name)
    from fleet.notify import edit_telegram_reply_markup
    if _commands_facade()._followup_composer_visible(pane) or not _commands_facade()._approval_overlay_live(pane):
        if message_id:
            edit_telegram_reply_markup(message_id, keyboard=[])
        return "approval:already_resolved"

    act = (action or "").strip().lower()
    if act == "y":
        _commands_facade()._tg_hook("_tmux_send_hex", _commands_facade()._tmux_send_hex)(session_name, ["79"])
    elif act == "tab":
        _commands_facade()._tg_hook("_tmux_send_hex", _commands_facade()._tmux_send_hex)(session_name, ["09"])
    elif act == "n":
        _commands_facade()._tg_hook("_tmux_send_hex", _commands_facade()._tmux_send_hex)(session_name, ["6e"])
        _commands_facade().time.sleep(0.12)
        after_pane = _commands_facade()._tg_hook("capture_pane", _commands_facade().capture_pane)(session_name)
        if "tell the agent what to do instead" in (after_pane or "").lower():
            _commands_facade()._tg_hook("_tmux_send_hex", _commands_facade()._tmux_send_hex)(session_name, ["0d"])

    if message_id:
        edit_telegram_reply_markup(message_id, keyboard=[])
    _commands_facade()._WATCH_STATE.get(session_name, {}).pop("approval_notice_open", None)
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
        return "unknown"

    if raw == "new:start":
        _commands_facade()._PENDING_LAUNCH.clear()
        text, kb = _commands_facade()._build_mode_picker()
        _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
            _commands_facade().FLEET_SESSION_NAME,
            "-",
            text,
            extra={"mode": "system", "category": "lifecycle_controls", "keyboard": kb},
        )
        return "new:start"

    if raw == "new:back":
        _commands_facade()._PENDING_LAUNCH.clear()
        text, kb = _commands_facade()._build_mode_picker()
        if message_id:
            from fleet.notify import edit_telegram_message

            _commands_facade()._tg_hook("edit_telegram_message", edit_telegram_message)(int(message_id), text, keyboard=kb)
        else:
            _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                _commands_facade().FLEET_SESSION_NAME,
                "-",
                text,
                extra={"mode": "system", "category": "lifecycle_controls", "keyboard": kb},
            )
        return "new:back"

    if raw == "new:modes_readme":
        _commands_facade()._PENDING_LAUNCH.clear()
        text, kb = _commands_facade()._build_modes_readme_card()
        if message_id:
            from fleet.notify import edit_telegram_message

            _commands_facade()._tg_hook("edit_telegram_message", edit_telegram_message)(int(message_id), text, keyboard=kb)
        else:
            _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                _commands_facade().FLEET_SESSION_NAME,
                "-",
                text,
                extra={"mode": "system", "category": "lifecycle_controls", "keyboard": kb},
            )
        return "new:modes_readme"

    if raw.startswith("new:mode:"):
        mode_key = raw.split(":", 2)[2].strip().lower()
        if mode_key == "expert":
            _commands_facade()._PENDING_LAUNCH.clear()
            text, kb = _commands_facade()._build_engine_picker()
            if message_id:
                from fleet.notify import edit_telegram_message

                _commands_facade()._tg_hook("edit_telegram_message", edit_telegram_message)(int(message_id), text, keyboard=kb)
            else:
                _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                    _commands_facade().FLEET_SESSION_NAME,
                    "-",
                    text,
                    extra={"mode": "system", "category": "lifecycle_controls", "keyboard": kb},
                )
            return "new:mode:expert"
        modes = _commands_facade()._load_router_modes_cfg()
        mcfg = modes.get(mode_key)
        if mcfg:
            _commands_facade()._PENDING_LAUNCH.clear()
            _commands_facade()._PENDING_LAUNCH.update(
                {
                    "mode": mode_key,
                    "engine": str(mcfg.get("engine") or "").strip(),
                    "tier": str(mcfg.get("tier") or "cheap").strip(),
                    "model": str(mcfg.get("model") or "").strip(),
                    "ts": _commands_facade().time.time(),
                    "msg_id": message_id,
                }
            )
            text, kb = _commands_facade()._build_label_wait_card(2, 2, "new:back")
            if message_id:
                from fleet.notify import edit_telegram_message

                _commands_facade()._tg_hook("edit_telegram_message", edit_telegram_message)(int(message_id), text, keyboard=kb)
            else:
                mid = _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                    _commands_facade().FLEET_SESSION_NAME,
                    "-",
                    text,
                    extra={"mode": "system", "category": "lifecycle_controls", "keyboard": kb},
                )
                if isinstance(mid, int) and not isinstance(mid, bool):
                    _commands_facade()._PENDING_LAUNCH["msg_id"] = mid
            return f"new:mode:{mode_key}"
        return f"new:mode:{mode_key}"

    if raw.startswith("new:eng:"):
        engine = raw[8:].strip()
        if engine:
            _commands_facade()._PENDING_LAUNCH.clear()
            text, kb = _commands_facade()._build_tier_picker(engine)
            if message_id:
                from fleet.notify import edit_telegram_message

                _commands_facade()._tg_hook("edit_telegram_message", edit_telegram_message)(int(message_id), text, keyboard=kb)
            else:
                _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                    _commands_facade().FLEET_SESSION_NAME,
                    "-",
                    text,
                    extra={"mode": "system", "category": "lifecycle_controls", "keyboard": kb},
                )
        return f"new:eng:{engine}"

    if raw.startswith("new:tier:"):
        parts = raw.split(":", 3)
        if len(parts) == 4:
            _, _, engine, tier = parts
            _commands_facade()._PENDING_LAUNCH.clear()
            _commands_facade()._PENDING_LAUNCH.update(
                {
                    "mode": "expert",
                    "engine": engine.strip(),
                    "tier": tier.strip(),
                    "model": "",
                    "ts": _commands_facade().time.time(),
                    "msg_id": message_id,
                }
            )
            text, kb = _commands_facade()._build_label_wait_card(4, 4, f"new:eng:{engine.strip()}")
            if message_id:
                from fleet.notify import edit_telegram_message

                _commands_facade()._tg_hook("edit_telegram_message", edit_telegram_message)(int(message_id), text, keyboard=kb)
            else:
                mid = _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                    _commands_facade().FLEET_SESSION_NAME,
                    "-",
                    text,
                    extra={"mode": "system", "category": "lifecycle_controls", "keyboard": kb},
                )
                if isinstance(mid, int) and not isinstance(mid, bool):
                    _commands_facade()._PENDING_LAUNCH["msg_id"] = mid
            return f"new:tier:{engine}:{tier}"

    if raw == "new:skip":
        if not _commands_facade().has_pending_general_launch():
            return "new:skip:expired"
        return _commands_facade()._spawn_pending_general_session(label_override="", message_id=None)

    if raw == "new:cancel":
        _commands_facade()._PENDING_LAUNCH.clear()
        if message_id:
            try:
                from fleet.notify import delete_telegram_message

                delete_telegram_message(int(message_id))
            except Exception:
                pass
        return "new:cancel"

    if raw.startswith("remopts:"):
        batch_id = raw[8:].strip()
        text, kb = _commands_facade()._format_removed_resume_picker(batch_id)
        _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
            _commands_facade().FLEET_SESSION_NAME,
            "-",
            text,
            extra={
                "mode": "system",
                "category": "lifecycle_controls",
                "ttl_s": _commands_facade()._live_timer("fleet_options_ttl_s", _commands_facade()._FLEET_OPTIONS_TTL_S, _commands_facade()._FLEET_TIMEOUTS.fleet_options_ttl_s),
                "keyboard": kb,
            },
        )
        return f"remopts:{batch_id}"

    if raw.startswith("remgo:"):
        parts = raw.split(":", 2)
        if len(parts) == 3:
            _, batch_id, idx_s = parts
            try:
                idx = int(idx_s)
            except ValueError:
                idx = 0
            items = _commands_facade()._REMOVED_BATCHES.get(batch_id) or []
            if 1 <= idx <= len(items):
                picked = items[idx - 1]
                if message_id:
                    try:
                        from fleet.notify import delete_telegram_message

                        delete_telegram_message(int(message_id))
                    except Exception:
                        pass
                return _commands_facade().handle_callback(f"reopen:{picked['session']}:{picked.get('sha') or '-'}")
        return "remgo:missing"

    if raw in ("readme:guide", "readme:wiki"):
        from fleet.transports.telegram.keyboards import build_general_readme_submenu_keyboard

        sub_kb = build_general_readme_submenu_keyboard()
        if message_id:
            from fleet.notify import edit_telegram_reply_markup

            _commands_facade()._tg_hook("edit_telegram_reply_markup", edit_telegram_reply_markup)(
                int(message_id), keyboard=sub_kb
            )
        return raw

    if raw == "readme:back":
        from fleet.transports.telegram.keyboards import build_general_readme_keyboard

        if message_id:
            from fleet.notify import edit_telegram_reply_markup

            _commands_facade()._tg_hook("edit_telegram_reply_markup", edit_telegram_reply_markup)(
                int(message_id), keyboard=build_general_readme_keyboard()
            )
        return "readme:back"

    if raw.startswith("readme:card:"):
        topic = raw.split(":", 2)[2].strip().lower()
        from fleet.cards import (
            format_general_engines_card,
            format_general_expert_card,
            format_general_modes_card,
            format_general_sessions_guide_card,
            format_general_tiers_card,
            format_general_wiki_card,
        )
        from fleet.transports.telegram.keyboards import build_readme_card_keyboard

        card_map = {
            "topics": format_general_wiki_card,
            "modes": format_general_modes_card,
            "expert": format_general_expert_card,
            "engines": format_general_engines_card,
            "tiers": format_general_tiers_card,
            "sessions": format_general_sessions_guide_card,
        }
        fn = card_map.get(topic)
        if fn is not None:
            from fleet.cards import format_ephemeral_card_with_bar
            from fleet.notify import register_ephemeral_bar

            base_body = fn()
            kb = build_readme_card_keyboard(topic)
            ttl_s = _commands_facade()._live_timer("readme_card_ttl_s", _commands_facade()._README_CARD_TTL_S, _commands_facade()._FLEET_TIMEOUTS.readme_card_ttl_s)
            rendered = format_ephemeral_card_with_bar(base_body, ttl_s, ttl_s)
            guide_mid = _commands_facade()._load_guide_msg_id()
            # If clicked from an already-open transient readme card, edit it in-place;
            # if clicked from the Guide, post a new transient card without bumping the Guide.
            pass
            if message_id and guide_mid > 0 and int(message_id) != guide_mid:
                from fleet.notify import edit_telegram_message

                _commands_facade()._tg_hook("edit_telegram_message", edit_telegram_message)(
                    int(message_id), rendered, keyboard=kb
                )
                _commands_facade()._ACTIVE_README_MSG_ID = int(message_id)
                register_ephemeral_bar(
                    int(message_id),
                    base_text=base_body,
                    total_s=ttl_s,
                    keyboard=kb,
                    kind="countdown",
                )
            else:
                if _commands_facade()._ACTIVE_README_MSG_ID > 0:
                    try:
                        from fleet.notify import delete_telegram_message

                        _commands_facade()._tg_hook("delete_telegram_message", delete_telegram_message)(
                            int(_commands_facade()._ACTIVE_README_MSG_ID)
                        )
                    except Exception:
                        pass
                    _commands_facade()._ACTIVE_README_MSG_ID = 0
                mid = _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                    _commands_facade().FLEET_SESSION_NAME,
                    "-",
                    rendered,
                    extra={
                        "mode": "system",
                        "category": "lifecycle_controls",
                        "ttl_s": ttl_s,
                        "keyboard": kb,
                    },
                )
                if isinstance(mid, int) and not isinstance(mid, bool) and mid > 0:
                    _commands_facade()._ACTIVE_README_MSG_ID = int(mid)
                    register_ephemeral_bar(
                        mid,
                        base_text=base_body,
                        total_s=ttl_s,
                        keyboard=kb,
                        kind="countdown",
                    )
                if message_id and guide_mid > 0 and int(message_id) == guide_mid:
                    try:
                        from fleet.notify import edit_telegram_reply_markup
                        from fleet.transports.telegram.keyboards import build_general_readme_keyboard

                        _commands_facade()._tg_hook("edit_telegram_reply_markup", edit_telegram_reply_markup)(
                            int(guide_mid), keyboard=build_general_readme_keyboard()
                        )
                    except Exception:
                        pass
        return raw

    if raw == "readme:options":
        from fleet.cards import format_ephemeral_card_with_bar, format_general_options_card
        from fleet.notify import global_forward_thinking_enabled, register_ephemeral_bar
        from fleet.transports.telegram.keyboards import build_general_options_keyboard

        base_body = format_general_options_card()
        kb = build_general_options_keyboard(forward_thinking=global_forward_thinking_enabled())
        ttl_s = _commands_facade()._live_timer("fleet_options_ttl_s", _commands_facade()._FLEET_OPTIONS_TTL_S, _commands_facade()._FLEET_TIMEOUTS.fleet_options_ttl_s)
        rendered = format_ephemeral_card_with_bar(base_body, ttl_s, ttl_s)
        mid = _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
            _commands_facade().FLEET_SESSION_NAME,
            "-",
            rendered,
            extra={
                "mode": "system",
                "category": "lifecycle_controls",
                "ttl_s": ttl_s,
                "keyboard": kb,
            },
        )
        if isinstance(mid, int) and not isinstance(mid, bool) and mid > 0:
            register_ephemeral_bar(
                mid,
                base_text=base_body,
                total_s=ttl_s,
                keyboard=kb,
                kind="countdown",
            )
        return "readme:options"

    if raw.startswith("fleetopt:"):
        action = raw[9:].strip()
        if action == "toggle_thoughts":
            from fleet.cards import format_ephemeral_card_with_bar, format_general_options_card
            from fleet.notify import (
                edit_telegram_message,
                global_forward_thinking_enabled,
                register_ephemeral_bar,
                set_global_forward_thinking,
            )
            from fleet.transports.telegram.keyboards import build_general_options_keyboard

            new_val = set_global_forward_thinking(not global_forward_thinking_enabled())
            base_body = format_general_options_card()
            kb = build_general_options_keyboard(forward_thinking=new_val)
            ttl_s = _commands_facade()._live_timer("fleet_options_ttl_s", _commands_facade()._FLEET_OPTIONS_TTL_S, _commands_facade()._FLEET_TIMEOUTS.fleet_options_ttl_s)
            if message_id:
                _commands_facade()._tg_hook("edit_telegram_message", edit_telegram_message)(
                    int(message_id),
                    format_ephemeral_card_with_bar(base_body, ttl_s, ttl_s),
                    keyboard=kb,
                )
                register_ephemeral_bar(
                    int(message_id),
                    base_text=base_body,
                    total_s=ttl_s,
                    keyboard=kb,
                    kind="countdown",
                )
            return f"fleetopt:toggle_thoughts:{'on' if new_val else 'off'}"
        if action == "close":
            if message_id:
                try:
                    from fleet.notify import delete_telegram_message

                    delete_telegram_message(int(message_id))
                except Exception:
                    pass
            return "fleetopt:close"
        if action == "clear_confirm":
            kb = [
                [
                    {"text": "⚠️ confirm clear General", "callback_data": "fleetopt:clear"},
                    {"text": "✖️ cancel", "callback_data": "fleetopt:close"},
                ]
            ]
            if message_id:
                from fleet.cards import format_ephemeral_card_with_bar
                from fleet.notify import edit_telegram_message, register_ephemeral_bar

                ttl_s = _commands_facade()._live_timer("fleet_options_ttl_s", _commands_facade()._FLEET_OPTIONS_TTL_S, _commands_facade()._FLEET_TIMEOUTS.fleet_options_ttl_s)
                c_body = "⚠️ **Clear #General?**\nThis clears tracked messages in `#General` and reposts the Guide."
                _commands_facade()._tg_hook("edit_telegram_message", edit_telegram_message)(
                    int(message_id),
                    format_ephemeral_card_with_bar(c_body, ttl_s, ttl_s),
                    keyboard=kb,
                )
                register_ephemeral_bar(
                    int(message_id),
                    base_text=c_body,
                    total_s=ttl_s,
                    keyboard=kb,
                    kind="countdown",
                )
            return "fleetopt:clear_confirm"
        if action == "remove_inactive_confirm":
            kb = [
                [
                    {"text": "⚠️ confirm remove inactive", "callback_data": "fleetopt:remove_inactive"},
                    {"text": "✖️ cancel", "callback_data": "fleetopt:close"},
                ]
            ]
            if message_id:
                from fleet.cards import format_ephemeral_card_with_bar
                from fleet.notify import edit_telegram_message, register_ephemeral_bar

                ttl_s = _commands_facade()._live_timer("fleet_options_ttl_s", _commands_facade()._FLEET_OPTIONS_TTL_S, _commands_facade()._FLEET_TIMEOUTS.fleet_options_ttl_s)
                c_body = "⚠️ **Remove inactive topics?**\nThis removes all exited, unstarred forum topics."
                _commands_facade()._tg_hook("edit_telegram_message", edit_telegram_message)(
                    int(message_id),
                    format_ephemeral_card_with_bar(c_body, ttl_s, ttl_s),
                    keyboard=kb,
                )
                register_ephemeral_bar(
                    int(message_id),
                    base_text=c_body,
                    total_s=ttl_s,
                    keyboard=kb,
                    kind="countdown",
                )
            return "fleetopt:remove_inactive_confirm"
        if action == "remove_inactive":
            if message_id:
                try:
                    from fleet.notify import delete_telegram_message

                    delete_telegram_message(int(message_id))
                except Exception:
                    pass
            return _commands_facade().handle_slash("remove_inactive_topics", "")
        if action == "gc":
            if message_id:
                try:
                    from fleet.notify import delete_telegram_message

                    delete_telegram_message(int(message_id))
                except Exception:
                    pass
            return _commands_facade().handle_slash("gc", "")
        if action == "clear":
            return _commands_facade().handle_slash("clear", "", message_id=message_id, thread_id=1)
        if action == "remove_all_confirm":
            kb = [
                [
                    {"text": "⚠️ confirm remove all", "callback_data": "fleetopt:remove_all"},
                    {"text": "✖️ cancel", "callback_data": "fleetopt:close"},
                ]
            ]
            if message_id:
                from fleet.cards import format_ephemeral_card_with_bar
                from fleet.notify import edit_telegram_message, register_ephemeral_bar

                ttl_s = _commands_facade()._live_timer("fleet_options_ttl_s", _commands_facade()._FLEET_OPTIONS_TTL_S, _commands_facade()._FLEET_TIMEOUTS.fleet_options_ttl_s)
                c_body = "⚠️ **Remove all forum topics?**\nThis removes every session topic."
                _commands_facade()._tg_hook("edit_telegram_message", edit_telegram_message)(
                    int(message_id),
                    format_ephemeral_card_with_bar(c_body, ttl_s, ttl_s),
                    keyboard=kb,
                )
                register_ephemeral_bar(
                    int(message_id),
                    base_text=c_body,
                    total_s=ttl_s,
                    keyboard=kb,
                    kind="countdown",
                )
            return "fleetopt:remove_all_confirm"
        if action == "remove_all":
            if message_id:
                try:
                    from fleet.notify import delete_telegram_message

                    delete_telegram_message(int(message_id))
                except Exception:
                    pass
            return _commands_facade().handle_slash("remove_all_topics", "")

    if raw == "sessions:open":
        _commands_facade().send_sessions_card(page=0, needle="")
        return "sessions"

    if raw == "sessions:all" or raw.startswith("sessions:") or raw.startswith("go:"):
        try:
            from fleet.notify import (
                delete_telegram_message,
                finalize_ephemeral_messages,
                is_sessions_panel_message,
                retire_sessions_panels,
            )

            if message_id and is_sessions_panel_message(int(message_id)):
                delete_telegram_message(int(message_id))
            retire_sessions_panels(0.0)
            finalize_ephemeral_messages()
        except Exception:
            pass

    if raw == "sessions:all" or raw.startswith("sessions:"):
        if raw == "sessions:inactive":
            _commands_facade().send_sessions_card(page=0, needle="", view="inactive")
            return "sessions"
        if raw in ("sessions:next", "sessions:page:next"):
            _commands_facade().send_sessions_card(page=_commands_facade()._SESSIONS_PAGE + 1, view="inactive")
            return "sessions"
        if raw in ("sessions:prev", "sessions:page:prev"):
            _commands_facade().send_sessions_card(page=max(0, _commands_facade()._SESSIONS_PAGE - 1), view="inactive")
            return "sessions"
        _commands_facade().send_sessions_card(page=0, needle="", view="auto")
        return "sessions"

    if raw.startswith("go:"):
        try:
            idx = int(raw[3:].strip() or "0")
        except ValueError:
            idx = 0
        return _commands_facade().handle_sessions_pick(idx)

    if raw.startswith("maxturns:"):
        parts = raw.split(":", 2)
        if len(parts) == 3:
            _, act, sess = parts
            if act == "yes" and sess:
                from fleet.notify import edit_telegram_reply_markup
                tel = _commands_facade()._tg_hook("_get_telemetry", _commands_facade()._get_telemetry)(sess)
                sha = str(tel.get("sha") or "-")
                res = _commands_facade()._tg_hook("handle_swipe_reply", _commands_facade().handle_swipe_reply)(sess, sha, "Yes", message_id=message_id)
                if message_id:
                    edit_telegram_reply_markup(message_id, keyboard=[])
                return f"maxturns:{res}"

    if raw.startswith("appr:"):
        parts = raw.split(":", 2)
        if len(parts) == 3:
            _, act, sess = parts
            return _commands_facade()._tg_hook("handle_approval_callback", _commands_facade().handle_approval_callback)(sess, act, message_id=message_id)

    if raw.startswith("qst:"):
        parts = raw.split(":", 2)
        if len(parts) == 3:
            _, act, sess = parts
            return _commands_facade()._tg_hook("handle_question_callback", _commands_facade().handle_question_callback)(sess, act, message_id=message_id)

    if raw.startswith("reopen:"):
        rest = raw[7:]
        parts = rest.split(":", 1)
        session = (parts[0] or "").strip()
        sha = (parts[1] if len(parts) > 1 else "-") or "-"
        if session:
            try:
                from fleet.cards import _balance_md_code, _md_quote_block, _ready_summary_lines, _strip_wrapping_quotes
                from fleet.notify import (
                    cancel_kill_autoclose,
                    get_or_create_forum_topic,
                    session_user_and_ready_excerpts,
                    update_forum_topic_status,
                    upsert_topic_record,
                )

                cancel_kill_autoclose(session)
                upsert_topic_record(
                    session,
                    state="working",
                    manual_attach=True,
                    closed_at=None,
                    last_active_at=_commands_facade().time.time(),
                    thread_id=0,
                )
                get_or_create_forum_topic(session, icon="🔄", suffix="Reopened")
                update_forum_topic_status(session, icon="🔄", suffix="Reopened")
                user_ex, ready_ex = session_user_and_ready_excerpts(session)
                user_bit = _balance_md_code(_strip_wrapping_quotes(user_ex[:800])) if user_ex else ""
                recap_parts = [
                    "👤 last request",
                    _md_quote_block(user_bit or "—"),
                    "",
                    *_ready_summary_lines(ready_ex),
                ]
                body = "\n".join(recap_parts).strip()
                _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                    session,
                    sha,
                    body,
                    extra={"mode": "turn", "footer": f"▶️ Resumed · {_commands_facade()._display_session(session)}"},
                )
                rec = _commands_facade()._sessions_topic_meta(session, sha)
                url = _commands_facade()._topic_deeplink(int(rec.get("thread_id") or 0))
                gen_extra: Dict[str, Any] = {"mode": "system"}
                if url:
                    gen_extra["keyboard"] = [[{"text": f"↗️ open {_commands_facade()._display_session(session)}", "url": url}]]
                _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                    _commands_facade().FLEET_SESSION_NAME,
                    sha,
                    f"▶️ Resumed `{_commands_facade()._display_session(session)}`",
                    extra=gen_extra,
                )
                _commands_facade().bump_general_guide()
                # Silent resume: await user's real follow-up.
            except Exception:
                pass
        return "reopen"

    if raw.startswith("log:"):
        rest = raw[4:]
        parts = rest.split(":", 1)
        session = (parts[0] or "").strip()
        sha = (parts[1] if len(parts) > 1 else "-") or "-"
        if session:
            try:
                md_text = ""
                try:
                    from sessions.cli import session_markdown_dump

                    md_text = session_markdown_dump(session) or (
                        session_markdown_dump(sha) if (sha and sha != "-") else ""
                    ) or ""
                except Exception:
                    md_text = ""
                if not md_text.strip():
                    md_text = f"# Log for `{session}`\n\n```\n{_commands_facade()._session_log_excerpt(session, sha)}\n```\n"
                safe_name = _commands_facade().re.sub(r"[^A-Za-z0-9._-]+", "_", session).strip("._") or "session"
                out_dir = _commands_facade().Path("/tmp/atools_logs")
                out_dir.mkdir(parents=True, exist_ok=True)
                md_path = out_dir / f"{safe_name}.md"
                md_path.write_text(md_text, encoding="utf-8")
                from fleet.notify import dedicated_topic_id, send_telegram_document

                has_open_topic = bool(dedicated_topic_id(session))
                from_general = (thread_id is not None and int(thread_id) <= 1) or not has_open_topic
                doc_target = _commands_facade().FLEET_SESSION_NAME if from_general else session
                doc_mode = "system" if from_general else "turn"
                sent_doc = _commands_facade()._tg_hook("send_telegram_document", send_telegram_document)(
                    doc_target,
                    md_path,
                    caption=f"📜 {session}.md",
                    extra={"mode": doc_mode},
                )
                try:
                    md_path.unlink(missing_ok=True)
                except Exception:
                    pass
                if not sent_doc:
                    from fleet.transports.telegram.keyboards import build_purged_topic_keyboard

                    excerpt = _commands_facade()._session_log_excerpt(session, sha)
                    _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                        _commands_facade().FLEET_SESSION_NAME,
                        sha,
                        f"📜 Log for `{session}`:\n\n{excerpt}",
                        extra={"mode": "system", "keyboard": build_purged_topic_keyboard(session, sha)},
                    )
            except Exception:
                pass
        return "log"

    if raw == "ps:refresh":
        _commands_facade().send_sessions_card()
        return "sessions"

    if raw.startswith("screen:") or raw.startswith("screen_refresh:"):
        is_refresh = raw.startswith("screen_refresh:")
        rest = raw[15:] if is_refresh else raw[7:]
        parts = rest.split(":", 1)
        session = parts[0] if parts else ""
        sha = parts[1] if len(parts) > 1 else "-"
        base_body = _commands_facade().format_live_screen_body(session)
        ttl_s = _commands_facade()._LIVE_SCREEN_TTL_S
        kb = [
            [
                {"text": "🔄 refresh", "callback_data": f"screen_refresh:{session}:{sha}"[:64]},
                {"text": "✖️ close", "callback_data": "fleetopt:close"},
            ]
        ]
        from fleet.cards import format_ephemeral_card_with_bar
        from fleet.notify import dedicated_topic_id, edit_telegram_message, register_ephemeral_bar

        rendered = format_ephemeral_card_with_bar(base_body, ttl_s, ttl_s)
        if is_refresh and message_id:
            _commands_facade()._tg_hook("edit_telegram_message", edit_telegram_message)(
                int(message_id),
                rendered,
                keyboard=kb,
            )
            try:
                register_ephemeral_bar(
                    int(message_id),
                    base_text=base_body,
                    total_s=ttl_s,
                    keyboard=kb,
                    kind="countdown",
                    live_session=session,
                )
            except Exception:
                pass
            return "screen_refresh"
        extra_send: Dict[str, Any] = {"mode": "system", "ttl_s": ttl_s, "keyboard": kb}
        if session:
            try:
                tid = dedicated_topic_id(session)
                if tid:
                    extra_send["message_thread_id"] = int(tid)
            except Exception:
                pass
        mid = _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
            session or "fleet",
            sha,
            rendered,
            extra=extra_send,
        )
        if isinstance(mid, int) and not isinstance(mid, bool) and mid > 0:
            try:
                register_ephemeral_bar(
                    int(mid),
                    base_text=base_body,
                    total_s=ttl_s,
                    keyboard=kb,
                    kind="countdown",
                    live_session=session,
                )
            except Exception:
                pass
        return "screen"

    if raw.startswith("diff:"):
        rest = raw[5:]
        parts = rest.split(":", 1)
        session = parts[0] if parts else ""
        sha = parts[1] if len(parts) > 1 else ""
        body = _commands_facade()._git_diff_excerpt(session, sha)
        _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
            session or "fleet",
            sha or "-",
            body,
            extra={"mode": "turn", "footer": f"📊 Git Status & Diff · {session}"},
        )
        return "diff"

    if raw.startswith("tools:"):
        rest = raw[6:]
        parts = rest.split(":", 1)
        session = parts[0] if parts else ""
        sha = parts[1] if len(parts) > 1 else ""
        tel = _commands_facade()._tg_hook("_get_telemetry", _commands_facade()._get_telemetry)(session) or _commands_facade()._tg_hook("_get_telemetry", _commands_facade()._get_telemetry)(sha)
        tools = tel.get("recent_tools") or []
        tools_s = ", ".join(str(t) for t in tools) if isinstance(tools, list) and tools else "(no tool calls recorded)"
        _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
            session or "fleet",
            sha or "-",
            f"🛠 Tools executed in this session:\n{tools_s}",
            extra={"mode": "turn", "telemetry": tel},
        )
        return "tools"

    if raw.startswith("kill:"):
        session = raw[5:].strip()
        if session:
            try:
                from fleet.notify import begin_telegram_kill

                _commands_facade()._tg_hook("kill_session", _commands_facade().kill_session)(session)
                begin_telegram_kill(session)
            except Exception:
                pass
        return "kill"

    if raw.startswith("keep:"):
        session = raw[5:].strip()
        if session:
            try:
                from fleet.notify import set_topic_keep

                set_topic_keep(session)
                rec_keep = False
                try:
                    from fleet.notify import get_topic_record

                    rec_keep = bool((get_topic_record(session) or {}).get("keep"))
                except Exception:
                    rec_keep = False
                flag = "📌 saved" if rec_keep else "unpinned"
                _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                    _commands_facade().FLEET_SESSION_NAME,
                    "-",
                    f"{flag}: `{session}`",
                    extra={"mode": "system"},
                )
            except Exception:
                pass
        return "keep"

    if raw.startswith("deltopic:"):
        session = raw[9:].strip()
        if session:
            try:
                from fleet.notify import delete_forum_topic

                delete_forum_topic(session)
                _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                    _commands_facade().FLEET_SESSION_NAME,
                    "-",
                    f"🗑 Removed topic `{session}`.",
                    extra={"mode": "system"},
                )
            except Exception:
                pass
        return "deltopic"

    if raw.startswith("think:"):
        parts = raw.split(":")
        sub = (parts[1] if len(parts) > 1 else "").strip().lower()
        session = (parts[2] if len(parts) > 2 else "").strip()
        sha = (parts[3] if len(parts) > 3 else "-") or "-"
        if session:
            try:
                from fleet.notify import (
                    edit_telegram_reply_markup,
                    forward_thinking_enabled,
                    get_topic_record,
                    set_topic_forward_thinking,
                )
                from fleet.transports.telegram.keyboards import build_options_keyboard

                if sub == "off":
                    set_topic_forward_thinking(session, False)
                    eff = False
                elif sub == "on":
                    set_topic_forward_thinking(session, True)
                    eff = True
                elif sub == "default":
                    set_topic_forward_thinking(session, None)
                    eff = forward_thinking_enabled(session)
                else:
                    eff = not forward_thinking_enabled(session)
                    set_topic_forward_thinking(session, eff)

                if sub == "toggle" and message_id:
                    is_starred = bool((get_topic_record(session) or {}).get("keep"))
                    kb = build_options_keyboard(session, sha, starred=is_starred, thoughts_enabled=eff)
                    _commands_facade()._tg_hook("edit_telegram_reply_markup", edit_telegram_reply_markup)(
                        int(message_id), keyboard=kb
                    )
                elif message_id and sub in ("on", "off"):
                    next_btn = (
                        {"text": "🔕 mute thoughts", "callback_data": f"think:off:{session}"[:64]}
                        if eff
                        else {"text": "🔔 unmute thoughts", "callback_data": f"think:on:{session}"[:64]}
                    )
                    _commands_facade()._tg_hook("edit_telegram_reply_markup", edit_telegram_reply_markup)(
                        int(message_id), keyboard=[[next_btn]]
                    )
                    state_txt = "ON" if eff else "OFF (muted for this topic)"
                    _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                        session,
                        sha,
                        f"💭 Silent thinking cards: **{state_txt}**.",
                        extra={"mode": "status", "category": "lifecycle_controls", "disable_notification": True, "keyboard": []},
                    )
                return f"think:{'on' if eff else 'off'}"
            except Exception:
                pass
        return "think"

    if raw.startswith("opts:"):
        rest = raw[5:]
        parts = rest.split(":", 1)
        session = (parts[0] or "").strip()
        sha = (parts[1] if len(parts) > 1 else "-") or "-"
        if session:
            try:
                from fleet.notify import (
                    edit_telegram_reply_markup,
                    forward_thinking_enabled,
                    get_topic_record,
                )
                from fleet.transports.telegram.keyboards import build_options_keyboard

                is_starred = bool((get_topic_record(session) or {}).get("keep"))
                th_on = forward_thinking_enabled(session)
                kb = build_options_keyboard(session, sha, starred=is_starred, thoughts_enabled=th_on)
                if message_id:
                    _commands_facade()._tg_hook("edit_telegram_reply_markup", edit_telegram_reply_markup)(
                        int(message_id), keyboard=kb
                    )
                else:
                    _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                        session,
                        sha,
                        f"⚙️ Options · `{session}`",
                        extra={"mode": "turn", "keyboard": kb},
                    )
            except Exception:
                pass
        return "opts"

    if raw.startswith("params:"):
        rest = raw[7:]
        parts = rest.split(":", 1)
        session = (parts[0] or "").strip()
        sha = (parts[1] if len(parts) > 1 else "-") or "-"
        if session:
            try:
                body = _commands_facade()._session_params_text(session, sha)
                _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                    session,
                    sha,
                    body,
                    extra={"mode": "turn", "footer": f"⚙️ Params · {session}"},
                )
            except Exception:
                pass
        return "params"

    if raw.startswith("star:"):
        session = raw[5:].strip()
        if session:
            try:
                from fleet.notify import set_topic_keep, get_topic_record
                set_topic_keep(session)
                rec_keep = bool((get_topic_record(session) or {}).get("keep"))
                shown = _commands_facade()._display_session(session)
                if rec_keep:
                    msg_text = f"⭐ `{shown}` won't be removed"
                else:
                    msg_text = f"☆ `{shown}` is subject to timed removal"
                _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                    session,
                    "-",
                    msg_text,
                    extra={"mode": "status", "category": "lifecycle_controls"},
                )
            except Exception:
                pass
        return "star"

    if raw.startswith("letgo:"):
        session = raw[6:].strip()
        if session:
            try:
                from fleet.notify import begin_telegram_let_go

                begin_telegram_let_go(session)
            except Exception:
                pass
        return "letgo"

    if raw.startswith("abort:"):
        session = raw[6:].strip()
        if session:
            try:
                from fleet.notify import cancel_let_go_autoclose

                cancel_let_go_autoclose(session)
                _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                    session,
                    "-",
                    f"✋ Aborted let-go for `{session}`.",
                    extra={"mode": "turn", "footer": "✋ Aborted"},
                )
            except Exception:
                pass
        return "abort"

    return "unknown"
