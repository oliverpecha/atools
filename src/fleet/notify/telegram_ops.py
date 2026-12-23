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


def _notify_fail(msg: str) -> None:
    line = f"{_notify_facade().time.strftime('%Y-%m-%dT%H:%M:%SZ', _notify_facade().time.gmtime())} {msg}\n"
    env = (_notify_facade().os.environ.get("ATOOLS_LOG_DIR") or "").strip()
    path = Path(env) / "arouter-fleet.log" if env else (Path.home() / ".atools" / "logs" / "arouter-fleet.log")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fp:
            fp.write(line)
    except Exception:
        pass

TOPIC_LEDGER_PATH = Path("/var/log/atools/telegram_topics_ledger.jsonl")

def _is_pytest_running() -> bool:
    env = _notify_facade().os.environ
    return bool(
        env.get("PYTEST_CURRENT_TEST")
        or env.get("ATOOLS_TEST_MODE") == "1"
        or env.get("ATOOLS_RUST_TEST") == "1"
        or "pytest" in sys.modules
    )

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
        is_pytest_fn=_notify_facade()._is_pytest_running,
        meta_dir_fn=_notify_facade()._session_meta_dir,
        topic_ledger_path=_notify_facade().TOPIC_LEDGER_PATH,
        router_config_path=_notify_facade().ROUTER_CONFIG_PATH,
    )

def cross_check_ledger_sessions(chat_id: Optional[str] = None) -> List[Dict[str, Any]]:
    return _tg_topic_ledger.cross_check_ledger_sessions(
        chat_id=chat_id,
        load_unclosed_fn=_notify_facade().load_unclosed_ledger_topics,
        load_registry_fn=_notify_facade().load_topics_registry,
        meta_dir_fn=_notify_facade()._session_meta_dir,
    )

def load_unclosed_ledger_topics(chat_id: Optional[str] = None) -> Dict[int, Dict[str, Any]]:
    return _tg_topic_ledger.load_unclosed_ledger_topics(
        chat_id=chat_id,
        topic_ledger_path=_notify_facade().TOPIC_LEDGER_PATH,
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
        cfg_loader=_notify_facade()._load_notify_cfg,
        creds_fn=_notify_facade()._telegram_creds,
        load_registry_fn=_notify_facade().load_topics_registry,
        meta_dir_fn=_notify_facade()._session_meta_dir,
        load_unclosed_fn=_notify_facade().load_unclosed_ledger_topics,
        post_fn=_notify_facade()._post,
        append_ledger_fn=_notify_facade()._append_topic_ledger,
        aliases_for_thread_fn=_notify_facade()._aliases_for_thread,
        topic_path_fn=_notify_facade()._topic_path,
        upsert_record_fn=_notify_facade().upsert_topic_record,
        sleep_fn=_notify_facade().time.sleep,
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
        cfg_loader=_notify_facade()._load_notify_cfg,
        creds_fn=_notify_facade()._telegram_creds,
        load_unclosed_fn=_notify_facade().load_unclosed_ledger_topics,
        post_fn=_notify_facade()._post,
        append_ledger_fn=_notify_facade()._append_topic_ledger,
        sleep_fn=_notify_facade().time.sleep,
    )

def _post(url: str, body: bytes, headers: Dict[str, str], timeout: float = 8.0) -> bytes:
    return _tg_api.post(url, body, headers, timeout=timeout, is_pytest_fn=_notify_facade()._is_pytest_running)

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
        cfg_loader=_notify_facade()._load_notify_cfg,
        creds_fn=_notify_facade()._telegram_creds,
        post_fn=_notify_facade()._post,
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
        cfg_loader=_notify_facade()._load_notify_cfg,
        creds_fn=_notify_facade()._telegram_creds,
        md_to_html_fn=markdown_to_telegram_html,
        post_fn=_notify_facade()._post,
    )

