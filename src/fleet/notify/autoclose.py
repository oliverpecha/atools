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
        session_name, user=user, ready=ready, display_label_fn=_notify_facade().display_session_label
    )

def format_let_go_topic_closed_card(session_name: str, user: str = "", ready: str = "") -> str:
    return _fleet_cards.format_let_go_topic_closed_card(
        session_name, user=user, ready=ready, display_label_fn=_notify_facade().display_session_label
    )

_AUTOCLOSE_LOCK = threading.Lock()

_AUTOCLOSE_TICKER_LOCK = threading.Lock()

_AUTOCLOSE_TICKER_THREAD: Optional[threading.Thread] = None

def _has_any_autoclose_record() -> bool:
    topics = (_notify_facade().load_topics_registry().get("topics") or {})
    for rec in topics.values():
        if not isinstance(rec, dict):
            continue
        state = str(rec.get("state") or "")
        kind = str(rec.get("close_kind") or "")
        if state not in _notify_facade()._AUTOCLOSE_PENDING_STATES and kind not in ("kill", "letgo"):
            continue
        try:
            close_at = float(rec.get("kill_close_at") or 0.0)
        except (TypeError, ValueError):
            close_at = 0.0
        if close_at > 0:
            return True
    return False

def _autoclose_ticker_loop() -> None:
    while _notify_facade()._has_any_autoclose_record():
        try:
            _notify_facade().finalize_killed_topics()
        except Exception:
            pass
        if not _notify_facade()._has_any_autoclose_record():
            break
        _notify_facade().time.sleep(0.35)

def _ensure_autoclose_ticker() -> None:
    global _AUTOCLOSE_TICKER_THREAD
    if _notify_facade()._is_pytest_running():
        return
    with _notify_facade()._AUTOCLOSE_TICKER_LOCK:
        if _AUTOCLOSE_TICKER_THREAD is not None and _AUTOCLOSE_TICKER_THREAD.is_alive():
            return
        t = threading.Thread(
            target=_notify_facade()._autoclose_ticker_loop,
            name="arouter-autoclose-ticker",
            daemon=True,
        )
        _AUTOCLOSE_TICKER_THREAD = t
        t.start()

def _effective_kill_autoclose_s() -> float:
    if _notify_facade().KILL_AUTOCLOSE_S != _FLEET_TIMEOUTS.kill_autoclose_s:
        return float(_notify_facade().KILL_AUTOCLOSE_S)
    return float(load_fleet_timeouts().kill_autoclose_s)

def begin_telegram_kill(session_name: str, sha: str = "-") -> bool:
    """Rename to Killed, post a 5s auto-close warning in-topic, and skip Finished."""
    ac_s = _notify_facade()._effective_kill_autoclose_s()
    if not session_name:
        return False
    _notify_facade().mark_session_killed(session_name)
    sha_s = str(sha or "-")
    if sha_s in ("", "-"):
        try:
            from sessions.reader import get_session_turn_telemetry

            tel = get_session_turn_telemetry(session_name) or {}
            sha_s = str(tel.get("sha") or "-")
        except Exception:
            sha_s = "-"
    _notify_facade().upsert_topic_record(
        session_name,
        state="killed",
        close_kind="kill",
        kill_close_at=_notify_facade().time.time() + ac_s + 30.0,
        closed_at=_notify_facade().time.time(),
        last_active_at=_notify_facade().time.time(),
    )
    _notify_facade().update_forum_topic_status(session_name, icon="‼️", suffix="Killed")
    _notify_facade().upsert_topic_record(
        session_name,
        state="killed",
        close_kind="kill",
        kill_close_at=_notify_facade().time.time() + ac_s,
    )
    shown = _notify_facade().display_session_label(session_name)
    mid = _notify_facade().send_telegram(
        session_name,
        sha_s,
        _notify_facade().format_kill_autoclose_card(ac_s, total_s=ac_s),
        extra={
            "mode": "status",
            "category": "lifecycle_controls",
            "footer": f"Killed ‼️ · {shown}",
            "keyboard": build_kill_autoclose_keyboard(session_name, sha_s),
        },
    )
    if isinstance(mid, int) and not isinstance(mid, bool) and mid > 0:
        _notify_facade().upsert_topic_record(
            session_name,
            kill_close_at=_notify_facade().time.time() + ac_s,
            autoclose_msg_id=mid,
            autoclose_total_s=ac_s,
            autoclose_last_sec=int(math.ceil(ac_s)),
        )
        _notify_facade()._ensure_autoclose_ticker()
    else:
        _notify_facade().upsert_topic_record(session_name, kill_close_at=_notify_facade().time.time() + ac_s)
        _notify_facade()._ensure_autoclose_ticker()
    return bool(mid)

