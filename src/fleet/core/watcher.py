"""Turn watcher, telemetry polling, and status/plan/approval event emitters."""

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


def _tg_hook(name: str, default):
    mod = sys.modules.get("fleet")
    if mod is not None:
        return getattr(mod, name, default)
    return default


_WATCH_STATE: Dict[str, Dict[str, Any]] = {}

_RATE_LIMIT_BACKOFF_SCHEDULE = (15.0, 45.0, 120.0)


def _auto_approve_overlays_enabled() -> bool:
    return os.environ.get("ATOOLS_AUTO_APPROVE_OVERLAYS", "").strip().lower() in ("1", "true", "yes", "on")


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
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return str(data.get("engine") or "").strip().lower()
    except Exception:
        pass
    return ""


def _is_goose_session(session_name: str, pane_text: str = "") -> bool:
    eng = _session_engine(session_name)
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
    if _MILESTONE_BUBBLE_RE.match(b):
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
    msg_hash = hashlib.sha256(last_msg.encode("utf-8")).hexdigest()[:16] if last_msg else ""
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
        return broadcast_turn_ready(session, telemetry)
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
    m = _MILESTONE_BUBBLE_RE.match(raw)
    if not m:
        return _plan_excerpt(raw)
    if m.group("bkw"):
        if not m.group("blead") and not m.group("bemoji") and not m.group("bcolon"):
            return _plan_excerpt(raw)
        kw = m.group("bkw")
        colon = m.group("bcolon") or ""
        rest = raw[m.end():]
        return _plan_excerpt(f"**{kw}**{colon}{rest}")
    kw = m.group("ukw")
    colon = m.group("ucolon") or ""
    rest = raw[m.end():]
    return _plan_excerpt(f"**{kw}**{colon}{rest}")


def _status_footer(kind: str) -> str:
    icon, suffix = _STATUS_FOOTER.get(kind) or _STATUS_PHASE[kind]
    return f"{icon} {suffix}"


def _emit_kind_feedback(session: str, sess_state: Dict[str, Any], ts: float, kind: str) -> None:
    icon, suffix = _STATUS_PHASE[kind]
    if _tg_hook("_set_topic_phase", _set_topic_phase)(session, sess_state, icon, suffix):
        _emit_typing(session, sess_state, ts)


