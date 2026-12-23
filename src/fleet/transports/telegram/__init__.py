"""Telegram Bot API transport adapter (polling, update routing, offset persistence)."""

from __future__ import annotations

import json
import os
import sys
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from fleet.core.commands import (
    handle_callback,
    handle_pending_general_prompt,
    handle_slash,
    handle_swipe_reply,
    has_pending_general_launch,
    parse_session_sha_header,
)
from fleet.core.reconciler import reconcile_inbound_topic
from fleet.supervisor import FLEET_SESSION_NAME, _fleet_log
from fleet.core.watcher import _get_telemetry


def _tg_hook(name: str, default):
    mod = sys.modules.get("fleet")
    if mod is not None:
        return getattr(mod, name, default)
    return default


def _configured_chat_id() -> Optional[str]:
    try:
        from fleet.notify import _load_notify_cfg

        cfg = _load_notify_cfg() or {}
        tg = cfg.get("telegram") or {}
        if not isinstance(tg, dict):
            return None
        cid = tg.get("chat_id")
        if cid is None or cid == "":
            return None
        return str(cid).strip()
    except Exception:
        return None


def _tg_token() -> str:
    try:
        from fleet.notify import _load_notify_cfg

        cfg = _load_notify_cfg() or {}
        tg = cfg.get("telegram") or {}
        if not isinstance(tg, dict):
            return ""
        return str(tg.get("bot_token") or tg.get("token") or "").strip()
    except Exception:
        return ""


def _answer_callback_query(callback_query_id: str) -> None:
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return
    token = _tg_hook("_tg_token", _tg_token)()
    if not token or not callback_query_id:
        return
    url = f"https://api.telegram.org/bot{token}/answerCallbackQuery"
    from fleet.transports.telegram.api import is_live_outbound_blocked

    if is_live_outbound_blocked(url):
        return
    body = json.dumps({"callback_query_id": callback_query_id}).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=8) as resp:
            resp.read()
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError):
        pass


def route_telegram_update(update: dict) -> str:
    if not isinstance(update, dict):
        return "ignored"

    expected = _tg_hook("_configured_chat_id", _configured_chat_id)()

    cb = update.get("callback_query")
    if isinstance(cb, dict):
        msg = cb.get("message") or {}
        chat = (msg.get("chat") or {}) if isinstance(msg, dict) else {}
        chat_id = chat.get("id")
        if expected is not None and str(chat_id) != expected:
            return "ignored"
        data = cb.get("data") or ""
        cb_msg_id = msg.get("message_id") if isinstance(msg, dict) else None
        cb_thread_id = msg.get("message_thread_id") if isinstance(msg, dict) else None
        label = _tg_hook("handle_callback", handle_callback)(
            str(data),
            message_id=cb_msg_id if isinstance(cb_msg_id, int) else None,
            thread_id=cb_thread_id if isinstance(cb_thread_id, int) else None,
        )
        _tg_hook("_answer_callback_query", _answer_callback_query)(str(cb.get("id") or ""))
        return label

    message = update.get("message") or update.get("edited_message")
    if not isinstance(message, dict):
        return "ignored"

    chat = message.get("chat") or {}
    chat_id = chat.get("id") if isinstance(chat, dict) else None
    if expected is not None and str(chat_id) != expected:
        return "ignored"

    msg_id = message.get("message_id")
    thread_id = message.get("message_thread_id")
    if isinstance(thread_id, int) and thread_id > 0:
        try:
            _tg_hook("reconcile_inbound_topic", reconcile_inbound_topic)(message, chat_id)
        except Exception:
            pass
    text = message.get("text") or message.get("caption") or ""
    if isinstance(msg_id, int) and msg_id > 0 and (thread_id is None or int(thread_id or 0) <= 1):
        try:
            from fleet.notify import remember_topic_message
            from fleet.transports.telegram.general_consolidator import compact_general_summary
            _u_meta = {"group": "user", "summary": compact_general_summary(str(text), group="user")}
            try:
                remember_topic_message(FLEET_SESSION_NAME, msg_id, thread_id=0, meta=_u_meta)
            except TypeError:
                remember_topic_message(FLEET_SESSION_NAME, msg_id, thread_id=0)
        except Exception:
            pass
    if isinstance(text, str) and text.startswith("/"):
        parts = text.split(maxsplit=1)
        command = parts[0]
        args = parts[1] if len(parts) > 1 else ""
        return _tg_hook("handle_slash", handle_slash)(
            command,
            args,
            message_id=msg_id if isinstance(msg_id, int) else None,
            thread_id=thread_id if isinstance(thread_id, int) else None,
        )

    # 1. Forum Topic Thread Routing (if inside a dedicated session topic, route directly!)
    thread_id = message.get("message_thread_id")
    if isinstance(thread_id, int) and thread_id > 0 and isinstance(text, str) and text.strip():
        from fleet.notify import resolve_session_by_topic
        topic_sess = resolve_session_by_topic(thread_id)
        if topic_sess:
            tel = _tg_hook("_get_telemetry", _get_telemetry)(topic_sess)
            sha = str(tel.get("sha") or "-")
            return _tg_hook("handle_swipe_reply", handle_swipe_reply)(topic_sess, sha, text, message_id=msg_id)

    # 2. Explicit Swipe-to-Reply
    reply_to = message.get("reply_to_message")
    if isinstance(reply_to, dict):
        header_src = reply_to.get("text") or reply_to.get("caption") or ""
        session, sha = _tg_hook("parse_session_sha_header", parse_session_sha_header)(str(header_src))
        if session and isinstance(text, str) and text.strip():
            return _tg_hook("handle_swipe_reply", handle_swipe_reply)(session, sha or "-", text, message_id=msg_id)

    # 3. Interactive #General session-launch prompt capture
    if (thread_id is None or (isinstance(thread_id, int) and thread_id <= 1)) and isinstance(text, str) and text.strip():
        if _tg_hook("has_pending_general_launch", has_pending_general_launch)():
            return _tg_hook("handle_pending_general_prompt", handle_pending_general_prompt)(
                text,
                message_id=msg_id if isinstance(msg_id, int) else None,
            )

    return "unhandled"


