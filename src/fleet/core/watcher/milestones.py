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


_STATUS_PHASE = {
    "pretool": ("💭", "Thinking"),
    "thought": ("💭", "Thought"),
    "draft": ("✍️", "Draft"),
    "milestone": ("📍", "Milestone"),
    "pane": ("🖥", "Pane"),
    "approval": ("🔐", "Approval"),
    "question": ("❓", "Question"),
}

_STATUS_FOOTER = {
    "pretool": ("💭", "Thought"),
    "thought": ("💭", "Thought"),
}

_MILESTONE_KEYWORDS = r"plan|finding|pivot|milestone|blocked"

_MILESTONE_BUBBLE_RE = re.compile(
    r"^\s*(?:"
    r"(?P<blead>(?:[^\w\s*`#]+\s*)*)\*\*(?P<bemoji>(?:[^\w\s*`#]+\s*)*)(?P<bkw>" + _MILESTONE_KEYWORDS + r")(?P<bcolon>:)?\*\*(?=\s*(?:\n|$|:)|\s+)"
    r"|"
    r"(?P<ulead>(?:[^\w\s*`#]+\s*)*)(?P<ukw>" + _MILESTONE_KEYWORDS + r")(?P<ucolon>:)(?=\s|$)"
    r")",
    re.IGNORECASE,
)

def _format_milestone_excerpt(bubble_body: str) -> str:
    """Normalize milestone headers: strip redundant leading emoji and bold keyword (e.g. '**Plan**: ...')."""
    raw = (bubble_body or "").strip()
    m = _watcher_facade()._MILESTONE_BUBBLE_RE.match(raw)
    if not m:
        return _watcher_facade()._plan_excerpt(raw)
    if m.group("bkw"):
        if not m.group("blead") and not m.group("bemoji") and not m.group("bcolon"):
            return _watcher_facade()._plan_excerpt(raw)
        kw = m.group("bkw")
        colon = m.group("bcolon") or ""
        rest = raw[m.end():]
        return _watcher_facade()._plan_excerpt(f"**{kw}**{colon}{rest}")
    kw = m.group("ukw")
    colon = m.group("ucolon") or ""
    rest = raw[m.end():]
    return _watcher_facade()._plan_excerpt(f"**{kw}**{colon}{rest}")

def _status_footer(kind: str) -> str:
    icon, suffix = _watcher_facade()._STATUS_FOOTER.get(kind) or _watcher_facade()._STATUS_PHASE[kind]
    return f"{icon} {suffix}"

def _emit_kind_feedback(session: str, sess_state: Dict[str, Any], ts: float, kind: str) -> None:
    icon, suffix = _watcher_facade()._STATUS_PHASE[kind]
    if _watcher_facade()._tg_hook("_set_topic_phase", _watcher_facade()._set_topic_phase)(session, sess_state, icon, suffix):
        _watcher_facade()._emit_typing(session, sess_state, ts)

def _emit_processing_feedback(session: str, sess_state: Dict[str, Any], ts: float) -> None:
    """Topic ⏳ vibing; typing only when we enter this phase."""
    try:
        from fleet.notify import is_awaiting_initial_prompt
        if is_awaiting_initial_prompt(session):
            return
    except Exception:
        pass
    if _watcher_facade()._tg_hook("_set_topic_phase", _watcher_facade()._set_topic_phase)(session, sess_state, "⏳", "vibing"):
        _watcher_facade()._emit_typing(session, sess_state, ts)

def _plan_excerpt(text: str, limit: int = 900) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    lines = raw.splitlines()
    taken: List[str] = []
    for ln in lines[:10]:
        taken.append(ln)
        body = "\n".join(taken).strip()
        if len(taken) >= 3 and not ln.strip():
            break
        if len(body) >= limit:
            break
    body = "\n".join(taken).strip()
    if len(body) > limit:
        body = body[: limit - 1].rstrip() + "…"
    return body