def cancel_kill_autoclose(session_name: str) -> None:
    rec = _notify_facade().get_topic_record(session_name) or {}
    ac_mid = rec.get("autoclose_msg_id")
    _notify_facade().clear_session_killed(session_name)
    _notify_facade().upsert_topic_record(
        session_name,
        state="working",
        close_kind=None,
        kill_close_at=None,
        autoclose_msg_id=None,
        autoclose_last_sec=None,
        closed_at=None,
        last_active_at=_notify_facade().time.time(),
    )
    if isinstance(ac_mid, int) and ac_mid > 0:
        try:
            _notify_facade().delete_telegram_message(ac_mid)
        except Exception:
            pass

def cancel_let_go_autoclose(session_name: str) -> None:
    rec = _notify_facade().get_topic_record(session_name) or {}
    ac_mid = rec.get("autoclose_msg_id")
    prev = str(rec.get("resume_state") or "closed")
    if prev in _notify_facade()._AUTOCLOSE_PENDING_STATES:
        prev = "closed"
    _notify_facade().upsert_topic_record(
        session_name,
        state=prev,
        close_kind=None,
        kill_close_at=None,
        autoclose_msg_id=None,
        autoclose_last_sec=None,
        last_active_at=_notify_facade().time.time(),
    )
    if isinstance(ac_mid, int) and ac_mid > 0:
        try:
            _notify_facade().delete_telegram_message(ac_mid)
        except Exception:
            pass

def begin_telegram_let_go(session_name: str, sha: str = "-") -> bool:
    """5s abort window, then delete the Forum Topic and recap in General."""
    ac_s = _notify_facade()._effective_kill_autoclose_s()
    if not session_name:
        return False
    rec = _notify_facade().get_topic_record(session_name) or {}
    prev = str(rec.get("state") or "closed")
    if prev in _notify_facade()._AUTOCLOSE_PENDING_STATES:
        prev = str(rec.get("resume_state") or "closed")
        if prev in _notify_facade()._AUTOCLOSE_PENDING_STATES:
            prev = "closed"
    sha_s = str(sha or rec.get("sha") or "-")
    if sha_s in ("", "-"):
        try:
            from sessions.reader import get_session_turn_telemetry

            tel = get_session_turn_telemetry(session_name) or {}
            sha_s = str(tel.get("sha") or "-")
        except Exception:
            sha_s = "-"
    _notify_facade().upsert_topic_record(
        session_name,
        state="letting_go",
        close_kind="letgo",
        resume_state=prev,
        kill_close_at=_notify_facade().time.time() + ac_s + 30.0,
        last_active_at=_notify_facade().time.time(),
        sha=sha_s if sha_s not in ("", "-") else rec.get("sha") or "",
    )
    shown = _notify_facade().display_session_label(session_name)
    mid = _notify_facade().send_telegram(
        session_name,
        sha_s,
        _notify_facade().format_let_go_autoclose_card(ac_s, total_s=ac_s),
        extra={
            "mode": "status",
            "category": "lifecycle_controls",
            "footer": f"Letting go 💨 · {shown}",
            "keyboard": build_let_go_autoclose_keyboard(session_name),
        },
    )
    if isinstance(mid, int) and not isinstance(mid, bool) and mid > 0:
        _notify_facade().upsert_topic_record(
            session_name,
            kill_close_at=_notify_facade().time.time() + ac_s,
            autoclose_msg_id=mid,
            autoclose_total_s=ac_s,
            autoclose_last_sec=int(math.ceil(ac_s)),
        )
        _notify_facade()._ensure_autoclose_ticker()
    else:
        _notify_facade().upsert_topic_record(session_name, kill_close_at=_notify_facade().time.time() + ac_s)
        _notify_facade()._ensure_autoclose_ticker()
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
        _notify_facade().send_telegram(
            "arouter-fleet",
            sha_s,
            _notify_facade().format_killed_topic_closed_card(session_name, user=user, ready=ready),
            extra={
                "mode": "system",
                "category": "lifecycle_controls",
                "keyboard": build_purged_topic_keyboard(session_name, sha_s),
            },
        )
    )
    if ok:
        _notify_facade()._bump_general_guide_safe()
    return ok

