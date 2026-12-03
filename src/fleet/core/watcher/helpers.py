from __future__ import annotations
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from fleet.engines.pane import (
    _APPROVAL_ACTION_RE,
    _approval_overlay_live,
    _approval_snippet,
    _is_retryable_rate_limit_error,
    _pane_approval_rejected,
    _pane_chrome_excerpt,
    _pane_nonempty_tail,
    _pane_since_prompt,
    _question_overlay_live,
    _question_snippet,
    build_approval_keyboard,
    build_question_keyboard,
    composer_draft_from_pane,
    extract_pane_answer,
    extract_pane_error,
    pane_looks_idle_at_followup,
    parse_cursor_question,
)
from fleet.core.reconciler import reconcile_forum_topics
from fleet.supervisor import FLEET_SESSION_NAME, _fleet_log
from fleet.transports import (
    broadcast_message,
    broadcast_mirror_user_turn,
    broadcast_status,
    broadcast_turn_ready,
    broadcast_typing,
)
from fleet.engines.tmux_io import (
    _clear_stale_composer_draft,
    _dismiss_followups_panel,
    _unstall_approval_prompt,
    capture_pane,
    inject_live_reply,
)
from router.process import get_running_sessions, load_session_metadata

def _watcher_facade():
    mod = sys.modules.get("fleet.core.watcher")
    if mod is None:
        import fleet.core.watcher as mod
    return mod


def _tg_hook(name: str, default):
    mod = _watcher_facade().sys.modules.get("fleet")
    if mod is not None:
        return getattr(mod, name, default)
    return default

_WATCH_STATE: Dict[str, Dict[str, Any]] = {}

_RATE_LIMIT_BACKOFF_SCHEDULE = (15.0, 45.0, 120.0)

def _auto_approve_overlays_enabled() -> bool:
    return _watcher_facade().os.environ.get("ATOOLS_AUTO_APPROVE_OVERLAYS", "").strip().lower() in ("1", "true", "yes", "on")

def _session_engine(session_name: str) -> str:
    try:
        from router.process import load_session_metadata
        meta = load_session_metadata(session_name) or {}
        eng = str(meta.get("engine") or "").strip().lower()
        if eng:
            return eng
    except Exception:
        pass
    try:
        from fleet.state import session_meta_dir as _session_meta_dir
        p = _session_meta_dir() / f"{session_name}.json"
        if p.is_file():
            data = _watcher_facade().json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return str(data.get("engine") or "").strip().lower()
    except Exception:
        pass
    return ""

def _is_goose_session(session_name: str, pane_text: str = "") -> bool:
    eng = _watcher_facade()._session_engine(session_name)
    if eng:
        return eng == "goose"
    if "G O O S E" in (pane_text or "") or "( O)> " in (pane_text or ""):
        return True
    return False

def _is_prompt_echo(body: str, prompt: str) -> bool:
    b = (body or "").strip()
    p = (prompt or "").strip()
    if not b or not p:
        return False
    if b == p:
        return True
    last = p.splitlines()[-1].strip()
    if last and b == last:
        return True
    if _watcher_facade()._MILESTONE_BUBBLE_RE.match(b):
        return False
    try:
        from fleet.state import prompts_match as _prompts_match

        if _prompts_match(b, p):
            return True
    except Exception:
        pass
    return False

def is_usable_turn_text(text: str) -> bool:
    from fleet.cards import is_usable_turn_text as _usable

    return _usable(text)

def fingerprint_turn(telemetry: Optional[Dict[str, Any]]) -> str:
    tel = telemetry or {}
    last_msg = tel.get("last_msg") or ""
    if not isinstance(last_msg, str):
        last_msg = str(last_msg)
    msg_hash = _watcher_facade().hashlib.sha256(last_msg.encode("utf-8")).hexdigest()[:16] if last_msg else ""
    # Answer text only — tool calls bump assistant_turns and must not emit extra Ready cards.
    try:
        user_turns = int(tel.get("user_turns") or 0)
    except (TypeError, ValueError):
        user_turns = 0
    sha = str(tel.get("sha") or "")
    if user_turns > 0:
        return f"{sha}|u{user_turns}|{msg_hash}"
    return f"{sha}|{msg_hash}"

def _get_telemetry(session: str, engine: str = "") -> Dict[str, Any]:
    try:
        from sessions.reader import get_session_turn_telemetry

        try:
            data = get_session_turn_telemetry(session, engine=engine)
        except TypeError:
            data = get_session_turn_telemetry(session)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}

def _notify_turn(session: str, telemetry: Dict[str, Any]) -> bool:
    try:
        return _watcher_facade().broadcast_turn_ready(session, telemetry)
    except Exception:
        return False

def _mirror_user_prompt(
    session: str,
    user_text: str,
    sha: str = "",
    skip_text: Optional[str] = None,
    launch: Optional[bool] = None,
) -> bool:
    try:
        from fleet.notify import launch_prompt_already_mirrored, mirror_user_turn_if_needed

        is_launch = launch if launch is not None else (not launch_prompt_already_mirrored(session))
        return bool(
            mirror_user_turn_if_needed(
                session,
                user_text,
                sha=sha,
                skip_text=skip_text,
                launch=bool(is_launch),
            )
        )
    except Exception:
        return False

def _transcript_still_writing(telemetry: Dict[str, Any], ts: float, window: float = 4.0) -> bool:
    try:
        mtime = float(telemetry.get("mtime") or 0.0)
    except (TypeError, ValueError):
        return False
    return mtime > 0 and (ts - mtime) < window

def _set_topic_phase(session: str, sess_state: Dict[str, Any], icon: str, suffix: str) -> bool:
    key = f"{icon}|{suffix}"
    if sess_state.get("topic_phase") == key:
        return False
    try:
        from fleet.notify import dedicated_topic_id, update_forum_topic_status

        if dedicated_topic_id(session) is None:
            return False
        update_forum_topic_status(session, icon=icon, suffix=suffix)
        sess_state["topic_phase"] = key
        return True
    except Exception:
        return False

def _emit_typing(session: str, sess_state: Dict[str, Any], ts: float) -> None:
    """One typing pulse per phase change — not a 5s loop (that hangs the topic)."""
    try:
        from fleet.notify import dedicated_topic_id, send_chat_action

        if dedicated_topic_id(session) is None:
            return
        if sess_state.get("typed_for_phase") == sess_state.get("topic_phase"):
            return
        send_chat_action(session, action="typing")
        sess_state["typed_for_phase"] = sess_state.get("topic_phase")
        sess_state["last_typing_ts"] = ts
    except Exception:
        pass

def _same_turn_answer(transcript: str, scraped: str) -> bool:
    """True when pane scrape is the TUI rendering of the same markdown transcript turn."""

    def norm(value: str) -> str:
        compact = _watcher_facade().re.sub(r"[*_`#>\[\]()]+", "", value or "")
        return _watcher_facade().re.sub(r"\s+", " ", compact).strip().lower()

    left = norm(transcript)
    right = norm(scraped)
    if not left or not right:
        return False
    return right[-160:] in left or left[-160:] in right
