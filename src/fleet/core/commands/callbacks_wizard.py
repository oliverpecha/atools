"""Launch wizard, README card picker, and fleet option callback handlers."""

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

DESTRUCTIVE_CONFIRM_TTL_S = 15.0


def present_destructive_confirm(
    *,
    title: str,
    detail: str,
    confirm_label: str,
    confirm_callback: str,
    cancel_callback: str = "fleetopt:close",
    edit_message_id: Optional[int] = None,
    target_session: Optional[str] = None,
) -> Optional[int]:
    """Single canonical Pattern C destructive confirmation (⚠️ confirm / ✖️ cancel, 15s fail-closed)."""
    from fleet.cards import format_ephemeral_card_with_bar
    from fleet.notify import edit_telegram_message, register_ephemeral_bar

    ttl_s = DESTRUCTIVE_CONFIRM_TTL_S
    kb = [
        [
            {"text": f"⚠️ {confirm_label}", "callback_data": confirm_callback[:64]},
            {"text": "✖️ cancel", "callback_data": cancel_callback[:64]},
        ]
    ]
    c_body = f"⚠️ **{title}**\n{detail}\nAuto-confirms in 15s unless you tap cancel."
    rendered = format_ephemeral_card_with_bar(c_body, ttl_s, ttl_s)
    cb_confirm = confirm_callback[:64]
    if edit_message_id and int(edit_message_id) > 0:
        _commands_facade()._tg_hook("edit_telegram_message", edit_telegram_message)(
            int(edit_message_id),
            rendered,
            keyboard=kb,
        )
        try:
            register_ephemeral_bar(
                int(edit_message_id),
                base_text=c_body,
                total_s=ttl_s,
                keyboard=kb,
                kind="countdown",
                on_timeout_callback=cb_confirm,
            )
        except TypeError:
            register_ephemeral_bar(
                int(edit_message_id),
                base_text=c_body,
                total_s=ttl_s,
                keyboard=kb,
                kind="countdown",
            )
        return int(edit_message_id)
    dest = target_session or _commands_facade().FLEET_SESSION_NAME
    mid = _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
        dest,
        "-",
        rendered,
        extra={
            "mode": "destructive_confirm",
            "category": "destructive_confirm",
            "ttl_s": ttl_s,
            "keyboard": kb,
        },
    )
    if isinstance(mid, int) and not isinstance(mid, bool) and mid > 0:
        try:
            register_ephemeral_bar(
                mid,
                base_text=c_body,
                total_s=ttl_s,
                keyboard=kb,
                kind="countdown",
                on_timeout_callback=cb_confirm,
            )
        except TypeError:
            register_ephemeral_bar(
                mid,
                base_text=c_body,
                total_s=ttl_s,
                keyboard=kb,
                kind="countdown",
            )
        return mid
    return None



def _handle_wizard_and_fleet_callback(data: str, message_id: Optional[int] = None, thread_id: Optional[int] = None) -> Optional[str]:
    raw = (data or "").strip()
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
            if message_id:
                present_destructive_confirm(
                    title="Clear #General?",
                    detail="This clears tracked messages in `#General` and reposts the Guide.",
                    confirm_label="confirm clear General",
                    confirm_callback="fleetopt:clear",
                    edit_message_id=int(message_id),
                )
            return "fleetopt:clear_confirm"
        if action == "remove_inactive_confirm":
            if message_id:
                present_destructive_confirm(
                    title="Remove inactive topics?",
                    detail="This removes all exited, unstarred forum topics.",
                    confirm_label="confirm remove inactive",
                    confirm_callback="fleetopt:remove_inactive",
                    edit_message_id=int(message_id),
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
            if message_id:
                present_destructive_confirm(
                    title="Remove all forum topics?",
                    detail="This removes every session topic.",
                    confirm_label="confirm remove all",
                    confirm_callback="fleetopt:remove_all",
                    edit_message_id=int(message_id),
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
    return None