def delete_telegram_message(message_id: int, cfg: Optional[Dict[str, Any]] = None) -> bool:
    ok = _tg_api.delete_telegram_message(
        message_id,
        cfg=cfg,
        cfg_loader=_notify_facade()._load_notify_cfg,
        creds_fn=_notify_facade()._telegram_creds,
        post_fn=_notify_facade()._post,
    )
    if ok:
        try:
            _tg_ephem.unregister_ephemeral_message(
                message_id,
                meta_dir_fn=_notify_facade()._session_meta_dir,
            )
        except Exception:
            pass
    return ok

_MAX_TOPIC_MSG_IDS = 4000

_MAX_TG_ATTACH_BYTES = 49 * 1024 * 1024

_MAX_TG_ATTACH_COUNT = 8

_MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")

_BACKTICK_RE = re.compile(r"`([^`]+)`")

_ABS_PATH_RE = re.compile(r"(/(?:[^\s`'\"<>]+)+)")

def _topic_msgs_path(session_name: str) -> Path:
    return _tg_topic_store.topic_msgs_path(session_name, meta_dir_fn=_notify_facade()._session_meta_dir)

def load_topic_message_records(session_name: str) -> List[Dict[str, int]]:
    return _tg_topic_store.load_topic_message_records(session_name, meta_dir_fn=_notify_facade()._session_meta_dir)

def load_topic_message_ids(session_name: str) -> List[int]:
    return _tg_topic_store.load_topic_message_ids(session_name, meta_dir_fn=_notify_facade()._session_meta_dir)

def save_topic_message_records(session_name: str, rows: List[Dict[str, int]]) -> None:
    _tg_topic_store.save_topic_message_records(session_name, rows, meta_dir_fn=_notify_facade()._session_meta_dir)

def save_topic_message_ids(session_name: str, ids: List[int]) -> None:
    _tg_topic_store.save_topic_message_ids(session_name, ids, meta_dir_fn=_notify_facade()._session_meta_dir)

def remember_topic_message(
    session_name: str,
    message_id: int,
    thread_id: Optional[int] = None,
    meta: Optional[Dict[str, Any]] = None,
) -> None:
    _tg_topic_store.remember_topic_message(
        session_name,
        message_id,
        thread_id=thread_id,
        meta_dir_fn=_notify_facade()._session_meta_dir,
        meta=meta,
    )