def notify_topic_closed_from_let_go(
    session_name: str,
    sha: str = "-",
) -> bool:
    """General card after a let-go topic is deleted: last user + last ready + reopen."""
    user, ready = session_user_and_ready_excerpts(session_name)
    sha_s = str(sha or "-")
    ok = bool(
        _notify_facade().send_telegram(
            "arouter-fleet",
            sha_s,
            _notify_facade().format_let_go_topic_closed_card(session_name, user=user, ready=ready),
            extra={
                "mode": "system",
                "category": "lifecycle_controls",
                "keyboard": build_purged_topic_keyboard(session_name, sha_s),
            },
        )
    )
    if ok:
        _notify_facade()._bump_general_guide_safe()
    return ok

def has_pending_autoclose(now: Optional[float] = None) -> bool:
    """Return True if any topic is actively counting down to auto-close."""
    ts = _notify_facade().time.time() if now is None else float(now)
    topics = (_notify_facade().load_topics_registry().get("topics") or {})
    for rec in topics.values():
        if not isinstance(rec, dict):
            continue
        state = str(rec.get("state") or "")
        kind = str(rec.get("close_kind") or "")
        if state not in _notify_facade()._AUTOCLOSE_PENDING_STATES and kind not in ("kill", "letgo"):
            continue
        try:
            close_at = float(rec.get("kill_close_at") or 0.0)
        except (TypeError, ValueError):
            close_at = 0.0
        if close_at > ts:
            return True
    try:
        for row in _notify_facade()._load_ephemeral_messages() or []:
            if row.get("on_timeout_callback") and float(row.get("delete_at") or 0.0) > ts:
                return True
    except Exception:
        pass
    return False

def finalize_killed_topics(now: Optional[float] = None) -> List[str]:
    """Tick countdown bars and delete kill/let-go topics whose abort window elapsed."""
    with _notify_facade()._AUTOCLOSE_LOCK:
        return _notify_facade()._finalize_killed_topics_unlocked(now=now)

