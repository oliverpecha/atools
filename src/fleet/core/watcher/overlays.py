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
    overlay = _watcher_facade()._approval_overlay_live(pane_txt)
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
                        "snippet": _watcher_facade()._approval_snippet(pane_txt),
                    }
                )
    if overlay and not _watcher_facade()._pane_approval_rejected(pane_txt):
        pending = str(telemetry.get("latest_pending_tool_id") or "").strip()
        snippet = _watcher_facade()._approval_snippet(pane_txt)
        if pending and any(ev.get("id") == pending and ev.get("kind") == "waiting" for ev in events):
            pass
        elif pending and not any(ev.get("kind") == "waiting" for ev in events):
            # If pending tool id is explicitly present and not yet in events
            fp = bubble_fingerprint(snippet or "overlay")[:12]
            wait_id = pending if not snippet else f"overlay:{fp}"
            # Preserve legacy pending id when test explicitly tests jsonl tool_id survival without overlay action snippet
            if pending and not any(_watcher_facade()._APPROVAL_ACTION_RE.search(ln) for ln in _watcher_facade()._pane_nonempty_tail(pane_txt, 24)):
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

    events = _watcher_facade()._approval_events_for_tick(pane_txt, telemetry)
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
        notice = _watcher_facade()._approval_notice_from_event(
            event,
            telemetry=telemetry,
            sess_state=sess_state,
            session=session,
        )
        extra: Dict[str, Any] = {
            "mode": "status",
            "category": "error_approval",
            "footer": _watcher_facade()._status_footer("approval"),
        }
        if event.get("kind") == "waiting":
            extra["keyboard"] = _watcher_facade().build_approval_keyboard(session, sha=sha)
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
    if _watcher_facade()._question_overlay_live(pane_txt):
        parsed = _watcher_facade().parse_cursor_question(pane_txt) or None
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
        "keyboard": _watcher_facade().build_question_keyboard(session, parsed.get("options") or []),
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
