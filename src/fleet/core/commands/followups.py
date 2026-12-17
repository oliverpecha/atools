from __future__ import annotations
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from fleet.engines.pane import (
    _approval_overlay_live,
    _followup_composer_visible,
    _question_overlay_live,
    composer_ready_for_inject,
    composer_ready_for_steer,
    extract_pane_answer,
    grok_composer_accepts_followup,
    pane_looks_idle_at_followup,
    parse_grok_question,
)
from fleet.core.reconciler import reconcile_forum_topics
from fleet.supervisor import FLEET_SESSION_NAME, _fleet_log
from fleet.transports import broadcast_message
from fleet.engines.tmux_io import (
    _session_alive_for_inject,
    _tmux_send_hex,
    capture_pane,
    clear_live_composer,
    inject_live_reply,
    inject_question_overlay,
    inject_steer_reply,
)
from fleet.core.watcher import (
    _WATCH_STATE,
    _get_telemetry,
    _is_goose_session,
    _session_engine,
    _set_topic_phase,
    fingerprint_turn,
)
from router.process import (
    get_running_sessions,
    kill_session,
    list_active_tmux_sessions,
    load_session_metadata,
)
from fleet.timeouts import DEFAULT_TIMEOUTS as _FLEET_TIMEOUTS, load_fleet_timeouts

def _commands_facade():
    mod = sys.modules.get("fleet.core.commands")
    if mod is None:
        import fleet.core.commands as mod
    return mod


def _tg_hook(name: str, default):
    mod = _commands_facade().sys.modules.get("fleet")
    if mod is not None:
        return getattr(mod, name, default)
    return default

_IDLE_HINTS = (
    "follow-up",
    "add a follow-up",
    "auto-review",
    "enter to send",
)

_HEADER_RE = re.compile(r"\[\s*([^|\]]+?)(?:\s*\|\s*([^\]]+?))?\s*\]")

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
    m = _commands_facade().re.search(r"\[\s*[*`]*([A-Za-z0-9._-]+)[*`]*\s*\|\s*[*`]*([A-Za-z0-9_-]{6,64})[*`]*\s*\]", s)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    # 2. Topic footer style (· <session> · <sha>)
    m2 = _commands_facade().re.search(r"·\s*([A-Za-z][A-Za-z0-9._-]{1,80})\s*·\s*([0-9a-fA-F]{7,40})", s)
    if m2:
        return m2.group(1).strip(), m2.group(2).strip()
    return None, None

def spawn_resume_reply(sha: str, text: str, full_id: str | None = None, resume_label: str = "") -> bool:
    if not text:
        return False
    resolved = full_id
    if not resolved:
        tel = _commands_facade()._tg_hook("_get_telemetry", _commands_facade()._get_telemetry)(sha)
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
            tel = _commands_facade()._tg_hook("_get_telemetry", _commands_facade()._get_telemetry)(cand)
            cwd = str(tel.get("cwd") or tel.get("workspace") or "").strip()
            if cwd and _commands_facade().os.path.isdir(cwd):
                found_cwd = cwd
                break
        if not found_cwd:
            from sessions.storage import find_canonical_session
            for cand in seen_keys:
                meta = find_canonical_session(cand, allow_latest_for_label=True) or {}
                cwd = str(meta.get("cwd") or meta.get("workspace") or "").strip()
                if cwd and _commands_facade().os.path.isdir(cwd):
                    found_cwd = cwd
                    break
        if found_cwd:
            work_dir = found_cwd
    except Exception:
        pass

    try:
        from router.process import RESUME_WATCHDOG_DEFAULT, resume_tracked_session

        try:
            rc = resume_tracked_session(
                str(resolved),
                followup=text,
                watchdog=RESUME_WATCHDOG_DEFAULT,
                detach=True,
                cwd=work_dir,
                resume_label=resume_label,
            )
        except TypeError:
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
    sess_state["armed_at"] = _commands_facade().time.time()
    # Keep plan/approval fingerprints so leftover pane/JSONL is not replayed.
    sess_state["await_change_from"] = sess_state.get("fp") or sess_state.get("notified_fp") or "pending"
    sess_state["armed_user_turns"] = int(sess_state.get("last_seen_user_turns") or 0)
    sess_state.pop("idle_since", None)
    sess_state["last_tg_user_prompt"] = text.strip()

def _pending_path(session: str) -> Path:
    from fleet.state import session_meta_dir as _session_meta_dir
    return _session_meta_dir() / f"{session}.pending_followups"

def _save_pending(session: str, sess_state: Dict[str, Any]) -> None:
    path = _commands_facade()._pending_path(session)
    q = sess_state.get("pending_followups")
    items = [str(x).strip() for x in q] if isinstance(q, list) else []
    items = [x for x in items if x]
    try:
        if not items:
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_commands_facade().json.dumps(items), encoding="utf-8")
    except Exception:
        pass