def _finalize_killed_topics_unlocked(now: Optional[float] = None) -> List[str]:
    ts = _notify_facade().time.time() if now is None else float(now)
    deleted: List[str] = []
    data = _notify_facade().load_topics_registry()
    topics = data.get("topics") or {}
    for name, rec in list(topics.items()):
        if not isinstance(rec, dict):
            continue
        session = str(rec.get("session") or name)
        state = str(rec.get("state") or "")
        kind = str(rec.get("close_kind") or "")
        if state not in _notify_facade()._AUTOCLOSE_PENDING_STATES and kind not in ("kill", "letgo"):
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
                    tot_f = float(rec.get("autoclose_total_s") or _notify_facade().KILL_AUTOCLOSE_S)
                except (TypeError, ValueError):
                    tot_f = float(_notify_facade().KILL_AUTOCLOSE_S)
                # Step by 2s (8->6->4->2) for windows >4s to stay under Telegram's edit burst limit
                step_s = 2 if tot_f > 4.0 else 1
                should_edit = (
                    last_sec is None
                    or (isinstance(last_sec, (int, float)) and (int(last_sec) - rem_sec) >= step_s)
                )
                if should_edit:
                    sha_s = str(rec.get("sha") or "-")
                    shown = _notify_facade().display_session_label(session)
                    tot_s = rec.get("autoclose_total_s")
                    if state == "letting_go" or kind == "letgo":
                        body = _notify_facade().format_turn_message_first(
                            _notify_facade().format_let_go_autoclose_card(float(rem_sec), total_s=tot_s),
                            f"Letting go 💨 · {shown}",
                        )
                        kb = build_let_go_autoclose_keyboard(session)
                    else:
                        body = _notify_facade().format_turn_message_first(
                            _notify_facade().format_kill_autoclose_card(float(rem_sec), total_s=tot_s),
                            f"Killed ‼️ · {shown}",
                        )
                        kb = build_kill_autoclose_keyboard(session, sha_s)
                    try:
                        if _notify_facade().edit_telegram_message(ac_mid, body, keyboard=kb):
                            _notify_facade().upsert_topic_record(
                                session,
                                autoclose_last_sec=rem_sec,
                                autoclose_next_edit_at=None,
                            )
                        else:
                            # Back off 2s on edit failure (e.g. Telegram 429) so we don't spam
                            _notify_facade().upsert_topic_record(session, autoclose_next_edit_at=ts + 2.0)
                    except Exception:
                        _notify_facade().upsert_topic_record(session, autoclose_next_edit_at=ts + 2.0)
            continue
        sha = str(rec.get("sha") or "-")
        ok = False
        try:
            ok = bool(_notify_facade().delete_forum_topic(session))
        except Exception:
            ok = False
        if ok:
            try:
                if state == "letting_go" or kind == "letgo":
                    _notify_facade().notify_topic_closed_from_let_go(session, sha=sha)
                else:
                    _notify_facade().notify_topic_closed_from_kill(session, sha=sha)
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
        display_label_fn=_notify_facade().display_session_label,
    )
    ok = _notify_facade().send_telegram(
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
        _notify_facade()._bump_general_guide_safe()
    return ok


def execute_confirmed_kill(session_name: str, sha: str = "-") -> bool:
    """Finalize a Pattern C confirmed kill: delete topic and post #General recap."""
    if not session_name:
        return False
    _notify_facade().mark_session_killed(session_name)
    rec = _notify_facade().get_topic_record(session_name) or {}
    _raw_sha = str(sha or "").strip()
    sha_s = _raw_sha if _raw_sha not in ("", "-") else str(rec.get("sha") or "-")
    _notify_facade().delete_forum_topic(session_name)
    posted = False
    try:
        posted = bool(notify_topic_closed_from_kill(session_name, sha_s))
    except Exception:
        posted = False
    if not posted:
        _bump_general_guide_safe()
    return True


def execute_confirmed_let_go(session_name: str, sha: str = "-") -> bool:
    """Finalize a Pattern C confirmed let-go: delete topic and post #General recap."""
    if not session_name:
        return False
    rec = _notify_facade().get_topic_record(session_name) or {}
    _raw_sha = str(sha or "").strip()
    sha_s = _raw_sha if _raw_sha not in ("", "-") else str(rec.get("sha") or "-")
    _notify_facade().delete_forum_topic(session_name)
    posted = False
    try:
        posted = bool(notify_topic_closed_from_let_go(session_name, sha_s))
    except Exception:
        posted = False
    if not posted:
        _bump_general_guide_safe()
    return True