def _tg_offset_path():
    from fleet.notify import _session_meta_dir
    return _session_meta_dir() / "arouter-fleet.tg_offset"


def _load_tg_offset() -> int:
    try:
        return int(_tg_offset_path().read_text(encoding="utf-8").strip())
    except Exception:
        return 0


def _save_tg_offset(offset: int) -> None:
    try:
        path = _tg_offset_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(int(offset)), encoding="utf-8")
    except Exception:
        pass


def poll_telegram_once(offset: int, timeout: int = 2, apply: bool = True) -> int:
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return offset
    token = _tg_hook("_tg_token", _tg_token)()
    if not token:
        return offset

    url = f"https://api.telegram.org/bot{token}/getUpdates"
    from fleet.transports.telegram.api import is_live_outbound_blocked

    if is_live_outbound_blocked(url):
        return offset
    payload = {
        "offset": int(offset),
        "timeout": int(timeout),
        "allowed_updates": ["message", "callback_query", "edited_message"],
    }
    body = json.dumps(payload).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=max(8, int(timeout) + 6)) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
        return offset

    if not isinstance(data, dict) or not data.get("ok"):
        return offset

    new_offset = int(offset)
    for item in data.get("result") or []:
        if not isinstance(item, dict):
            continue
        uid = item.get("update_id")
        if apply:
            try:
                label = _tg_hook("route_telegram_update", route_telegram_update)(item)
                msg = item.get("message") or item.get("edited_message") or {}
                thread = msg.get("message_thread_id") if isinstance(msg, dict) else None
                snippet = ""
                if isinstance(msg, dict):
                    snippet = str(msg.get("text") or msg.get("caption") or "")[:80]
                _tg_hook("_fleet_log", _fleet_log)(f"tg update={uid} thread={thread} result={label} text={snippet!r}")
            except Exception as exc:
                _tg_hook("_fleet_log", _fleet_log)(f"tg update={uid} error {type(exc).__name__}: {exc}")
                _tg_hook("_fleet_log", _fleet_log)(traceback.format_exc())
        if isinstance(uid, int):
            new_offset = max(new_offset, uid + 1)
    return new_offset



def _register_bot_commands(token: str) -> bool:
    if not token:
        return False
    try:
        from fleet.core.commands import sync_bot_commands

        return bool(sync_bot_commands())
    except Exception:
        return False


class TelegramTransport:
    """Telegram Bot API implementation of the fleet Transport protocol."""

    name: str = "telegram"

    def __init__(self) -> None:
        self._offset: int = 0

    def start(self) -> None:
        token = _tg_hook("_tg_token", _tg_token)()
        if token:
            try:
                _tg_hook("_register_bot_commands", _register_bot_commands)(token)
            except Exception as exc:
                _tg_hook("_fleet_log", _fleet_log)(f"register_bot_commands failed: {exc}")
        self._offset = _tg_hook("_load_tg_offset", _load_tg_offset)()
        if self._offset <= 0:
            # Drain backlog on first boot without executing stale commands
            self._offset = _tg_hook("poll_telegram_once", poll_telegram_once)(0, timeout=0, apply=False)
            if self._offset > 0:
                _tg_hook("_save_tg_offset", _save_tg_offset)(self._offset)

    def poll_tick(self, timeout: int = 2) -> None:
        new_offset = _tg_hook("poll_telegram_once", poll_telegram_once)(
            self._offset, timeout=timeout, apply=True
        )
        if new_offset > self._offset:
            self._offset = new_offset
            _tg_hook("_save_tg_offset", _save_tg_offset)(self._offset)

    def route_update(self, update: dict[str, Any]) -> str:
        return _tg_hook("route_telegram_update", route_telegram_update)(update)

    def send_message(
        self,
        session: str,
        sha: str,
        text: str,
        extra: Optional[Dict[str, Any]] = None,
    ) -> bool:
        from fleet.notify import send_telegram
        return bool(send_telegram(session, sha, text, extra=extra))

    def notify_turn_ready(self, session: str, telemetry: Dict[str, Any]) -> bool:
        from fleet.notify import notify_turn_ready
        return bool(notify_turn_ready(session, telemetry))

    def mirror_user_turn(
        self,
        session: str,
        user_text: str,
        sha: str = "",
        skip_text: Optional[str] = None,
    ) -> bool:
        from fleet.notify import mirror_user_turn_if_needed
        return bool(mirror_user_turn_if_needed(session, user_text, sha=sha, skip_text=skip_text))

    def update_status(self, session: str, icon: str = "", suffix: str = "") -> bool:
        from fleet.notify import update_forum_topic_status
        return bool(update_forum_topic_status(session, icon=icon, suffix=suffix))

    def send_typing(self, session: str) -> None:
        from fleet.notify import send_chat_action
        send_chat_action(session, "typing")
