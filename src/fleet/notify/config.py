from __future__ import annotations
import hashlib
import json
import math
import threading
import mimetypes
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from core.config import ROUTER_CONFIG_PATH
from fleet.transports.telegram import topics as _tg_topics
from fleet import cards as _fleet_cards
from fleet.debrief import (
    _git_dirty_count,
    format_max_turns_pause_card,
    format_session_debrief,
    session_user_and_ready_excerpts,
)
from core.labels import label_depth_level
from fleet.notifiers.bark import bark_url as _bark_url
from fleet.transports.telegram import api as _tg_api
from fleet import state as _fleet_state
from fleet.timeouts import DEFAULT_TIMEOUTS as _FLEET_TIMEOUTS, load_fleet_timeouts
from fleet.transports.telegram import topic_store as _tg_topic_store
from fleet.formatting import (
    chunk_text as _chunk_text,
    excerpt as _excerpt,
    split_utf16 as _split_utf16,
    utf16_len as _utf16_len,
)
from fleet.transports.telegram import topic_ledger as _tg_topic_ledger
from fleet.transports.telegram import attachments as _tg_attach
from fleet.transports.telegram import ephemeral as _tg_ephem
from fleet.transports.telegram.keyboards import (
    build_context_keyboard,
    build_kill_autoclose_keyboard,
    build_let_go_autoclose_keyboard,
    build_max_turns_keyboard,
    build_purged_topic_keyboard,
    build_ready_options_menu,
)
from fleet.formatting import (
    html_esc as _html_esc,
    markdown_to_telegram_html,
)
from fleet.notifiers.bark import send_bark as _fleet_send_bark
from fleet.notifiers.push import send_push as _fleet_send_push

def _notify_facade():
    mod = sys.modules.get("fleet.notify")
    if mod is None:
        import fleet.notify as mod
    return mod


# Depth is encoded only in the arouter label (session id / --label). Telegram has no
# separate label field. -L{n} with n > 1 stays off Telegram; -L0, -L1, and labels
# without the suffix (including default sha / arun-*) still transmit.
_LABEL_DEPTH_RE = re.compile(r"-L(\d+)$")

# Visible titles/headers drop -Ln and a trailing Ln segment (html2L2 → html2).
_LEVEL_DISPLAY_RE = re.compile(r"(?:-L\d+|L\d+)$", re.I)

# Forum list chip must be a getForumTopicIconStickers glyph. Telegram has no
# ⏳/🔐/👤/🔄 stickers, so those statuses use the closest chip in the set.
_FORUM_ICON_STICKER_EMOJI = {
    "✅": "✅",
    "🧠": "🧠",
    "✍️": "✍️",
    "💻": "💻",
    "🏁": "🏁",
    "‼️": "‼️",
    "❗️": "❗️",
    "⏳": "☕️",  # vibing (hourglass is not a forum sticker)
    "🔐": "🪪",  # Approval (lock is not a forum sticker)
    "👤": "🗣",  # VPS / CLI user turn
    "📱": "📱",  # Phone / Telegram user turn
    "🔄": "📣",  # Reopened
    "⚡️": "⚡️",  # Started / launch chip
    "💡": "🪪",  # old Approval callers
    "🟢": "✅",
    "💭": "🧠",
    "🖥": "💻",
    "🚨": "‼️",
    "⚠️": "❗️",
    "🛑": "‼️",  # Killed
    "🚀": "🚀",  # Launch
    "🏴‍☠️": "🏴‍☠️",  # Hijacked / watchdog timeout
    "📍": "⭐️",  # starred (no 📌/📍 forum sticker)
    "📌": "⭐️",
    "⭐️": "⭐️",
    "⭐": "⭐️",
}

_FORUM_ICON_COLOR_GREEN = 9367192  # 0x8EEE98

_forum_icon_id_cache: Optional[Dict[str, str]] = None