def consolidate_expiring_general_messages(
    now: Optional[float] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    from fleet.transports.telegram import general_consolidator as _gc
    from fleet.supervisor import _fleet_log

    def _send_digest(group: str, text: str, kept_items: List[str]) -> Optional[int]:
        res = _notify_facade().send_telegram(
            "arouter-fleet",
            "-",
            text,
            extra={
                "mode": "system",
                "category": "lifecycle_controls",
                "general_group": group,
                "general_is_digest": True,
                "general_digest_items": kept_items,
                "disable_notification": True,
            },
        )
        return res if isinstance(res, int) and not isinstance(res, bool) and res > 0 else None

    def _send_archived(group: str, text: str, archived_items: List[str]) -> Optional[int]:
        res = _notify_facade().send_telegram(
            "arouter-fleet",
            "-",
            text,
            extra={
                "mode": "system",
                "category": "lifecycle_controls",
                "general_group": "archived_digest",
                "general_is_digest": True,
                "general_is_archived": True,
                "general_digest_items": archived_items,
                "disable_notification": True,
            },
        )
        return res if isinstance(res, int) and not isinstance(res, bool) and res > 0 else None

    def _load_guide_mid() -> int:
        try:
            from fleet.core.commands import _load_guide_msg_id
            return int(_load_guide_msg_id() or 0)
        except Exception:
            return 0

    def _bump_guide() -> int:
        try:
            from fleet.core.commands import bump_general_guide
            return int(bump_general_guide() or 0)
        except Exception:
            return 0

    return _gc.consolidate_expiring_general_messages(
        now=now,
        consolidate_age_s=_gc.general_consolidate_age_s(),
        cfg=cfg,
        meta_dir_fn=_notify_facade()._session_meta_dir,
        dedicated_topic_id_fn=_notify_facade().dedicated_topic_id,
        send_digest_fn=_send_digest,
        send_archived_fn=_send_archived,
        delete_messages_fn=lambda ids, cfg=None: _tg_api.delete_telegram_messages_ids(
            ids,
            cfg=cfg,
            cfg_loader=_notify_facade()._load_notify_cfg,
            creds_fn=_notify_facade()._telegram_creds,
            post_fn=_notify_facade()._post,
            delete_single_fn=_notify_facade().delete_telegram_message,
        ),
        load_ephemeral_fn=_notify_facade()._load_ephemeral_messages,
        save_ephemeral_fn=_notify_facade()._save_ephemeral_messages,
        load_guide_msg_id_fn=_load_guide_mid,
        bump_guide_fn=_bump_guide,
        log_fn=_fleet_log,
    )

def delete_telegram_messages(
    message_ids: List[int],
    cfg: Optional[Dict[str, Any]] = None,
) -> int:
    return _tg_api.delete_telegram_messages(
        message_ids,
        cfg=cfg,
        cfg_loader=_notify_facade()._load_notify_cfg,
        creds_fn=_notify_facade()._telegram_creds,
        post_fn=_notify_facade()._post,
        delete_single_fn=_notify_facade().delete_telegram_message,
    )

def _topic_owned_message_ids() -> Set[int]:
    return _tg_topic_store.topic_owned_message_ids(
        meta_dir_fn=_notify_facade()._session_meta_dir, dedicated_topic_id_fn=_notify_facade().dedicated_topic_id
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
        meta_dir_fn=_notify_facade()._session_meta_dir,
        cfg_loader=_notify_facade()._load_notify_cfg,
        dedicated_topic_id_fn=_notify_facade().dedicated_topic_id,
        delete_messages_fn=lambda ids, cfg=None: _tg_api.delete_telegram_messages_ids(
            ids,
            cfg=cfg,
            cfg_loader=_notify_facade()._load_notify_cfg,
            creds_fn=_notify_facade()._telegram_creds,
            post_fn=_notify_facade()._post,
            delete_single_fn=_notify_facade().delete_telegram_message,
        ),
        load_ephemeral_fn=_notify_facade()._load_ephemeral_messages,
        save_ephemeral_fn=_notify_facade()._save_ephemeral_messages,
    )

_safe_attach_file = _tg_attach.safe_attach_file

extract_attachment_paths = _tg_attach.extract_attachment_paths

_encode_multipart = _tg_attach.encode_multipart

_get_bytes = _tg_attach.get_bytes

telegram_inbound_dir = _tg_attach.telegram_inbound_dir

def _tg_attach_path(session_name: str) -> Path:
    return _tg_attach.tg_attach_path(session_name, meta_dir_fn=_notify_facade()._session_meta_dir)

def _session_cwd(session_name: str) -> str:
    return _tg_attach.session_cwd(session_name, meta_dir_fn=_notify_facade()._session_meta_dir)

def _consume_attach_sidecar(session_name: str) -> List[Path]:
    return _tg_attach.consume_attach_sidecar(session_name, meta_dir_fn=_notify_facade()._session_meta_dir)

def collect_turn_attachments(session_name: str, text: str) -> List[Path]:
    return _tg_attach.collect_turn_attachments(session_name, text, meta_dir_fn=_notify_facade()._session_meta_dir)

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
        cfg_loader=_notify_facade()._load_notify_cfg,
        creds_fn=_notify_facade()._telegram_creds,
        transmit_allowed_fn=_notify_facade().telegram_transmit_allowed,
        get_or_create_topic_fn=_notify_facade().get_or_create_forum_topic,
        post_fn=_notify_facade()._post,
        notify_fail_fn=_notify_facade()._notify_fail,
        message_id_fn=_notify_facade()._telegram_message_id,
        remember_topic_message_fn=_notify_facade().remember_topic_message,
        meta_dir_fn=_notify_facade()._session_meta_dir,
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
        send_document_fn=_notify_facade().send_telegram_document,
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
        cfg_loader=_notify_facade()._load_notify_cfg,
        creds_fn=_notify_facade()._telegram_creds,
        post_fn=_notify_facade()._post,
        get_bytes_fn=_notify_facade()._get_bytes,
        inbound_dir_fn=_notify_facade().telegram_inbound_dir,
    )