def _hydrate_pending(session: str, sess_state: Dict[str, Any]) -> None:
    if sess_state.get("pending_loaded"):
        return
    sess_state["pending_loaded"] = True
    if sess_state.get("pending_followups"):
        return
    try:
        raw = _commands_facade().json.loads(_commands_facade()._pending_path(session).read_text(encoding="utf-8"))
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
        _commands_facade()._save_pending(session, sess_state)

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
        _commands_facade()._save_pending(session, sess_state)
        return False
    # Never type into a busy / soft tool-gap pane — that chains Telegram text
    # into Cursor's steer queue instead of a real user turn.
    try:
        pane_txt = _commands_facade()._tg_hook("capture_pane", _commands_facade().capture_pane)(session)
    except Exception:
        pane_txt = ""
    is_goose = _commands_facade()._is_goose_session(session, pane_txt)
    eng = "goose" if is_goose else _commands_facade()._session_engine(session)
    is_grok = eng in ("grok", "grok-cli")
    grok_live = bool(is_grok and _commands_facade().grok_composer_accepts_followup(pane_txt))
    ready = (
        (
            _commands_facade().pane_looks_idle_at_followup(pane_txt, engine="goose" if is_goose else eng)
            or grok_live
        )
        if (is_goose or is_grok)
        else _commands_facade().composer_ready_for_inject(pane_txt, engine=eng)
    )
    if not ready:
        return False
    if not _commands_facade()._tg_hook("inject_live_reply", _commands_facade().inject_live_reply)(session, pending):
        return False
    try:
        from fleet.supervisor import _fleet_log

        meta_engine = eng if eng not in ("", "cursor", "cursor-agent") else ""
        _fleet_log(
            f"pending followup flushed session={session} engine={meta_engine or ('goose' if is_goose else 'grok')} len={len(pending)}"
        )
    except Exception:
        pass
    q.pop(0)
    if not q:
        sess_state.pop("pending_followups", None)
    _commands_facade()._save_pending(session, sess_state)
    _commands_facade()._arm_live_followup(sess_state, pending)
    return True