def _forum_topic_icon_ids(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    global _forum_icon_id_cache
    if _forum_icon_id_cache is not None:
        return _forum_icon_id_cache
    _forum_icon_id_cache = _tg_topics.fetch_forum_topic_icon_ids(
        cfg=cfg, cfg_loader=_notify_facade()._load_notify_cfg, creds_fn=_notify_facade()._telegram_creds, post_fn=_notify_facade()._post
    )
    return _forum_icon_id_cache

def _forum_icon_custom_emoji_id(status_icon: str, cfg: Optional[Dict[str, Any]] = None) -> Optional[str]:
    return _tg_topics.forum_icon_custom_emoji_id(
        status_icon, cfg=cfg, sticker_map=_notify_facade()._FORUM_ICON_STICKER_EMOJI, icon_ids_fn=_notify_facade()._forum_topic_icon_ids
    )

def launch_forum_icon_and_suffix(origin: str = "") -> Tuple[str, str]:
    return _tg_topics.launch_forum_icon_and_suffix(
        origin=origin, custom_emoji_id_fn=_notify_facade()._forum_icon_custom_emoji_id
    )

def format_launch_header(session_name: str, source: str = "vps") -> str:
    return _fleet_cards.format_launch_header(session_name, source=source, display_label_fn=_notify_facade().display_session_label)

format_launch_prompt_body = _fleet_cards.format_launch_prompt_body

def format_launch_card(session_name: str, prompt: str, source: str = "vps") -> str:
    return _fleet_cards.format_launch_card(session_name, prompt, source=source, display_label_fn=_notify_facade().display_session_label)

format_vps_followup_card = _fleet_cards.format_vps_followup_card

session_run_seconds = _fleet_cards.session_run_seconds

def format_hijacked_card(session_name: str, elapsed_s: float = 0.0) -> str:
    return _fleet_cards.format_hijacked_card(session_name, elapsed_s=elapsed_s, display_label_fn=_notify_facade().display_session_label)

def telegram_transmit_allowed(session_name: str) -> bool:
    """Gate Forum Topics / TG posts by arouter label. -L{n} with n > 1 → False; -L0/-L1/untagged transmit."""
    sname = str(session_name or "").strip()
    if sname.startswith("test-proof-"):
        return False
    try:
        rec = _notify_facade().get_topic_record(sname) or {}
        if isinstance(rec, dict) and rec.get("manual_attach"):
            return True
    except Exception:
        pass
    level = label_depth_level(sname)
    if level is not None and level > 1:
        return False
    try:
        from router.process import load_session_metadata
        meta = load_session_metadata(sname) or {}
        if isinstance(meta, dict):
            if meta.get("notify_disabled"):
                return False
            if str(meta.get("notify_policy") or "").strip().lower() in ("silent", "rollup", "escalate_only"):
                return False
            if str(meta.get("execution_class") or "").strip().upper() == "L2":
                return False
            if str(meta.get("parent_id") or "").strip():
                return False
            cwd = str(meta.get("cwd") or "")
            if "/pytest-of-" in cwd:
                return False
    except Exception:
        pass
    return True

def display_session_label(session_name: str) -> str:
    """User-facing session name without arouter level tags (-L1, L2, …)."""
    raw = str(session_name or "").strip()
    if not raw:
        return ""
    stripped = _notify_facade()._LEVEL_DISPLAY_RE.sub("", raw).rstrip("-_")
    return stripped or raw

def forum_topic_title(session_name: str, icon: str = "", suffix: str = "") -> str:
    return _tg_topics.forum_topic_title(
        session_name, icon=icon, suffix=suffix, display_label_fn=_notify_facade().display_session_label
    )

def initial_vps_prompt_to_mirror(
    *,
    origin: str = "",
    resumed_from: str = "",
    launch_prompt: str = "",
    last_user_msg: str = "",
    user_turns: int = 0,
    last_role: str = "",
    last_assistant_msg: str = "",
    assistant_turns: int = 0,
) -> str:
    """Launch query for a brand-new VPS session, else empty (fleet restart baseline).

    Still returns the launch text when the assistant already started answering.
    Fleet restart of later turns is skipped via user_turns > 1; duplicates are
    skipped by ``_user_prompt_recorded``. Telegram-origin and resume stay empty.
    """
    _ = last_role
    _ = last_assistant_msg
    _ = assistant_turns
    if str(origin or "").strip().lower() == "telegram":
        return ""
    if str(resumed_from or "").strip():
        return ""
    try:
        turns = int(user_turns or 0)
    except (TypeError, ValueError):
        turns = 0
    if turns > 1:
        return ""
    launch = str(launch_prompt or "").strip()
    last = str(last_user_msg or "").strip()
    if not launch and not last:
        return ""
    if last and launch and not _notify_facade()._prompts_match(last, launch):
        return ""
    return last or launch

def _load_notify_cfg() -> Dict[str, Any]:
    cfg: Dict[str, Any] = {}
    try:
        cfg_path = _notify_facade().ROUTER_CONFIG_PATH
        if cfg_path.exists():
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                nested = data.get("notify")
                if isinstance(nested, dict):
                    cfg.update(nested)
                if data.get("notify_url") and not (cfg.get("url") or "").strip():
                    cfg["url"] = data.get("notify_url")
    except Exception:
        pass

    env_url = (_notify_facade().os.environ.get("ATOOLS_NOTIFY_URL") or "").strip()
    if env_url:
        cfg["url"] = env_url
    env_token = (_notify_facade().os.environ.get("ATOOLS_NOTIFY_TOKEN") or "").strip()
    if env_token:
        cfg["token"] = env_token

    env_bark = (_notify_facade().os.environ.get("ATOOLS_BARK_URL") or "").strip()
    if env_bark:
        bark = cfg.get("bark")
        if isinstance(bark, dict):
            bark = dict(bark)
            bark["url"] = env_bark
            cfg["bark"] = bark
        else:
            cfg["bark"] = env_bark

    env_tg_token = (_notify_facade().os.environ.get("ATOOLS_TG_BOT_TOKEN") or "").strip()
    env_tg_chat = (_notify_facade().os.environ.get("ATOOLS_TG_CHAT_ID") or "").strip()
    if env_tg_token or env_tg_chat:
        tg = cfg.get("telegram")
        tg = dict(tg) if isinstance(tg, dict) else {}
        if env_tg_token:
            tg["bot_token"] = env_tg_token
        if env_tg_chat:
            tg["chat_id"] = env_tg_chat
        cfg["telegram"] = tg

    return cfg

_telegram_creds = _tg_api.telegram_creds

def _configured(cfg: Optional[Dict[str, Any]] = None) -> bool:
    if _notify_facade().os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    if cfg is None:
        cfg = _notify_facade()._load_notify_cfg()
    if (cfg.get("url") or "").strip():
        return True
    if _bark_url(cfg.get("bark")):
        return True
    token, chat = _notify_facade()._telegram_creds(cfg)
    return bool(token and chat)