def ingest_telegram_media(message: Dict[str, Any], session_name: str) -> str:
    return _tg_attach.ingest_telegram_media(
        message,
        session_name,
        save_file_fn=_notify_facade().save_inbound_telegram_file,
    )

def _ephemeral_messages_path() -> Path:
    return _tg_ephem.ephemeral_messages_path(meta_dir_fn=_notify_facade()._session_meta_dir)

def _load_ephemeral_messages() -> List[Dict[str, Any]]:
    return _tg_ephem.load_ephemeral_messages(meta_dir_fn=_notify_facade()._session_meta_dir)

def _save_ephemeral_messages(rows: List[Dict[str, Any]]) -> None:
    _tg_ephem.save_ephemeral_messages(rows, meta_dir_fn=_notify_facade()._session_meta_dir)

def schedule_telegram_message_delete(
    message_id: int,
    delay_s: float,
    *,
    kind: str = "panel",
    now: Optional[float] = None,
) -> None:
    _tg_ephem.schedule_telegram_message_delete(
        message_id, delay_s, kind=kind, now=now, meta_dir_fn=_notify_facade()._session_meta_dir
    )

def schedule_telegram_reaction(
    message_id: int,
    emoji: str = "⚡",
    delay_s: Optional[float] = None,
    *,
    now: Optional[float] = None,
) -> None:
    _tg_ephem.schedule_telegram_reaction(
        message_id, emoji=emoji, delay_s=delay_s, now=now, meta_dir_fn=_notify_facade()._session_meta_dir
    )

def note_sessions_panel(message_id: int, ttl_s: Optional[float] = None, now: Optional[float] = None) -> None:
    _tg_ephem.note_sessions_panel(message_id, ttl_s=ttl_s, now=now, meta_dir_fn=_notify_facade()._session_meta_dir)

def retire_sessions_panels(delay_s: Optional[float] = None, now: Optional[float] = None) -> None:
    _tg_ephem.retire_sessions_panels(delay_s=delay_s, now=now, meta_dir_fn=_notify_facade()._session_meta_dir)

def is_sessions_panel_message(message_id: int) -> bool:
    return _tg_ephem.is_sessions_panel_message(message_id, meta_dir_fn=_notify_facade()._session_meta_dir)

def register_ephemeral_bar(
    message_id: int,
    *,
    base_text: str,
    total_s: float,
    keyboard: Optional[List[List[Dict[str, str]]]] = None,
    kind: str = "countdown",
    now: Optional[float] = None,
    live_session: str = "",
    preserve_deadline: bool = False,
    on_timeout_callback: str = "",
) -> None:
    _tg_ephem.register_ephemeral_bar(
        message_id,
        base_text=base_text,
        total_s=total_s,
        keyboard=keyboard,
        kind=kind,
        now=now,
        live_session=live_session,
        preserve_deadline=preserve_deadline,
        on_timeout_callback=on_timeout_callback,
        meta_dir_fn=_notify_facade()._session_meta_dir,
    )

def _dispatch_ephemeral_timeout(cb_data: str, _mid: int) -> None:
    from fleet.core.commands import handle_callback

    handle_callback(cb_data, message_id=None)