def handle_swipe_reply(session_name: str, sha: str, text: str, message_id: Optional[int] = None) -> str:
    """Swipe-to-Reply or Forum Thread Reply: live inject or resume spawn."""
    if _commands_facade()._tg_hook("_session_alive_for_inject", _commands_facade()._session_alive_for_inject)(session_name):
        sess_state = _commands_facade()._WATCH_STATE.setdefault(session_name, {})
        _commands_facade()._hydrate_pending(session_name, sess_state)
        sess_state["last_tg_user_prompt"] = text.strip()
        try:
            from fleet.state import remember_user_prompt
            from fleet.notify import upsert_topic_record

            remember_user_prompt(session_name, text)
            _clean_live = str(text or "").strip()
            if _clean_live:
                upsert_topic_record(session_name, last_user_prompt=_clean_live[:1200])
        except Exception:
            pass
        try:
            from fleet.notify import clear_awaiting_prompt_card
            clear_awaiting_prompt_card(session_name)
        except Exception:
            pass
        _commands_facade()._tg_hook("_set_topic_phase", _commands_facade()._set_topic_phase)(session_name, sess_state, "⏳", "vibing")
        pane_txt = _commands_facade()._tg_hook("capture_pane", _commands_facade().capture_pane)(session_name)
        is_goose = _commands_facade()._is_goose_session(session_name, pane_txt)
        eng = "goose" if is_goose else _commands_facade()._session_engine(session_name)
        is_grok = eng in ("grok", "grok-cli")
        question_live = _commands_facade()._question_overlay_live(pane_txt)
        grok_live = bool(is_grok and _commands_facade().grok_composer_accepts_followup(pane_txt))
        if question_live:
            busy = False
        elif is_goose:
            busy = not _commands_facade().pane_looks_idle_at_followup(pane_txt, engine="goose")
        elif is_grok:
            busy = not (
                _commands_facade().pane_looks_idle_at_followup(pane_txt, engine=eng) or grok_live
            )
        else:
            busy = not _commands_facade().composer_ready_for_inject(pane_txt, engine=eng)
        if busy:
            if (not is_goose) and _commands_facade().composer_ready_for_steer(pane_txt) and _commands_facade()._tg_hook("inject_steer_reply", _commands_facade().inject_steer_reply)(session_name, text):
                _commands_facade()._arm_live_followup(sess_state, text)
                try:
                    from fleet.notify import react_to_message, send_chat_action

                    if message_id:
                        react_to_message(message_id, emoji="⚡")
                    send_chat_action(session_name, action="typing")
                except Exception:
                    pass
                return "steered"
            _commands_facade()._tg_hook("_queue_followup", _commands_facade()._queue_followup)(sess_state, text, session=session_name)
            try:
                from fleet.notify import react_to_message, send_chat_action

                if message_id:
                    react_to_message(message_id, emoji="⚡")
                send_chat_action(session_name, action="typing")
            except Exception:
                pass
            return "queued"
        _commands_facade()._arm_live_followup(sess_state, text)
        if _commands_facade()._tg_hook("inject_live_reply", _commands_facade().inject_live_reply)(session_name, text):
            try:
                from fleet.notify import react_to_message, send_chat_action, edit_telegram_reply_markup

                if question_live:
                    qid = sess_state.pop("question_msg_id", None)
                    sess_state.pop("question_notice_open", None)
                    if qid:
                        edit_telegram_reply_markup(int(qid), keyboard=[])
                if message_id:
                    react_to_message(message_id, emoji="⚡")
                else:
                    _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(session_name, sha, f"⚡ Sent follow-up to `{session_name}`:\n──────\n👤\n{text.strip()}", extra={"mode": "user_turn"})
                send_chat_action(session_name, action="typing")
            except Exception:
                pass
            return "live"
        _commands_facade()._tg_hook("_queue_followup", _commands_facade()._queue_followup)(sess_state, text, session=session_name)
        return "queued"

    # Topic open but session dead/inactive → resume Cursor thread and inject.
    if session_name in _commands_facade()._tg_hook("list_active_tmux_sessions", _commands_facade().list_active_tmux_sessions)():
        try:
            _commands_facade()._tg_hook("kill_session", _commands_facade().kill_session)(session_name)
            try:
                _commands_facade().invalidate_sessions_cache()
            except Exception:
                pass
        except Exception:
            pass
    target = sha if (sha and sha != "-") else session_name
    full_id = ""
    try:
        from fleet.notify import get_topic_record

        rec = get_topic_record(session_name) or {}
        full_id = str(rec.get("full_id") or "").strip()
    except Exception:
        full_id = ""
    # L2 pods require the FILES/VERIFY contract and are read-only when attached from Telegram.
    try:
        from router.process import load_session_metadata

        _l2_meta = load_session_metadata(session_name) or (load_session_metadata(full_id) if full_id else None) or {}
        if str(_l2_meta.get("execution_class") or "").strip().upper() == "L2":
            _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                session_name,
                sha,
                f"ℹ️ `{session_name}` is an L2 pod subsession (FILES/VERIFY contract) and cannot be resumed interactively from Telegram.",
                extra={"mode": "status"},
            )
            return "l2-readonly"
    except Exception:
        pass
    resume_key = full_id or target
    _claimed_pre = False
    try:
        from fleet.notify import claim_user_prompt, set_session_origin, upsert_topic_record

        set_session_origin(session_name, "telegram")
        _claimed_pre = bool(claim_user_prompt(session_name, text))
        _clean_res = str(text or "").strip()
        if _clean_res:
            upsert_topic_record(session_name, last_user_prompt=_clean_res[:1200])
    except Exception:
        pass
    _spawn_fn = _commands_facade()._tg_hook("spawn_resume_reply", _commands_facade().spawn_resume_reply)
    try:
        _resumed_ok = _spawn_fn(target, text, full_id=full_id or None, resume_label=session_name)
    except TypeError:
        _resumed_ok = _spawn_fn(target, text, full_id=full_id or None)
    if not _resumed_ok and _claimed_pre:
        try:
            from fleet.notify import release_user_prompt

            release_user_prompt(session_name, text)
        except Exception:
            pass
    if _resumed_ok:
        try:
            from fleet.notify import bind_resumed_topic, claim_user_prompt, react_to_message, reopen_forum_topic

            if not _claimed_pre:
                claim_user_prompt(session_name, text)
            if message_id:
                react_to_message(message_id, emoji="🔥")
            bound = bind_resumed_topic(session_name, resume_key)
            if not bound:
                try:
                    reopen_forum_topic(session_name, icon="⏳", suffix="vibing", state="working")
                except TypeError:
                    reopen_forum_topic(session_name, icon="⏳", suffix="vibing")
        except Exception:
            pass
        sess_state = _commands_facade()._WATCH_STATE.setdefault(session_name, {})
        sess_state.pop("notified_fp", None)
        _commands_facade()._arm_live_followup(sess_state, text)
        _commands_facade()._tg_hook("_set_topic_phase", _commands_facade()._set_topic_phase)(session_name, sess_state, "⏳", "vibing")
        return "resume"
    _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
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
) -> Any:
    try:
        from fleet.notify import send_telegram

        return send_telegram(session_name, sha, text, extra=extra)
    except Exception:
        return False

def _git_diff_excerpt(session: str, sha: str, cap: int = 3500) -> str:
    cwd = "/root/atools"
    tel = _commands_facade()._tg_hook("_get_telemetry", _commands_facade()._get_telemetry)(session) or _commands_facade()._tg_hook("_get_telemetry", _commands_facade()._get_telemetry)(sha)
    cand = (tel.get("cwd") or "").strip()
    if cand and _commands_facade().os.path.isdir(cand):
        cwd = cand
    try:
        st = _commands_facade().subprocess.run(
            ["git", "status", "-sb"],
            capture_output=True,
            text=True,
            check=False,
            cwd=cwd,
            timeout=10,
        )
        df = _commands_facade().subprocess.run(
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

def _display_session(name: str) -> str:
    try:
        from fleet.notify import display_session_label
        return display_session_label(name)
    except Exception:
        return str(name or "")