def _turn_bubbles_from_telemetry(telemetry: Dict[str, Any], user_prompt: str) -> List[str]:
    if telemetry.get("is_error"):
        return []
    last_role = str(telemetry.get("last_role") or "").strip().lower()
    bubbles = telemetry.get("turn_bubbles")
    out: List[str] = []
    if isinstance(bubbles, list):
        for item in bubbles:
            text = str(item or "").strip()
            if text and not _watcher_facade()._is_prompt_echo(text, user_prompt) and "⚠️ **Engine / API Error**" not in text:
                out.append(text)
        if out:
            return out
    if last_role and last_role != "assistant":
        return []
    trans = str(telemetry.get("last_msg") or "").strip()
    if trans and not _watcher_facade()._is_prompt_echo(trans, user_prompt) and "⚠️ **Engine / API Error**" not in trans:
        return [trans]
    return []

def _emit_status_card(
    session: str,
    excerpt: str,
    sess_state: Dict[str, Any],
    telemetry: Dict[str, Any],
    kind: str,
    event_id: str,
) -> bool:
    from fleet.state import outbox_has, outbox_record, turn_already_notified
    from fleet.notify import send_telegram

    if not excerpt:
        return False
    if outbox_has(session, event_id):
        return False
    tel_fp = {
        "sha": telemetry.get("sha"),
        "last_msg": excerpt,
        "user_turns": telemetry.get("user_turns") or 0,
    }
    if sess_state.get("notified_fp") == _watcher_facade().fingerprint_turn(tel_fp):
        return False
    if turn_already_notified(session, tel_fp):
        return False
    if kind in _watcher_facade()._STATUS_PHASE and kind != "thought":
        try:
            _watcher_facade()._emit_kind_feedback(session, sess_state, _watcher_facade().time.time(), kind)
        except Exception:
            pass
    try:
        status_cat = "cognition" if kind in ("plan", "thought", "pretool", "milestone") else "lifecycle_controls"
        sha_s = str(telemetry.get("sha") or "-")
        extra_status: Dict[str, Any] = {
            "mode": "status",
            "category": status_cat,
            "footer": _watcher_facade()._status_footer(kind),
        }
        if status_cat == "cognition":
            extra_status["disable_notification"] = True
        if kind == "thought":
            extra_status["keyboard"] = [
                [{"text": "🔕 mute thoughts", "callback_data": f"think:off:{session}"[:64]}]
            ]
        elif kind == "pretool":
            extra_status["keyboard"] = [
                [{"text": "live", "callback_data": f"screen:{session}:{sha_s}"[:64]}]
            ]
        ok = send_telegram(
            session,
            str(telemetry.get("sha") or ""),
            excerpt,
            extra=extra_status,
        )
    except Exception:
        return False
    if ok is False:
        return False
    outbox_record(session, event_id)
    sess_state["last_status_kind"] = kind
    return True

