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


def _stamp_path(session_name: str) -> Path:
    return _fleet_state.stamp_path(session_name, meta_dir_fn=_notify_facade()._session_meta_dir)

_session_meta_dir = _fleet_state.session_meta_dir

def _turn_stamp_path(session_name: str) -> Path:
    return _fleet_state.turn_stamp_path(session_name, meta_dir_fn=_notify_facade()._session_meta_dir)

def _origin_path(session_name: str) -> Path:
    return _fleet_state.origin_path(session_name, meta_dir_fn=_notify_facade()._session_meta_dir)

def _killed_path(session_name: str) -> Path:
    return _fleet_state.killed_path(session_name, meta_dir_fn=_notify_facade()._session_meta_dir)

KILL_AUTOCLOSE_S = _FLEET_TIMEOUTS.kill_autoclose_s

SESSION_PANEL_TTL_S = _FLEET_TIMEOUTS.session_panel_ttl_s

SESSION_PANEL_SAFETY_S = _FLEET_TIMEOUTS.session_panel_safety_s

REACTION_DELAY_S = _FLEET_TIMEOUTS.reaction_delay_s

_AUTOCLOSE_PENDING_STATES = ("killed", "letting_go")

def set_session_origin(session_name: str, origin: str) -> None:
    _fleet_state.set_session_origin(session_name, origin, meta_dir_fn=_notify_facade()._session_meta_dir)

def get_session_origin(session_name: str) -> str:
    return _fleet_state.get_session_origin(session_name, meta_dir_fn=_notify_facade()._session_meta_dir)

def is_session_killed(session_name: str) -> bool:
    return _fleet_state.is_session_killed(
        session_name, meta_dir_fn=_notify_facade()._session_meta_dir, get_topic_record_fn=_notify_facade().get_topic_record
    )

def mark_session_killed(session_name: str) -> None:
    _fleet_state.mark_session_killed(session_name, meta_dir_fn=_notify_facade()._session_meta_dir)

def clear_session_killed(session_name: str) -> None:
    _fleet_state.clear_session_killed(session_name, meta_dir_fn=_notify_facade()._session_meta_dir)

def _user_stamp_path(session_name: str) -> Path:
    return _fleet_state.user_stamp_path(session_name, meta_dir_fn=_notify_facade()._session_meta_dir)

def _topic_path(session_name: str) -> Path:
    return _tg_topic_store.topic_path(session_name, meta_dir_fn=_notify_facade()._session_meta_dir)

def _topics_registry_path() -> Path:
    return _tg_topic_store.topics_registry_path(meta_dir_fn=_notify_facade()._session_meta_dir)

def _topic_ttl_seconds(cfg: Optional[Dict[str, Any]] = None) -> float:
    return _tg_topic_store.topic_ttl_seconds(cfg=cfg, cfg_loader=_notify_facade()._load_notify_cfg)

_file_mtime = _fleet_state.file_mtime

def session_last_activity_ts(session_name: str, *, include_transcript: bool = True) -> float:
    return _fleet_state.session_last_activity_ts(
        session_name,
        meta_dir_fn=_notify_facade()._session_meta_dir,
        topic_path_fn=_notify_facade()._topic_path,
        include_transcript=include_transcript,
    )