def finalize_ephemeral_messages(now: Optional[float] = None) -> List[int]:
    return _tg_ephem.finalize_ephemeral_messages(
        now=now,
        meta_dir_fn=_notify_facade()._session_meta_dir,
        react_fn=_notify_facade().react_to_message,
        delete_fn=_notify_facade().delete_telegram_message,
        edit_fn=_notify_facade().edit_telegram_message,
        on_timeout_fn=_dispatch_ephemeral_timeout,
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
        transmit_allowed_fn=_notify_facade().telegram_transmit_allowed,
        topic_path_fn=_notify_facade()._topic_path,
        ensure_registry_fn=_notify_facade()._ensure_topic_registry,
        get_record_fn=_notify_facade().get_topic_record,
        sync_topic_file_fn=_notify_facade()._sync_tg_topic_file,
        cfg_loader=_notify_facade()._load_notify_cfg,
        creds_fn=_notify_facade()._telegram_creds,
        meta_dir_fn=_notify_facade()._session_meta_dir,
        topic_title_fn=_notify_facade().forum_topic_title,
        custom_emoji_id_fn=_notify_facade()._forum_icon_custom_emoji_id,
        post_fn=_notify_facade()._post,
        append_ledger_fn=_notify_facade()._append_topic_ledger,
        upsert_record_fn=_notify_facade().upsert_topic_record,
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
            base = _notify_facade()._session_meta_dir()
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
    return _notify_facade()._session_meta_dir() / f"{safe}.awaiting_prompt"

def is_awaiting_initial_prompt(session_name: str) -> bool:
    return bool(session_name) and _notify_facade()._awaiting_prompt_marker_path(session_name).is_file()

def _record_awaiting_prompt_card(session_name: str, message_id: Any) -> None:
    if not session_name:
        return
    mid = int(message_id) if isinstance(message_id, int) and not isinstance(message_id, bool) and message_id > 0 else 0
    p = _notify_facade()._awaiting_prompt_marker_path(session_name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"{mid}\n", encoding="utf-8")

def clear_awaiting_prompt_card(session_name: str) -> bool:
    if not session_name:
        return False
    p = _notify_facade()._awaiting_prompt_marker_path(session_name)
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
    if _notify_facade().os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    if not session_name or session_name in ("arouter-fleet", "notify-test", "fleet"):
        return False
    if not _notify_facade().telegram_transmit_allowed(session_name):
        return False
    rf = str(resumed_from or "").strip()
    _prev_before_bind = _notify_facade().get_topic_record(session_name) or {}
    _was_reopened_before_bind = bool(
        str(_prev_before_bind.get("state") or "") == "reopened"
        or _prev_before_bind.get("manual_attach")
        or _prev_before_bind.get("reopened_at")
    )
    if rf:
        try:
            _notify_facade().bind_resumed_topic(session_name, rf)
        except Exception:
            pass
    origin_s = str(origin or "").strip().lower() or _notify_facade().get_session_origin(session_name)
    if origin_s:
        _notify_facade().set_session_origin(session_name, origin_s)
    clean = str(prompt or "").strip()
    tg_origin = origin_s == "telegram"
    if rf:
        if _was_reopened_before_bind or clean:
            icon, suffix = ("⏳", "vibing")
        else:
            icon, suffix = ("🔄", "Reopened")
        source = "phone" if tg_origin else "vps"
    elif clean:
        icon, suffix = _notify_facade().launch_forum_icon_and_suffix(origin_s)
        source = "phone" if tg_origin else "vps"
    else:
        icon, suffix = ("⚡️", "Started")
        source = "vps"
    tid = _notify_facade().get_or_create_forum_topic(session_name, icon=icon, suffix=suffix)
    if not tid:
        _notify_facade()._notify_fail(f"announce_session_started no forum thread session={session_name}")
        return False
    # Write topic ID file immediately so mirror_user_turn_if_needed finds it without delay
    _notify_facade()._sync_tg_topic_file(session_name, tid)
    _notify_facade()._ensure_topic_registry(session_name, tid, state="working")
    _params_meta = _notify_facade()._load_params_meta_for_card(session_name)
    _params_sha = str(_params_meta.get("id") or "-")[:8] if _params_meta else "-"
    _params_card = _fleet_cards.format_params_card(session_name, _params_meta, sha=_params_sha)
    if rf:
        if not _was_reopened_before_bind:
            _notify_facade().send_telegram(
                session_name,
                _params_sha,
                _params_card,
                extra={"mode": "spawn"},
            )
        return True
    if not clean:
        _notify_facade().send_telegram(session_name, _params_sha, _params_card, extra={"mode": "spawn"})
        pmid = _notify_facade().send_telegram(
            session_name, _params_sha,
            "💬 **Ready for your prompt**\nSend a message in this topic to get started.",
            extra={"mode": "system", "message_thread_id": tid},
        )
        _notify_facade()._record_awaiting_prompt_card(session_name, pmid)
        return True
    if not _notify_facade().claim_user_prompt(session_name, clean):
        return True
    # Post Params card first (with [🛑 kill] [options]), then the launch prompt card
    _notify_facade().send_telegram(
        session_name,
        _params_sha,
        _params_card,
        extra={"mode": "spawn"},
    )
    card = _notify_facade().format_launch_card(session_name, clean, source=source)
    ok = _notify_facade().send_telegram(session_name, "-", card, extra={"mode": "user_turn"})
    if not ok:
        _notify_facade().release_user_prompt(session_name, clean)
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
        dedicated_topic_id_fn=_notify_facade().dedicated_topic_id,
        topic_path_fn=_notify_facade()._topic_path,
        cfg_loader=_notify_facade()._load_notify_cfg,
        creds_fn=_notify_facade()._telegram_creds,
        topic_title_fn=_notify_facade().forum_topic_title,
        custom_emoji_id_fn=_notify_facade()._forum_icon_custom_emoji_id,
        get_record_fn=_notify_facade().get_topic_record,
        upsert_record_fn=_notify_facade().upsert_topic_record,
        post_fn=_notify_facade()._post,
    )