def _emit_processing_feedback(session: str, sess_state: Dict[str, Any], ts: float) -> None:
    """Topic ⏳ vibing; typing only when we enter this phase."""
    try:
        from fleet.notify import is_awaiting_initial_prompt
        if is_awaiting_initial_prompt(session):
            return
    except Exception:
        pass
    if _tg_hook("_set_topic_phase", _set_topic_phase)(session, sess_state, "⏳", "vibing"):
        _emit_typing(session, sess_state, ts)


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
            if text and not _is_prompt_echo(text, user_prompt) and "⚠️ **Engine / API Error**" not in text:
                out.append(text)
        if out:
            return out
    if last_role and last_role != "assistant":
        return []
    trans = str(telemetry.get("last_msg") or "").strip()
    if trans and not _is_prompt_echo(trans, user_prompt) and "⚠️ **Engine / API Error**" not in trans:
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
    if sess_state.get("notified_fp") == fingerprint_turn(tel_fp):
        return False
    if turn_already_notified(session, tel_fp):
        return False
    if kind in _STATUS_PHASE and kind != "thought":
        try:
            _emit_kind_feedback(session, sess_state, time.time(), kind)
        except Exception:
            pass
    try:
        status_cat = "cognition" if kind in ("plan", "thought", "pretool", "milestone") else "lifecycle_controls"
        sha_s = str(telemetry.get("sha") or "-")
        extra_status: Dict[str, Any] = {
            "mode": "status",
            "category": status_cat,
            "footer": _status_footer(kind),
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
    bubbles = _turn_bubbles_from_telemetry(telemetry, user_prompt)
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
        if not _MILESTONE_BUBBLE_RE.match(bubble_body):
            return False
        excerpt = _format_milestone_excerpt(bubble_body)
        event_id = f"milestone:{sha}:{user_turns}:{idx}:{bubble_fingerprint(excerpt)}"
        return _emit_status_card(session, excerpt, sess_state, telemetry, "milestone", event_id)

    first = cleaned[0]
    first_excerpt = _plan_excerpt(first)
    first_is_milestone = bool(_MILESTONE_BUBBLE_RE.match(first))
    pre_id = f"pretool:{sha}:{user_turns}:{bubble_fingerprint(first_excerpt)}"
    tel_fp = {"sha": sha, "last_msg": first, "user_turns": telemetry.get("user_turns") or 0}
    already_ready = sess_state.get("notified_fp") == fingerprint_turn(tel_fp) or turn_already_notified(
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
        elif _emit_status_card(session, first_excerpt, sess_state, telemetry, "pretool", pre_id):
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
        sess_state["plan_text"] = _plan_excerpt(active)
    elif prev_full and active.startswith(prev_full) and len(active) > len(prev_full):
        excerpt = _plan_excerpt(active)
        draft_id = f"draft:{sha}:{user_turns}:{cur_idx}:{bubble_fingerprint(excerpt)}"
        if _emit_status_card(session, excerpt, sess_state, telemetry, "draft", draft_id):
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

    bubbles = _turn_bubbles_from_telemetry(telemetry, user_prompt)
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
        if not _MILESTONE_BUBBLE_RE.match(bubble_body):
            continue
        excerpt = _format_milestone_excerpt(bubble_body)
        event_id = f"milestone:{sha}:{user_turns}:{idx}:{bubble_fingerprint(excerpt)}"
        if _emit_status_card(session, excerpt, sess_state, telemetry, "milestone", event_id):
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
        if _emit_status_card(session, card_body, sess_state, telemetry, "thought", event_id):
            sess_state["emitted_thought_count"] = idx + 1
            posted = True
    return posted


def _emit_pane_chrome(
    session: str,
    pane_txt: str,
    sess_state: Dict[str, Any],
    telemetry: Dict[str, Any],
) -> bool:
    excerpt = _pane_chrome_excerpt(pane_txt)
    if not excerpt or len(excerpt) < 8:
        return False
    chrome_fp = hashlib.sha256(excerpt.encode("utf-8")).hexdigest()[:16]
    last_ts = float(sess_state.get("last_chrome_ts") or 0.0)
    now = time.time()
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
            extra={"mode": "status", "footer": _status_footer("pane")},
        )
        return True
    except Exception:
        sess_state.pop("chrome_sent_fp", None)
        return False


def _approval_notice_from_event(
    event: Dict[str, str],
    *,
    telemetry: Optional[Dict[str, Any]] = None,
    sess_state: Optional[Dict[str, Any]] = None,
    session: str = "",
) -> str:
    tool = str(event.get("tool") or "").strip()
    kind = str(event.get("kind") or "")
    snippet = str(event.get("snippet") or "").strip()
    if kind == "rejected":
        if tool:
            return f"{tool} was rejected on the VPS. Telegram cannot approve or retry it."
        return "A VPS permission prompt was rejected. Telegram cannot approve or retry it."
    fence = chr(96) * 3
    header = f"🔐 **Permission Required** · `{tool}`" if tool else "🔐 **Permission Required**"
    parts = [header]
    if snippet:
        parts.append(f"{fence}\n{snippet}\n{fence}")
    if telemetry is not None:
        try:
            from fleet.cards import format_approval_reasoning_section
            from fleet.notify import forward_thinking_enabled

            thoughts_on = bool(forward_thinking_enabled(session)) if session else False
            emitted_cnt = 0
            if isinstance(sess_state, dict):
                cur_ut = telemetry.get("user_turns") or 0
                if sess_state.get("emitted_thought_turn") == cur_ut:
                    emitted_cnt = int(sess_state.get("emitted_thought_count") or 0)
            reasoning = format_approval_reasoning_section(
                telemetry.get("turn_thoughts"),
                telemetry.get("prev_turn_thoughts"),
                already_emitted_count=emitted_cnt,
                thoughts_enabled=thoughts_on,
            )
            if reasoning:
                parts.append(reasoning)
        except Exception:
            pass
    parts.append("_Waiting on a permission prompt on the VPS — approve or reject below, or reply with instructions to reject & steer._")
    return "\n\n".join(parts)


def _approval_events_for_tick(
    pane_txt: str,
    telemetry: Dict[str, Any],
) -> List[Dict[str, str]]:
    from fleet.state import bubble_fingerprint

    events: List[Dict[str, str]] = []
    overlay = _approval_overlay_live(pane_txt)
    raw = telemetry.get("approval_events") or []
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            kind = str(item.get("kind") or "")
            if kind == "rejected":
                events.append(
                    {
                        "id": str(item["id"]),
                        "tool": str(item.get("tool") or ""),
                        "kind": "rejected",
                    }
                )
            elif kind == "waiting" and overlay:
                events.append(
                    {
                        "id": str(item["id"]),
                        "tool": str(item.get("tool") or ""),
                        "kind": "waiting",
                        "snippet": _approval_snippet(pane_txt),
                    }
                )
    if overlay and not _pane_approval_rejected(pane_txt):
        pending = str(telemetry.get("latest_pending_tool_id") or "").strip()
        snippet = _approval_snippet(pane_txt)
        if pending and any(ev.get("id") == pending and ev.get("kind") == "waiting" for ev in events):
            pass
        elif pending and not any(ev.get("kind") == "waiting" for ev in events):
            # If pending tool id is explicitly present and not yet in events
            fp = bubble_fingerprint(snippet or "overlay")[:12]
            wait_id = pending if not snippet else f"overlay:{fp}"
            # Preserve legacy pending id when test explicitly tests jsonl tool_id survival without overlay action snippet
            if pending and not any(_APPROVAL_ACTION_RE.search(ln) for ln in _pane_nonempty_tail(pane_txt, 24)):
                wait_id = pending
            events.append(
                {
                    "id": wait_id,
                    "tool": "",
                    "kind": "waiting",
                    "snippet": snippet,
                }
            )
        elif not any(ev.get("kind") == "waiting" for ev in events):
            fp = bubble_fingerprint(snippet or "overlay")[:12]
            wait_id = f"overlay:{fp}"
            events.append(
                {
                    "id": wait_id,
                    "tool": "",
                    "kind": "waiting",
                    "snippet": snippet,
                }
            )
    return events


def _emit_approval_status(
    session: str,
    pane_txt: str,
    sess_state: Dict[str, Any],
    telemetry: Dict[str, Any],
) -> bool:
    from fleet.state import bubble_fingerprint, outbox_has, outbox_record
    from fleet.notify import send_telegram

    events = _approval_events_for_tick(pane_txt, telemetry)
    if not events:
        return False
    sha = str(telemetry.get("sha") or "")
    posted = False
    for event in events:
        tool_call_id = str(event.get("id") or "")
        if not tool_call_id:
            continue
        event_id = f"approval:{sha}:{tool_call_id}"
        if outbox_has(session, event_id):
            sess_state["approval_sent"] = event.get("kind")
            continue
        notice = _approval_notice_from_event(
            event,
            telemetry=telemetry,
            sess_state=sess_state,
            session=session,
        )
        extra: Dict[str, Any] = {
            "mode": "status",
            "category": "error_approval",
            "footer": _status_footer("approval"),
        }
        if event.get("kind") == "waiting":
            extra["keyboard"] = build_approval_keyboard(session, sha=sha)
        try:
            ok = send_telegram(
                session,
                sha,
                notice,
                extra=extra,
            )
        except Exception:
            ok = False
        if ok is False:
            continue
        if isinstance(ok, int) and not isinstance(ok, bool):
            sess_state["approval_msg_id"] = int(ok)
        outbox_record(session, event_id)
        sess_state["approval_sent"] = event.get("kind")
        sess_state["approval_fp"] = bubble_fingerprint(event_id)
        sess_state["last_status_kind"] = "approval"
        sess_state["approval_notice_open"] = True
        posted = True
    return posted


def _emit_question_status(
    session: str,
    pane_txt: str,
    sess_state: Dict[str, Any],
    telemetry: Dict[str, Any],
) -> bool:
    from fleet.state import bubble_fingerprint, outbox_has, outbox_record
    from fleet.notify import send_telegram

    parsed: Optional[Dict[str, Any]] = None
    if _question_overlay_live(pane_txt):
        parsed = parse_cursor_question(pane_txt) or None
    if not parsed:
        sess_state.pop("question_notice_open", None)
        return False
    from router.engines.pane import format_question_telegram, _question_stable_key

    formatted = format_question_telegram(parsed)
    body = str(formatted.get("body") or "").strip()
    header = str(formatted.get("header") or "").strip()
    if not body and not header:
        sess_state.pop("question_notice_open", None)
        return False
    sha = str(telemetry.get("sha") or "")
    fp = bubble_fingerprint(_question_stable_key(parsed))[:16]
    event_id = f"question:{sha}:{fp}"
    if outbox_has(session, event_id) or sess_state.get("question_fp") == fp:
        sess_state["question_notice_open"] = True
        return False
    prev_id = sess_state.get("question_msg_id")
    if prev_id and sess_state.get("question_fp"):
        try:
            from fleet.notify import edit_telegram_reply_markup

            edit_telegram_reply_markup(int(prev_id), keyboard=[])
        except Exception:
            pass
    from router.engines.pane import _question_choice_options

    choice_labels = [
        str(o.get("label") or "").strip()
        for o in _question_choice_options(parsed)
        if str(o.get("label") or "").strip()
    ]
    extra: Dict[str, Any] = {
        "mode": "status",
        "category": "error_approval",
        "header": "",
        "footer": "",
        "keyboard": build_question_keyboard(session, parsed.get("options") or []),
    }
    card = f"{header}\n\n{body}".strip() if header else body
    try:
        ok = send_telegram(session, sha, card, extra=extra)
    except Exception:
        ok = False
    if ok is False:
        return False
    if isinstance(ok, int) and not isinstance(ok, bool):
        sess_state["question_msg_id"] = int(ok)
    outbox_record(session, event_id)
    sess_state["last_status_kind"] = "question"
    sess_state["question_notice_open"] = True
    sess_state["question_fp"] = fp
    sess_state["question_choices"] = choice_labels
    return True


def _busy_tick(
    session: str,
    sess_state: Dict[str, Any],
    telemetry: Dict[str, Any],
    pane_txt: str,
    user_prompt: str,
    ts: float,
) -> None:
    """Working only when we actually post text; otherwise stay on vibing."""
    live_pane = _pane_since_prompt(pane_txt, user_prompt)
    posted = False
    posted = _emit_approval_status(session, live_pane, sess_state, telemetry) or posted
    posted = _emit_question_status(session, live_pane, sess_state, telemetry) or posted
    topic_ready = bool(sess_state.get("topic_ready"))
    if not topic_ready:
        try:
            from fleet.notify import dedicated_topic_id

            if dedicated_topic_id(session) is not None:
                sess_state["topic_ready"] = True
                topic_ready = True
        except Exception:
            topic_ready = True
    if topic_ready:
        posted = _emit_native_thoughts(session, sess_state, telemetry) or posted
        posted = _emit_plan_status(session, sess_state, telemetry, user_prompt) or posted
    kind = str(sess_state.get("last_status_kind") or "")
    if posted and kind in _STATUS_PHASE and kind != "thought":
        _emit_kind_feedback(session, sess_state, ts, kind)
    else:
        _emit_processing_feedback(session, sess_state, ts)


def watch_turns_once(
    now: float | None = None,
    idle_grace: float = 2.5,
    state: dict | None = None,
    reconcile: bool = True,
) -> list:
    if state is None:
        state = _WATCH_STATE
    ts = time.time() if now is None else float(now)
    notified: List[str] = []
    if reconcile:
        try:
            _tg_hook("reconcile_forum_topics", reconcile_forum_topics)(now=ts, state=state)
        except Exception as exc:
            _fleet_log(f"watch_turns_once reconcile error: {exc}")

    try:
        sessions = _tg_hook("get_running_sessions", get_running_sessions)()
    except Exception:
        sessions = []

    seen: set[str] = set()
    for entry in sessions:
        if not isinstance(entry, dict):
            continue
        session = entry.get("session") or entry.get("name") or ""
        if not session or session == FLEET_SESSION_NAME:
            continue
        seen.add(session)

        sess_state = state.setdefault(session, {})
        _tg_hook("_hydrate_pending", lambda *a, **k: False)(session, sess_state)
        eng_hint = str(entry.get("engine") or "").strip().lower()
        pane_txt = _tg_hook("capture_pane", capture_pane)(session)
        if not eng_hint and _is_goose_session(session, pane_txt):
            eng_hint = "goose"
        pane_idle = pane_looks_idle_at_followup(pane_txt, engine=eng_hint)
        try:
            telemetry = dict(_tg_hook("_get_telemetry", _get_telemetry)(session, engine=eng_hint) or {})
        except TypeError:
            telemetry = dict(_tg_hook("_get_telemetry", _get_telemetry)(session) or {})
        if not eng_hint and telemetry.get("engine"):
            eng_hint = str(telemetry.get("engine") or "").strip().lower()
        try:
            cur_user_turns = int(telemetry.get("user_turns") or 0)
        except (TypeError, ValueError):
            cur_user_turns = 0
        init_prompt = str(entry.get("prompt") or "").strip()
        followup = str(entry.get("followup") or "").strip()
        resumed_from = str(entry.get("resumed_from") or "").strip()
        # Resume metadata.prompt is the original launch query, not this turn.
        if not telemetry.get("last_user_msg"):
            if followup:
                telemetry["last_user_msg"] = followup
            elif init_prompt and not resumed_from:
                telemetry["last_user_msg"] = init_prompt
        if sess_state.get("last_tg_user_prompt"):
            telemetry["last_tg_user_prompt"] = sess_state["last_tg_user_prompt"]

        last_role = (telemetry.get("last_role") or "").strip()
        if (
            sess_state.get("armed_user_turns") is not None
            and cur_user_turns > int(sess_state["armed_user_turns"])
            and last_role == "assistant"
            and telemetry.get("turn_bubbles")
        ):
            sess_state.pop("await_change_from", None)
        sess_state["last_seen_user_turns"] = cur_user_turns
        bubbles = telemetry.get("turn_bubbles")
        if isinstance(bubbles, list) and bubbles:
            telemetry["last_msg"] = bubbles[-1]
        tg_prompt = str(sess_state.get("last_tg_user_prompt") or "").strip()
        user_prompt = tg_prompt or str(telemetry.get("last_user_msg") or followup or init_prompt).strip()

        # Mirror VPS user prompts into the session Telegram topic for follow-up turns
        # (initial launch prompt with non-empty entry.prompt is announced at spawn).
        prev_mirrored_turns = sess_state.get("last_mirrored_user_turns")
        sha = str(telemetry.get("sha") or "")
        last_u = str(telemetry.get("last_user_msg") or "").strip()
        if prev_mirrored_turns is None:
            # First tick for this session in this daemon run
            if cur_user_turns > 1 or resumed_from:
                sess_state["last_mirrored_user_turns"] = cur_user_turns
            elif cur_user_turns == 1 and not init_prompt and last_u:
                _tg_hook("_mirror_user_prompt", _mirror_user_prompt)(session, last_u, sha=sha, skip_text=tg_prompt)
                sess_state["last_mirrored_user_turns"] = 1
            else:
                sess_state["last_mirrored_user_turns"] = 1 if init_prompt else 0
        elif cur_user_turns > prev_mirrored_turns:
            is_vps_turn = (cur_user_turns > 1) or (cur_user_turns == 1 and not init_prompt)
            if is_vps_turn and last_u and not (resumed_from and last_u in (init_prompt, followup)):
                _tg_hook("_mirror_user_prompt", _mirror_user_prompt)(session, last_u, sha=sha, skip_text=tg_prompt)
            sess_state["last_mirrored_user_turns"] = cur_user_turns

        live_pane = _pane_since_prompt(pane_txt, user_prompt)
        overlay = _approval_overlay_live(live_pane)
        question = (
            _question_overlay_live(live_pane)
            or _question_overlay_live(pane_txt)
        )
        if _emit_approval_status(session, live_pane, sess_state, telemetry):
            _emit_kind_feedback(session, sess_state, ts, "approval")
        if _emit_question_status(session, live_pane if _question_overlay_live(live_pane) else pane_txt, sess_state, telemetry):
            _emit_kind_feedback(session, sess_state, ts, "question")
        if overlay and _auto_approve_overlays_enabled():
            _unstall_approval_prompt(session, sess_state)
        if overlay and not _pane_approval_rejected(live_pane):
            sess_state.pop("idle_since", None)
            _busy_tick(session, sess_state, telemetry, pane_txt, user_prompt, ts)
            continue
        if question:
            sess_state.pop("idle_since", None)
            _busy_tick(session, sess_state, telemetry, pane_txt, user_prompt, ts)
            continue

        # Detect live CLI/API errors (e.g. rate limits / spending caps) when pane drops back to idle prompt
        pane_err = extract_pane_error(pane_txt, prompt=user_prompt, engine=eng_hint) if pane_idle else ""
        if pane_err and (last_role != "assistant" or not str(telemetry.get("last_msg") or "").strip() or "⚠️ **Engine / API Error**" in str(telemetry.get("last_msg") or "")):
            last_role = "assistant"
            telemetry["last_role"] = "assistant"
            telemetry["last_msg"] = pane_err
            telemetry["is_error"] = True
            telemetry["turn_bubbles"] = [pane_err]
            if cur_user_turns <= 0:
                telemetry["user_turns"] = 1
                cur_user_turns = 1

        # Auto-Backoff & Retry on transient API Rate Limit / Spending Cap errors
        err_candidate = str(pane_err or (telemetry.get("last_msg") if telemetry.get("is_error") else "") or "")
        if pane_idle and _tg_hook("_is_retryable_rate_limit_error", _is_retryable_rate_limit_error)(err_candidate):
            max_rl_retries = int(os.environ.get("ATOOLS_RATE_LIMIT_MAX_RETRIES", "5"))
            rl_turn_key = f"u{cur_user_turns}:a{telemetry.get('assistant_turns', 0)}"
            if sess_state.get("rl_turn_key") != rl_turn_key:
                sess_state["rl_turn_key"] = rl_turn_key
                sess_state["rl_retries"] = 0
                sess_state.pop("rl_retry_at", None)
            rl_retries = int(sess_state.get("rl_retries") or 0)
            if rl_retries < max_rl_retries:
                retry_at = sess_state.get("rl_retry_at")
                if retry_at is None:
                    delay_s = _RATE_LIMIT_BACKOFF_SCHEDULE[min(rl_retries, len(_RATE_LIMIT_BACKOFF_SCHEDULE) - 1)]
                    sess_state["rl_retry_at"] = ts + delay_s
                    _tg_hook("_set_topic_phase", _set_topic_phase)(session, sess_state, "⏳", f"backoff {int(delay_s)}s ({rl_retries + 1}/{max_rl_retries})")
                    _tg_hook("_fleet_log", _fleet_log)(f"rate-limit backoff scheduled session={session} attempt={rl_retries + 1}/{max_rl_retries} delay={delay_s}s")
                    continue
                if ts < float(retry_at):
                    continue
                # Backoff timer elapsed: auto-inject continuation prompt
                sess_state.pop("rl_retry_at", None)
                sess_state["rl_retries"] = rl_retries + 1
                retry_prompt = "Continue from where you left off."
                if _tg_hook("inject_live_reply", inject_live_reply)(session, retry_prompt):
                    _tg_hook("_arm_live_followup", lambda *a, **k: False)(sess_state, retry_prompt)
                    _tg_hook("_set_topic_phase", _set_topic_phase)(session, sess_state, "⏳", "vibing")
                    _tg_hook("_fleet_log", _fleet_log)(f"rate-limit auto-retry injected session={session} attempt={rl_retries + 1}/{max_rl_retries}")
                    continue

        awaiting_init = False
        try:
            from fleet.notify import is_awaiting_initial_prompt

            awaiting_init = bool(is_awaiting_initial_prompt(session))
        except Exception:
            awaiting_init = False
        if (
            awaiting_init
            and cur_user_turns <= 0
            and not init_prompt
            and not tg_prompt
            and not sess_state.get("await_assistant")
        ):
            sess_state.pop("idle_since", None)
            continue

        if (
            _is_goose_session(session, pane_txt)
            and pane_idle
            and not telemetry.get("last_msg")
            and last_role != "assistant"
        ):
            scraped_answer = extract_pane_answer(pane_txt, prompt=user_prompt, engine=eng_hint)
            if scraped_answer and not _is_prompt_echo(scraped_answer, user_prompt):
                last_role = "assistant"
                telemetry["last_role"] = "assistant"
                telemetry["last_msg"] = scraped_answer
                telemetry["turn_bubbles"] = [scraped_answer]
                if cur_user_turns <= 0:
                    telemetry["user_turns"] = 1
                    cur_user_turns = 1
        idle = (last_role == "assistant") and pane_idle
        body_now = str(telemetry.get("last_msg") or "")
        # If awaiting a newly injected turn, wait until user_turns advances past armed_user_turns (when armed_user_turns > 0)
        armed_ut = sess_state.get("armed_user_turns")
        turn_not_advanced = bool(
            sess_state.get("await_assistant")
            and armed_ut is not None
            and int(armed_ut) > 0
            and cur_user_turns <= int(armed_ut)
        )
        if sess_state.get("await_assistant") and (
            not idle or _is_prompt_echo(body_now, user_prompt) or not body_now.strip() or turn_not_advanced
        ):
            armed_at = float(sess_state.get("armed_at") or 0.0)
            if pane_idle and armed_at > 0 and (ts - armed_at) > 15.0 and sess_state.get("pending_followups"):
                sess_state.pop("await_assistant", None)
                _tg_hook("_flush_pending_followup", lambda *a, **k: False)(session, sess_state, str(telemetry.get("sha") or ""))
            sess_state.pop("idle_since", None)
            _busy_tick(session, sess_state, telemetry, pane_txt, user_prompt, ts)
            continue
        if sess_state.get("await_assistant") and idle and not _is_prompt_echo(body_now, user_prompt) and not turn_not_advanced:
            sess_state.pop("await_assistant", None)

        if not idle:
            sess_state.pop("idle_since", None)
            _busy_tick(session, sess_state, telemetry, pane_txt, user_prompt, ts)
            continue

        fp = fingerprint_turn(telemetry)
        force_ready = False
        if sess_state.get("await_change_from") == fp:
            if sess_state.get("notified_fp") != fp:
                force_ready = True
                sess_state.pop("await_change_from", None)
            else:
                _emit_processing_feedback(session, sess_state, ts)
                continue
        else:
            sess_state.pop("await_change_from", None)

        if sess_state.get("fp") != fp:
            sess_state["fp"] = fp
            sess_state["idle_since"] = ts

        if sess_state.get("idle_since") is None:
            sess_state["idle_since"] = ts

        still_writing = _transcript_still_writing(telemetry, ts)
        in_grace = (ts - float(sess_state["idle_since"])) < float(idle_grace)
        if (in_grace or still_writing) and not force_ready:
            _emit_processing_feedback(session, sess_state, ts)
            continue

        if sess_state.get("notified_fp") == fp:
            _tg_hook("_flush_pending_followup", lambda *a, **k: False)(session, sess_state, str(telemetry.get("sha") or ""))
            continue

        from fleet.cards import is_usable_turn_text as _usable_turn
        from fleet.state import outbox_has, ready_outbox_id

        ready_body = str(telemetry.get("last_msg") or "")
        if not _usable_turn(ready_body) or _is_prompt_echo(ready_body, user_prompt):
            _emit_processing_feedback(session, sess_state, ts)
            continue

        ready_id = ready_outbox_id(telemetry)
        if outbox_has(session, ready_id):
            sess_state["notified_fp"] = fp
            _tg_hook("_flush_pending_followup", lambda *a, **k: False)(session, sess_state, str(telemetry.get("sha") or ""))
            continue

        try:
            _flush_unposted_milestones_before_ready(session, sess_state, telemetry, user_prompt)
        except Exception:
            pass
        sess_state.pop("topic_working_icon", None)
        sess_state.pop("topic_phase", None)
        if _tg_hook("_notify_turn", _notify_turn)(session, telemetry):
            sess_state["notified_fp"] = fp
            notified.append(session)
        _tg_hook("_flush_pending_followup", lambda *a, **k: False)(session, sess_state, str(telemetry.get("sha") or ""))

    for stale in list(state.keys()):
        if stale not in seen:
            state.pop(stale, None)

    return notified


def _same_turn_answer(transcript: str, scraped: str) -> bool:
    """True when pane scrape is the TUI rendering of the same markdown transcript turn."""

    def norm(value: str) -> str:
        compact = re.sub(r"[*_`#>\[\]()]+", "", value or "")
        return re.sub(r"\s+", " ", compact).strip().lower()

    left = norm(transcript)
    right = norm(scraped)
    if not left or not right:
        return False
    return right[-160:] in left or left[-160:] in right