def _emit_plan_status(
    session: str,
    sess_state: Dict[str, Any],
    telemetry: Dict[str, Any],
    user_prompt: str = "",
) -> bool:
    """Pre-tool for the first bubble; Draft only on strict prefix growth. Not Ready."""
    from fleet.cards import is_usable_turn_text, strip_tui_chrome_lines
    from fleet.state import bubble_fingerprint, turn_already_notified

    from fleet.cards import is_max_turns_prompt_text
    bubbles = _watcher_facade()._turn_bubbles_from_telemetry(telemetry, user_prompt)
    if not bubbles:
        return False
    cleaned: List[str] = []
    for raw in bubbles:
        body = strip_tui_chrome_lines(raw)
        if is_usable_turn_text(body) and not is_max_turns_prompt_text(body):
            cleaned.append(body)
    if not cleaned:
        return False

    sha = str(telemetry.get("sha") or "")
    user_turns = telemetry.get("user_turns") or 0
    posted = False

    if sess_state.get("plan_user_turns") != user_turns:
        sess_state["plan_full"] = ""
        sess_state["plan_text"] = ""
        sess_state.pop("plan_bubble_idx", None)
        sess_state["plan_user_turns"] = user_turns

    def _emit_milestone_bubble(idx: int, bubble_body: str) -> bool:
        if not _watcher_facade()._MILESTONE_BUBBLE_RE.match(bubble_body):
            return False
        excerpt = _watcher_facade()._format_milestone_excerpt(bubble_body)
        event_id = f"milestone:{sha}:{user_turns}:{idx}:{bubble_fingerprint(excerpt)}"
        return _watcher_facade()._emit_status_card(session, excerpt, sess_state, telemetry, "milestone", event_id)

    first = cleaned[0]
    first_excerpt = _watcher_facade()._plan_excerpt(first)
    first_is_milestone = bool(_watcher_facade()._MILESTONE_BUBBLE_RE.match(first))
    pre_id = f"pretool:{sha}:{user_turns}:{bubble_fingerprint(first_excerpt)}"
    tel_fp = {"sha": sha, "last_msg": first, "user_turns": telemetry.get("user_turns") or 0}
    already_ready = sess_state.get("notified_fp") == _watcher_facade().fingerprint_turn(tel_fp) or turn_already_notified(
        session, tel_fp
    )
    if (
        not first_is_milestone
        and len(cleaned) == 1
        and not already_ready
        and sess_state.get("pretool_turn") != user_turns
    ):
        from fleet.state import outbox_has

        if outbox_has(session, pre_id):
            sess_state["pretool_turn"] = user_turns
            sess_state.setdefault("plan_full", first)
            sess_state.setdefault("plan_text", first_excerpt)
        elif _watcher_facade()._emit_status_card(session, first_excerpt, sess_state, telemetry, "pretool", pre_id):
            sess_state["pretool_turn"] = user_turns
            sess_state["plan_full"] = first
            sess_state["plan_text"] = first_excerpt
            posted = True

    active = cleaned[-1]
    cur_idx = len(cleaned) - 1
    prev_idx = sess_state.get("plan_bubble_idx")
    prev_full = str(sess_state.get("plan_full") or "").strip()
    if cur_idx != prev_idx:
        start_idx = 0 if prev_idx is None else prev_idx + 1
        for idx in range(start_idx, cur_idx + 1):
            if _emit_milestone_bubble(idx, cleaned[idx]):
                posted = True
        sess_state["plan_bubble_idx"] = cur_idx
        sess_state["plan_full"] = active
        sess_state["plan_text"] = _watcher_facade()._plan_excerpt(active)
    elif prev_full and active.startswith(prev_full) and len(active) > len(prev_full):
        excerpt = _watcher_facade()._plan_excerpt(active)
        draft_id = f"draft:{sha}:{user_turns}:{cur_idx}:{bubble_fingerprint(excerpt)}"
        if _watcher_facade()._emit_status_card(session, excerpt, sess_state, telemetry, "draft", draft_id):
            sess_state["plan_full"] = active
            sess_state["plan_text"] = excerpt
            posted = True
    elif not sess_state.get("plan_full"):
        sess_state["plan_full"] = first
        sess_state["plan_text"] = first_excerpt
    return posted

def _flush_unposted_milestones_before_ready(
    session: str,
    sess_state: Dict[str, Any],
    telemetry: Dict[str, Any],
    user_prompt: str = "",
) -> bool:
    """Emit any unposted intermediate milestone bubbles (Plan/Finding/Pivot/...) before Ready."""
    from fleet.cards import is_max_turns_prompt_text, is_usable_turn_text, strip_tui_chrome_lines
    from fleet.state import bubble_fingerprint

    bubbles = _watcher_facade()._turn_bubbles_from_telemetry(telemetry, user_prompt)
    if not bubbles:
        return False
    has_max_turns = is_max_turns_prompt_text(str(telemetry.get("last_msg") or ""))
    cleaned: List[str] = []
    for raw in bubbles:
        body = strip_tui_chrome_lines(raw)
        if is_max_turns_prompt_text(body):
            has_max_turns = True
            continue
        if is_usable_turn_text(body):
            cleaned.append(body)
    end_idx = len(cleaned) if has_max_turns else (len(cleaned) - 1)
    if end_idx <= 0:
        return False

    sha = str(telemetry.get("sha") or "")
    user_turns = telemetry.get("user_turns") or 0
    if sess_state.get("plan_user_turns") != user_turns:
        sess_state["plan_full"] = ""
        sess_state["plan_text"] = ""
        sess_state.pop("plan_bubble_idx", None)
        sess_state["plan_user_turns"] = user_turns

    prev_idx = sess_state.get("plan_bubble_idx")
    start_idx = 0 if prev_idx is None else int(prev_idx) + 1
    posted = False
    for idx in range(start_idx, end_idx):
        bubble_body = cleaned[idx]
        if not _watcher_facade()._MILESTONE_BUBBLE_RE.match(bubble_body):
            continue
        excerpt = _watcher_facade()._format_milestone_excerpt(bubble_body)
        event_id = f"milestone:{sha}:{user_turns}:{idx}:{bubble_fingerprint(excerpt)}"
        if _watcher_facade()._emit_status_card(session, excerpt, sess_state, telemetry, "milestone", event_id):
            posted = True
    if end_idx - 1 >= start_idx:
        sess_state["plan_bubble_idx"] = end_idx - 1
    return posted