def clamp_stale_topic_timestamps(session_name: str, rec: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return _tg_topic_store.clamp_stale_topic_timestamps(
        session_name, rec=rec, meta_dir_fn=_notify_facade()._session_meta_dir, last_activity_fn=_notify_facade().session_last_activity_ts
    )

def load_topics_registry() -> Dict[str, Any]:
    return _tg_topic_store.load_topics_registry(meta_dir_fn=_notify_facade()._session_meta_dir)

def save_topics_registry(data: Dict[str, Any]) -> None:
    _tg_topic_store.save_topics_registry(data, meta_dir_fn=_notify_facade()._session_meta_dir)

def get_topic_record(session_name: str) -> Optional[Dict[str, Any]]:
    return _tg_topic_store.get_topic_record(session_name, meta_dir_fn=_notify_facade()._session_meta_dir)

def upsert_topic_record(session_name: str, **fields: Any) -> Dict[str, Any]:
    return _tg_topic_store.upsert_topic_record(session_name, meta_dir_fn=_notify_facade()._session_meta_dir, **fields)

def _parse_bool_env(name: str) -> Optional[bool]:
    raw = _notify_facade().os.environ.get(name)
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
    env_val = _notify_facade()._parse_bool_env("ATOOLS_FLEET_FORWARD_THINKING")
    if env_val is not None:
        return env_val
    stored = _tg_topic_store.get_fleet_setting(
        "forward_thinking", None, meta_dir_fn=_notify_facade()._session_meta_dir
    )
    if isinstance(stored, bool):
        return stored
    effective_cfg = _notify_facade()._load_notify_cfg() if cfg is None else cfg
    tg = effective_cfg.get("telegram") if isinstance(effective_cfg, dict) else None
    if isinstance(tg, dict) and isinstance(tg.get("forward_thinking"), bool):
        return bool(tg["forward_thinking"])
    return True

def set_global_forward_thinking(enabled: bool) -> bool:
    return bool(
        _tg_topic_store.set_fleet_setting(
            "forward_thinking", bool(enabled), meta_dir_fn=_notify_facade()._session_meta_dir
        )
    )

def topic_forward_thinking_override(session_name: str) -> Optional[bool]:
    return _tg_topic_store.get_topic_forward_thinking(
        session_name, meta_dir_fn=_notify_facade()._session_meta_dir
    )

def set_topic_forward_thinking(session_name: str, value: Optional[bool]) -> Optional[bool]:
    return _tg_topic_store.set_topic_forward_thinking(
        session_name, value, meta_dir_fn=_notify_facade()._session_meta_dir
    )

def forward_thinking_enabled(
    session_name: str = "",
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    """Effective setting for a topic: per-topic override -> global default (ON)."""
    if session_name:
        override = _notify_facade().topic_forward_thinking_override(session_name)
        if isinstance(override, bool):
            return override
    return _notify_facade().global_forward_thinking_enabled(cfg=cfg)

def _sync_tg_topic_file(session_name: str, thread_id: int) -> None:
    _tg_topic_store.sync_tg_topic_file(session_name, thread_id, meta_dir_fn=_notify_facade()._session_meta_dir)

def _ensure_topic_registry(session_name: str, thread_id: int, **extra: Any) -> None:
    _tg_topic_store.ensure_topic_registry(session_name, thread_id, meta_dir_fn=_notify_facade()._session_meta_dir, **extra)

def _aliases_for_thread(thread_id: int) -> List[str]:
    names: List[str] = []
    try:
        tid = int(thread_id)
    except (TypeError, ValueError):
        return names
    if tid <= 0:
        return names
    meta = _notify_facade()._session_meta_dir()
    if meta.is_dir():
        for p in meta.glob("*.tg_topic"):
            try:
                if int(p.read_text(encoding="utf-8").strip()) == tid:
                    names.append(p.name[: -len(".tg_topic")])
            except Exception:
                continue
    for name, rec in (_notify_facade().load_topics_registry().get("topics") or {}).items():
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
    return _fleet_state.outbox_path(session_name, meta_dir_fn=_notify_facade()._session_meta_dir)

_OUTBOX_CACHE = _fleet_state._OUTBOX_CACHE

bubble_fingerprint = _fleet_state.bubble_fingerprint

def outbox_has(session: str, event_id: str) -> bool:
    return _fleet_state.outbox_has(session, event_id, meta_dir_fn=_notify_facade()._session_meta_dir)

def outbox_record(session: str, event_id: str) -> None:
    _fleet_state.outbox_record(session, event_id, meta_dir_fn=_notify_facade()._session_meta_dir)

ready_outbox_id = _fleet_state.ready_outbox_id

def dedicated_topic_id(session_name: str) -> Optional[int]:
    return _tg_topic_store.dedicated_topic_id(session_name, meta_dir_fn=_notify_facade()._session_meta_dir)

def _is_dedicated_topic(session_name: str, thread_id: Any) -> bool:
    return _tg_topic_store.is_dedicated_topic(
        session_name, thread_id, dedicated_topic_id_fn=_notify_facade().dedicated_topic_id
    )

_prompts_match = _fleet_state.prompts_match

def remember_user_prompt(session_name: str, user_text: str) -> bool:
    return _fleet_state.remember_user_prompt(session_name, user_text, meta_dir_fn=_notify_facade()._session_meta_dir)

def launch_prompt_already_mirrored(session_name: str) -> bool:
    return _fleet_state.launch_prompt_already_mirrored(session_name, meta_dir_fn=_notify_facade()._session_meta_dir)

def _user_turn_claim_path(session_name: str, user_text: str) -> Path:
    return _fleet_state.user_turn_claim_path(session_name, user_text, meta_dir_fn=_notify_facade()._session_meta_dir)

def claim_user_prompt(session_name: str, user_text: str) -> bool:
    return _fleet_state.claim_user_prompt(session_name, user_text, meta_dir_fn=_notify_facade()._session_meta_dir)

def release_user_prompt(session_name: str, user_text: str) -> None:
    _fleet_state.release_user_prompt(session_name, user_text, meta_dir_fn=_notify_facade()._session_meta_dir)

def _user_prompt_recorded(session_name: str, user_text: str) -> bool:
    return _fleet_state.user_prompt_recorded(session_name, user_text, meta_dir_fn=_notify_facade()._session_meta_dir)

_turn_fingerprint = _fleet_state.turn_fingerprint

def turn_already_notified(session_name: str, telemetry: Dict[str, Any]) -> bool:
    return _fleet_state.turn_already_notified(session_name, telemetry, meta_dir_fn=_notify_facade()._session_meta_dir)
