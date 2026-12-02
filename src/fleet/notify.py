"""Push a finished or turn-ready arouter session to phones/desktops (Bark, Telegram, ntfy/webhook).

WI-TOOLS-18 UX Features:
- Message-First Layout: puts the assistant's actual response first and a compact status bar at the bottom.
- No [session | sha] chrome: identity lives in the compact footer (and the Forum Topic tab).
- Markdown → Telegram HTML so bold/code/links render on the phone.
- Full User + Assistant Turn Mirroring: mirrors CLI/SSH user prompts ('👤 ...') into the session's topic thread.
- Auto-Chunking: splits long responses (>3600 chars) into sequential messages instead of truncating the middle.
- Dynamic Forum Topic Status Icons: chip uses sticker glyphs; title is
  `{name} · {status}` with no emoji in the name (vibing, ready, Finished).
"""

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


from fleet.transports.telegram import topics as _tg_topics


def _forum_topic_icon_ids(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
    global _forum_icon_id_cache
    if _forum_icon_id_cache is not None:
        return _forum_icon_id_cache
    _forum_icon_id_cache = _tg_topics.fetch_forum_topic_icon_ids(
        cfg=cfg, cfg_loader=_load_notify_cfg, creds_fn=_telegram_creds, post_fn=_post
    )
    return _forum_icon_id_cache


def _forum_icon_custom_emoji_id(status_icon: str, cfg: Optional[Dict[str, Any]] = None) -> Optional[str]:
    return _tg_topics.forum_icon_custom_emoji_id(
        status_icon, cfg=cfg, sticker_map=_FORUM_ICON_STICKER_EMOJI, icon_ids_fn=_forum_topic_icon_ids
    )


def launch_forum_icon_and_suffix(origin: str = "") -> Tuple[str, str]:
    return _tg_topics.launch_forum_icon_and_suffix(
        origin=origin, custom_emoji_id_fn=_forum_icon_custom_emoji_id
    )


from fleet import cards as _fleet_cards


def format_launch_header(session_name: str, source: str = "vps") -> str:
    return _fleet_cards.format_launch_header(session_name, source=source, display_label_fn=display_session_label)


format_launch_prompt_body = _fleet_cards.format_launch_prompt_body


def format_launch_card(session_name: str, prompt: str, source: str = "vps") -> str:
    return _fleet_cards.format_launch_card(session_name, prompt, source=source, display_label_fn=display_session_label)


format_vps_followup_card = _fleet_cards.format_vps_followup_card


session_run_seconds = _fleet_cards.session_run_seconds


from fleet.debrief import (
    _git_dirty_count,
    format_max_turns_pause_card,
    format_session_debrief,
    session_user_and_ready_excerpts,
)


def format_hijacked_card(session_name: str, elapsed_s: float = 0.0) -> str:
    return _fleet_cards.format_hijacked_card(session_name, elapsed_s=elapsed_s, display_label_fn=display_session_label)


from core.labels import label_depth_level

def telegram_transmit_allowed(session_name: str) -> bool:
    """Gate Forum Topics / TG posts by arouter label. -L{n} with n > 1 → False; -L0/-L1/untagged transmit."""
    sname = str(session_name or "").strip()
    if sname.startswith("test-proof-"):
        return False
    try:
        rec = get_topic_record(sname) or {}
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
    stripped = _LEVEL_DISPLAY_RE.sub("", raw).rstrip("-_")
    return stripped or raw


def forum_topic_title(session_name: str, icon: str = "", suffix: str = "") -> str:
    return _tg_topics.forum_topic_title(
        session_name, icon=icon, suffix=suffix, display_label_fn=display_session_label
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
    if last and launch and not _prompts_match(last, launch):
        return ""
    return last or launch


def _load_notify_cfg() -> Dict[str, Any]:
    cfg: Dict[str, Any] = {}
    try:
        if ROUTER_CONFIG_PATH.exists():
            data = json.loads(ROUTER_CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                nested = data.get("notify")
                if isinstance(nested, dict):
                    cfg.update(nested)
                if data.get("notify_url") and not (cfg.get("url") or "").strip():
                    cfg["url"] = data.get("notify_url")
    except Exception:
        pass

    env_url = (os.environ.get("ATOOLS_NOTIFY_URL") or "").strip()
    if env_url:
        cfg["url"] = env_url
    env_token = (os.environ.get("ATOOLS_NOTIFY_TOKEN") or "").strip()
    if env_token:
        cfg["token"] = env_token

    env_bark = (os.environ.get("ATOOLS_BARK_URL") or "").strip()
    if env_bark:
        bark = cfg.get("bark")
        if isinstance(bark, dict):
            bark = dict(bark)
            bark["url"] = env_bark
            cfg["bark"] = bark
        else:
            cfg["bark"] = env_bark

    env_tg_token = (os.environ.get("ATOOLS_TG_BOT_TOKEN") or "").strip()
    env_tg_chat = (os.environ.get("ATOOLS_TG_CHAT_ID") or "").strip()
    if env_tg_token or env_tg_chat:
        tg = cfg.get("telegram")
        tg = dict(tg) if isinstance(tg, dict) else {}
        if env_tg_token:
            tg["bot_token"] = env_tg_token
        if env_tg_chat:
            tg["chat_id"] = env_tg_chat
        cfg["telegram"] = tg

    return cfg


from fleet.notifiers.bark import bark_url as _bark_url

from fleet.transports.telegram import api as _tg_api

_telegram_creds = _tg_api.telegram_creds


def _configured(cfg: Optional[Dict[str, Any]] = None) -> bool:
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    if cfg is None:
        cfg = _load_notify_cfg()
    if (cfg.get("url") or "").strip():
        return True
    if _bark_url(cfg.get("bark")):
        return True
    token, chat = _telegram_creds(cfg)
    return bool(token and chat)


from fleet import state as _fleet_state


def _stamp_path(session_name: str) -> Path:
    return _fleet_state.stamp_path(session_name, meta_dir_fn=_session_meta_dir)


_session_meta_dir = _fleet_state.session_meta_dir


def _turn_stamp_path(session_name: str) -> Path:
    return _fleet_state.turn_stamp_path(session_name, meta_dir_fn=_session_meta_dir)


def _origin_path(session_name: str) -> Path:
    return _fleet_state.origin_path(session_name, meta_dir_fn=_session_meta_dir)


def _killed_path(session_name: str) -> Path:
    return _fleet_state.killed_path(session_name, meta_dir_fn=_session_meta_dir)


from fleet.timeouts import DEFAULT_TIMEOUTS as _FLEET_TIMEOUTS, load_fleet_timeouts

KILL_AUTOCLOSE_S = _FLEET_TIMEOUTS.kill_autoclose_s
SESSION_PANEL_TTL_S = _FLEET_TIMEOUTS.session_panel_ttl_s
SESSION_PANEL_SAFETY_S = _FLEET_TIMEOUTS.session_panel_safety_s
REACTION_DELAY_S = _FLEET_TIMEOUTS.reaction_delay_s
_AUTOCLOSE_PENDING_STATES = ("killed", "letting_go")


def set_session_origin(session_name: str, origin: str) -> None:
    _fleet_state.set_session_origin(session_name, origin, meta_dir_fn=_session_meta_dir)


def get_session_origin(session_name: str) -> str:
    return _fleet_state.get_session_origin(session_name, meta_dir_fn=_session_meta_dir)


def is_session_killed(session_name: str) -> bool:
    return _fleet_state.is_session_killed(
        session_name, meta_dir_fn=_session_meta_dir, get_topic_record_fn=get_topic_record
    )


def mark_session_killed(session_name: str) -> None:
    _fleet_state.mark_session_killed(session_name, meta_dir_fn=_session_meta_dir)


def clear_session_killed(session_name: str) -> None:
    _fleet_state.clear_session_killed(session_name, meta_dir_fn=_session_meta_dir)


def _user_stamp_path(session_name: str) -> Path:
    return _fleet_state.user_stamp_path(session_name, meta_dir_fn=_session_meta_dir)


from fleet.transports.telegram import topic_store as _tg_topic_store


def _topic_path(session_name: str) -> Path:
    return _tg_topic_store.topic_path(session_name, meta_dir_fn=_session_meta_dir)


def _topics_registry_path() -> Path:
    return _tg_topic_store.topics_registry_path(meta_dir_fn=_session_meta_dir)


def _topic_ttl_seconds(cfg: Optional[Dict[str, Any]] = None) -> float:
    return _tg_topic_store.topic_ttl_seconds(cfg=cfg, cfg_loader=_load_notify_cfg)


_file_mtime = _fleet_state.file_mtime


def session_last_activity_ts(session_name: str, *, include_transcript: bool = True) -> float:
    return _fleet_state.session_last_activity_ts(
        session_name,
        meta_dir_fn=_session_meta_dir,
        topic_path_fn=_topic_path,
        include_transcript=include_transcript,
    )


def clamp_stale_topic_timestamps(session_name: str, rec: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return _tg_topic_store.clamp_stale_topic_timestamps(
        session_name, rec=rec, meta_dir_fn=_session_meta_dir, last_activity_fn=session_last_activity_ts
    )


def load_topics_registry() -> Dict[str, Any]:
    return _tg_topic_store.load_topics_registry(meta_dir_fn=_session_meta_dir)


def save_topics_registry(data: Dict[str, Any]) -> None:
    _tg_topic_store.save_topics_registry(data, meta_dir_fn=_session_meta_dir)


def get_topic_record(session_name: str) -> Optional[Dict[str, Any]]:
    return _tg_topic_store.get_topic_record(session_name, meta_dir_fn=_session_meta_dir)


def upsert_topic_record(session_name: str, **fields: Any) -> Dict[str, Any]:
    return _tg_topic_store.upsert_topic_record(session_name, meta_dir_fn=_session_meta_dir, **fields)


def _parse_bool_env(name: str) -> Optional[bool]:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return None
    low = str(raw).strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    return None


def global_forward_thinking_enabled(cfg: Optional[Dict[str, Any]] = None) -> bool:
    """Global default for silent thinking cards (default ON)."""
    env_val = _parse_bool_env("ATOOLS_FLEET_FORWARD_THINKING")
    if env_val is not None:
        return env_val
    stored = _tg_topic_store.get_fleet_setting(
        "forward_thinking", None, meta_dir_fn=_session_meta_dir
    )
    if isinstance(stored, bool):
        return stored
    effective_cfg = _load_notify_cfg() if cfg is None else cfg
    tg = effective_cfg.get("telegram") if isinstance(effective_cfg, dict) else None
    if isinstance(tg, dict) and isinstance(tg.get("forward_thinking"), bool):
        return bool(tg["forward_thinking"])
    return True


def set_global_forward_thinking(enabled: bool) -> bool:
    return bool(
        _tg_topic_store.set_fleet_setting(
            "forward_thinking", bool(enabled), meta_dir_fn=_session_meta_dir
        )
    )


def topic_forward_thinking_override(session_name: str) -> Optional[bool]:
    return _tg_topic_store.get_topic_forward_thinking(
        session_name, meta_dir_fn=_session_meta_dir
    )


def set_topic_forward_thinking(session_name: str, value: Optional[bool]) -> Optional[bool]:
    return _tg_topic_store.set_topic_forward_thinking(
        session_name, value, meta_dir_fn=_session_meta_dir
    )


def forward_thinking_enabled(
    session_name: str = "",
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    """Effective setting for a topic: per-topic override -> global default (ON)."""
    if session_name:
        override = topic_forward_thinking_override(session_name)
        if isinstance(override, bool):
            return override
    return global_forward_thinking_enabled(cfg=cfg)


def _sync_tg_topic_file(session_name: str, thread_id: int) -> None:
    _tg_topic_store.sync_tg_topic_file(session_name, thread_id, meta_dir_fn=_session_meta_dir)


def _ensure_topic_registry(session_name: str, thread_id: int, **extra: Any) -> None:
    _tg_topic_store.ensure_topic_registry(session_name, thread_id, meta_dir_fn=_session_meta_dir, **extra)


def _aliases_for_thread(thread_id: int) -> List[str]:
    names: List[str] = []
    try:
        tid = int(thread_id)
    except (TypeError, ValueError):
        return names
    if tid <= 0:
        return names
    meta = _session_meta_dir()
    if meta.is_dir():
        for p in meta.glob("*.tg_topic"):
            try:
                if int(p.read_text(encoding="utf-8").strip()) == tid:
                    names.append(p.name[: -len(".tg_topic")])
            except Exception:
                continue
    for name, rec in (load_topics_registry().get("topics") or {}).items():
        if not isinstance(rec, dict):
            continue
        try:
            if int(rec.get("thread_id") or 0) == tid:
                names.append(str(rec.get("session") or name))
        except (TypeError, ValueError):
            continue
    seen: set[str] = set()
    out: List[str] = []
    for n in names:
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return out


_user_prompt_hash = _fleet_state.user_prompt_hash


def _outbox_path(session_name: str) -> Path:
    return _fleet_state.outbox_path(session_name, meta_dir_fn=_session_meta_dir)


_OUTBOX_CACHE = _fleet_state._OUTBOX_CACHE


bubble_fingerprint = _fleet_state.bubble_fingerprint


def outbox_has(session: str, event_id: str) -> bool:
    return _fleet_state.outbox_has(session, event_id, meta_dir_fn=_session_meta_dir)


def outbox_record(session: str, event_id: str) -> None:
    _fleet_state.outbox_record(session, event_id, meta_dir_fn=_session_meta_dir)


ready_outbox_id = _fleet_state.ready_outbox_id


def dedicated_topic_id(session_name: str) -> Optional[int]:
    return _tg_topic_store.dedicated_topic_id(session_name, meta_dir_fn=_session_meta_dir)


def _is_dedicated_topic(session_name: str, thread_id: Any) -> bool:
    return _tg_topic_store.is_dedicated_topic(
        session_name, thread_id, dedicated_topic_id_fn=dedicated_topic_id
    )


_prompts_match = _fleet_state.prompts_match


def remember_user_prompt(session_name: str, user_text: str) -> bool:
    return _fleet_state.remember_user_prompt(session_name, user_text, meta_dir_fn=_session_meta_dir)


def launch_prompt_already_mirrored(session_name: str) -> bool:
    return _fleet_state.launch_prompt_already_mirrored(session_name, meta_dir_fn=_session_meta_dir)


def _user_turn_claim_path(session_name: str, user_text: str) -> Path:
    return _fleet_state.user_turn_claim_path(session_name, user_text, meta_dir_fn=_session_meta_dir)


def claim_user_prompt(session_name: str, user_text: str) -> bool:
    return _fleet_state.claim_user_prompt(session_name, user_text, meta_dir_fn=_session_meta_dir)


def release_user_prompt(session_name: str, user_text: str) -> None:
    _fleet_state.release_user_prompt(session_name, user_text, meta_dir_fn=_session_meta_dir)


def _user_prompt_recorded(session_name: str, user_text: str) -> bool:
    return _fleet_state.user_prompt_recorded(session_name, user_text, meta_dir_fn=_session_meta_dir)


_turn_fingerprint = _fleet_state.turn_fingerprint


def turn_already_notified(session_name: str, telemetry: Dict[str, Any]) -> bool:
    return _fleet_state.turn_already_notified(session_name, telemetry, meta_dir_fn=_session_meta_dir)


from fleet.formatting import (
    chunk_text as _chunk_text,
    excerpt as _excerpt,
    split_utf16 as _split_utf16,
    utf16_len as _utf16_len,
)

def _notify_fail(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {msg}\n"
    env = (os.environ.get("ATOOLS_LOG_DIR") or "").strip()
    path = Path(env) / "arouter-fleet.log" if env else (Path.home() / ".atools" / "logs" / "arouter-fleet.log")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fp:
            fp.write(line)
    except Exception:
        pass


TOPIC_LEDGER_PATH = Path("/var/log/atools/telegram_topics_ledger.jsonl")


def _is_pytest_running() -> bool:
    return bool(os.environ.get("PYTEST_CURRENT_TEST") or "pytest" in sys.modules)


from fleet.transports.telegram import topic_ledger as _tg_topic_ledger


def _append_topic_ledger(
    event: str,
    chat_id: str,
    thread_id: int,
    session_name: str,
    title: str = "",
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    _tg_topic_ledger.append_topic_ledger(
        event,
        chat_id,
        thread_id,
        session_name,
        title=title,
        extra=extra,
        is_pytest_fn=_is_pytest_running,
        meta_dir_fn=_session_meta_dir,
        topic_ledger_path=TOPIC_LEDGER_PATH,
        router_config_path=ROUTER_CONFIG_PATH,
    )


def cross_check_ledger_sessions(chat_id: Optional[str] = None) -> List[Dict[str, Any]]:
    return _tg_topic_ledger.cross_check_ledger_sessions(
        chat_id=chat_id,
        load_unclosed_fn=load_unclosed_ledger_topics,
        load_registry_fn=load_topics_registry,
        meta_dir_fn=_session_meta_dir,
    )


def load_unclosed_ledger_topics(chat_id: Optional[str] = None) -> Dict[int, Dict[str, Any]]:
    return _tg_topic_ledger.load_unclosed_ledger_topics(
        chat_id=chat_id,
        topic_ledger_path=TOPIC_LEDGER_PATH,
    )


def delete_all_forum_topics(
    include_kept: bool = True,
    pace_seconds: float = 0.65,
    cfg: Optional[Dict[str, Any]] = None,
) -> List[int]:
    return _tg_topic_ledger.delete_all_forum_topics(
        include_kept=include_kept,
        pace_seconds=pace_seconds,
        cfg=cfg,
        cfg_loader=_load_notify_cfg,
        creds_fn=_telegram_creds,
        load_registry_fn=load_topics_registry,
        meta_dir_fn=_session_meta_dir,
        load_unclosed_fn=load_unclosed_ledger_topics,
        post_fn=_post,
        append_ledger_fn=_append_topic_ledger,
        aliases_for_thread_fn=_aliases_for_thread,
        topic_path_fn=_topic_path,
        upsert_record_fn=upsert_topic_record,
        sleep_fn=time.sleep,
    )


def purge_unclosed_ledger_topics(
    keep_sessions: Optional[Set[str]] = None,
    pace_seconds: float = 0.6,
    cfg: Optional[Dict[str, Any]] = None,
) -> List[int]:
    return _tg_topic_ledger.purge_unclosed_ledger_topics(
        keep_sessions=keep_sessions,
        pace_seconds=pace_seconds,
        cfg=cfg,
        cfg_loader=_load_notify_cfg,
        creds_fn=_telegram_creds,
        load_unclosed_fn=load_unclosed_ledger_topics,
        post_fn=_post,
        append_ledger_fn=_append_topic_ledger,
        sleep_fn=time.sleep,
    )


def _post(url: str, body: bytes, headers: Dict[str, str], timeout: float = 8.0) -> bytes:
    return _tg_api.post(url, body, headers, timeout=timeout, is_pytest_fn=_is_pytest_running)


_telegram_message_id = _tg_api.telegram_message_id


def edit_telegram_reply_markup(
    message_id: int,
    keyboard: Optional[List[List[Dict[str, str]]]] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    return _tg_api.edit_telegram_reply_markup(
        message_id,
        keyboard=keyboard,
        cfg=cfg,
        cfg_loader=_load_notify_cfg,
        creds_fn=_telegram_creds,
        post_fn=_post,
    )


def edit_telegram_message(
    message_id: int,
    text: str,
    keyboard: Optional[List[List[Dict[str, str]]]] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    return _tg_api.edit_telegram_message(
        message_id,
        text,
        keyboard=keyboard,
        cfg=cfg,
        cfg_loader=_load_notify_cfg,
        creds_fn=_telegram_creds,
        md_to_html_fn=markdown_to_telegram_html,
        post_fn=_post,
    )


def delete_telegram_message(message_id: int, cfg: Optional[Dict[str, Any]] = None) -> bool:
    return _tg_api.delete_telegram_message(
        message_id,
        cfg=cfg,
        cfg_loader=_load_notify_cfg,
        creds_fn=_telegram_creds,
        post_fn=_post,
    )


_MAX_TOPIC_MSG_IDS = 4000
_MAX_TG_ATTACH_BYTES = 49 * 1024 * 1024
_MAX_TG_ATTACH_COUNT = 8
_MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
_BACKTICK_RE = re.compile(r"`([^`]+)`")
_ABS_PATH_RE = re.compile(r"(/(?:[^\s`'\"<>]+)+)")


def _topic_msgs_path(session_name: str) -> Path:
    return _tg_topic_store.topic_msgs_path(session_name, meta_dir_fn=_session_meta_dir)


def load_topic_message_records(session_name: str) -> List[Dict[str, int]]:
    return _tg_topic_store.load_topic_message_records(session_name, meta_dir_fn=_session_meta_dir)


def load_topic_message_ids(session_name: str) -> List[int]:
    return _tg_topic_store.load_topic_message_ids(session_name, meta_dir_fn=_session_meta_dir)


def save_topic_message_records(session_name: str, rows: List[Dict[str, int]]) -> None:
    _tg_topic_store.save_topic_message_records(session_name, rows, meta_dir_fn=_session_meta_dir)


def save_topic_message_ids(session_name: str, ids: List[int]) -> None:
    _tg_topic_store.save_topic_message_ids(session_name, ids, meta_dir_fn=_session_meta_dir)


def remember_topic_message(
    session_name: str,
    message_id: int,
    thread_id: Optional[int] = None,
) -> None:
    _tg_topic_store.remember_topic_message(
        session_name, message_id, thread_id=thread_id, meta_dir_fn=_session_meta_dir
    )


def delete_telegram_messages(
    message_ids: List[int],
    cfg: Optional[Dict[str, Any]] = None,
) -> int:
    return _tg_api.delete_telegram_messages(
        message_ids,
        cfg=cfg,
        cfg_loader=_load_notify_cfg,
        creds_fn=_telegram_creds,
        post_fn=_post,
        delete_single_fn=delete_telegram_message,
    )


def _topic_owned_message_ids() -> Set[int]:
    return _tg_topic_store.topic_owned_message_ids(
        meta_dir_fn=_session_meta_dir, dedicated_topic_id_fn=dedicated_topic_id
    )


def clear_forum_topic_messages(
    session_name: str,
    extra_ids: Optional[List[int]] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> int:
    return _tg_topic_store.clear_forum_topic_messages(
        session_name,
        extra_ids=extra_ids,
        cfg=cfg,
        meta_dir_fn=_session_meta_dir,
        cfg_loader=_load_notify_cfg,
        dedicated_topic_id_fn=dedicated_topic_id,
        delete_messages_fn=lambda ids, cfg=None: _tg_api.delete_telegram_messages_ids(
            ids,
            cfg=cfg,
            cfg_loader=_load_notify_cfg,
            creds_fn=_telegram_creds,
            post_fn=_post,
            delete_single_fn=delete_telegram_message,
        ),
        load_ephemeral_fn=_load_ephemeral_messages,
        save_ephemeral_fn=_save_ephemeral_messages,
    )


from fleet.transports.telegram import attachments as _tg_attach
from fleet.transports.telegram import ephemeral as _tg_ephem

_safe_attach_file = _tg_attach.safe_attach_file
extract_attachment_paths = _tg_attach.extract_attachment_paths
_encode_multipart = _tg_attach.encode_multipart
_get_bytes = _tg_attach.get_bytes
telegram_inbound_dir = _tg_attach.telegram_inbound_dir


def _tg_attach_path(session_name: str) -> Path:
    return _tg_attach.tg_attach_path(session_name, meta_dir_fn=_session_meta_dir)


def _session_cwd(session_name: str) -> str:
    return _tg_attach.session_cwd(session_name, meta_dir_fn=_session_meta_dir)


def _consume_attach_sidecar(session_name: str) -> List[Path]:
    return _tg_attach.consume_attach_sidecar(session_name, meta_dir_fn=_session_meta_dir)


def collect_turn_attachments(session_name: str, text: str) -> List[Path]:
    return _tg_attach.collect_turn_attachments(session_name, text, meta_dir_fn=_session_meta_dir)


def send_telegram_document(
    session_name: str,
    path: Path,
    caption: str = "",
    extra: Optional[Dict[str, Any]] = None,
) -> bool:
    return _tg_attach.send_telegram_document(
        session_name,
        path,
        caption=caption,
        extra=extra,
        cfg_loader=_load_notify_cfg,
        creds_fn=_telegram_creds,
        transmit_allowed_fn=telegram_transmit_allowed,
        get_or_create_topic_fn=get_or_create_forum_topic,
        post_fn=_post,
        notify_fail_fn=_notify_fail,
        message_id_fn=_telegram_message_id,
        remember_topic_message_fn=remember_topic_message,
        meta_dir_fn=_session_meta_dir,
    )


def send_telegram_documents(
    session_name: str,
    sha: str,
    paths: List[Path],
    extra: Optional[Dict[str, Any]] = None,
) -> int:
    return _tg_attach.send_telegram_documents(
        session_name,
        sha,
        paths,
        extra=extra,
        send_document_fn=send_telegram_document,
    )


def save_inbound_telegram_file(
    file_id: str,
    dest_name: str,
    session_name: str,
    cfg: Optional[Dict[str, Any]] = None,
) -> Optional[Path]:
    return _tg_attach.save_inbound_telegram_file(
        file_id,
        dest_name,
        session_name,
        cfg=cfg,
        cfg_loader=_load_notify_cfg,
        creds_fn=_telegram_creds,
        post_fn=_post,
        get_bytes_fn=_get_bytes,
        inbound_dir_fn=telegram_inbound_dir,
    )


def ingest_telegram_media(message: Dict[str, Any], session_name: str) -> str:
    return _tg_attach.ingest_telegram_media(
        message,
        session_name,
        save_file_fn=save_inbound_telegram_file,
    )


def _ephemeral_messages_path() -> Path:
    return _tg_ephem.ephemeral_messages_path(meta_dir_fn=_session_meta_dir)


def _load_ephemeral_messages() -> List[Dict[str, Any]]:
    return _tg_ephem.load_ephemeral_messages(meta_dir_fn=_session_meta_dir)


def _save_ephemeral_messages(rows: List[Dict[str, Any]]) -> None:
    _tg_ephem.save_ephemeral_messages(rows, meta_dir_fn=_session_meta_dir)


def schedule_telegram_message_delete(
    message_id: int,
    delay_s: float,
    *,
    kind: str = "panel",
    now: Optional[float] = None,
) -> None:
    _tg_ephem.schedule_telegram_message_delete(
        message_id, delay_s, kind=kind, now=now, meta_dir_fn=_session_meta_dir
    )


def schedule_telegram_reaction(
    message_id: int,
    emoji: str = "⚡",
    delay_s: Optional[float] = None,
    *,
    now: Optional[float] = None,
) -> None:
    _tg_ephem.schedule_telegram_reaction(
        message_id, emoji=emoji, delay_s=delay_s, now=now, meta_dir_fn=_session_meta_dir
    )


def note_sessions_panel(message_id: int, ttl_s: Optional[float] = None, now: Optional[float] = None) -> None:
    _tg_ephem.note_sessions_panel(message_id, ttl_s=ttl_s, now=now, meta_dir_fn=_session_meta_dir)


def retire_sessions_panels(delay_s: Optional[float] = None, now: Optional[float] = None) -> None:
    _tg_ephem.retire_sessions_panels(delay_s=delay_s, now=now, meta_dir_fn=_session_meta_dir)


def is_sessions_panel_message(message_id: int) -> bool:
    return _tg_ephem.is_sessions_panel_message(message_id, meta_dir_fn=_session_meta_dir)


def register_ephemeral_bar(
    message_id: int,
    *,
    base_text: str,
    total_s: float,
    keyboard: Optional[List[List[Dict[str, str]]]] = None,
    kind: str = "countdown",
    now: Optional[float] = None,
    live_session: str = "",
) -> None:
    _tg_ephem.register_ephemeral_bar(
        message_id,
        base_text=base_text,
        total_s=total_s,
        keyboard=keyboard,
        kind=kind,
        now=now,
        live_session=live_session,
        meta_dir_fn=_session_meta_dir,
    )


def finalize_ephemeral_messages(now: Optional[float] = None) -> List[int]:
    return _tg_ephem.finalize_ephemeral_messages(
        now=now,
        meta_dir_fn=_session_meta_dir,
        react_fn=react_to_message,
        delete_fn=delete_telegram_message,
        edit_fn=edit_telegram_message,
    )



def get_or_create_forum_topic(
    session_name: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    icon: str = "⏳",
    suffix: str = "vibing",
) -> Optional[int]:
    return _tg_topics.get_or_create_forum_topic(
        session_name,
        cfg=cfg,
        icon=icon,
        suffix=suffix,
        transmit_allowed_fn=telegram_transmit_allowed,
        topic_path_fn=_topic_path,
        ensure_registry_fn=_ensure_topic_registry,
        get_record_fn=get_topic_record,
        sync_topic_file_fn=_sync_tg_topic_file,
        cfg_loader=_load_notify_cfg,
        creds_fn=_telegram_creds,
        meta_dir_fn=_session_meta_dir,
        topic_title_fn=forum_topic_title,
        custom_emoji_id_fn=_forum_icon_custom_emoji_id,
        post_fn=_post,
        append_ledger_fn=_append_topic_ledger,
        upsert_record_fn=upsert_topic_record,
    )



def _load_params_meta_for_card(session_name: str, sha: str = "-") -> Dict[str, Any]:
    meta: Dict[str, Any] = {}
    try:
        loaded = load_session_metadata(session_name)
        if isinstance(loaded, dict):
            meta = loaded
    except Exception:
        meta = {}
    if not meta:
        try:
            base = _session_meta_dir()
            if base.is_dir():
                for mf in sorted(base.glob("*/meta.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:50]:
                    try:
                        d = json.loads(mf.read_text(encoding="utf-8"))
                    except Exception:
                        continue
                    if isinstance(d, dict) and (
                        d.get("label") == session_name
                        or d.get("session") == session_name
                        or d.get("name") == session_name
                        or (sha and sha != "-" and str(d.get("id") or "").startswith(sha))
                    ):
                        meta = d
                        break
        except Exception:
            pass
    return meta


def _awaiting_prompt_marker_path(session_name: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", str(session_name or "").strip()) or "session"
    return _session_meta_dir() / f"{safe}.awaiting_prompt"

def is_awaiting_initial_prompt(session_name: str) -> bool:
    return bool(session_name) and _awaiting_prompt_marker_path(session_name).is_file()

def _record_awaiting_prompt_card(session_name: str, message_id: Any) -> None:
    if not session_name:
        return
    mid = int(message_id) if isinstance(message_id, int) and not isinstance(message_id, bool) and message_id > 0 else 0
    p = _awaiting_prompt_marker_path(session_name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"{mid}\n", encoding="utf-8")

def clear_awaiting_prompt_card(session_name: str) -> bool:
    if not session_name:
        return False
    p = _awaiting_prompt_marker_path(session_name)
    if not p.is_file():
        return False
    p.unlink(missing_ok=True)
    return True

def announce_session_started(
    session_name: str,
    prompt: str = "",
    *,
    origin: str = "",
    resumed_from: str = "",
) -> bool:
    """Create the Forum Topic and post the VPS launch prompt as soon as arouter spawns."""
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    if not session_name or session_name in ("arouter-fleet", "notify-test", "fleet"):
        return False
    if not telegram_transmit_allowed(session_name):
        return False
    rf = str(resumed_from or "").strip()
    if rf:
        try:
            bind_resumed_topic(session_name, rf)
        except Exception:
            pass
    origin_s = str(origin or "").strip().lower() or get_session_origin(session_name)
    if origin_s:
        set_session_origin(session_name, origin_s)
    clean = str(prompt or "").strip()
    tg_origin = origin_s == "telegram"
    if rf:
        icon, suffix = ("🔄", "Reopened")
        source = "vps"
    elif clean:
        icon, suffix = launch_forum_icon_and_suffix(origin_s)
        source = "phone" if tg_origin else "vps"
    else:
        icon, suffix = ("⚡️", "Started")
        source = "vps"
    tid = get_or_create_forum_topic(session_name, icon=icon, suffix=suffix)
    if not tid:
        _notify_fail(f"announce_session_started no forum thread session={session_name}")
        return False
    # Write topic ID file immediately so mirror_user_turn_if_needed finds it without delay
    _sync_tg_topic_file(session_name, tid)
    _ensure_topic_registry(session_name, tid, state="working")
    _params_meta = _load_params_meta_for_card(session_name)
    _params_sha = str(_params_meta.get("id") or "-")[:8] if _params_meta else "-"
    _params_card = _fleet_cards.format_params_card(session_name, _params_meta, sha=_params_sha)
    if rf:
        send_telegram(
            session_name,
            _params_sha,
            _params_card,
            extra={"mode": "spawn"},
        )
        return True
    if not clean:
        send_telegram(session_name, _params_sha, _params_card, extra={"mode": "spawn"})
        pmid = send_telegram(
            session_name, _params_sha,
            "💬 **Ready for your prompt**\nSend a message in this topic to get started.",
            extra={"mode": "system", "message_thread_id": tid},
        )
        _record_awaiting_prompt_card(session_name, pmid)
        return True
    if not claim_user_prompt(session_name, clean):
        return True
    # Post Params card first (with [🛑 kill] [options]), then the launch prompt card
    send_telegram(
        session_name,
        _params_sha,
        _params_card,
        extra={"mode": "spawn"},
    )
    card = format_launch_card(session_name, clean, source=source)
    ok = send_telegram(session_name, "-", card, extra={"mode": "user_turn"})
    if not ok:
        release_user_prompt(session_name, clean)
        return False
    return True


def update_forum_topic_status(
    session_name: str,
    icon: str = "✅",
    suffix: str = "",
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    return _tg_topics.update_forum_topic_status(
        session_name,
        icon=icon,
        suffix=suffix,
        cfg=cfg,
        dedicated_topic_id_fn=dedicated_topic_id,
        topic_path_fn=_topic_path,
        cfg_loader=_load_notify_cfg,
        creds_fn=_telegram_creds,
        topic_title_fn=forum_topic_title,
        custom_emoji_id_fn=_forum_icon_custom_emoji_id,
        get_record_fn=get_topic_record,
        upsert_record_fn=upsert_topic_record,
        post_fn=_post,
    )


def send_chat_action(session_name: str, action: str = "typing", cfg: Optional[Dict[str, Any]] = None) -> bool:
    return _tg_api.send_chat_action(
        session_name,
        action=action,
        cfg=cfg,
        dedicated_topic_id_fn=dedicated_topic_id,
        cfg_loader=_load_notify_cfg,
        creds_fn=_telegram_creds,
        post_fn=_post,
    )


# Telegram only accepts this closed reaction set. ⚡ must be U+26A1 (no VS16).
_REACTION_EMOJI = ("⚡", "🔥", "👍", "👀", "❤", "🎉")


def react_to_message(message_id: int, emoji: str = "⚡", cfg: Optional[Dict[str, Any]] = None) -> bool:
    return _tg_api.react_to_message(
        message_id,
        emoji=emoji,
        cfg=cfg,
        cfg_loader=_load_notify_cfg,
        creds_fn=_telegram_creds,
        post_fn=_post,
        fallback_emojis=_REACTION_EMOJI,
    )


def pin_telegram_message(message_id: int, cfg: Optional[Dict[str, Any]] = None) -> bool:
    return _tg_api.pin_telegram_message(
        message_id,
        cfg=cfg,
        cfg_loader=_load_notify_cfg,
        creds_fn=_telegram_creds,
        post_fn=_post,
    )


def acknowledge_incoming_message(
    message_id: int,
    emoji: str = "⚡",
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    """Pin now; react after REACTION_DELAY_S so the ack doesn't land instantly."""
    del cfg
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        mid = 0
    if mid <= 0:
        return False
    pin_telegram_message(mid)
    schedule_telegram_reaction(mid, emoji=emoji)
    return True


close_forum_topic = _tg_topics.close_forum_topic


def reopen_forum_topic(
    session_name: str,
    icon: str = "🔄",
    suffix: str = "Reopened",
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    return _tg_topics.reopen_forum_topic(
        session_name,
        icon=icon,
        suffix=suffix,
        cfg=cfg,
        transmit_allowed_fn=telegram_transmit_allowed,
        dedicated_topic_id_fn=dedicated_topic_id,
        get_record_fn=get_topic_record,
        cfg_loader=_load_notify_cfg,
        creds_fn=_telegram_creds,
        post_fn=_post,
        sync_topic_file_fn=_sync_tg_topic_file,
        upsert_record_fn=upsert_topic_record,
        update_status_fn=update_forum_topic_status,
    )


def delete_forum_topic(session_name: str, cfg: Optional[Dict[str, Any]] = None) -> bool:
    return _tg_topics.delete_forum_topic(
        session_name,
        cfg=cfg,
        dedicated_topic_id_fn=dedicated_topic_id,
        get_record_fn=get_topic_record,
        load_unclosed_fn=load_unclosed_ledger_topics,
        cfg_loader=_load_notify_cfg,
        creds_fn=_telegram_creds,
        post_fn=_post,
        append_ledger_fn=_append_topic_ledger,
        aliases_for_thread_fn=_aliases_for_thread,
        topic_path_fn=_topic_path,
        upsert_record_fn=upsert_topic_record,
    )


def purge_deep_level_topics(cfg: Optional[Dict[str, Any]] = None) -> List[str]:
    return _tg_topics.purge_deep_level_topics(
        cfg=cfg,
        cfg_loader=_load_notify_cfg,
        load_registry_fn=load_topics_registry,
        meta_dir_fn=_session_meta_dir,
        transmit_allowed_fn=telegram_transmit_allowed,
        get_record_fn=get_topic_record,
        topic_path_fn=_topic_path,
        delete_topic_fn=delete_forum_topic,
        upsert_record_fn=upsert_topic_record,
    )


def _exit_code_int(rec: Optional[Dict[str, Any]]) -> Optional[int]:
    raw = (rec or {}).get("exit_code")
    try:
        if raw is None or raw == "":
            return None
        return int(raw)
    except (TypeError, ValueError):
        return None


def topic_tab_icon_suffix(
    rec: Optional[Dict[str, Any]] = None,
    *,
    keep: Optional[bool] = None,
) -> Tuple[str, str]:
    return _tg_topics.topic_tab_icon_suffix(rec=rec, keep=keep, exit_code_int_fn=_exit_code_int)


def set_topic_keep(
    session_name: str,
    keep: Optional[bool] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    return _tg_topics.set_topic_keep(
        session_name,
        keep=keep,
        cfg=cfg,
        get_record_fn=get_topic_record,
        dedicated_topic_id_fn=dedicated_topic_id,
        cancel_let_go_fn=cancel_let_go_autoclose,
        exit_code_int_fn=_exit_code_int,
        upsert_record_fn=upsert_topic_record,
        aliases_for_thread_fn=_aliases_for_thread,
        tab_icon_suffix_fn=topic_tab_icon_suffix,
        update_status_fn=update_forum_topic_status,
    )


def bind_resumed_topic(
    new_session: str,
    resumed_from: str,
    cfg: Optional[Dict[str, Any]] = None,
) -> Optional[int]:
    return _tg_topics.bind_resumed_topic(
        new_session,
        resumed_from,
        cfg=cfg,
        transmit_allowed_fn=telegram_transmit_allowed,
        load_registry_fn=load_topics_registry,
        topic_path_fn=_topic_path,
        dedicated_topic_id_fn=dedicated_topic_id,
        sync_topic_file_fn=_sync_tg_topic_file,
        upsert_record_fn=upsert_topic_record,
        reopen_topic_fn=reopen_forum_topic,
    )


def resolve_session_by_topic(thread_id: int) -> Optional[str]:
    return _tg_topics.resolve_session_by_topic(
        thread_id,
        load_registry_fn=load_topics_registry,
        meta_dir_fn=_session_meta_dir,
        get_record_fn=get_topic_record,
    )


from fleet.transports.telegram.keyboards import (
    build_context_keyboard,
    build_kill_autoclose_keyboard,
    build_let_go_autoclose_keyboard,
    build_max_turns_keyboard,
    build_purged_topic_keyboard,
    build_ready_options_menu,
)








_WRAP_QUOTES_RE = re.compile(
    r"^[\s]*[\"“”«»„‟](.+?)[\"“”«»„‟][\s]*$",
    re.S,
)


_strip_wrapping_quotes = _fleet_cards._strip_wrapping_quotes


_md_quote_block = _fleet_cards._md_quote_block


format_kill_autoclose_card = _fleet_cards.format_kill_autoclose_card


format_let_go_autoclose_card = _fleet_cards.format_let_go_autoclose_card


def format_killed_topic_closed_card(session_name: str, user: str = "", ready: str = "") -> str:
    return _fleet_cards.format_killed_topic_closed_card(
        session_name, user=user, ready=ready, display_label_fn=display_session_label
    )


def format_let_go_topic_closed_card(session_name: str, user: str = "", ready: str = "") -> str:
    return _fleet_cards.format_let_go_topic_closed_card(
        session_name, user=user, ready=ready, display_label_fn=display_session_label
    )


_AUTOCLOSE_LOCK = threading.Lock()
_AUTOCLOSE_TICKER_LOCK = threading.Lock()
_AUTOCLOSE_TICKER_THREAD: Optional[threading.Thread] = None


def _has_any_autoclose_record() -> bool:
    topics = (load_topics_registry().get("topics") or {})
    for rec in topics.values():
        if not isinstance(rec, dict):
            continue
        state = str(rec.get("state") or "")
        kind = str(rec.get("close_kind") or "")
        if state not in _AUTOCLOSE_PENDING_STATES and kind not in ("kill", "letgo"):
            continue
        try:
            close_at = float(rec.get("kill_close_at") or 0.0)
        except (TypeError, ValueError):
            close_at = 0.0
        if close_at > 0:
            return True
    return False


def _autoclose_ticker_loop() -> None:
    while _has_any_autoclose_record():
        try:
            finalize_killed_topics()
        except Exception:
            pass
        if not _has_any_autoclose_record():
            break
        time.sleep(0.35)


def _ensure_autoclose_ticker() -> None:
    global _AUTOCLOSE_TICKER_THREAD
    if _is_pytest_running():
        return
    with _AUTOCLOSE_TICKER_LOCK:
        if _AUTOCLOSE_TICKER_THREAD is not None and _AUTOCLOSE_TICKER_THREAD.is_alive():
            return
        t = threading.Thread(
            target=_autoclose_ticker_loop,
            name="arouter-autoclose-ticker",
            daemon=True,
        )
        _AUTOCLOSE_TICKER_THREAD = t
        t.start()


def _effective_kill_autoclose_s() -> float:
    if KILL_AUTOCLOSE_S != _FLEET_TIMEOUTS.kill_autoclose_s:
        return float(KILL_AUTOCLOSE_S)
    return float(load_fleet_timeouts().kill_autoclose_s)


def begin_telegram_kill(session_name: str, sha: str = "-") -> bool:
    """Rename to Killed, post a 5s auto-close warning in-topic, and skip Finished."""
    ac_s = _effective_kill_autoclose_s()
    if not session_name:
        return False
    mark_session_killed(session_name)
    sha_s = str(sha or "-")
    if sha_s in ("", "-"):
        try:
            from sessions.reader import get_session_turn_telemetry

            tel = get_session_turn_telemetry(session_name) or {}
            sha_s = str(tel.get("sha") or "-")
        except Exception:
            sha_s = "-"
    upsert_topic_record(
        session_name,
        state="killed",
        close_kind="kill",
        kill_close_at=time.time() + ac_s + 30.0,
        closed_at=time.time(),
        last_active_at=time.time(),
    )
    update_forum_topic_status(session_name, icon="‼️", suffix="Killed")
    upsert_topic_record(
        session_name,
        state="killed",
        close_kind="kill",
        kill_close_at=time.time() + ac_s,
    )
    shown = display_session_label(session_name)
    mid = send_telegram(
        session_name,
        sha_s,
        format_kill_autoclose_card(ac_s, total_s=ac_s),
        extra={
            "mode": "status",
            "category": "lifecycle_controls",
            "footer": f"Killed ‼️ · {shown}",
            "keyboard": build_kill_autoclose_keyboard(session_name, sha_s),
        },
    )
    if isinstance(mid, int) and not isinstance(mid, bool) and mid > 0:
        upsert_topic_record(
            session_name,
            kill_close_at=time.time() + ac_s,
            autoclose_msg_id=mid,
            autoclose_total_s=ac_s,
            autoclose_last_sec=int(math.ceil(ac_s)),
        )
        _ensure_autoclose_ticker()
    else:
        upsert_topic_record(session_name, kill_close_at=time.time() + ac_s)
        _ensure_autoclose_ticker()
    return bool(mid)


def cancel_kill_autoclose(session_name: str) -> None:
    rec = get_topic_record(session_name) or {}
    ac_mid = rec.get("autoclose_msg_id")
    clear_session_killed(session_name)
    upsert_topic_record(
        session_name,
        state="working",
        close_kind=None,
        kill_close_at=None,
        autoclose_msg_id=None,
        autoclose_last_sec=None,
        closed_at=None,
        last_active_at=time.time(),
    )
    if isinstance(ac_mid, int) and ac_mid > 0:
        try:
            delete_telegram_message(ac_mid)
        except Exception:
            pass


def cancel_let_go_autoclose(session_name: str) -> None:
    rec = get_topic_record(session_name) or {}
    ac_mid = rec.get("autoclose_msg_id")
    prev = str(rec.get("resume_state") or "closed")
    if prev in _AUTOCLOSE_PENDING_STATES:
        prev = "closed"
    upsert_topic_record(
        session_name,
        state=prev,
        close_kind=None,
        kill_close_at=None,
        autoclose_msg_id=None,
        autoclose_last_sec=None,
        last_active_at=time.time(),
    )
    if isinstance(ac_mid, int) and ac_mid > 0:
        try:
            delete_telegram_message(ac_mid)
        except Exception:
            pass


def begin_telegram_let_go(session_name: str, sha: str = "-") -> bool:
    """5s abort window, then delete the Forum Topic and recap in General."""
    ac_s = _effective_kill_autoclose_s()
    if not session_name:
        return False
    rec = get_topic_record(session_name) or {}
    prev = str(rec.get("state") or "closed")
    if prev in _AUTOCLOSE_PENDING_STATES:
        prev = str(rec.get("resume_state") or "closed")
        if prev in _AUTOCLOSE_PENDING_STATES:
            prev = "closed"
    sha_s = str(sha or rec.get("sha") or "-")
    if sha_s in ("", "-"):
        try:
            from sessions.reader import get_session_turn_telemetry

            tel = get_session_turn_telemetry(session_name) or {}
            sha_s = str(tel.get("sha") or "-")
        except Exception:
            sha_s = "-"
    upsert_topic_record(
        session_name,
        state="letting_go",
        close_kind="letgo",
        resume_state=prev,
        kill_close_at=time.time() + ac_s + 30.0,
        last_active_at=time.time(),
        sha=sha_s if sha_s not in ("", "-") else rec.get("sha") or "",
    )
    shown = display_session_label(session_name)
    mid = send_telegram(
        session_name,
        sha_s,
        format_let_go_autoclose_card(ac_s, total_s=ac_s),
        extra={
            "mode": "status",
            "category": "lifecycle_controls",
            "footer": f"Letting go 💨 · {shown}",
            "keyboard": build_let_go_autoclose_keyboard(session_name),
        },
    )
    if isinstance(mid, int) and not isinstance(mid, bool) and mid > 0:
        upsert_topic_record(
            session_name,
            kill_close_at=time.time() + ac_s,
            autoclose_msg_id=mid,
            autoclose_total_s=ac_s,
            autoclose_last_sec=int(math.ceil(ac_s)),
        )
        _ensure_autoclose_ticker()
    else:
        upsert_topic_record(session_name, kill_close_at=time.time() + ac_s)
        _ensure_autoclose_ticker()
    return bool(mid)


def _bump_general_guide_safe() -> None:
    try:
        from fleet.core.commands import bump_general_guide

        bump_general_guide()
    except Exception:
        pass


def notify_topic_closed_from_kill(
    session_name: str,
    sha: str = "-",
) -> bool:
    """General card after a killed topic is deleted: last user + last ready + reopen."""
    user, ready = session_user_and_ready_excerpts(session_name)
    sha_s = str(sha or "-")
    ok = bool(
        send_telegram(
            "arouter-fleet",
            sha_s,
            format_killed_topic_closed_card(session_name, user=user, ready=ready),
            extra={
                "mode": "system",
                "category": "lifecycle_controls",
                "keyboard": build_purged_topic_keyboard(session_name, sha_s),
            },
        )
    )
    if ok:
        _bump_general_guide_safe()
    return ok


def notify_topic_closed_from_let_go(
    session_name: str,
    sha: str = "-",
) -> bool:
    """General card after a let-go topic is deleted: last user + last ready + reopen."""
    user, ready = session_user_and_ready_excerpts(session_name)
    sha_s = str(sha or "-")
    ok = bool(
        send_telegram(
            "arouter-fleet",
            sha_s,
            format_let_go_topic_closed_card(session_name, user=user, ready=ready),
            extra={
                "mode": "system",
                "category": "lifecycle_controls",
                "keyboard": build_purged_topic_keyboard(session_name, sha_s),
            },
        )
    )
    if ok:
        _bump_general_guide_safe()
    return ok


def has_pending_autoclose(now: Optional[float] = None) -> bool:
    """Return True if any topic is actively counting down to auto-close."""
    ts = time.time() if now is None else float(now)
    topics = (load_topics_registry().get("topics") or {})
    for rec in topics.values():
        if not isinstance(rec, dict):
            continue
        state = str(rec.get("state") or "")
        kind = str(rec.get("close_kind") or "")
        if state not in _AUTOCLOSE_PENDING_STATES and kind not in ("kill", "letgo"):
            continue
        try:
            close_at = float(rec.get("kill_close_at") or 0.0)
        except (TypeError, ValueError):
            close_at = 0.0
        if close_at > ts:
            return True
    return False


def finalize_killed_topics(now: Optional[float] = None) -> List[str]:
    """Tick countdown bars and delete kill/let-go topics whose abort window elapsed."""
    with _AUTOCLOSE_LOCK:
        return _finalize_killed_topics_unlocked(now=now)


def _finalize_killed_topics_unlocked(now: Optional[float] = None) -> List[str]:
    ts = time.time() if now is None else float(now)
    deleted: List[str] = []
    data = load_topics_registry()
    topics = data.get("topics") or {}
    for name, rec in list(topics.items()):
        if not isinstance(rec, dict):
            continue
        session = str(rec.get("session") or name)
        state = str(rec.get("state") or "")
        kind = str(rec.get("close_kind") or "")
        if state not in _AUTOCLOSE_PENDING_STATES and kind not in ("kill", "letgo"):
            continue
        try:
            close_at = float(rec.get("kill_close_at") or 0.0)
        except (TypeError, ValueError):
            close_at = 0.0
        if close_at <= 0:
            continue
        if ts < close_at:
            ac_mid = rec.get("autoclose_msg_id")
            if isinstance(ac_mid, int) and ac_mid > 0:
                try:
                    next_edit_at = float(rec.get("autoclose_next_edit_at") or 0.0)
                except (TypeError, ValueError):
                    next_edit_at = 0.0
                if next_edit_at > ts:
                    continue
                rem_sec = max(1, int(math.ceil(close_at - ts)))
                last_sec = rec.get("autoclose_last_sec")
                try:
                    tot_f = float(rec.get("autoclose_total_s") or KILL_AUTOCLOSE_S)
                except (TypeError, ValueError):
                    tot_f = float(KILL_AUTOCLOSE_S)
                # Step by 2s (8->6->4->2) for windows >4s to stay under Telegram's edit burst limit
                step_s = 2 if tot_f > 4.0 else 1
                should_edit = (
                    last_sec is None
                    or (isinstance(last_sec, (int, float)) and (int(last_sec) - rem_sec) >= step_s)
                )
                if should_edit:
                    sha_s = str(rec.get("sha") or "-")
                    shown = display_session_label(session)
                    tot_s = rec.get("autoclose_total_s")
                    if state == "letting_go" or kind == "letgo":
                        body = format_turn_message_first(
                            format_let_go_autoclose_card(float(rem_sec), total_s=tot_s),
                            f"Letting go 💨 · {shown}",
                        )
                        kb = build_let_go_autoclose_keyboard(session)
                    else:
                        body = format_turn_message_first(
                            format_kill_autoclose_card(float(rem_sec), total_s=tot_s),
                            f"Killed ‼️ · {shown}",
                        )
                        kb = build_kill_autoclose_keyboard(session, sha_s)
                    try:
                        if edit_telegram_message(ac_mid, body, keyboard=kb):
                            upsert_topic_record(
                                session,
                                autoclose_last_sec=rem_sec,
                                autoclose_next_edit_at=None,
                            )
                        else:
                            # Back off 2s on edit failure (e.g. Telegram 429) so we don't spam
                            upsert_topic_record(session, autoclose_next_edit_at=ts + 2.0)
                    except Exception:
                        upsert_topic_record(session, autoclose_next_edit_at=ts + 2.0)
            continue
        sha = str(rec.get("sha") or "-")
        ok = False
        try:
            ok = bool(delete_forum_topic(session))
        except Exception:
            ok = False
        if ok:
            try:
                if state == "letting_go" or kind == "letgo":
                    notify_topic_closed_from_let_go(session, sha=sha)
                else:
                    notify_topic_closed_from_kill(session, sha=sha)
            except Exception:
                pass
            deleted.append(session)
    return deleted


def notify_topic_purged(
    session_name: str,
    sha: str = "-",
    inactive_seconds: float = 0.0,
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    """Post a General-topic summary card after an inactive Forum Topic is deleted."""
    del cfg
    user, ready = session_user_and_ready_excerpts(session_name)
    sha_s = str(sha or "-")
    text = _fleet_cards.format_inactive_topic_purged_card(
        session_name,
        user=user,
        ready=ready,
        inactive_seconds=inactive_seconds,
        display_label_fn=display_session_label,
    )
    ok = send_telegram(
        "arouter-fleet",
        sha_s or "-",
        text,
        extra={
            "mode": "system",
            "category": "lifecycle_controls",
            "keyboard": build_purged_topic_keyboard(session_name, sha_s or "-"),
        },
    )
    if ok:
        _bump_general_guide_safe()
    return ok


_MAX_TURNS_PROMPT_RE = re.compile(
    r"I've reached the maximum number of actions I can do without user input\.?\s*Would you like me to continue\?",
    re.I,
)


is_max_turns_prompt_text = _fleet_cards.is_max_turns_prompt_text










format_telegram_header = _fleet_cards.format_telegram_header


format_turn_message_first = _fleet_cards.format_turn_message_first


_LEGACY_TURN_PREFIX_RE = re.compile(
    r"^(?:🟢\s*)?Turn complete[^\n]*swipe-reply[^\n]*\n+",
    re.I,
)
_LEGACY_BRACKET_HEADER_RE = re.compile(
    r"^\[\s*[^|\]]+(?:\s*\|\s*[^\]]+)?\s*\]\s*\n+",
)


_NOISE_ONLY_RE = re.compile(r"^[\s▎▍▌▋▊▉█│┃┤├┌┐└┘─━═•·.]+$")
_TOOL_HEADER_RE = re.compile(
    r"^(?:Edited|Read|Grepped|Globbed|Searched|Listed|Monitored)\s+\S+",
    re.I,
)
_TOOL_TRACE_RE = re.compile(
    r"^(?:"
    r"(?:WebSearch|WebFetch|Read|Grep|Glob|Shell|CallDynamicTool|GetDynamicTools|"
    r"Wrote|StrReplace|Ran(?!\s+into\s+this\s+error\b))\b.*"
    r"|Found\s+\d+\s+references?"
    r")$",
    re.I,
)
_ACTIVITY_SUMMARY_RE = re.compile(
    r"^(?:"
    r"(?:Read|Edited|Grepped|Globbed|Searched|Listed|Monitored)"
    r"(?:,\s*(?:read|edited|grepped|globbed|searched|listed|monitored))+\b.*"
    r"|…?\s*\d+\s+earlier items hidden.*"
    r")$",
    re.I,
)
_HUD_LINE_RE = re.compile(
    r"^(?:"
    r".*\bAuto-review\b.*"
    r"|.*\d+(?:\.\d+)?%\s*·.*"
    r"|.*\d+\s+files?\s+edited.*"
    r"|~\s*"
    r"|Grok\s+[\d.]+\s+\w+.*"
    r"|>\s*Enter to send\s*·\s*Ctrl\+J newline.*"
    r"|Enter to send\s*·\s*Ctrl\+J newline.*"
    r"|[━╌─]+\s+\d+%\s+\d+(?:\.\d+)?[kKmM]?/\d+(?:\.\d+)?[kKmM]?.*"
    r"|⏱\s*\d+[ms].*"
    r")$",
    re.I,
)
_TOOL_PAYLOAD_RE = re.compile(
    r"['\"]type['\"]\s*:\s*['\"]tool_use['\"]",
    re.I,
)
_READY_FOOTER_LINE_RE = re.compile(
    r"^(?:🟢|✅)\s*Ready\b.*·",
    re.I,
)


strip_tui_chrome_lines = _fleet_cards.strip_tui_chrome_lines


is_usable_turn_text = _fleet_cards.is_usable_turn_text


_strip_legacy_turn_chrome = _fleet_cards.strip_legacy_turn_chrome


from fleet.formatting import (
    html_esc as _html_esc,
    markdown_to_telegram_html,
)
from fleet.notifiers.bark import send_bark as _fleet_send_bark
from fleet.notifiers.push import send_push as _fleet_send_push


def send_push(title: str, message: str, extra: Optional[Dict[str, str]] = None) -> bool:
    return _fleet_send_push(
        title,
        message,
        extra=extra,
        cfg_loader=_load_notify_cfg,
        post_fn=_post,
    )


def send_bark(title: str, message: str, extra: Optional[Dict[str, Any]] = None) -> bool:
    return _fleet_send_bark(
        title,
        message,
        extra=extra,
        cfg_loader=_load_notify_cfg,
        post_fn=_post,
        excerpt_fn=_excerpt,
    )

def send_telegram(
    session_name: str,
    sha: str,
    text: str,
    extra: Optional[Dict[str, Any]] = None,
) -> Any:
    return _tg_api.send_telegram(
        session_name,
        sha,
        text,
        extra=extra,
        cfg_loader=_load_notify_cfg,
        creds_fn=_telegram_creds,
        transmit_allowed_fn=telegram_transmit_allowed,
        get_or_create_topic_fn=get_or_create_forum_topic,
        notify_fail_fn=_notify_fail,
        strip_legacy_fn=_strip_legacy_turn_chrome,
        chunk_text_fn=_chunk_text,
        build_keyboard_fn=build_context_keyboard,
        format_turn_fn=format_turn_message_first,
        md_to_html_fn=markdown_to_telegram_html,
        utf16_len_fn=_utf16_len,
        post_fn=_post,
        message_id_fn=_telegram_message_id,
        remember_topic_message_fn=remember_topic_message,
        acknowledge_fn=acknowledge_incoming_message,
        schedule_delete_fn=schedule_telegram_message_delete,
    )


def mirror_user_turn_if_needed(
    session_name: str,
    user_text: str,
    sha: str = "",
    skip_text: Optional[str] = None,
    set_status: bool = True,
    source: str = "vps",
    launch: bool = False,
) -> bool:
    """Mirror a user prompt (from CLI/SSH/Phone) into the Telegram thread once per turn."""
    clean_u = (user_text or "").strip()
    if not clean_u:
        return False
    clear_awaiting_prompt_card(session_name)
    # If the user typed this prompt inside Telegram, don't echo it back at them.
    if skip_text and _prompts_match(clean_u, skip_text):
        remember_user_prompt(session_name, clean_u)
        return False
    if not claim_user_prompt(session_name, clean_u):
        return False

    sha_s = str(sha or "").strip()
    phone = str(source or "vps").strip().lower() == "phone"
    header = ""
    if phone:
        header = f"📱 Phone · {display_session_label(session_name)}"
        icon, suffix = "📱", "Phone"
        body = clean_u
    else:
        icon, suffix = "👤", "VPS"
        body = format_vps_followup_card(clean_u)
    if launch:
        header = ""
        body = format_launch_card(
            session_name, clean_u, source="phone" if phone else "vps"
        )
        icon, suffix = launch_forum_icon_and_suffix("telegram" if phone else "")
    if set_status:
        update_forum_topic_status(session_name, icon=icon, suffix=suffix)
    extra: Dict[str, Any] = {"mode": "user_turn"}
    if header:
        extra["header"] = header
    ok = send_telegram(
        session_name,
        sha_s or "-",
        body,
        extra=extra,
    )
    if ok is False:
        release_user_prompt(session_name, clean_u)
        return False
    return True


def notify_turn_ready(session_name: str, telemetry: Dict[str, Any]) -> bool:
    """Notify when a turn is ready for follow-up. Message comes first; status footer comes after."""
    cfg = _load_notify_cfg()
    if not _configured(cfg):
        return False

    telemetry = telemetry or {}
    bubbles = telemetry.get("turn_bubbles")
    if isinstance(bubbles, list) and bubbles:
        source_msg = str(bubbles[-1] or "")
    else:
        source_msg = str(telemetry.get("last_msg") or "")
    eng = str(telemetry.get("engine") or "").strip().lower()
    raw_msg = strip_tui_chrome_lines(_strip_legacy_turn_chrome(source_msg), engine=eng)
    if not is_usable_turn_text(raw_msg):
        return False

    fingerprint = _turn_fingerprint(telemetry)
    stamp = _turn_stamp_path(session_name)
    try:
        if stamp.exists() and stamp.read_text(encoding="utf-8").strip() == fingerprint:
            return False
    except Exception:
        pass

    event_id = ready_outbox_id(telemetry)
    if outbox_has(session_name, event_id):
        return False

    sha = str(telemetry.get("sha") or "")
    is_max_turns = bool(telemetry.get("is_max_turns")) or is_max_turns_prompt_text(raw_msg)
    is_error_turn = (
        bool(telemetry.get("is_error"))
        or "⚠️ **Engine / API Error**" in raw_msg
        or raw_msg.lstrip().startswith("🚨 [")
    )
    custom_keyboard = None
    if is_max_turns:
        raw_msg = format_max_turns_pause_card(session_name, telemetry)
        footer = "⏸️ Max turns reached · awaiting approval"
        tab_icon, tab_suffix = "🔐", "max-turns"
        custom_keyboard = build_max_turns_keyboard(session_name, sha)
    elif is_error_turn:
        smeta: Dict[str, Any] = {}
        try:
            from router.process import load_session_metadata
            smeta = load_session_metadata(session_name) or {}
        except Exception:
            smeta = {}
        err_engine = str(telemetry.get("engine") or smeta.get("engine") or "").strip()
        raw_model = str(smeta.get("model") or telemetry.get("model") or "").strip()
        err_provider = str(telemetry.get("provider") or smeta.get("provider") or "").strip()
        err_model = raw_model
        if ":" in raw_model:
            _p, _m = raw_model.split(":", 1)
            if not err_provider:
                err_provider = _p.strip()
            err_model = _m.strip()
        if not err_provider and err_engine == "goose":
            err_provider = "google"
        err_tier = str(telemetry.get("tier") or smeta.get("tier") or "").strip()
        meta_bits = []
        if err_engine:
            meta_bits.append(f"engine: `{err_engine}`")
        if err_provider:
            meta_bits.append(f"provider: `{err_provider}`")
        if err_model:
            meta_bits.append(f"model: `{err_model}`")
        if err_tier:
            meta_bits.append(f"tier: `{err_tier}`")
        if meta_bits and "provider: `" not in raw_msg:
            meta_line = " · ".join(meta_bits)
            if "⚠️ **Engine / API Error**" in raw_msg:
                raw_msg = raw_msg.replace("⚠️ **Engine / API Error**", f"⚠️ **Engine / API Error**\n{meta_line}", 1)
            else:
                raw_msg = f"{meta_line}\n\n{raw_msg}"
        footer = "❌ Error · turn blocked"
        tab_icon, tab_suffix = "⚠️", "error"
    else:
        try:
            turns = int(telemetry.get("user_turns") or 0)
        except (TypeError, ValueError):
            turns = 0
        if turns <= 0:
            turns = telemetry.get("assistant_turns") or 1
        footer = f"Ready ✅ · turn {turns}"
        tab_icon, tab_suffix = "✅", "ready"

    token, chat_id = _telegram_creds(cfg)
    telegram_ok = False
    tg_allowed = telegram_transmit_allowed(session_name)
    if token and chat_id and tg_allowed:
        # Topic tab flips to Ready (or Error / Max-turns) *before* the body posts.
        update_forum_topic_status(session_name, icon=tab_icon, suffix=tab_suffix, cfg=cfg)
        turn_category = "error_approval" if (is_max_turns or is_error_turn) else "transcript"
        extra_turn: Dict[str, Any] = {
            "mode": "turn",
            "category": turn_category,
            "telemetry": telemetry,
            "footer": footer,
        }
        if custom_keyboard is not None:
            extra_turn["keyboard"] = custom_keyboard
        if not send_telegram(
            session_name,
            sha,
            raw_msg,
            extra=extra_turn,
        ):
            # Roll back the tab if the body never left, so TG isn't stuck on Ready.
            _notify_fail(
                f"ready send false session={session_name} thread={dedicated_topic_id(session_name)}"
            )
            update_forum_topic_status(session_name, icon="⏳", suffix="vibing", cfg=cfg)
            return False
        try:
            send_telegram_documents(
                session_name,
                sha,
                collect_turn_attachments(session_name, raw_msg),
                extra={"mode": "turn"},
            )
        except Exception:
            pass
        telegram_ok = True

    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(fingerprint + "\n", encoding="utf-8")
    except Exception:
        pass
    outbox_record(session_name, event_id)
    send_bark(
        f"arouter turn: {session_name}",
        _excerpt(raw_msg, limit=500),
        extra={"copy": f"asessions {sha or session_name}"},
    )
    if (cfg.get("url") or "").strip():
        send_push(
            f"arouter turn: {session_name}",
            _excerpt(raw_msg, limit=700),
            extra={"tags": "speech_balloon", "session": session_name},
        )
    return True


def notify_session_finished(session_name: str, exit_code: Optional[int] = None) -> bool:
    """Idempotent: one push per session after the runner writes .exit. Message first, status footer after."""
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    if is_session_killed(session_name):
        return False
    cfg = _load_notify_cfg()
    if not _configured(cfg):
        return False

    stamp = _stamp_path(session_name)
    flat_stamp = _session_meta_dir() / f"{session_name}.notified"
    try:
        if stamp.exists() or flat_stamp.exists():
            return False
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text("1\n", encoding="utf-8")
    except Exception:
        try:
            flat_stamp.parent.mkdir(parents=True, exist_ok=True)
            flat_stamp.write_text("1\n", encoding="utf-8")
        except Exception:
            pass

    sha = None
    final_msg = None
    telemetry: Dict[str, Any] = {}
    try:
        from sessions.reader import get_session_completion_and_sha, get_session_turn_telemetry

        sha, final_msg = get_session_completion_and_sha(session_name)
        telemetry = get_session_turn_telemetry(session_name) or {}
    except Exception:
        pass

    if not final_msg:
        try:
            from router.process import get_log_path
            from router.engines.pane import extract_pane_answer
            from core.terminal import _ANSI_ALL_RE

            log_p = get_log_path(session_name)
            if log_p.is_file():
                raw_log = _ANSI_ALL_RE.sub("", log_p.read_text(encoding="utf-8", errors="replace"))
                final_msg = extract_pane_answer(raw_log)
        except Exception:
            pass

    if exit_code is None:
        try:
            from router.process import read_exit_code

            exit_code = read_exit_code(session_name)
        except Exception:
            exit_code = None

    target = sha or session_name
    sha_s = str(sha or "")[:8]
    shown = display_session_label(session_name)
    rec = get_topic_record(session_name) or {}
    is_starred = bool(rec.get("keep"))
    hijacked = exit_code in (124, 137)
    if is_starred and hijacked:
        # Starred topics stay preserved as ⭐️ starred — skip Hijacked status & card.
        update_forum_topic_status(session_name, icon="⭐️", suffix="starred", cfg=cfg)
        return True
    if hijacked:
        elapsed = session_run_seconds(session_name)
        status = "HIJACKED"
        footer = ""
        topic_icon, topic_suffix = "🏴‍☠️", "Hijacked"
        message_first_body = format_hijacked_card(session_name, elapsed)
    elif exit_code not in (None, 0):
        status = f"exited {exit_code}"
        footer = f"Exited ({exit_code}) · {shown} · {sha_s or target}"
        topic_icon, topic_suffix = "🏁", "Finished"
        message_first_body = ""
    else:
        status = "finished"
        footer = f"Finished 🏁 · {shown} · {sha_s or target}"
        topic_icon, topic_suffix = "🏁", "Finished"
        message_first_body = ""
    if is_starred:
        topic_icon, topic_suffix = "⭐️", "starred"

    turn_stamp = _turn_stamp_path(session_name)
    if (not hijacked) and turn_stamp.exists() and telemetry.get("last_msg"):
        try:
            if turn_stamp.read_text(encoding="utf-8").strip() == _turn_fingerprint(telemetry):
                # Already posted the final turn — leave topic open; icon only.
                update_forum_topic_status(session_name, icon=topic_icon, suffix=topic_suffix, cfg=cfg)
                return True
        except Exception:
            pass

    last_u = telemetry.get("last_user_msg") or ""
    tg_allowed = telegram_transmit_allowed(session_name)
    if last_u and tg_allowed and not hijacked:
        mirror_user_turn_if_needed(session_name, str(last_u), sha=str(sha or ""))

    title = f"arouter {status}: {session_name}"
    if not message_first_body:
        message_first_body = _strip_legacy_turn_chrome(str(final_msg or "")) or (
            f"Session {session_name} {status}.\nOpen with: asessions {target}"
        )

    # Open/delete lifecycle: never close/collapse, and never mint a brand-new topic for an already-exited session.
    has_existing_topic = bool(dedicated_topic_id(session_name) or get_topic_record(session_name))
    if has_existing_topic:
        update_forum_topic_status(session_name, icon=topic_icon, suffix=topic_suffix, cfg=cfg)
    ok = False
    if tg_allowed and has_existing_topic and send_telegram(
        session_name,
        str(sha or ""),
        message_first_body,
        extra={"mode": "finished", "telemetry": telemetry, "footer": footer},
    ):
        ok = True
        try:
            send_telegram_documents(
                session_name,
                str(sha or ""),
                collect_turn_attachments(session_name, message_first_body),
                extra={"mode": "finished"},
            )
        except Exception:
            pass
    if send_bark(
        title,
        _excerpt(message_first_body, limit=500),
        extra={"session": session_name, "copy": f"asessions {target}"},
    ):
        ok = True
    if (cfg.get("url") or "").strip():
        if send_push(
            title,
            f"{message_first_body}\n\n{footer}",
            extra={"tags": "white_check_mark" if exit_code in (None, 0) else "warning", "session": session_name},
        ):
            ok = True
    return ok


def main() -> int:
    import time

    if len(sys.argv) >= 2 and sys.argv[1] in ("--ledger-status", "ledger"):
        rows = cross_check_ledger_sessions()
        print(f"Unclosed ledger topics: {len(rows)}")
        for r in rows:
            print(
                f"  tid={r['thread_id']:<6} session={r['session']:<24} "
                f"cid={r['canonical_id']:<32} engine={r.get('engine','-'):<7} "
                f"tier={r.get('tier','-'):<8} model={r.get('model','-'):<18} "
                f"status={r['status']} created={r['created']}"
            )
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] == "--purge-unclosed":
        purged = purge_unclosed_ledger_topics()
        print(f"Purged {len(purged)} unclosed ledger topics: {purged}")
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] in (
        "--remove-all-topics",
        "remove-all-topics",
        "--delete-all-topics",
        "delete-all-topics",
    ):
        removed = delete_all_forum_topics(include_kept=True)
        print(f"Removed {len(removed)} forum topics: {removed}")
        return 0
    if len(sys.argv) >= 2 and sys.argv[1] in ("--clear-general", "clear-general"):
        count = clear_forum_topic_messages("arouter-fleet")
        print(f"Cleared {count} messages in General.")
        return 0

    if len(sys.argv) < 2:
        print("Usage: python3 -m fleet.notify <session> [exit_code]", file=sys.stderr)
        return 2
    session = sys.argv[1]
    code = None
    if len(sys.argv) > 2:
        try:
            code = int(sys.argv[2])
        except ValueError:
            code = None
    time.sleep(0.4)
    notify_session_finished(session, exit_code=code)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