def _emit_native_thoughts(
    session: str,
    sess_state: Dict[str, Any],
    telemetry: Dict[str, Any],
) -> bool:
    """Silently emit new native model thinking blocks when enabled for this topic."""
    from fleet.cards import format_thinking_card_body
    from fleet.notify import forward_thinking_enabled
    from fleet.state import bubble_fingerprint, outbox_has

    if not forward_thinking_enabled(session):
        return False

    thoughts = [str(t or "").strip() for t in (telemetry.get("turn_thoughts") or []) if str(t or "").strip()]
    if not thoughts:
        return False

    from fleet.state import turn_already_notified

    sha = str(telemetry.get("sha") or "")
    user_turns = telemetry.get("user_turns") or 0
    armed_ut = sess_state.get("armed_user_turns")
    if (
        sess_state.get("await_assistant")
        and armed_ut is not None
        and int(armed_ut) > 0
        and int(user_turns) <= int(armed_ut)
    ):
        return False
    if turn_already_notified(session, telemetry):
        return False
    if sess_state.get("emitted_thought_turn") != user_turns:
        sess_state["emitted_thought_turn"] = user_turns
        sess_state["emitted_thought_count"] = 0

    emitted_count = int(sess_state.get("emitted_thought_count") or 0)
    posted = False
    for idx in range(emitted_count, len(thoughts)):
        raw_th = thoughts[idx]
        card_body = format_thinking_card_body(raw_th)
        if not card_body:
            sess_state["emitted_thought_count"] = idx + 1
            continue
        event_id = f"thought:{sha}:{user_turns}:{idx}:{bubble_fingerprint(raw_th)}"
        if outbox_has(session, event_id):
            sess_state["emitted_thought_count"] = idx + 1
            continue
        if _watcher_facade()._emit_status_card(session, card_body, sess_state, telemetry, "thought", event_id):
            sess_state["emitted_thought_count"] = idx + 1
            posted = True
    return posted

def _emit_pane_chrome(
    session: str,
    pane_txt: str,
    sess_state: Dict[str, Any],
    telemetry: Dict[str, Any],
) -> bool:
    excerpt = _watcher_facade()._pane_chrome_excerpt(pane_txt)
    if not excerpt or len(excerpt) < 8:
        return False
    chrome_fp = _watcher_facade().hashlib.sha256(excerpt.encode("utf-8")).hexdigest()[:16]
    last_ts = float(sess_state.get("last_chrome_ts") or 0.0)
    now = _watcher_facade().time.time()
    if sess_state.get("chrome_sent_fp") == chrome_fp or (last_ts and (now - last_ts) < 20.0):
        return False
    sess_state["chrome_sent_fp"] = chrome_fp
    sess_state["last_chrome_ts"] = now
    sess_state["last_status_kind"] = "pane"
    try:
        from fleet.notify import send_telegram

        send_telegram(
            session,
            str(telemetry.get("sha") or ""),
            excerpt,
            extra={"mode": "status", "footer": _watcher_facade()._status_footer("pane")},
        )
        return True
    except Exception:
        sess_state.pop("chrome_sent_fp", None)
        return False
