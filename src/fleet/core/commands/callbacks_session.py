"""Session control, streaming, approval/question, and topic lifecycle callback handlers."""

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


def _handle_session_callback(data: str, message_id: Optional[int] = None, thread_id: Optional[int] = None) -> Optional[str]:
    raw = (data or "").strip()
    if raw == "sessions:open":
        _commands_facade().send_sessions_card(page=0, needle="")
        return "sessions"

    if raw.startswith("go:"):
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
        edit_mid: Optional[int] = None
        if message_id and int(message_id) > 0:
            try:
                from fleet.notify import is_sessions_panel_message

                if is_sessions_panel_message(int(message_id)):
                    edit_mid = int(message_id)
            except Exception:
                edit_mid = None

        def _call_sessions(**kw: Any) -> None:
            if edit_mid is not None:
                try:
                    _commands_facade().send_sessions_card(**kw, edit_message_id=edit_mid)
                    return
                except TypeError:
                    pass
            kw.pop("preserve_timer", None)
            try:
                _commands_facade().send_sessions_card(**kw)
            except TypeError:
                kw.pop("refresh", None)
                _commands_facade().send_sessions_card(**kw)

        if raw == "sessions:active":
            _call_sessions(page=0, needle="", view="active", preserve_timer=False, refresh=False)
            return "sessions"
        if raw == "sessions:inactive":
            _call_sessions(page=0, needle="", view="inactive", preserve_timer=False, refresh=False)
            return "sessions"
        if raw == "sessions:refresh:inactive":
            _call_sessions(
                page=_commands_facade()._SESSIONS_PAGE,
                view="inactive",
                preserve_timer=False,
                refresh=True,
            )
            return "sessions"
        if raw in ("sessions:next", "sessions:page:next"):
            _call_sessions(page=_commands_facade()._SESSIONS_PAGE + 1, view="inactive", preserve_timer=False, refresh=False)
            return "sessions"
        if raw in ("sessions:prev", "sessions:page:prev"):
            _call_sessions(page=max(0, _commands_facade()._SESSIONS_PAGE - 1), view="inactive", preserve_timer=False, refresh=False)
            return "sessions"
        if raw == "sessions:all":
            _call_sessions(page=0, needle="", view="auto", preserve_timer=False, refresh=True)
            return "sessions"
        _call_sessions(page=0, needle="", view="auto", preserve_timer=False, refresh=False)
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
                _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                    sess,
                    sha,
                    f"✅ Turn-cap approved — continuing `{_commands_facade()._display_session(sess)}`.",
                    extra={"mode": "status", "category": "lifecycle_controls", "disable_notification": True, "keyboard": []},
                )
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
            from fleet.core.commands.sessions_ui import reopen_session_topic

            reopen_session_topic(session, sha=sha)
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
        try:
            _commands_facade().send_sessions_card(refresh=True)
        except TypeError:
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
                from fleet.core.commands.callbacks_wizard import present_destructive_confirm

                shown = _commands_facade()._display_session(session)
                present_destructive_confirm(
                    title=f"Kill `{shown}`?",
                    detail="This terminates the live session and removes its forum topic.",
                    confirm_label="confirm kill",
                    confirm_callback=f"kill_confirm:{session}",
                    target_session=session,
                )
            except Exception:
                pass
        return "kill_confirm_prompt"

    if raw.startswith("kill_confirm:"):
        session = raw[13:].strip()
        if session:
            try:
                from fleet.notify import delete_telegram_message, execute_confirmed_kill

                if message_id:
                    try:
                        delete_telegram_message(int(message_id))
                    except Exception:
                        pass
                _commands_facade()._tg_hook("kill_session", _commands_facade().kill_session)(session)
                execute_confirmed_kill(session)
                try:
                    _commands_facade().invalidate_sessions_cache()
                except Exception:
                    pass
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
                    toggle_kb = [[{"text": "unstar ☆", "callback_data": f"star:{session}"[:64]}]]
                else:
                    msg_text = f"☆ `{shown}` is subject to timed removal"
                    toggle_kb = [[{"text": "star ⭐️", "callback_data": f"star:{session}"[:64]}]]
                _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                    session,
                    "-",
                    msg_text,
                    extra={"mode": "status", "category": "lifecycle_controls", "keyboard": toggle_kb},
                )
            except Exception:
                pass
        return "star"

    if raw.startswith("letgo:"):
        session = raw[6:].strip()
        if session:
            try:
                from fleet.core.commands.callbacks_wizard import present_destructive_confirm

                shown = _commands_facade()._display_session(session)
                present_destructive_confirm(
                    title=f"Remove topic `{shown}`?",
                    detail="This removes the finished forum topic and posts a recap in `#General`.",
                    confirm_label="confirm let go",
                    confirm_callback=f"letgo_confirm:{session}",
                    target_session=session,
                )
            except Exception:
                pass
        return "letgo_confirm_prompt"

    if raw.startswith("letgo_confirm:"):
        session = raw[14:].strip()
        if session:
            try:
                from fleet.notify import delete_telegram_message, execute_confirmed_let_go

                if message_id:
                    try:
                        delete_telegram_message(int(message_id))
                    except Exception:
                        pass
                execute_confirmed_let_go(session)
            except Exception:
                pass
        return "letgo"

    if raw.startswith("abort:"):
        session = raw[6:].strip()
        if session:
            try:
                from fleet.notify import cancel_kill_autoclose, cancel_let_go_autoclose, get_topic_record

                rec = get_topic_record(session) or {}
                kind = str(rec.get("close_kind") or "")
                is_starred = bool(rec.get("keep"))
                star_btn = (
                    {"text": "unstar ☆", "callback_data": f"star:{session}"[:64]}
                    if is_starred
                    else {"text": "star ⭐️", "callback_data": f"star:{session}"[:64]}
                )
                finished_kb = [[star_btn, {"text": "let go 💨", "callback_data": f"letgo:{session}"[:64]}]]
                if kind == "kill" or str(rec.get("state") or "") == "killed":
                    cancel_kill_autoclose(session)
                    msg_txt = f"✋ Aborted topic removal for `{session}`."
                else:
                    cancel_let_go_autoclose(session)
                    msg_txt = f"✋ Aborted let-go for `{session}`."
                _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                    session,
                    "-",
                    msg_txt,
                    extra={
                        "mode": "status",
                        "category": "lifecycle_controls",
                        "footer": "✋ Aborted",
                        "keyboard": finished_kb,
                    },
                )
            except Exception:
                pass
        return "abort"
    return None
