"""arouter fleet daemon: 2s turn watcher + Telegram control plane (WI-TOOLS-18).

Pane scrape still uses bottom-up extraction (WI-TOOLS-17): scan upward from
'-> Add a follow-up', stop at the last tool/diff block, and drop TUI chrome.

WI-TOOLS-18:
1. Mirror CLI/SSH user prompts ('👤 <prompt>') into the session topic.
2. Deduplicate Telegram-typed prompts (react ⚡ / 🔥 instead of echoing).
3. Dedicated Forum Topic icons (⏳ working -> 🟢 ready -> 🏁 finished) and
   typing indicators only inside per-session topics, not the shared chat.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from router.process import (
    get_running_sessions,
    kill_session,
    list_active_tmux_sessions,
    read_exit_code,
)
from router.fleet.pane import (
    BasePaneAdapter,
    CursorPaneAdapter,
    GenericPaneAdapter,
    GoosePaneAdapter,
    _ACTIVE_STATUS_WORDS,
    _ACTIVITY_SUMMARY_RE,
    _APPROVAL_ACTION_RE,
    _APPROVAL_CODEISH_RE,
    _APPROVAL_REJECT_RE,
    _APPROVAL_WAIT_RE,
    _BRAILLE_RE,
    _CHROME_DROP_RE,
    _FOLLOWUPS_PANEL_RE,
    _HARD_SPEND_CAP_EXHAUSTED_RE,
    _IDLE_HINTS,
    _PANE_ERROR_LINE_RE,
    _RATE_LIMIT_BACKOFF_SCHEDULE,
    _RATE_LIMIT_RETRYABLE_RE,
    _RUNNING_HUD_RE,
    _SPINNER_CHARS,
    _TOOL_BOUNDARY_RE,
    _TOOL_TRACE_RE,
    _approval_overlay_live,
    _approval_snippet,
    _auto_approve_overlays_enabled,
    _followup_composer_visible,
    _followups_panel_open,
    _hud_looks_busy,
    _is_followup_or_prompt_line,
    _is_retryable_rate_limit_error,
    _line_has_active_status_word,
    _line_is_user_prompt,
    _pane_approval_rejected,
    _pane_chrome_excerpt,
    _pane_needs_approval,
    _pane_nonempty_tail,
    _pane_progress_line,
    _pane_since_prompt,
    build_approval_keyboard,
    composer_draft_from_pane,
    composer_ready_for_inject,
    composer_ready_for_steer,
    extract_pane_answer,
    extract_pane_error,
    get_pane_adapter,
    pane_looks_idle_at_followup,
)
from router.fleet.reconciler import (
    reconcile_forum_topics,
    reconcile_inbound_topic,
)
from router.fleet.supervisor import (
    FLEET_SESSION_NAME,
    FLEET_UNIT,
    _atools_root,
    _daemon_running,
    _fleet_log,
    _fleet_log_path,
    _fleet_path_env,
    _fleet_unit_path,
    _start_fleet_tmux,
    _systemctl_user,
    _write_fleet_unit,
    fleet_status,
    start_fleet,
    stop_fleet,
)
from router.fleet.watcher import (
    _RATE_LIMIT_BACKOFF_SCHEDULE,
    _WATCH_STATE,
    _approval_events_for_tick,
    _approval_notice_from_event,
    _auto_approve_overlays_enabled,
    _busy_tick,
    _emit_approval_status,
    _emit_kind_feedback,
    _emit_pane_chrome,
    _emit_plan_status,
    _emit_processing_feedback,
    _emit_status_card,
    _emit_typing,
    _get_telemetry,
    _is_goose_session,
    _is_prompt_echo,
    _mirror_user_prompt,
    _notify_turn,
    _plan_excerpt,
    _same_turn_answer,
    _session_engine,
    _set_topic_phase,
    _status_footer,
    _transcript_still_writing,
    _turn_bubbles_from_telemetry,
    fingerprint_turn,
    is_usable_turn_text,
    watch_turns_once,
)
from router.fleet.tmux_io import (
    _clear_stale_composer_draft,
    _descendant_cmds,
    _dismiss_followups_panel,
    _proc_cmdline,
    _session_alive_for_inject,
    _tmux_send_hex,
    _unstall_approval_prompt,
    capture_pane,
    clear_live_composer,
    inject_live_reply,
    inject_steer_reply,
    tmux_session_attached,
)



_IDLE_HINTS = (
    "follow-up",
    "add a follow-up",
    "auto-review",
    "enter to send",
)

_HEADER_RE = re.compile(r"\[\s*([^|\]]+?)(?:\s*\|\s*([^\]]+?))?\s*\]")
# Footer identity: "🟢 Ready · turn 1 · grok-4.6 · tg-message_edit · 5c8ba4c3"
_FOOTER_ID_RE = re.compile(
    r"·\s*([A-Za-z][A-Za-z0-9._-]{1,80})\s*·\s*([0-9a-fA-F]{7,40})\s*$"
)

def parse_session_sha_header(text: str) -> tuple[Optional[str], Optional[str]]:
    """
    Extract (session_name, sha) from:
    1. Standard bracket headers: [session | sha]
    2. Shared topic card footers: · <session> · <sha>
    """
    if not text:
        return None, None
    s = str(text)
    # 1. Bracket style [session | sha]
    m = re.search(r"\[\s*[*`]*([A-Za-z0-9._-]+)[*`]*\s*\|\s*[*`]*([A-Za-z0-9_-]{6,64})[*`]*\s*\]", s)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    # 2. Topic footer style (· <session> · <sha>)
    m2 = re.search(r"·\s*([A-Za-z][A-Za-z0-9._-]{1,80})\s*·\s*([0-9a-fA-F]{7,40})", s)
    if m2:
        return m2.group(1).strip(), m2.group(2).strip()
    return None, None




def spawn_resume_reply(sha: str, text: str, full_id: str | None = None) -> bool:
    if not text:
        return False
    resolved = full_id
    if not resolved:
        tel = _get_telemetry(sha)
        resolved = tel.get("full_id") or sha
    if not resolved or resolved == "-":
        return False

    work_dir = "/root/atools"
    try:
        seen_keys = []
        for cand in (full_id, resolved, sha):
            c = str(cand or "").strip()
            if c and c != "-" and c not in seen_keys:
                seen_keys.append(c)
        found_cwd = ""
        for cand in seen_keys:
            tel = _get_telemetry(cand)
            cwd = str(tel.get("cwd") or tel.get("workspace") or "").strip()
            if cwd and os.path.isdir(cwd):
                found_cwd = cwd
                break
        if not found_cwd:
            from sessions.storage import find_canonical_session
            for cand in seen_keys:
                meta = find_canonical_session(cand, allow_latest_for_label=True) or {}
                cwd = str(meta.get("cwd") or meta.get("workspace") or "").strip()
                if cwd and os.path.isdir(cwd):
                    found_cwd = cwd
                    break
        if found_cwd:
            work_dir = found_cwd
    except Exception:
        pass

    try:
        from router.process import RESUME_WATCHDOG_DEFAULT, resume_tracked_session

        rc = resume_tracked_session(
            str(resolved),
            followup=text,
            watchdog=RESUME_WATCHDOG_DEFAULT,
            detach=True,
            cwd=work_dir,
        )
        return rc == 0
    except Exception:
        return False


def _arm_live_followup(sess_state: Dict[str, Any], text: str) -> None:
    sess_state["await_assistant"] = True
    sess_state["armed_at"] = time.time()
    # Keep plan/approval fingerprints so leftover pane/JSONL is not replayed.
    sess_state["await_change_from"] = sess_state.get("fp") or sess_state.get("notified_fp") or "pending"
    sess_state["armed_user_turns"] = int(sess_state.get("last_seen_user_turns") or 0)
    sess_state.pop("idle_since", None)
    sess_state["last_tg_user_prompt"] = text.strip()


def _pending_path(session: str) -> Path:
    from router.notify import _session_meta_dir
    return _session_meta_dir() / f"{session}.pending_followups"


def _save_pending(session: str, sess_state: Dict[str, Any]) -> None:
    path = _pending_path(session)
    q = sess_state.get("pending_followups")
    items = [str(x).strip() for x in q] if isinstance(q, list) else []
    items = [x for x in items if x]
    try:
        if not items:
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(items), encoding="utf-8")
    except Exception:
        pass


def _hydrate_pending(session: str, sess_state: Dict[str, Any]) -> None:
    if sess_state.get("pending_loaded"):
        return
    sess_state["pending_loaded"] = True
    if sess_state.get("pending_followups"):
        return
    try:
        raw = json.loads(_pending_path(session).read_text(encoding="utf-8"))
    except Exception:
        return
    if isinstance(raw, list):
        sess_state["pending_followups"] = [str(x).strip() for x in raw if str(x).strip()]


def _queue_followup(sess_state: Dict[str, Any], text: str, session: str = "") -> None:
    """Queue one Telegram follow-up. Never concatenate with earlier drafts."""
    payload = (text or "").strip()
    if not payload:
        return
    q = sess_state.setdefault("pending_followups", [])
    if not isinstance(q, list):
        q = []
        sess_state["pending_followups"] = q
    if not q or q[-1] != payload:
        q.append(payload)
    sess_state.pop("pending_followup", None)
    if session:
        _save_pending(session, sess_state)


def _flush_pending_followup(session: str, sess_state: Dict[str, Any], sha: str = "") -> bool:
    q = sess_state.get("pending_followups")
    if not isinstance(q, list) or not q:
        legacy = str(sess_state.get("pending_followup") or "").strip()
        sess_state.pop("pending_followup", None)
        if not legacy:
            return False
        q = [legacy]
        sess_state["pending_followups"] = q
    pending = str(q[0] or "").strip()
    if not pending:
        q.pop(0)
        _save_pending(session, sess_state)
        return False
    # Never type into a busy / soft tool-gap pane — that chains Telegram text
    # into Cursor's steer queue instead of a real user turn.
    try:
        pane_txt = capture_pane(session)
    except Exception:
        pane_txt = ""
    if not (composer_ready_for_inject(pane_txt) or (_is_goose_session(session, pane_txt) and pane_looks_idle_at_followup(pane_txt))):
        return False
    if not inject_live_reply(session, pending):
        return False
    q.pop(0)
    if not q:
        sess_state.pop("pending_followups", None)
    _save_pending(session, sess_state)
    _arm_live_followup(sess_state, pending)
    return True


def handle_swipe_reply(session_name: str, sha: str, text: str, message_id: Optional[int] = None) -> str:
    """Swipe-to-Reply or Forum Thread Reply: live inject or resume spawn."""
    if _session_alive_for_inject(session_name):
        sess_state = _WATCH_STATE.setdefault(session_name, {})
        _hydrate_pending(session_name, sess_state)
        sess_state["last_tg_user_prompt"] = text.strip()
        try:
            from router.notify import remember_user_prompt

            remember_user_prompt(session_name, text)
        except Exception:
            pass
        _set_topic_phase(session_name, sess_state, "⏳", "Processing")
        pane_txt = capture_pane(session_name)
        if _is_goose_session(session_name, pane_txt):
            busy = not pane_looks_idle_at_followup(pane_txt)
        else:
            busy = not composer_ready_for_inject(pane_txt)
        if busy:
            if composer_ready_for_steer(pane_txt) and inject_steer_reply(session_name, text):
                _arm_live_followup(sess_state, text)
                try:
                    from router.notify import react_to_message, send_chat_action

                    if message_id:
                        react_to_message(message_id, emoji="⚡")
                    send_chat_action(session_name, action="typing")
                except Exception:
                    pass
                return "steered"
            _queue_followup(sess_state, text, session=session_name)
            try:
                from router.notify import react_to_message, send_chat_action

                if message_id:
                    react_to_message(message_id, emoji="⚡")
                send_chat_action(session_name, action="typing")
            except Exception:
                pass
            return "queued"
        _arm_live_followup(sess_state, text)
        if inject_live_reply(session_name, text):
            try:
                from router.notify import react_to_message, send_chat_action

                if message_id:
                    react_to_message(message_id, emoji="⚡")
                else:
                    _send_telegram(session_name, sha, f"⚡ Sent follow-up to `{session_name}`.", extra={"mode": "spawn"})
                send_chat_action(session_name, action="typing")
            except Exception:
                pass
            return "live"
        _queue_followup(sess_state, text, session=session_name)
        return "queued"

    # Topic open but session dead/inactive → resume Cursor thread and inject.
    if session_name in list_active_tmux_sessions():
        try:
            kill_session(session_name)
        except Exception:
            pass
    target = sha if (sha and sha != "-") else session_name
    full_id = ""
    try:
        from router.notify import get_topic_record

        rec = get_topic_record(session_name) or {}
        full_id = str(rec.get("full_id") or "").strip()
    except Exception:
        full_id = ""
    resume_key = full_id or target
    if spawn_resume_reply(target, text, full_id=full_id or None):
        try:
            from router.notify import bind_resumed_topic, react_to_message, reopen_forum_topic

            if message_id:
                react_to_message(message_id, emoji="🔥")
            bound = bind_resumed_topic(session_name, resume_key)
            if not bound:
                reopen_forum_topic(session_name)
        except Exception:
            pass
        _send_telegram(
            session_name,
            sha,
            f"▶️ Resumed `{str(resume_key)[:8]}` with your follow-up.",
            extra={"mode": "spawn"},
        )
        return "resume"
    _send_telegram(
        session_name,
        sha,
        f"⚠️ Could not resume `{session_name}` — agent missing or spawn failed. Try again.",
        extra={"mode": "spawn"},
    )
    return "resume-failed"


def _send_telegram(
    session_name: str,
    sha: str,
    text: str,
    extra: Optional[Dict[str, Any]] = None,
) -> bool:
    try:
        from router.notify import send_telegram

        return bool(send_telegram(session_name, sha, text, extra=extra))
    except Exception:
        return False


def _git_diff_excerpt(session: str, sha: str, cap: int = 3500) -> str:
    cwd = "/root/atools"
    tel = _get_telemetry(session) or _get_telemetry(sha)
    cand = (tel.get("cwd") or "").strip()
    if cand and os.path.isdir(cand):
        cwd = cand
    try:
        st = subprocess.run(
            ["git", "status", "-sb"],
            capture_output=True,
            text=True,
            check=False,
            cwd=cwd,
            timeout=10,
        )
        df = subprocess.run(
            ["git", "diff", "--stat"],
            capture_output=True,
            text=True,
            check=False,
            cwd=cwd,
            timeout=15,
        )
        out = ((st.stdout or "").strip() + "\n\n" + (df.stdout or "").strip()).strip()
        if not out:
            out = "(working tree clean — no uncommitted changes)"
    except Exception as exc:
        out = f"(git diff failed: {exc})"
    if len(out) > cap:
        out = out[: cap - 1].rstrip() + "…"
    return out


def _session_log_excerpt(session: str, sha: str, limit: int = 3200) -> str:
    parts: List[str] = []
    try:
        from sessions.reader import get_session_completion_and_sha, get_session_turn_telemetry

        tel = get_session_turn_telemetry(session) or {}
        last = str(tel.get("last_msg") or "").strip()
        if last:
            parts.append(last)
        else:
            target = sha if sha and sha not in ("-", "") else session
            _, msg = get_session_completion_and_sha(target)
            if msg:
                parts.append(str(msg).strip())
    except Exception:
        pass
    try:
        from core.terminal import _ANSI_ALL_RE
        from router.process import get_log_path

        log_p = get_log_path(session)
        if log_p.is_file():
            raw = _ANSI_ALL_RE.sub("", log_p.read_text(encoding="utf-8", errors="replace"))
            tail = raw[-limit:] if len(raw) > limit else raw
            if tail.strip():
                parts.append(tail.strip())
    except Exception:
        pass
    body = "\n\n".join(p for p in parts if p).strip()
    if not body:
        return f"(no log available for `{session}`)"
    if len(body) > limit:
        return body[-limit:].lstrip()
    return body


def _format_session_age(seconds: float) -> str:
    dt = max(0.0, float(seconds))
    if dt < 3600:
        return f"{int(dt // 60)}m"
    if dt < 86400:
        return f"{dt / 3600:.1f}h"
    return f"{dt / 86400:.1f}d"


def _sessions_all_text() -> str:
    from router.notify import load_topics_registry, session_last_activity_ts
    from router.process import load_session_metadata

    now_ts = time.time()
    rows: List[Tuple[float, str]] = []
    seen: set[str] = set()

    try:
        running = get_running_sessions()
    except Exception:
        running = []
    running_names: set[str] = set()
    for entry in running:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("session") or entry.get("name") or "")
        if not name or name == FLEET_SESSION_NAME:
            continue
        running_names.add(name)
        sha = str(entry.get("sha") or "-")[:8]
        model = str(entry.get("model") or "-")
        elapsed = str(entry.get("elapsed") or "")
        age = elapsed or _format_session_age(now_ts - session_last_activity_ts(name))
        rows.append((now_ts, f"🟢 `{name}` · {sha} · {model} · {age}"))
        seen.add(name)

    topics = (load_topics_registry().get("topics") or {})
    for name, rec in topics.items():
        if not isinstance(rec, dict):
            continue
        session = str(rec.get("session") or name)
        if not session or session == FLEET_SESSION_NAME or session in seen:
            continue
        st = str(rec.get("state") or "")
        icon = "🟢" if st in ("working", "ready") else ("🧹" if st == "purged" else "🏁")
        sha = str(rec.get("sha") or "-")[:8]
        model = "-"
        try:
            meta = load_session_metadata(session) or {}
            model = str(meta.get("model") or "-")
        except Exception:
            model = "-"
        try:
            ref = float(rec.get("last_active_at") or rec.get("closed_at") or rec.get("created_at") or 0.0)
        except (TypeError, ValueError):
            ref = 0.0
        activity = session_last_activity_ts(session)
        sort_ts = max(ref, activity)
        age = _format_session_age(now_ts - sort_ts if sort_ts else 0.0)
        rows.append((sort_ts, f"{icon} `{session}` · {sha} · {model} · {age}"))
        seen.add(session)

    meta_dir = None
    try:
        from router.notify import _session_meta_dir

        meta_dir = _session_meta_dir()
    except Exception:
        meta_dir = None
    if meta_dir is not None and meta_dir.is_dir():
        for p in meta_dir.glob("*.json"):
            session = p.name[: -len(".json")]
            if not session or session == FLEET_SESSION_NAME or session in seen or session.endswith(".topics"):
                continue
            if session == "arouter-fleet.topics":
                continue
            try:
                meta = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            sha = str(meta.get("chat_id") or meta.get("sha") or "-")[:8]
            model = str(meta.get("model") or "-")
            try:
                sort_ts = float(p.stat().st_mtime)
            except Exception:
                sort_ts = 0.0
            icon = "🏁"
            age = _format_session_age(now_ts - sort_ts if sort_ts else 0.0)
            rows.append((sort_ts, f"{icon} `{session}` · {sha} · {model} · {age}"))
            seen.add(session)

    rows.sort(key=lambda item: item[0], reverse=True)
    lines = [item[1] for item in rows[:15]]
    if not lines:
        return "😴 No sessions recorded."
    return "📋 All Sessions\n" + "\n".join(lines)



def handle_approval_callback(session_name: str, action: str, message_id: Optional[int] = None) -> str:
    """Executes y, tab, or n on a live Cursor DecisionSurface from Telegram callback."""
    pane = capture_pane(session_name)
    from router.notify import edit_telegram_reply_markup
    if _followup_composer_visible(pane) or not _approval_overlay_live(pane):
        if message_id:
            edit_telegram_reply_markup(message_id, keyboard=[])
        return "approval:already_resolved"

    act = (action or "").strip().lower()
    if act == "y":
        _tmux_send_hex(session_name, ["79"])
    elif act == "tab":
        _tmux_send_hex(session_name, ["09"])
    elif act == "n":
        _tmux_send_hex(session_name, ["6e"])
        time.sleep(0.12)
        after_pane = capture_pane(session_name)
        if "tell the agent what to do instead" in (after_pane or "").lower():
            _tmux_send_hex(session_name, ["0d"])

    if message_id:
        edit_telegram_reply_markup(message_id, keyboard=[])
    _WATCH_STATE.get(session_name, {}).pop("approval_notice_open", None)
    return f"approval:{act}"

def handle_callback(data: str, message_id: Optional[int] = None) -> str:
    raw = (data or "").strip()
    if not raw:
        return "unknown"

    if raw == "sessions:all" or raw.startswith("sessions:"):
        _send_telegram(FLEET_SESSION_NAME, "-", _sessions_all_text(), extra={"mode": "ps"})
        return "sessions"

    if raw.startswith("maxturns:"):
        parts = raw.split(":", 2)
        if len(parts) == 3:
            _, act, sess = parts
            if act == "yes" and sess:
                from router.notify import edit_telegram_reply_markup
                tel = _get_telemetry(sess)
                sha = str(tel.get("sha") or "-")
                res = handle_swipe_reply(sess, sha, "Yes", message_id=message_id)
                if message_id:
                    edit_telegram_reply_markup(message_id, keyboard=[])
                return f"maxturns:{res}"

    if raw.startswith("appr:"):
        parts = raw.split(":", 2)
        if len(parts) == 3:
            _, act, sess = parts
            return handle_approval_callback(sess, act, message_id=message_id)

    if raw.startswith("reopen:"):
        rest = raw[7:]
        parts = rest.split(":", 1)
        session = (parts[0] or "").strip()
        sha = (parts[1] if len(parts) > 1 else "-") or "-"
        if session:
            try:
                from router.notify import get_or_create_forum_topic, upsert_topic_record

                upsert_topic_record(
                    session,
                    state="working",
                    closed_at=None,
                    last_active_at=time.time(),
                    thread_id=0,
                )
                get_or_create_forum_topic(session)
                body = _session_log_excerpt(session, sha)
                _send_telegram(
                    session,
                    sha,
                    body,
                    extra={"mode": "turn", "footer": f"🔄 Reopened · {session}"},
                )
                running = {
                    str(e.get("session") or e.get("name") or "")
                    for e in (get_running_sessions() or [])
                    if isinstance(e, dict)
                }
                if session not in running:
                    spawn_resume_reply(sha if sha != "-" else session, "Continue session — reopened from Telegram.")
            except Exception:
                pass
        return "reopen"

    if raw.startswith("log:"):
        rest = raw[4:]
        parts = rest.split(":", 1)
        session = (parts[0] or "").strip()
        sha = (parts[1] if len(parts) > 1 else "-") or "-"
        if session:
            try:
                from router.notify import build_purged_topic_keyboard

                excerpt = _session_log_excerpt(session, sha)
                _send_telegram(
                    FLEET_SESSION_NAME,
                    sha,
                    f"📜 Log for `{session}`:\n\n{excerpt}",
                    extra={"mode": "system", "keyboard": build_purged_topic_keyboard(session, sha)},
                )
            except Exception:
                pass
        return "log"

    if raw == "ps:refresh":
        handle_slash("ps", "")
        return "ps"

    if raw.startswith("screen:"):
        rest = raw[7:]
        parts = rest.split(":", 1)
        session = parts[0] if parts else ""
        sha = parts[1] if len(parts) > 1 else "-"
        pane = capture_pane(session)
        ans = extract_pane_answer(pane) or (pane.strip()[-1800:] if pane else "(session pane no longer active)")
        _send_telegram(
            session or "fleet",
            sha,
            ans,
            extra={"mode": "turn", "footer": f"📺 Live Screen Snapshot · {session}"},
        )
        return "screen"

    if raw.startswith("diff:"):
        rest = raw[5:]
        parts = rest.split(":", 1)
        session = parts[0] if parts else ""
        sha = parts[1] if len(parts) > 1 else ""
        body = _git_diff_excerpt(session, sha)
        _send_telegram(
            session or "fleet",
            sha or "-",
            body,
            extra={"mode": "turn", "footer": f"📊 Git Status & Diff · {session}"},
        )
        return "diff"

    if raw.startswith("tools:"):
        rest = raw[6:]
        parts = rest.split(":", 1)
        session = parts[0] if parts else ""
        sha = parts[1] if len(parts) > 1 else ""
        tel = _get_telemetry(session) or _get_telemetry(sha)
        tools = tel.get("recent_tools") or []
        tools_s = ", ".join(str(t) for t in tools) if isinstance(tools, list) and tools else "(no tool calls recorded)"
        _send_telegram(
            session or "fleet",
            sha or "-",
            f"🛠 Tools executed in this session:\n{tools_s}",
            extra={"mode": "turn", "telemetry": tel},
        )
        return "tools"

    if raw.startswith("kill:"):
        session = raw[5:].strip()
        if session:
            try:
                kill_session(session)
                from router.notify import close_forum_topic
                # close_forum_topic permanently disabled
                _send_telegram(FLEET_SESSION_NAME, "-", f"🛑 Terminated session `{session}`.", extra={"mode": "system"})
            except Exception:
                pass
        return "kill"

    if raw.startswith("keep:"):
        session = raw[5:].strip()
        if session:
            try:
                from router.notify import set_topic_keep

                set_topic_keep(session)
                rec_keep = False
                try:
                    from router.notify import get_topic_record

                    rec_keep = bool((get_topic_record(session) or {}).get("keep"))
                except Exception:
                    rec_keep = False
                flag = "📌 saved" if rec_keep else "unpinned"
                _send_telegram(
                    FLEET_SESSION_NAME,
                    "-",
                    f"{flag}: `{session}`",
                    extra={"mode": "system"},
                )
            except Exception:
                pass
        return "keep"

    if raw.startswith("deltopic:"):
        session = raw[9:].strip()
        if session:
            try:
                from router.notify import delete_forum_topic

                delete_forum_topic(session)
                _send_telegram(
                    FLEET_SESSION_NAME,
                    "-",
                    f"🗑 Deleted topic `{session}`.",
                    extra={"mode": "system"},
                )
            except Exception:
                pass
        return "deltopic"

    return "unknown"


def _resolve_tier_cmd(tier: str, name: str, prompt: str) -> List[str]:
    wrapper = {"cheap": "acheap", "balanced": "abalanced", "smart": "asmart"}.get(tier, "")
    if wrapper:
        path = shutil.which(wrapper) or f"/root/atools/bin/{wrapper}"
        if os.path.exists(path):
            return [path, "--detach", "--name", name, prompt]
    arouter = shutil.which("arouter") or "/root/atools/bin/arouter"
    return [arouter, "--detach", "--name", name, tier, prompt]


def handle_slash(
    command: str,
    args: str,
    message_id: Optional[int] = None,
    thread_id: Optional[int] = None,
) -> str:
    cmd = (command or "").strip().lstrip("/").split("@", 1)[0].lower()
    arg = (args or "").strip()

    if cmd in ("clear", "cls"):
        from router.notify import (
            clear_forum_topic_messages,
            delete_telegram_message,
            resolve_session_by_topic,
            schedule_telegram_message_delete,
        )
        target_sess = FLEET_SESSION_NAME
        if isinstance(thread_id, int) and thread_id > 1:
            resolved = resolve_session_by_topic(thread_id)
            if resolved:
                target_sess = resolved
        extra_ids = [int(message_id)] if isinstance(message_id, int) and message_id > 0 else []
        deleted = clear_forum_topic_messages(target_sess, extra_ids=extra_ids)
        if isinstance(message_id, int) and message_id > 0:
            try:
                delete_telegram_message(int(message_id))
            except Exception:
                pass
        return f"clear: {deleted}"

    if cmd in ("delete-all-topics", "delete_all_topics", "deletealltopics", "nuke_topics", "cleartopics"):
        from router.notify import delete_all_forum_topics, delete_telegram_message
        if isinstance(message_id, int) and message_id > 0:
            try:
                delete_telegram_message(int(message_id))
            except Exception:
                pass
        deleted_tids = delete_all_forum_topics(include_kept=True)
        _send_telegram(
            FLEET_SESSION_NAME,
            "-",
            f"🧹 Deleted {len(deleted_tids)} forum topic(s).",
            extra={"mode": "system"},
        )
        return f"delete_all_topics: {len(deleted_tids)}"

    if cmd in ("ps", "sessions"):
        try:
            sessions = get_running_sessions()
        except Exception:
            sessions = []
        if not sessions:
            text = "😴 No active arouter sessions running."
        else:
            lines = [f"🟢 Active Sessions ({len(sessions)}):"]
            for s in sessions:
                lines.append(
                    f"• {s.get('session', '-')} ({s.get('tier', '-')} · {s.get('model', '-')} · {s.get('elapsed', '-')})"
                )
            text = "\n".join(lines)
        _send_telegram(FLEET_SESSION_NAME, "-", text, extra={"mode": "ps"})
        return f"ps: {len(sessions)} sessions"

    if cmd in ("cheap", "balanced", "smart"):
        if not arg:
            _send_telegram(FLEET_SESSION_NAME, "-", f"Usage: /{cmd} <prompt>", extra={"mode": "system"})
            return f"usage: /{cmd} <prompt>"
        name = f"tg-{cmd}-{int(time.time())}"
        argv = _resolve_tier_cmd(cmd, name, arg)
        try:
            res = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            if res.returncode == 0:
                # Record user prompt in state & user_stamp so the initial prompt shows once at the top of the new topic
                sess_state = _WATCH_STATE.setdefault(name, {})
                sess_state["last_tg_user_prompt"] = arg
                from router.notify import remember_user_prompt, send_chat_action

                remember_user_prompt(name, arg)
                _send_telegram(
                    name,
                    "-",
                    f"👤 {arg}",
                    extra={
                        "mode": "spawn",
                        "footer": f"⏳ Working · {cmd} · {name}",
                    },
                )
                send_chat_action(name, action="typing")
                return f"spawned {cmd}:{name}"
            err = (res.stderr or res.stdout or "").strip().splitlines()
            hint = err[-1] if err else f"exit {res.returncode}"
            _send_telegram(FLEET_SESSION_NAME, "-", f"⚠️ Failed to spawn {name}: {hint}", extra={"mode": "system"})
            return f"spawn failed {cmd}:{name}: {hint}"
        except Exception as exc:
            return f"spawn failed {cmd}:{name}: {exc}"

    if cmd == "topics":
        try:
            from router.notify import load_topics_registry

            topics = (load_topics_registry().get("topics") or {})
        except Exception:
            topics = {}
        now_ts = time.time()
        open_lines: List[str] = []
        closed_lines: List[str] = []
        for name in sorted(topics, key=lambda n: str(n)):
            rec = topics.get(name)
            if not isinstance(rec, dict):
                continue
            st = str(rec.get("state") or "?")
            if st == "purged":
                continue
            keep = " 📌" if rec.get("keep") else ""
            ref = rec.get("last_active_at") or rec.get("closed_at") or rec.get("created_at") or 0
            try:
                dt = max(0.0, now_ts - float(ref))
            except (TypeError, ValueError):
                dt = 0.0
            if dt < 3600:
                age = f"{int(dt // 60)}m"
            elif dt < 86400:
                age = f"{dt / 3600:.1f}h"
            else:
                age = f"{dt / 86400:.1f}d"
            line = f"• {name} [{st}]{keep} · {age}"
            if st in ("working", "ready"):
                open_lines.append(line)
            else:
                closed_lines.append(line)
        parts = ["📂 Forum Topics", "Open:"]
        parts.extend(open_lines or ["(none)"])
        parts.append("Closed:")
        parts.extend(closed_lines or ["(none)"])
        _send_telegram(FLEET_SESSION_NAME, "-", "\n".join(parts), extra={"mode": "system"})
        return "topics"

    if cmd in ("garbage-collector", "garbage_collector", "gc", "gctopics"):
        try:
            summary = reconcile_forum_topics()
        except Exception as exc:
            _send_telegram(FLEET_SESSION_NAME, "-", f"⚠️ Garbage Collector failed: {exc}", extra={"mode": "system"})
            return "garbage-collector failed"
        text = (
            f"♻️ Garbage Collector: closed {len(summary.get('closed') or [])}, "
            f"purged {len(summary.get('purged') or [])}, "
            f"reopened {len(summary.get('reopened') or [])}"
        )
        _send_telegram(FLEET_SESSION_NAME, "-", text, extra={"mode": "system"})
        return "garbage-collector"

    if cmd == "kill":
        session = arg.split()[0] if arg else ""
        if not session:
            _send_telegram(FLEET_SESSION_NAME, "-", "Usage: /kill <session>", extra={"mode": "system"})
            return "usage: /kill <session>"
        try:
            code = kill_session(session)
            from router.notify import close_forum_topic
            # close_forum_topic permanently disabled
        except Exception as exc:
            return f"kill failed: {exc}"
        msg = f"🛑 Killed `{session}`" if code == 0 else f"⚠️ Kill status {code}: `{session}`"
        _send_telegram(FLEET_SESSION_NAME, "-", msg, extra={"mode": "system"})
        return f"killed {session}" if code == 0 else f"kill status {code}: {session}"

    return f"unknown command: /{cmd}"


def _configured_chat_id() -> Optional[str]:
    try:
        from router.notify import _load_notify_cfg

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
        from router.notify import _load_notify_cfg

        cfg = _load_notify_cfg() or {}
        tg = cfg.get("telegram") or {}
        if not isinstance(tg, dict):
            return ""
        return str(tg.get("bot_token") or tg.get("token") or "").strip()
    except Exception:
        return ""


def _answer_callback_query(callback_query_id: str) -> None:
    token = _tg_token()
    if not token or not callback_query_id:
        return
    url = f"https://api.telegram.org/bot{token}/answerCallbackQuery"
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

    expected = _configured_chat_id()

    cb = update.get("callback_query")
    if isinstance(cb, dict):
        msg = cb.get("message") or {}
        chat = (msg.get("chat") or {}) if isinstance(msg, dict) else {}
        chat_id = chat.get("id")
        if expected is not None and str(chat_id) != expected:
            return "ignored"
        data = cb.get("data") or ""
        cb_msg_id = msg.get("message_id") if isinstance(msg, dict) else None
        label = handle_callback(str(data), message_id=cb_msg_id if isinstance(cb_msg_id, int) else None)
        _answer_callback_query(str(cb.get("id") or ""))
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
            reconcile_inbound_topic(message, chat_id)
        except Exception:
            pass
    if isinstance(msg_id, int) and msg_id > 0 and (thread_id is None or int(thread_id or 0) <= 1):
        try:
            from router.notify import remember_topic_message
            remember_topic_message(FLEET_SESSION_NAME, msg_id, thread_id=0)
        except Exception:
            pass
    text = message.get("text") or message.get("caption") or ""
    if isinstance(text, str) and text.startswith("/"):
        parts = text.split(maxsplit=1)
        command = parts[0]
        args = parts[1] if len(parts) > 1 else ""
        return handle_slash(
            command,
            args,
            message_id=msg_id if isinstance(msg_id, int) else None,
            thread_id=thread_id if isinstance(thread_id, int) else None,
        )

    # 1. Forum Topic Thread Routing (if inside a dedicated session topic, route directly!)
    thread_id = message.get("message_thread_id")
    if isinstance(thread_id, int) and thread_id > 0 and isinstance(text, str) and text.strip():
        from router.notify import resolve_session_by_topic
        topic_sess = resolve_session_by_topic(thread_id)
        if topic_sess:
            tel = _get_telemetry(topic_sess)
            sha = str(tel.get("sha") or "-")
            return handle_swipe_reply(topic_sess, sha, text, message_id=msg_id)

    # 2. Explicit Swipe-to-Reply
    reply_to = message.get("reply_to_message")
    if isinstance(reply_to, dict):
        header_src = reply_to.get("text") or reply_to.get("caption") or ""
        session, sha = parse_session_sha_header(str(header_src))
        if session and isinstance(text, str) and text.strip():
            return handle_swipe_reply(session, sha or "-", text, message_id=msg_id)

    return "unhandled"


def _tg_offset_path():
    from router.notify import _session_meta_dir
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
    token = _tg_token()
    if not token:
        return offset

    url = f"https://api.telegram.org/bot{token}/getUpdates"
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
                label = route_telegram_update(item)
                msg = item.get("message") or item.get("edited_message") or {}
                thread = msg.get("message_thread_id") if isinstance(msg, dict) else None
                snippet = ""
                if isinstance(msg, dict):
                    snippet = str(msg.get("text") or msg.get("caption") or "")[:80]
                _fleet_log(f"tg update={uid} thread={thread} result={label} text={snippet!r}")
            except Exception as exc:
                _fleet_log(f"tg update={uid} error {type(exc).__name__}: {exc}")
                _fleet_log(traceback.format_exc())
        if isinstance(uid, int):
            new_offset = max(new_offset, uid + 1)
    return new_offset


def run_fleet(loop_sleep: float = 2.0) -> None:
    _fleet_log(f"daemon pid={os.getpid()} unbuffered=1")
    offset = _load_tg_offset()
    # Restart must not replay the last 100 topic messages as follow-ups.
    if offset <= 0:
        try:
            offset = poll_telegram_once(0, timeout=0, apply=False)
            _save_tg_offset(offset)
        except Exception:
            pass
    sleep_for = float(loop_sleep)
    while True:
        started = time.time()
        try:
            watch_turns_once()
        except Exception:
            pass
        tg_timeout = max(1, min(3, int(sleep_for)))
        try:
            offset = poll_telegram_once(offset, timeout=tg_timeout)
            if offset:
                _save_tg_offset(offset)
        except Exception:
            pass
        elapsed = time.time() - started
        remain = sleep_for - elapsed
        if remain > 0:
            time.sleep(remain)



def _register_bot_commands(token: str) -> bool:
    if not token:
        return False
    commands = [
        {"command": "status", "description": "Show session or fleet status"},
        {"command": "clear", "description": "Delete tracked messages in this topic or General"},
        {"command": "delete_all_topics", "description": "Delete all forum topics and purge ghosts"},
        {"command": "kill", "description": "Terminate the session bound to this topic"},
        {"command": "help", "description": "Show available bot commands"},
    ]
    url = f"https://api.telegram.org/bot{token}/setMyCommands"
    try:
        data = json.dumps({"commands": commands}).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def main() -> None:
    run_fleet()


if __name__ == "__main__":
    main()