def send_chat_action(session_name: str, action: str = "typing", cfg: Optional[Dict[str, Any]] = None) -> bool:
    return _tg_api.send_chat_action(
        session_name,
        action=action,
        cfg=cfg,
        dedicated_topic_id_fn=_notify_facade().dedicated_topic_id,
        cfg_loader=_notify_facade()._load_notify_cfg,
        creds_fn=_notify_facade()._telegram_creds,
        post_fn=_notify_facade()._post,
    )

# Telegram only accepts this closed reaction set. ⚡ must be U+26A1 (no VS16).
_REACTION_EMOJI = ("⚡", "🔥", "👍", "👀", "❤", "🎉")

def react_to_message(message_id: int, emoji: str = "⚡", cfg: Optional[Dict[str, Any]] = None) -> bool:
    return _tg_api.react_to_message(
        message_id,
        emoji=emoji,
        cfg=cfg,
        cfg_loader=_notify_facade()._load_notify_cfg,
        creds_fn=_notify_facade()._telegram_creds,
        post_fn=_notify_facade()._post,
        fallback_emojis=_notify_facade()._REACTION_EMOJI,
    )

def pin_telegram_message(message_id: int, cfg: Optional[Dict[str, Any]] = None) -> bool:
    return _tg_api.pin_telegram_message(
        message_id,
        cfg=cfg,
        cfg_loader=_notify_facade()._load_notify_cfg,
        creds_fn=_notify_facade()._telegram_creds,
        post_fn=_notify_facade()._post,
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
    _notify_facade().pin_telegram_message(mid)
    _notify_facade().schedule_telegram_reaction(mid, emoji=emoji)
    return True

close_forum_topic = _tg_topics.close_forum_topic

def reopen_forum_topic(
    session_name: str,
    icon: str = "🔄",
    suffix: str = "Reopened",
    cfg: Optional[Dict[str, Any]] = None,
    state: str = "working",
) -> bool:
    return _tg_topics.reopen_forum_topic(
        session_name,
        icon=icon,
        suffix=suffix,
        cfg=cfg,
        state=state,
        transmit_allowed_fn=_notify_facade().telegram_transmit_allowed,
        dedicated_topic_id_fn=_notify_facade().dedicated_topic_id,
        get_record_fn=_notify_facade().get_topic_record,
        cfg_loader=_notify_facade()._load_notify_cfg,
        creds_fn=_notify_facade()._telegram_creds,
        post_fn=_notify_facade()._post,
        sync_topic_file_fn=_notify_facade()._sync_tg_topic_file,
        upsert_record_fn=_notify_facade().upsert_topic_record,
        update_status_fn=_notify_facade().update_forum_topic_status,
    )

def delete_forum_topic(session_name: str, cfg: Optional[Dict[str, Any]] = None) -> bool:
    return _tg_topics.delete_forum_topic(
        session_name,
        cfg=cfg,
        dedicated_topic_id_fn=_notify_facade().dedicated_topic_id,
        get_record_fn=_notify_facade().get_topic_record,
        load_unclosed_fn=_notify_facade().load_unclosed_ledger_topics,
        cfg_loader=_notify_facade()._load_notify_cfg,
        creds_fn=_notify_facade()._telegram_creds,
        post_fn=_notify_facade()._post,
        append_ledger_fn=_notify_facade()._append_topic_ledger,
        aliases_for_thread_fn=_notify_facade()._aliases_for_thread,
        topic_path_fn=_notify_facade()._topic_path,
        upsert_record_fn=_notify_facade().upsert_topic_record,
    )

def purge_deep_level_topics(cfg: Optional[Dict[str, Any]] = None) -> List[str]:
    return _tg_topics.purge_deep_level_topics(
        cfg=cfg,
        cfg_loader=_notify_facade()._load_notify_cfg,
        load_registry_fn=_notify_facade().load_topics_registry,
        meta_dir_fn=_notify_facade()._session_meta_dir,
        transmit_allowed_fn=_notify_facade().telegram_transmit_allowed,
        get_record_fn=_notify_facade().get_topic_record,
        topic_path_fn=_notify_facade()._topic_path,
        delete_topic_fn=_notify_facade().delete_forum_topic,
        upsert_record_fn=_notify_facade().upsert_topic_record,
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
    return _tg_topics.topic_tab_icon_suffix(rec=rec, keep=keep, exit_code_int_fn=_notify_facade()._exit_code_int)

def set_topic_keep(
    session_name: str,
    keep: Optional[bool] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    return _tg_topics.set_topic_keep(
        session_name,
        keep=keep,
        cfg=cfg,
        get_record_fn=_notify_facade().get_topic_record,
        dedicated_topic_id_fn=_notify_facade().dedicated_topic_id,
        cancel_let_go_fn=_notify_facade().cancel_let_go_autoclose,
        exit_code_int_fn=_notify_facade()._exit_code_int,
        upsert_record_fn=_notify_facade().upsert_topic_record,
        aliases_for_thread_fn=_notify_facade()._aliases_for_thread,
        tab_icon_suffix_fn=_notify_facade().topic_tab_icon_suffix,
        update_status_fn=_notify_facade().update_forum_topic_status,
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
        transmit_allowed_fn=_notify_facade().telegram_transmit_allowed,
        load_registry_fn=_notify_facade().load_topics_registry,
        topic_path_fn=_notify_facade()._topic_path,
        dedicated_topic_id_fn=_notify_facade().dedicated_topic_id,
        sync_topic_file_fn=_notify_facade()._sync_tg_topic_file,
        upsert_record_fn=_notify_facade().upsert_topic_record,
        reopen_topic_fn=_notify_facade().reopen_forum_topic,
    )

def resolve_session_by_topic(thread_id: int) -> Optional[str]:
    return _tg_topics.resolve_session_by_topic(
        thread_id,
        load_registry_fn=_notify_facade().load_topics_registry,
        meta_dir_fn=_notify_facade()._session_meta_dir,
        get_record_fn=_notify_facade().get_topic_record,
    )
