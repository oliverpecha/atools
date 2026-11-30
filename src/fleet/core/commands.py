"""Transport-agnostic fleet commands, reply routing, pending queue, and callbacks."""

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
    pane_looks_idle_at_followup,
    parse_cursor_question,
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


def _tg_hook(name: str, default):
    mod = sys.modules.get("fleet")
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
        tel = _tg_hook("_get_telemetry", _get_telemetry)(sha)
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
            tel = _tg_hook("_get_telemetry", _get_telemetry)(cand)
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
    from fleet.state import session_meta_dir as _session_meta_dir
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
        pane_txt = _tg_hook("capture_pane", capture_pane)(session)
    except Exception:
        pane_txt = ""
    is_goose = _is_goose_session(session, pane_txt)
    eng = "goose" if is_goose else _session_engine(session)
    ready = (
        pane_looks_idle_at_followup(pane_txt, engine="goose")
        if is_goose
        else composer_ready_for_inject(pane_txt, engine=eng)
    )
    if not ready:
        return False
    if not _tg_hook("inject_live_reply", inject_live_reply)(session, pending):
        return False
    try:
        from fleet.supervisor import _fleet_log

        _fleet_log(f"pending followup flushed session={session} engine={'goose' if is_goose else 'cursor'} len={len(pending)}")
    except Exception:
        pass
    q.pop(0)
    if not q:
        sess_state.pop("pending_followups", None)
    _save_pending(session, sess_state)
    _arm_live_followup(sess_state, pending)
    return True


def handle_swipe_reply(session_name: str, sha: str, text: str, message_id: Optional[int] = None) -> str:
    """Swipe-to-Reply or Forum Thread Reply: live inject or resume spawn."""
    if _tg_hook("_session_alive_for_inject", _session_alive_for_inject)(session_name):
        sess_state = _WATCH_STATE.setdefault(session_name, {})
        _hydrate_pending(session_name, sess_state)
        sess_state["last_tg_user_prompt"] = text.strip()
        try:
            from fleet.state import remember_user_prompt

            remember_user_prompt(session_name, text)
        except Exception:
            pass
        try:
            from fleet.notify import clear_awaiting_prompt_card
            clear_awaiting_prompt_card(session_name)
        except Exception:
            pass
        _tg_hook("_set_topic_phase", _set_topic_phase)(session_name, sess_state, "⏳", "vibing")
        pane_txt = _tg_hook("capture_pane", capture_pane)(session_name)
        is_goose = _is_goose_session(session_name, pane_txt)
        eng = "goose" if is_goose else _session_engine(session_name)
        question_live = _question_overlay_live(pane_txt)
        if question_live:
            busy = False
        elif is_goose:
            busy = not pane_looks_idle_at_followup(pane_txt, engine="goose")
        else:
            busy = not composer_ready_for_inject(pane_txt, engine=eng)
        if busy:
            if (not is_goose) and composer_ready_for_steer(pane_txt) and _tg_hook("inject_steer_reply", inject_steer_reply)(session_name, text):
                _arm_live_followup(sess_state, text)
                try:
                    from fleet.notify import react_to_message, send_chat_action

                    if message_id:
                        react_to_message(message_id, emoji="⚡")
                    send_chat_action(session_name, action="typing")
                except Exception:
                    pass
                return "steered"
            _tg_hook("_queue_followup", _queue_followup)(sess_state, text, session=session_name)
            try:
                from fleet.notify import react_to_message, send_chat_action

                if message_id:
                    react_to_message(message_id, emoji="⚡")
                send_chat_action(session_name, action="typing")
            except Exception:
                pass
            return "queued"
        _arm_live_followup(sess_state, text)
        if _tg_hook("inject_live_reply", inject_live_reply)(session_name, text):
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
                    _tg_hook("_send_telegram", _send_telegram)(session_name, sha, f"⚡ Sent follow-up to `{session_name}`:\n──────\n👤\n{text.strip()}", extra={"mode": "user_turn"})
                send_chat_action(session_name, action="typing")
            except Exception:
                pass
            return "live"
        _tg_hook("_queue_followup", _queue_followup)(sess_state, text, session=session_name)
        return "queued"

    # Topic open but session dead/inactive → resume Cursor thread and inject.
    if session_name in _tg_hook("list_active_tmux_sessions", list_active_tmux_sessions)():
        try:
            _tg_hook("kill_session", kill_session)(session_name)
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
    resume_key = full_id or target
    if _tg_hook("spawn_resume_reply", spawn_resume_reply)(target, text, full_id=full_id or None):
        try:
            from fleet.notify import bind_resumed_topic, react_to_message, reopen_forum_topic

            if message_id:
                react_to_message(message_id, emoji="🔥")
            bound = bind_resumed_topic(session_name, resume_key)
            if not bound:
                reopen_forum_topic(session_name)
        except Exception:
            pass
        _tg_hook("_send_telegram", _send_telegram)(
            session_name,
            sha,
            f"▶️ Resumed `{str(resume_key)[:8]}` with your follow-up.",
            extra={"mode": "spawn"},
        )
        return "resume"
    _tg_hook("_send_telegram", _send_telegram)(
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
    tel = _tg_hook("_get_telemetry", _get_telemetry)(session) or _tg_hook("_get_telemetry", _get_telemetry)(sha)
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


def _display_session(name: str) -> str:
    try:
        from fleet.notify import display_session_label
        return display_session_label(name)
    except Exception:
        return str(name or "")


_SESSIONS_PICKS: List[Dict[str, Any]] = []
_SESSIONS_PICK_CAP = 10  # 🔟 is the last Telegram keycap; buttons stay 1–10
_SESSIONS_BTN_ROW = 5
_SESSIONS_QUERY_W = 42
_SESSIONS_LABEL_W = 18
_SESSIONS_HISTORY_PAGE = 10
_SESSIONS_PAGE = 0
_SESSIONS_NEEDLE = ""
_KEYCAP = {
    1: "1️⃣",
    2: "2️⃣",
    3: "3️⃣",
    4: "4️⃣",
    5: "5️⃣",
    6: "6️⃣",
    7: "7️⃣",
    8: "8️⃣",
    9: "9️⃣",
    10: "🔟",
}


def _clip_tg(text: str, width: int) -> str:
    raw = re.sub(r"\s+", " ", (text or "").strip())
    if len(raw) <= width:
        return raw
    return raw[: max(1, width - 1)].rstrip() + "…"


def _topic_deeplink(thread_id: int) -> str:
    from fleet.transports.telegram import _configured_chat_id

    cid = (_tg_hook("_configured_chat_id", _configured_chat_id)() or "").strip()
    if not cid or int(thread_id or 0) <= 0:
        return ""
    if cid.startswith("-100"):
        internal = cid[4:]
    else:
        internal = cid.lstrip("-")
    if not internal:
        return ""
    return f"https://t.me/c/{internal}/{int(thread_id)}"


def _sessions_topic_meta(session: str, sha: str = "") -> Dict[str, Any]:
    from fleet.notify import get_topic_record, load_topics_registry, dedicated_topic_id

    rec = get_topic_record(session) or {}
    if not rec and sha:
        topics = (load_topics_registry().get("topics") or {})
        for name, item in topics.items():
            if not isinstance(item, dict):
                continue
            if str(item.get("sha") or "")[:8] == str(sha)[:8] or str(name) == sha:
                rec = item
                session = str(item.get("session") or name)
                break
    try:
        tid = int(rec.get("thread_id") or 0) or dedicated_topic_id(session) or 0
    except (TypeError, ValueError):
        tid = 0
    state = str(rec.get("state") or "")
    open_topic = bool(tid) and state in ("working", "ready")
    return {
        "session": session,
        "thread_id": int(tid or 0),
        "state": state,
        "open": open_topic,
        "sha": str(rec.get("sha") or sha or "-")[:8],
    }


def _sessions_query_of(raw: str) -> str:
    from fleet.notify import _strip_wrapping_quotes

    return _clip_tg(_strip_wrapping_quotes(raw), _SESSIONS_QUERY_W)


def _sessions_catalog() -> Dict[str, List[Dict[str, Any]]]:
    from sessions.cli import (
        explorer_is_main_depth,
        explorer_is_sub_depth,
        get_all_history_records,
        take_recent_main_history,
    )

    try:
        running = [
            e
            for e in (_tg_hook("get_running_sessions", get_running_sessions)() or [])
            if isinstance(e, dict)
        ]
    except Exception:
        running = []
    live: List[Dict[str, Any]] = []
    for entry in running:
        name = str(entry.get("session") or entry.get("name") or "").strip()
        if not name or name == FLEET_SESSION_NAME:
            continue
        sha = str(entry.get("chat_id") or entry.get("sha") or "")[:8]
        meta = _sessions_topic_meta(name, sha)
        query = str(entry.get("followup") or entry.get("prompt") or "")
        live.append(
            {
                "session": name,
                "sha": meta.get("sha") or sha or "-",
                "query": _sessions_query_of(query),
                "tier": str(entry.get("tier") or "-"),
                "when": str(entry.get("elapsed") or ""),
                "thread_id": meta.get("thread_id") or 0,
                "open": bool(meta.get("open")),
                "live": True,
                "entry": entry,
            }
        )
    main = [x for x in live if explorer_is_main_depth(x.get("entry") or x)]
    sub = [x for x in live if explorer_is_sub_depth(x.get("entry") or x)]
    tagged = {id(x) for x in main} | {id(x) for x in sub}
    for x in live:
        if id(x) not in tagged:
            main.append(x)

    active_keys = set()
    for x in live:
        sess_full = str(x.get("session") or "").strip().lower()
        if sess_full:
            active_keys.add(sess_full)
        sha = str(x.get("sha") or "").strip()
        if sha and sha != "-":
            active_keys.add(sha[:8].lower())
        ent = x.get("entry") or {}
        for k in ("id", "canonical_id", "uuid", "chat_id", "engine_session_id"):
            val = str(ent.get(k) or "").strip()
            if val and val != "-":
                active_keys.add(val[:8].lower())

    history: List[Dict[str, Any]] = []
    try:
        try:
            all_hist_recs = get_all_history_records(limit=None, strict=False)
        except TypeError:
            all_hist_recs = get_all_history_records(limit=None)
        raw_hist = take_recent_main_history(all_hist_recs, active_keys, limit=None)
    except Exception:
        raw_hist = []
    for rec in raw_hist:
        name = str(rec.get("label") or rec.get("name") or rec.get("uuid") or "").strip()
        if not name or name in ("—", "-", "N/A"):
            name = str(rec.get("uuid") or "")
        sha = str(rec.get("uuid") or rec.get("full_id") or "")[:8]
        meta = _sessions_topic_meta(name, sha)
        history.append(
            {
                "session": name,
                "sha": meta.get("sha") or sha or "-",
                "query": _sessions_query_of(str(rec.get("query") or "")),
                "tier": str(rec.get("tier") or "—"),
                "when": str(rec.get("elapsed") or rec.get("duration") or rec.get("finished") or ""),
                "finished": str(rec.get("finished") or "").strip(),
                "duration": str(rec.get("duration") or rec.get("elapsed") or "").strip(),
                "thread_id": meta.get("thread_id") or 0,
                "open": bool(meta.get("open")),
                "live": False,
            }
        )
    return {"main": main, "sub": sub, "history": history}


def _sessions_item_blob(item: Dict[str, Any]) -> str:
    return " ".join(
        str(item.get(k) or "")
        for k in ("session", "sha", "query", "tier")
    ).lower()


def _filter_sessions_catalog(
    catalog: Dict[str, List[Dict[str, Any]]],
    needle: str,
) -> Dict[str, List[Dict[str, Any]]]:
    q = (needle or "").strip().lower()
    if not q:
        return catalog
    out: Dict[str, List[Dict[str, Any]]] = {}
    for key, rows in catalog.items():
        out[key] = [item for item in (rows or []) if q in _sessions_item_blob(item)]
    return out


def _sessions_pick_rows(
    catalog: Dict[str, List[Dict[str, Any]]],
    hist_page: int = 0,
) -> Tuple[List[Dict[str, Any]], int, int, int, int, bool]:
    """Page 0: live main/sub + history filling up to 10. Later pages: history only."""
    main = [dict(item, section="main") for item in (catalog.get("main") or [])]
    sub = [dict(item, section="sub") for item in (catalog.get("sub") or [])]
    live = main + sub
    history = list(catalog.get("history") or [])
    total = len(history)
    page = max(0, int(hist_page or 0))
    first_hist = max(0, _SESSIONS_PICK_CAP - len(live))
    if page <= 0:
        hist_slice = history[:first_hist]
        rows = live[: _SESSIONS_PICK_CAP] + [dict(item, section="history") for item in hist_slice]
        start = 0
        has_more = total > len(hist_slice)
        return rows, 0, total, start, start + len(hist_slice), has_more
    start = first_hist + (page - 1) * _SESSIONS_PICK_CAP
    if total and start >= total:
        leftover = max(0, total - first_hist)
        max_page = 1 + max(0, (leftover - 1) // _SESSIONS_PICK_CAP) if leftover else 0
        page = max(1, max_page)
        start = first_hist + (page - 1) * _SESSIONS_PICK_CAP
    hist_slice = history[start : start + _SESSIONS_PICK_CAP]
    rows = [dict(item, section="history") for item in hist_slice]
    has_more = start + len(hist_slice) < total
    return rows, page, total, start, start + len(hist_slice), has_more


def format_sessions_card(
    catalog: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    page: Optional[int] = None,
    needle: Optional[str] = None,
) -> Tuple[str, List[List[Dict[str, str]]]]:
    """asessions-style General card + numbered pick buttons (Telegram width)."""
    global _SESSIONS_PICKS, _SESSIONS_PAGE, _SESSIONS_NEEDLE
    if needle is not None:
        _SESSIONS_NEEDLE = str(needle or "")
    catalog = catalog or _sessions_catalog()
    catalog = _filter_sessions_catalog(catalog, _SESSIONS_NEEDLE)
    hist_page = _SESSIONS_PAGE if page is None else int(page)
    picks, hist_page, hist_total, hist_from, hist_to, hist_more = _sessions_pick_rows(
        catalog, hist_page
    )
    _SESSIONS_PAGE = hist_page
    _SESSIONS_PICKS = picks
    numbered = list(enumerate(picks, 1))
    by_section: Dict[str, List[Tuple[int, Dict[str, Any]]]] = {"main": [], "sub": [], "history": []}
    for n, item in numbered:
        by_section.setdefault(str(item.get("section") or "history"), []).append((n, item))

    lines: List[str] = ["📋 **Sessions**"]
    if _SESSIONS_NEEDLE:
        lines.append(f"_filter:_ `{_clip_tg(_SESSIONS_NEEDLE, 24)}`")
    sections = (
        ("main", "🟢 **Main**"),
        ("sub", "🧩 **Subs**"),
        ("history", "📜 **History**"),
    )
    shown_any = False
    for key, title in sections:
        group = by_section.get(key) or []
        if not group:
            continue
        shown_any = True
        lines.append("")
        lines.append("")
        if key == "history" and (hist_total > len(group) or hist_from > 0):
            lines.append(f"{title} · {hist_from + 1}–{hist_to} of {hist_total}")
        else:
            lines.append(title)
        lines.append("")
        for n, item in group:
            label = _clip_tg(_display_session(str(item.get("session") or "")), _SESSIONS_LABEL_W)
            cap = _KEYCAP.get(n, str(n))
            bits = [cap, f"**{label}**"]
            when = str(item.get("when") or "").strip()
            tier = str(item.get("tier") or "").strip()
            extra = " · ".join(x for x in (tier, when) if x and x not in ("-", "—"))
            if extra:
                bits.append(f"· {extra}")
            lines.append(" ".join(bits))
            query = str(item.get("query") or "").strip()
            if query:
                lines.append(query)
            lines.append("")
    if not shown_any:
        lines.append("")
        lines.append("_No sessions yet. Use_ `/cheap` _to start._")
    lines.append("")
    if hist_total > 0 and (hist_total > len(by_section.get("history") or []) or hist_from > 0):
        lines.append(f"📜 **History** · {hist_from + 1}–{hist_to} of {hist_total}")
    lines.append("")
    lines.append("Tap a number — or `/sessions label`")

    keyboard: List[List[Dict[str, str]]] = []
    row: List[Dict[str, str]] = []
    for n, item in numbered:
        btn: Dict[str, str] = {"text": str(n), "callback_data": f"go:{n}"}
        row.append(btn)
        if len(row) >= _SESSIONS_BTN_ROW:
            keyboard.append(row)
            row = []
    if row:
        keyboard.append(row)
    nav: List[Dict[str, str]] = []
    if hist_page > 0:
        nav.append({"text": "◀️ prev", "callback_data": "sessions:prev"})
    nav.append({"text": "🔄 refresh", "callback_data": "sessions:all"})
    if hist_more:
        nav.append({"text": "next ➡️", "callback_data": "sessions:next"})
    keyboard.append(nav)
    return "\n".join(lines).strip(), keyboard


def format_sessions_panels(
    catalog: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    page: Optional[int] = None,
    needle: Optional[str] = None,
    view: str = "auto",
) -> List[Tuple[str, List[List[Dict[str, str]]]]]:
    """Active-first /sessions: shows Active (+ Inactive button) if any active, else Inactive only."""
    global _SESSIONS_PICKS, _SESSIONS_PAGE, _SESSIONS_NEEDLE
    if needle is not None:
        _SESSIONS_NEEDLE = str(needle or "")
    cat = _filter_sessions_catalog(catalog or _sessions_catalog(), _SESSIONS_NEEDLE)
    main = [dict(item, section="main") for item in (cat.get("main") or [])]
    sub = [dict(item, section="sub") for item in (cat.get("sub") or [])]
    active_all = (main + sub)[:_SESSIONS_PICK_CAP]
    history = list(cat.get("history") or [])
    total = len(history)
    hist_page = max(0, int(_SESSIONS_PAGE if page is None else (page or 0)))
    start = hist_page * _SESSIONS_PICK_CAP
    if total and start >= total:
        hist_page = max(0, (total - 1) // _SESSIONS_PICK_CAP)
        start = hist_page * _SESSIONS_PICK_CAP
    hist_slice = [dict(item, section="history") for item in history[start : start + _SESSIONS_PICK_CAP]]
    hist_to = start + len(hist_slice)
    hist_more = hist_to < total
    _SESSIONS_PAGE = hist_page
    show_active = (view == "active") or (view == "auto" and bool(active_all))
    _SESSIONS_PICKS = active_all if show_active else hist_slice

    def _render_items(items: List[Tuple[int, Dict[str, Any]]]) -> List[str]:
        out: List[str] = []
        for n, item in items:
            label = _clip_tg(_display_session(str(item.get("session") or "")), _SESSIONS_LABEL_W)
            cap = _KEYCAP.get(n, str(n))
            bits = [cap, f"**{label}**"]
            when = str(item.get("when") or "").strip()
            tier = str(item.get("tier") or "").strip()
            extra = " · ".join(x for x in (tier, when) if x and x not in ("-", "—"))
            if extra:
                bits.append(f"· {extra}")
            out.append(" ".join(bits))
            query = str(item.get("query") or "").strip()
            if query:
                out.append(query)
            out.append("")
        return out

    def _num_rows(indices: List[int]) -> List[List[Dict[str, str]]]:
        kb: List[List[Dict[str, str]]] = []
        row: List[Dict[str, str]] = []
        for n in indices:
            row.append({"text": str(n), "callback_data": f"go:{n}"})
            if len(row) >= _SESSIONS_BTN_ROW:
                kb.append(row)
                row = []
        if row:
            kb.append(row)
        return kb

    panels: List[Tuple[str, List[List[Dict[str, str]]]]] = []
    def _render_rich_items(items: List[Tuple[int, Dict[str, Any]]], *, active: bool = False) -> List[str]:
        from fleet.cards import _balance_md_code, _strip_wrapping_quotes
        from fleet.debrief import session_user_and_ready_excerpts

        out: List[str] = []
        for n, item in reversed(items):
            sess = str(item.get("session") or "")
            label = _clip_tg(_display_session(sess), _SESSIONS_LABEL_W)
            cap = _KEYCAP.get(n, str(n))
            tier = str(item.get("tier") or "").strip()
            head = f"{cap} **{label}**"
            if tier and tier not in ("-", "—"):
                head += f" · {tier}"
            out.append(head)
            if active:
                when = str(item.get("when") or "").strip()
                if when:
                    out.append(f"Active for `{when}`")
            else:
                finished = str(item.get("finished") or "").strip()
                duration = str(item.get("duration") or item.get("when") or "").strip()
                if finished:
                    out.append(f"Finished `{finished}`")
                if duration:
                    out.append(f"After `{duration}`")
            start_q = str(item.get("query") or "").strip()
            if start_q:
                out.append("⚡️ start prompt")
                out.append(f"> {_balance_md_code(start_q)}")
            try:
                last_u, last_r = session_user_and_ready_excerpts(sess)
            except Exception:
                last_u, last_r = "", ""
            last_u_clean = _clip_tg(_strip_wrapping_quotes(last_u), 160) if last_u else ""
            if last_u_clean and last_u_clean.lower()[:30] != start_q.lower()[:30]:
                out.append("👤 last request")
                out.append(f"> {_balance_md_code(last_u_clean)}")
            last_r_clean = _clip_tg(last_r, 200) if last_r else ""
            if last_r_clean:
                out.append("✅ last ready")
                out.append(f"> {_balance_md_code(last_r_clean)}")
            else:
                out.append("☑️ no last ready")
            out.append("")
        return out

    if show_active:
        a_lines: List[str] = [
            "🟢 **Active sessions** ·",
            "main work currently being done or waiting for follow-up",
        ]
        if _SESSIONS_NEEDLE:
            a_lines.append(f"_filter:_ `{_clip_tg(_SESSIONS_NEEDLE, 24)}`")
        a_lines.append("──────")
        main_numbered = [(i + 1, item) for i, item in enumerate(active_all) if item.get("section") == "main"]
        sub_numbered = [(i + 1, item) for i, item in enumerate(active_all) if item.get("section") == "sub"]
        if main_numbered:
            main_rendered = _render_rich_items(main_numbered, active=True)
            for idx_l, line in enumerate(main_rendered):
                a_lines.append(line)
                # Extra blank line between items (not after the final item)
                if line == "" and idx_l < len(main_rendered) - 1:
                    a_lines.append("")
        if sub_numbered:
            a_lines.extend([
                "🧩 **Subsessions** ·",
                "unsurfaced parallel sessions that have spawned for efficiency",
                "──────",
            ])
            sub_rendered = _render_rich_items(sub_numbered, active=True)
            for idx_l, line in enumerate(sub_rendered):
                a_lines.append(line)
                if line == "" and idx_l < len(sub_rendered) - 1:
                    a_lines.append("")
        if total > 0:
            if main_numbered or sub_numbered:
                if a_lines and a_lines[-1] != "":
                    a_lines.append("")
                a_lines.append("")
            a_lines.extend([
                "📜 **Inactive sessions** ·",
                f"{total} history records. Tap below to explore",
            ])
        a_kb = _num_rows(list(range(len(active_all), 0, -1)))
        nav_a: List[Dict[str, str]] = []
        if total > 0:
            nav_a.append({"text": "📜 Inactive", "callback_data": "sessions:inactive"})
        nav_a.append({"text": "🔄 refresh", "callback_data": "sessions:all"})
        a_kb.append(nav_a)
        panels.append(("\n".join(a_lines).strip(), a_kb))
        return panels

    # Inactive sessions (decreasing order, extra blank line between sessions, decreasing buttons)
    h_lines: List[str] = ["📜 **Inactive sessions** ·"]
    if _SESSIONS_NEEDLE:
        h_lines.append(f"_filter:_ `{_clip_tg(_SESSIONS_NEEDLE, 24)}`")
    if hist_slice:
        h_lines.append(f"showing {hist_to}-{start + 1} of {total} history records. Tap a number — or `/sessions label`")
        h_lines.append("──────")
        h_lines.append("")
        for line in _render_rich_items(list(enumerate(hist_slice, 1)), active=False):
            h_lines.append(line)
            if line == "":
                h_lines.append("")
        h_lines.append("──────")
        h_lines.append(f"showing {hist_to}-{start + 1} of {total}.")
    else:
        h_lines.append("")
        h_lines.append("_No history yet. Use_ `/cheap` _to start._")
    h_kb = _num_rows(list(range(len(hist_slice), 0, -1)))
    nav: List[Dict[str, str]] = []
    if hist_page > 0:
        nav.append({"text": "◀️ prev", "callback_data": "sessions:prev"})
    nav.append({"text": "🔄 refresh", "callback_data": "sessions:inactive"})
    if hist_more:
        nav.append({"text": "next ➡️", "callback_data": "sessions:next"})
    h_kb.append(nav)
    panels.append(("\n".join(h_lines).strip(), h_kb))
    return panels


def send_sessions_card(page: Optional[int] = None, needle: Optional[str] = None, view: str = "auto") -> str:
    panels = format_sessions_panels(page=page, needle=needle, view=view)
    try:
        from fleet.notify import finalize_ephemeral_messages, retire_sessions_panels

        retire_sessions_panels(0.0)
        finalize_ephemeral_messages()
    except Exception:
        pass
    from fleet.cards import format_ephemeral_card_with_bar
    from fleet.notify import register_ephemeral_bar

    panel_ttl_s = float(load_fleet_timeouts().session_panel_ttl_s)
    for text, keyboard in panels:
        rendered = format_ephemeral_card_with_bar(text, panel_ttl_s, panel_ttl_s)
        mid = _tg_hook("_send_telegram", _send_telegram)(
            FLEET_SESSION_NAME,
            "-",
            rendered,
            extra={"mode": "system", "category": "session_panel", "keyboard": keyboard},
        )
        if isinstance(mid, int) and not isinstance(mid, bool) and mid > 0:
            register_ephemeral_bar(
                mid,
                base_text=text,
                total_s=panel_ttl_s,
                keyboard=keyboard,
                kind="panel",
            )
    return f"sessions: {len(_SESSIONS_PICKS)}"


def handle_sessions_query(arg: str) -> str:
    """`/sessions 3` picks; `/sessions flys` filters or opens a unique label."""
    raw = (arg or "").strip()
    if not raw:
        return send_sessions_card(page=0, needle="")
    if raw.isdigit():
        return handle_sessions_pick(int(raw))
    catalog = _filter_sessions_catalog(_sessions_catalog(), raw)
    hits: List[Dict[str, Any]] = []
    for key in ("main", "sub", "history"):
        hits.extend(catalog.get(key) or [])
    if len(hits) == 1:
        global _SESSIONS_PICKS
        _SESSIONS_PICKS = hits
        return handle_sessions_pick(1)
    return send_sessions_card(page=0, needle=raw)


_OPEN_TOPIC_BANNER_TTL_S = 8.0
_LIVE_SCREEN_TTL_S = 30.0


def _send_open_topic_banner(
    session_name: str,
    sha: str,
    title: str,
    *,
    thread_id: int = 0,
    ttl_s: float = _OPEN_TOPIC_BANNER_TTL_S,
) -> Optional[int]:
    """Post a #General banner with an ↗️ open URL button and an 8s countdown bar."""
    tid = int(thread_id or 0)
    if not tid:
        rec = _sessions_topic_meta(session_name, sha)
        tid = int(rec.get("thread_id") or 0)
    url = _topic_deeplink(tid) if tid else ""
    kb = [[{"text": f"↗️ open {_display_session(session_name)}", "url": url}]] if url else None
    try:
        from fleet.cards import format_ephemeral_card_with_bar
    except Exception:
        from fleet.transports.telegram.ephemeral import format_ephemeral_card_with_bar
    rendered = format_ephemeral_card_with_bar(title, ttl_s, ttl_s)
    extra: Dict[str, Any] = {"mode": "system", "ttl_s": ttl_s}
    if kb:
        extra["keyboard"] = kb
    mid = _tg_hook("_send_telegram", _send_telegram)(
        FLEET_SESSION_NAME,
        sha or "-",
        rendered,
        extra=extra,
    )
    if isinstance(mid, int) and not isinstance(mid, bool) and mid > 0:
        try:
            from fleet.notify import register_ephemeral_bar

            register_ephemeral_bar(
                mid,
                base_text=title,
                total_s=ttl_s,
                keyboard=kb,
                kind="countdown",
            )
        except Exception:
            pass
        return mid
    return None


def handle_sessions_pick(index: int) -> str:
    """Closed/missing topic → reopen (+ resume if dead). Open topic → deep-link."""
    if index < 1 or index > len(_SESSIONS_PICKS):
        send_sessions_card()
        return "sessions"
    item = _SESSIONS_PICKS[index - 1]
    session = str(item.get("session") or "").strip()
    sha = str(item.get("sha") or "-")
    tid = int(item.get("thread_id") or 0)
    if item.get("open") and tid:
        _send_open_topic_banner(
            session,
            sha,
            f"↗️ `{_display_session(session)}` is already open.",
            thread_id=tid,
        )
        return "go-open"

    if not session:
        return "go"
    try:
        from fleet.notify import (
            cancel_kill_autoclose,
            get_or_create_forum_topic,
            reopen_forum_topic,
            update_forum_topic_status,
            upsert_topic_record,
        )

        cancel_kill_autoclose(session)
        upsert_topic_record(
            session,
            state="working",
            manual_attach=True,
            closed_at=None,
            last_active_at=time.time(),
        )
        try:
            reopen_forum_topic(session)
        except Exception:
            pass
        get_or_create_forum_topic(session)
        update_forum_topic_status(session, icon="🔄", suffix="Reopened")
        # Silent reopen: open the topic tab and await the user's real follow-up.
        rec = _sessions_topic_meta(session, sha)
        _send_open_topic_banner(
            session,
            sha,
            f"▶️ Resumed `{_display_session(session)}`",
            thread_id=int(rec.get("thread_id") or 0),
        )
    except Exception:
        pass
    bump_general_guide()
    return "go-reopen"


def _sessions_all_text() -> str:
    text, _kb = format_sessions_card()
    return text


def handle_approval_callback(session_name: str, action: str, message_id: Optional[int] = None) -> str:
    """Executes y, tab, or n on a live Cursor DecisionSurface from Telegram callback."""
    pane = _tg_hook("capture_pane", capture_pane)(session_name)
    from fleet.notify import edit_telegram_reply_markup
    if _followup_composer_visible(pane) or not _approval_overlay_live(pane):
        if message_id:
            edit_telegram_reply_markup(message_id, keyboard=[])
        return "approval:already_resolved"

    act = (action or "").strip().lower()
    if act == "y":
        _tg_hook("_tmux_send_hex", _tmux_send_hex)(session_name, ["79"])
    elif act == "tab":
        _tg_hook("_tmux_send_hex", _tmux_send_hex)(session_name, ["09"])
    elif act == "n":
        _tg_hook("_tmux_send_hex", _tmux_send_hex)(session_name, ["6e"])
        time.sleep(0.12)
        after_pane = _tg_hook("capture_pane", capture_pane)(session_name)
        if "tell the agent what to do instead" in (after_pane or "").lower():
            _tg_hook("_tmux_send_hex", _tmux_send_hex)(session_name, ["0d"])

    if message_id:
        edit_telegram_reply_markup(message_id, keyboard=[])
    _WATCH_STATE.get(session_name, {}).pop("approval_notice_open", None)
    return f"approval:{act}"


def handle_question_callback(session_name: str, action: str, message_id: Optional[int] = None) -> str:
    """Submit a Cursor AskQuestion option from Telegram (index or Other text)."""
    pane = _tg_hook("capture_pane", capture_pane)(session_name)
    from fleet.notify import edit_telegram_reply_markup
    parsed = parse_cursor_question(pane) or {}
    if not _question_overlay_live(pane):
        if message_id:
            edit_telegram_reply_markup(message_id, keyboard=[])
        return "question:already_resolved"
    from router.engines.pane import _question_choice_options

    stored = (_WATCH_STATE.get(session_name) or {}).get("question_choices")
    if isinstance(stored, list) and stored:
        options = [{"label": str(x)} for x in stored]
    else:
        options = list(_question_choice_options(parsed))
    act = (action or "").strip()
    answer = act
    if act.isdigit():
        idx = int(act)
        if 0 <= idx < len(options):
            answer = str(options[idx].get("label") or "").strip()
    if not answer:
        return "question:empty"
    if not _tg_hook("inject_question_overlay", inject_question_overlay)(session_name, answer):
        return "question:inject_failed"
    if message_id:
        edit_telegram_reply_markup(message_id, keyboard=[])
    _WATCH_STATE.get(session_name, {}).pop("question_notice_open", None)
    return f"question:{act}"


def _session_params_text(session: str, sha: str = "-") -> str:
    meta: Dict[str, Any] = {}
    try:
        loaded = load_session_metadata(session)
        if isinstance(loaded, dict):
            meta = loaded
    except Exception:
        meta = {}
    if not meta and sha and sha != "-":
        try:
            loaded = load_session_metadata(sha)
            if isinstance(loaded, dict):
                meta = loaded
        except Exception:
            meta = {}
    if not meta:
        try:
            from fleet.notify import _session_meta_dir
            base = _session_meta_dir()
            if base.is_dir():
                for mf in sorted(base.glob("*/meta.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:50]:
                    try:
                        d = json.loads(mf.read_text(encoding="utf-8"))
                    except Exception:
                        continue
                    if isinstance(d, dict) and (
                        d.get("label") == session
                        or d.get("session") == session
                        or d.get("name") == session
                        or (sha and sha != "-" and str(d.get("id") or "").startswith(sha))
                    ):
                        meta = d
                        break
        except Exception:
            pass
    from fleet.cards import format_params_card
    return format_params_card(session, meta, sha=sha)


def _sessions_recent_entries(limit: int = 8) -> List[tuple]:
    entries: List[tuple] = []
    seen: set[str] = set()
    try:
        for e in (_tg_hook("get_running_sessions", get_running_sessions)() or []):
            if not isinstance(e, dict):
                continue
            name = str(e.get("session") or e.get("name") or "")
            if not name or name == FLEET_SESSION_NAME or name in seen:
                continue
            entries.append((name, str(e.get("sha") or "-")[:8]))
            seen.add(name)
    except Exception:
        pass
    return entries[:limit]



from fleet.timeouts import DEFAULT_TIMEOUTS as _FLEET_TIMEOUTS, load_fleet_timeouts

_PENDING_LAUNCH: Dict[str, Any] = {}
_ACTIVE_README_MSG_ID: int = 0
_PENDING_LAUNCH_TTL_S = _FLEET_TIMEOUTS.pending_launch_ttl_s
_REMOVED_BATCHES: Dict[str, List[Dict[str, str]]] = {}
_FLEET_OPTIONS_TTL_S = _FLEET_TIMEOUTS.fleet_options_ttl_s
_EMPTY_SWEEP_TTL_S = _FLEET_TIMEOUTS.empty_sweep_ttl_s
_README_CARD_TTL_S = _FLEET_TIMEOUTS.readme_card_ttl_s
_SPAWN_ERROR_TTL_S = _FLEET_TIMEOUTS.spawn_error_ttl_s


def _live_timer(name: str, local_override: float, default_val: float) -> float:
    if local_override != default_val:
        return float(local_override)
    return float(getattr(load_fleet_timeouts(), name))


def _store_removed_batch(entries: List[Dict[str, Any]]) -> str:
    batch_id = str(int(time.time() * 1000))[-8:]
    items: List[Dict[str, str]] = []
    for item in entries[:_SESSIONS_PICK_CAP]:
        sess = str(item.get("session") or "").strip()
        if not sess:
            continue
        items.append(
            {
                "session": sess,
                "sha": str(item.get("sha") or "-")[:8],
                "query": _sessions_query_of(str(item.get("user") or "")),
            }
        )
    if len(_REMOVED_BATCHES) > 20:
        for old_k in list(_REMOVED_BATCHES.keys())[:-10]:
            _REMOVED_BATCHES.pop(old_k, None)
    _REMOVED_BATCHES[batch_id] = items
    return batch_id


def _format_removed_resume_picker(batch_id: str) -> Tuple[str, List[List[Dict[str, str]]]]:
    items = _REMOVED_BATCHES.get(batch_id) or []
    if not items:
        return "No removed sessions available to resume.", [[{"text": "✖️ close", "callback_data": "fleetopt:close"}]]
    lines: List[str] = ["▶️ **Resume Removed Session**", ""]
    row: List[Dict[str, str]] = []
    kb: List[List[Dict[str, str]]] = []
    for n, item in enumerate(items, 1):
        label = _clip_tg(_display_session(item["session"]), _SESSIONS_LABEL_W)
        cap = _KEYCAP.get(n, str(n))
        lines.append(f"{cap} **{label}**")
        if item.get("query"):
            lines.append(item["query"])
        lines.append("")
        row.append({"text": str(n), "callback_data": f"remgo:{batch_id}:{n}"[:64]})
        if len(row) >= _SESSIONS_BTN_ROW:
            kb.append(row)
            row = []
    if row:
        kb.append(row)
    kb.append([{"text": "✖️ close", "callback_data": "fleetopt:close"}])
    lines.append("Tap a number to resume its topic.")
    return "\n".join(lines).strip(), kb


def _load_router_engines_cfg() -> Dict[str, Dict[str, str]]:
    from core.config import ROUTER_CONFIG_PATH

    try:
        data = json.loads(ROUTER_CONFIG_PATH.read_text(encoding="utf-8"))
        engines = data.get("engines")
        if isinstance(engines, dict) and engines:
            out: Dict[str, Dict[str, str]] = {}
            for eng, tiers in engines.items():
                if isinstance(tiers, dict):
                    out[str(eng)] = {str(k): str(v) for k, v in tiers.items()}
            if out:
                return out
    except Exception:
        pass
    return {
        "goose": {"cheap": "cheap", "balanced": "balanced", "smart": "smart"},
        "cursor": {"cheap": "auto", "balanced": "balanced", "smart": "smart"},
    }


def _guide_msg_id_path() -> Path:
    from fleet.state import session_meta_dir

    return session_meta_dir() / "arouter-fleet.guide_msg_id"


def _load_guide_msg_id() -> int:
    try:
        return int(_guide_msg_id_path().read_text(encoding="utf-8").strip())
    except Exception:
        return 0


def _save_guide_msg_id(mid: int) -> None:
    try:
        p = _guide_msg_id_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"{int(mid)}\n", encoding="utf-8")
    except Exception:
        pass


def post_general_readme_card(*, pin: bool = False) -> int:
    """Delete previous #General Guide (if any) and post a fresh one at the bottom."""
    from fleet.cards import format_general_readme_card
    from fleet.transports.telegram.keyboards import build_general_readme_keyboard

    old_mid = _load_guide_msg_id()
    if old_mid > 0:
        try:
            from fleet.notify import delete_telegram_message

            delete_telegram_message(old_mid)
        except Exception:
            pass
    text = format_general_readme_card()
    kb = build_general_readme_keyboard()
    mid = _tg_hook("_send_telegram", _send_telegram)(
        FLEET_SESSION_NAME,
        "-",
        text,
        extra={"mode": "system", "category": "lifecycle_controls", "keyboard": kb},
    )
    mid_i = mid if isinstance(mid, int) and not isinstance(mid, bool) else 0
    if mid_i > 0:
        _save_guide_msg_id(mid_i)
    if pin and mid_i > 0:
        try:
            from fleet.notify import pin_telegram_message

            _tg_hook("pin_telegram_message", pin_telegram_message)(mid_i)
        except Exception:
            pass
    return mid_i


def bump_general_guide() -> int:
    """Ensure #General Guide is always the last card posted after General bursts."""
    return post_general_readme_card(pin=False)


def _load_router_modes_cfg() -> Dict[str, Dict[str, str]]:
    try:
        from router.config import load_modes_config

        return load_modes_config()
    except Exception:
        return {
            "zero": {"label": "🆓 zero mode", "tier": "cheap", "engine": "goose", "model": "nvidia:mistralai/mistral-large-4-1t-a52b", "description": "Free NVIDIA Mistral on Goose"},
            "pennies": {"label": "🪙 pennies mode", "tier": "cheap", "engine": "cursor", "model": "auto", "description": "Cursor auto low-cost routing"},
            "drink": {"label": "🥤 drink mode", "tier": "balanced", "engine": "cursor", "model": "cursor-grok-4.6-medium", "description": "Cursor Grok 4.6 balanced coding"},
            "lunch": {"label": "🌮 lunch mode", "tier": "smart", "engine": "goose", "model": "gemini-3.8-flash", "description": "Goose Gemini Neon smart reasoning"},
            "expert": {"label": "🎓 expert mode", "tier": "manual", "engine": "", "model": "", "description": "Manual engine & tier selection"},
        }


def _build_mode_picker() -> Tuple[str, List[List[Dict[str, str]]]]:
    modes = _load_router_modes_cfg()
    text = (
        "⚡ **Starting New Session**\n"
        "──────\n"
        "Choose a mode that reflects the budget you are allowing to this agent:"
    )
    order = ("expert", "lunch", "drink", "pennies", "zero")
    kb: List[List[Dict[str, str]]] = []
    for key in order:
        if key in modes:
            lbl = str(modes[key].get("label") or key)
            kb.append([{"text": lbl, "callback_data": f"new:mode:{key}"[:64]}])
    kb.append([{"text": "✖️ cancel", "callback_data": "new:cancel"}])
    return text, kb


def _build_modes_readme_card() -> Tuple[str, List[List[Dict[str, str]]]]:
    modes = _load_router_modes_cfg()
    lines = [
        "🎨 **Modes**",
        "Modes pair a budget level with a concrete engine and model.",
        "──────",
    ]
    for key in ("zero", "pennies", "drink", "lunch", "expert"):
        m = modes.get(key)
        if not m:
            continue
        lbl = str(m.get("label") or key)
        eng = str(m.get("engine") or "").strip()
        mod = str(m.get("model") or "").strip()
        desc = str(m.get("description") or "").strip()
        detail = f"`{eng}/{mod}`" if (eng and mod) else "manual engine & tier"
        lines.append(f"• {lbl}: {detail}" + (f" — {desc}" if desc else ""))
    kb = [
        [
            {"text": "◀️ back", "callback_data": "new:back"},
            {"text": "✖️ cancel", "callback_data": "new:cancel"},
        ]
    ]
    return "\n".join(lines), kb


def _build_engine_picker() -> Tuple[str, List[List[Dict[str, str]]]]:
    engines = list(_load_router_engines_cfg().keys())
    text = "⚡ **Starting New Session**\nStep 2/4 — Choose an **engine**:"
    row = [{"text": eng, "callback_data": f"new:eng:{eng}"[:64]} for eng in engines]
    kb = [
        row,
        [
            {"text": "◀️ back", "callback_data": "new:back"},
            {"text": "✖️ cancel", "callback_data": "new:cancel"},
        ],
    ]
    return text, kb


def _build_tier_picker(engine: str) -> Tuple[str, List[List[Dict[str, str]]]]:
    engines = _load_router_engines_cfg()
    tiers_map = engines.get(engine) or {"cheap": "", "balanced": "", "smart": ""}
    tier_order = [t for t in ("cheap", "balanced", "smart") if t in tiers_map] or list(tiers_map.keys())
    lines = ["⚡ **Starting New Session**", f"Engine: `{engine}`", "Step 3/4 — Choose a **tier**:"]
    for t in tier_order:
        model = str(tiers_map.get(t) or "").strip()
        if model:
            lines.append(f"• `{t}` → `{model}`")
    row = [{"text": t, "callback_data": f"new:tier:{engine}:{t}"[:64]} for t in tier_order]
    kb = [
        row,
        [
            {"text": "◀️ back", "callback_data": "new:mode:expert"},
            {"text": "✖️ cancel", "callback_data": "new:cancel"},
        ],
    ]
    return "\n".join(lines), kb


def _build_label_wait_card(step_x: int, step_y: int, back_cb: str) -> Tuple[str, List[List[Dict[str, str]]]]:
    text = (
        "⚡ **Starting New Session**\n"
        "──────\n"
        f"Step {step_x}/{step_y} • Give session a label (send message)"
    )
    kb = [
        [{"text": "⏭️ skip", "callback_data": "new:skip"}],
        [
            {"text": "◀️ back", "callback_data": back_cb[:64]},
            {"text": "✖️ cancel", "callback_data": "new:cancel"},
        ],
    ]
    return text, kb


def _resolve_engine_tier_cmd(
    engine: str,
    tier: str,
    name: str,
    prompt: str = "",
    *,
    model: str = "",
) -> List[str]:
    arouter = shutil.which("arouter") or "/root/atools/bin/arouter"
    cmd = [arouter, "--detach", "--label", name]
    if engine:
        cmd.extend(["--engine", engine])
    if model:
        cmd.extend(["--model", model])
    elif tier:
        cmd.append(tier)
    if prompt:
        cmd.append(prompt)
    return cmd


def _sanitize_session_label(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (raw or "").strip()).strip("-.")
    return cleaned[:48]


def has_pending_general_launch(now: Optional[float] = None) -> bool:
    if not _PENDING_LAUNCH:
        return False
    ts = time.time() if now is None else float(now)
    created = float(_PENDING_LAUNCH.get("ts") or 0.0)
    if created <= 0 or (ts - created) > _live_timer('pending_launch_ttl_s', _PENDING_LAUNCH_TTL_S, _FLEET_TIMEOUTS.pending_launch_ttl_s):
        _PENDING_LAUNCH.clear()
        return False
    return bool(_PENDING_LAUNCH.get("engine") and (_PENDING_LAUNCH.get("tier") or _PENDING_LAUNCH.get("model")))


def _spawn_pending_general_session(label_override: str = "", message_id: Optional[int] = None) -> str:
    engine = str(_PENDING_LAUNCH.get("engine") or "").strip()
    tier = str(_PENDING_LAUNCH.get("tier") or "cheap").strip()
    model = str(_PENDING_LAUNCH.get("model") or "").strip()
    mode = str(_PENDING_LAUNCH.get("mode") or tier).strip()
    picker_mid = _PENDING_LAUNCH.get("msg_id")
    _PENDING_LAUNCH.clear()

    clean_lbl = _sanitize_session_label(label_override)
    name = clean_lbl or f"tg-{mode}-{int(time.time())}"
    argv = _resolve_engine_tier_cmd(engine, tier, name, "", model=model)
    try:
        res = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=load_fleet_timeouts().spawn_cmd_timeout_s)
        if res.returncode == 0:
            _WATCH_STATE.setdefault(name, {})
            stdout_txt = str(getattr(res, "stdout", "") or "")
            m_cid = re.search(r"canonical ID:\s*([A-Za-z0-9_-]+)", stdout_txt)
            spawn_sha = m_cid.group(1)[:8] if m_cid else "-"

            try:
                rec = _sessions_topic_meta(name, spawn_sha)
                tid = int(rec.get("thread_id") or 0)
                if tid and _topic_deeplink(tid):
                    _send_open_topic_banner(
                        name,
                        spawn_sha,
                        f"⚡ Started `{_display_session(name)}`",
                        thread_id=tid,
                    )
            except Exception:
                pass
            return f"spawned {engine}/{tier}:{name}"
        err = (res.stderr or res.stdout or "").strip().splitlines()
        hint = err[-1] if err else f"exit {res.returncode}"
        _tg_hook("_send_telegram", _send_telegram)(
            FLEET_SESSION_NAME,
            "-",
            f"⚠️ Failed to spawn `{name}` ({engine}/{tier}): {hint}",
            extra={"mode": "system", "ttl_s": _live_timer("spawn_error_ttl_s", _SPAWN_ERROR_TTL_S, _FLEET_TIMEOUTS.spawn_error_ttl_s)},
        )
        return f"spawn failed {engine}/{tier}:{name}: {hint}"
    except Exception as exc:
        return f"spawn failed {engine}/{tier}:{name}: {exc}"
    finally:
        if isinstance(picker_mid, int) and picker_mid > 0:
            try:
                from fleet.notify import delete_telegram_message

                delete_telegram_message(picker_mid)
            except Exception:
                pass
        _delete_slash_command_msg(message_id)


def handle_pending_general_prompt(text: str, message_id: Optional[int] = None) -> str:
    """Consume a plain-text #General label message for the active interactive session picker."""
    if not has_pending_general_launch():
        return "unhandled"
    label_raw = (text or "").strip()
    if not label_raw:
        return "unhandled"
    return _spawn_pending_general_session(label_override=label_raw, message_id=message_id)


def format_live_screen_body(session: str) -> str:
    pane = _tg_hook("capture_pane", capture_pane)(session) or ""
    cleaned_lines = [ln.rstrip() for ln in pane.splitlines()]
    while cleaned_lines and not cleaned_lines[-1]:
        cleaned_lines.pop()
    tail = "\n".join(cleaned_lines[-35:]).strip()
    ans = tail[-2400:] if tail else "(session pane no longer active)"
    label = _display_session(session) if session else "fleet"
    stamp = time.strftime("%H:%M:%S", time.gmtime())
    return f"📺 **Live Screen · {label}** · `{stamp} UTC`\n──────\n{ans}"


def handle_callback(data: str, message_id: Optional[int] = None, thread_id: Optional[int] = None) -> str:
    raw = (data or "").strip()
    if not raw:
        return "unknown"

    if raw == "new:start":
        _PENDING_LAUNCH.clear()
        text, kb = _build_mode_picker()
        _tg_hook("_send_telegram", _send_telegram)(
            FLEET_SESSION_NAME,
            "-",
            text,
            extra={"mode": "system", "category": "lifecycle_controls", "keyboard": kb},
        )
        return "new:start"

    if raw == "new:back":
        _PENDING_LAUNCH.clear()
        text, kb = _build_mode_picker()
        if message_id:
            from fleet.notify import edit_telegram_message

            _tg_hook("edit_telegram_message", edit_telegram_message)(int(message_id), text, keyboard=kb)
        else:
            _tg_hook("_send_telegram", _send_telegram)(
                FLEET_SESSION_NAME,
                "-",
                text,
                extra={"mode": "system", "category": "lifecycle_controls", "keyboard": kb},
            )
        return "new:back"

    if raw == "new:modes_readme":
        _PENDING_LAUNCH.clear()
        text, kb = _build_modes_readme_card()
        if message_id:
            from fleet.notify import edit_telegram_message

            _tg_hook("edit_telegram_message", edit_telegram_message)(int(message_id), text, keyboard=kb)
        else:
            _tg_hook("_send_telegram", _send_telegram)(
                FLEET_SESSION_NAME,
                "-",
                text,
                extra={"mode": "system", "category": "lifecycle_controls", "keyboard": kb},
            )
        return "new:modes_readme"

    if raw.startswith("new:mode:"):
        mode_key = raw.split(":", 2)[2].strip().lower()
        if mode_key == "expert":
            _PENDING_LAUNCH.clear()
            text, kb = _build_engine_picker()
            if message_id:
                from fleet.notify import edit_telegram_message

                _tg_hook("edit_telegram_message", edit_telegram_message)(int(message_id), text, keyboard=kb)
            else:
                _tg_hook("_send_telegram", _send_telegram)(
                    FLEET_SESSION_NAME,
                    "-",
                    text,
                    extra={"mode": "system", "category": "lifecycle_controls", "keyboard": kb},
                )
            return "new:mode:expert"
        modes = _load_router_modes_cfg()
        mcfg = modes.get(mode_key)
        if mcfg:
            _PENDING_LAUNCH.clear()
            _PENDING_LAUNCH.update(
                {
                    "mode": mode_key,
                    "engine": str(mcfg.get("engine") or "").strip(),
                    "tier": str(mcfg.get("tier") or "cheap").strip(),
                    "model": str(mcfg.get("model") or "").strip(),
                    "ts": time.time(),
                    "msg_id": message_id,
                }
            )
            text, kb = _build_label_wait_card(2, 2, "new:back")
            if message_id:
                from fleet.notify import edit_telegram_message

                _tg_hook("edit_telegram_message", edit_telegram_message)(int(message_id), text, keyboard=kb)
            else:
                mid = _tg_hook("_send_telegram", _send_telegram)(
                    FLEET_SESSION_NAME,
                    "-",
                    text,
                    extra={"mode": "system", "category": "lifecycle_controls", "keyboard": kb},
                )
                if isinstance(mid, int) and not isinstance(mid, bool):
                    _PENDING_LAUNCH["msg_id"] = mid
            return f"new:mode:{mode_key}"
        return f"new:mode:{mode_key}"

    if raw.startswith("new:eng:"):
        engine = raw[8:].strip()
        if engine:
            _PENDING_LAUNCH.clear()
            text, kb = _build_tier_picker(engine)
            if message_id:
                from fleet.notify import edit_telegram_message

                _tg_hook("edit_telegram_message", edit_telegram_message)(int(message_id), text, keyboard=kb)
            else:
                _tg_hook("_send_telegram", _send_telegram)(
                    FLEET_SESSION_NAME,
                    "-",
                    text,
                    extra={"mode": "system", "category": "lifecycle_controls", "keyboard": kb},
                )
        return f"new:eng:{engine}"

    if raw.startswith("new:tier:"):
        parts = raw.split(":", 3)
        if len(parts) == 4:
            _, _, engine, tier = parts
            _PENDING_LAUNCH.clear()
            _PENDING_LAUNCH.update(
                {
                    "mode": "expert",
                    "engine": engine.strip(),
                    "tier": tier.strip(),
                    "model": "",
                    "ts": time.time(),
                    "msg_id": message_id,
                }
            )
            text, kb = _build_label_wait_card(4, 4, f"new:eng:{engine.strip()}")
            if message_id:
                from fleet.notify import edit_telegram_message

                _tg_hook("edit_telegram_message", edit_telegram_message)(int(message_id), text, keyboard=kb)
            else:
                mid = _tg_hook("_send_telegram", _send_telegram)(
                    FLEET_SESSION_NAME,
                    "-",
                    text,
                    extra={"mode": "system", "category": "lifecycle_controls", "keyboard": kb},
                )
                if isinstance(mid, int) and not isinstance(mid, bool):
                    _PENDING_LAUNCH["msg_id"] = mid
            return f"new:tier:{engine}:{tier}"

    if raw == "new:skip":
        if not has_pending_general_launch():
            return "new:skip:expired"
        return _spawn_pending_general_session(label_override="", message_id=None)

    if raw == "new:cancel":
        _PENDING_LAUNCH.clear()
        if message_id:
            try:
                from fleet.notify import delete_telegram_message

                delete_telegram_message(int(message_id))
            except Exception:
                pass
        return "new:cancel"

    if raw.startswith("remopts:"):
        batch_id = raw[8:].strip()
        text, kb = _format_removed_resume_picker(batch_id)
        _tg_hook("_send_telegram", _send_telegram)(
            FLEET_SESSION_NAME,
            "-",
            text,
            extra={
                "mode": "system",
                "category": "lifecycle_controls",
                "ttl_s": _live_timer("fleet_options_ttl_s", _FLEET_OPTIONS_TTL_S, _FLEET_TIMEOUTS.fleet_options_ttl_s),
                "keyboard": kb,
            },
        )
        return f"remopts:{batch_id}"

    if raw.startswith("remgo:"):
        parts = raw.split(":", 2)
        if len(parts) == 3:
            _, batch_id, idx_s = parts
            try:
                idx = int(idx_s)
            except ValueError:
                idx = 0
            items = _REMOVED_BATCHES.get(batch_id) or []
            if 1 <= idx <= len(items):
                picked = items[idx - 1]
                if message_id:
                    try:
                        from fleet.notify import delete_telegram_message

                        delete_telegram_message(int(message_id))
                    except Exception:
                        pass
                return handle_callback(f"reopen:{picked['session']}:{picked.get('sha') or '-'}")
        return "remgo:missing"

    if raw in ("readme:guide", "readme:wiki"):
        from fleet.transports.telegram.keyboards import build_general_readme_submenu_keyboard

        sub_kb = build_general_readme_submenu_keyboard()
        if message_id:
            from fleet.notify import edit_telegram_reply_markup

            _tg_hook("edit_telegram_reply_markup", edit_telegram_reply_markup)(
                int(message_id), keyboard=sub_kb
            )
        return raw

    if raw == "readme:back":
        from fleet.transports.telegram.keyboards import build_general_readme_keyboard

        if message_id:
            from fleet.notify import edit_telegram_reply_markup

            _tg_hook("edit_telegram_reply_markup", edit_telegram_reply_markup)(
                int(message_id), keyboard=build_general_readme_keyboard()
            )
        return "readme:back"

    if raw.startswith("readme:card:"):
        topic = raw.split(":", 2)[2].strip().lower()
        from fleet.cards import (
            format_general_engines_card,
            format_general_expert_card,
            format_general_modes_card,
            format_general_sessions_guide_card,
            format_general_tiers_card,
            format_general_wiki_card,
        )
        from fleet.transports.telegram.keyboards import build_readme_card_keyboard

        card_map = {
            "topics": format_general_wiki_card,
            "modes": format_general_modes_card,
            "expert": format_general_expert_card,
            "engines": format_general_engines_card,
            "tiers": format_general_tiers_card,
            "sessions": format_general_sessions_guide_card,
        }
        fn = card_map.get(topic)
        if fn is not None:
            from fleet.cards import format_ephemeral_card_with_bar
            from fleet.notify import register_ephemeral_bar

            base_body = fn()
            kb = build_readme_card_keyboard(topic)
            ttl_s = _live_timer("readme_card_ttl_s", _README_CARD_TTL_S, _FLEET_TIMEOUTS.readme_card_ttl_s)
            rendered = format_ephemeral_card_with_bar(base_body, ttl_s, ttl_s)
            guide_mid = _load_guide_msg_id()
            # If clicked from an already-open transient readme card, edit it in-place;
            # if clicked from the Guide, post a new transient card without bumping the Guide.
            global _ACTIVE_README_MSG_ID
            if message_id and guide_mid > 0 and int(message_id) != guide_mid:
                from fleet.notify import edit_telegram_message

                _tg_hook("edit_telegram_message", edit_telegram_message)(
                    int(message_id), rendered, keyboard=kb
                )
                _ACTIVE_README_MSG_ID = int(message_id)
                register_ephemeral_bar(
                    int(message_id),
                    base_text=base_body,
                    total_s=ttl_s,
                    keyboard=kb,
                    kind="countdown",
                )
            else:
                if _ACTIVE_README_MSG_ID > 0:
                    try:
                        from fleet.notify import delete_telegram_message

                        _tg_hook("delete_telegram_message", delete_telegram_message)(
                            int(_ACTIVE_README_MSG_ID)
                        )
                    except Exception:
                        pass
                    _ACTIVE_README_MSG_ID = 0
                mid = _tg_hook("_send_telegram", _send_telegram)(
                    FLEET_SESSION_NAME,
                    "-",
                    rendered,
                    extra={
                        "mode": "system",
                        "category": "lifecycle_controls",
                        "ttl_s": ttl_s,
                        "keyboard": kb,
                    },
                )
                if isinstance(mid, int) and not isinstance(mid, bool) and mid > 0:
                    _ACTIVE_README_MSG_ID = int(mid)
                    register_ephemeral_bar(
                        mid,
                        base_text=base_body,
                        total_s=ttl_s,
                        keyboard=kb,
                        kind="countdown",
                    )
                if message_id and guide_mid > 0 and int(message_id) == guide_mid:
                    try:
                        from fleet.notify import edit_telegram_reply_markup
                        from fleet.transports.telegram.keyboards import build_general_readme_keyboard

                        _tg_hook("edit_telegram_reply_markup", edit_telegram_reply_markup)(
                            int(guide_mid), keyboard=build_general_readme_keyboard()
                        )
                    except Exception:
                        pass
        return raw

    if raw == "readme:options":
        from fleet.cards import format_ephemeral_card_with_bar, format_general_options_card
        from fleet.notify import global_forward_thinking_enabled, register_ephemeral_bar
        from fleet.transports.telegram.keyboards import build_general_options_keyboard

        base_body = format_general_options_card()
        kb = build_general_options_keyboard(forward_thinking=global_forward_thinking_enabled())
        ttl_s = _live_timer("fleet_options_ttl_s", _FLEET_OPTIONS_TTL_S, _FLEET_TIMEOUTS.fleet_options_ttl_s)
        rendered = format_ephemeral_card_with_bar(base_body, ttl_s, ttl_s)
        mid = _tg_hook("_send_telegram", _send_telegram)(
            FLEET_SESSION_NAME,
            "-",
            rendered,
            extra={
                "mode": "system",
                "category": "lifecycle_controls",
                "ttl_s": ttl_s,
                "keyboard": kb,
            },
        )
        if isinstance(mid, int) and not isinstance(mid, bool) and mid > 0:
            register_ephemeral_bar(
                mid,
                base_text=base_body,
                total_s=ttl_s,
                keyboard=kb,
                kind="countdown",
            )
        return "readme:options"

    if raw.startswith("fleetopt:"):
        action = raw[9:].strip()
        if action == "toggle_thoughts":
            from fleet.cards import format_ephemeral_card_with_bar, format_general_options_card
            from fleet.notify import (
                edit_telegram_message,
                global_forward_thinking_enabled,
                register_ephemeral_bar,
                set_global_forward_thinking,
            )
            from fleet.transports.telegram.keyboards import build_general_options_keyboard

            new_val = set_global_forward_thinking(not global_forward_thinking_enabled())
            base_body = format_general_options_card()
            kb = build_general_options_keyboard(forward_thinking=new_val)
            ttl_s = _live_timer("fleet_options_ttl_s", _FLEET_OPTIONS_TTL_S, _FLEET_TIMEOUTS.fleet_options_ttl_s)
            if message_id:
                _tg_hook("edit_telegram_message", edit_telegram_message)(
                    int(message_id),
                    format_ephemeral_card_with_bar(base_body, ttl_s, ttl_s),
                    keyboard=kb,
                )
                register_ephemeral_bar(
                    int(message_id),
                    base_text=base_body,
                    total_s=ttl_s,
                    keyboard=kb,
                    kind="countdown",
                )
            return f"fleetopt:toggle_thoughts:{'on' if new_val else 'off'}"
        if action == "close":
            if message_id:
                try:
                    from fleet.notify import delete_telegram_message

                    delete_telegram_message(int(message_id))
                except Exception:
                    pass
            return "fleetopt:close"
        if action == "clear_confirm":
            kb = [
                [
                    {"text": "⚠️ confirm clear General", "callback_data": "fleetopt:clear"},
                    {"text": "✖️ cancel", "callback_data": "fleetopt:close"},
                ]
            ]
            if message_id:
                from fleet.cards import format_ephemeral_card_with_bar
                from fleet.notify import edit_telegram_message, register_ephemeral_bar

                ttl_s = _live_timer("fleet_options_ttl_s", _FLEET_OPTIONS_TTL_S, _FLEET_TIMEOUTS.fleet_options_ttl_s)
                c_body = "⚠️ **Clear #General?**\nThis clears tracked messages in `#General` and reposts the Guide."
                _tg_hook("edit_telegram_message", edit_telegram_message)(
                    int(message_id),
                    format_ephemeral_card_with_bar(c_body, ttl_s, ttl_s),
                    keyboard=kb,
                )
                register_ephemeral_bar(
                    int(message_id),
                    base_text=c_body,
                    total_s=ttl_s,
                    keyboard=kb,
                    kind="countdown",
                )
            return "fleetopt:clear_confirm"
        if action == "remove_inactive_confirm":
            kb = [
                [
                    {"text": "⚠️ confirm remove inactive", "callback_data": "fleetopt:remove_inactive"},
                    {"text": "✖️ cancel", "callback_data": "fleetopt:close"},
                ]
            ]
            if message_id:
                from fleet.cards import format_ephemeral_card_with_bar
                from fleet.notify import edit_telegram_message, register_ephemeral_bar

                ttl_s = _live_timer("fleet_options_ttl_s", _FLEET_OPTIONS_TTL_S, _FLEET_TIMEOUTS.fleet_options_ttl_s)
                c_body = "⚠️ **Remove inactive topics?**\nThis removes all exited, unstarred forum topics."
                _tg_hook("edit_telegram_message", edit_telegram_message)(
                    int(message_id),
                    format_ephemeral_card_with_bar(c_body, ttl_s, ttl_s),
                    keyboard=kb,
                )
                register_ephemeral_bar(
                    int(message_id),
                    base_text=c_body,
                    total_s=ttl_s,
                    keyboard=kb,
                    kind="countdown",
                )
            return "fleetopt:remove_inactive_confirm"
        if action == "remove_inactive":
            if message_id:
                try:
                    from fleet.notify import delete_telegram_message

                    delete_telegram_message(int(message_id))
                except Exception:
                    pass
            return handle_slash("remove_inactive_topics", "")
        if action == "gc":
            if message_id:
                try:
                    from fleet.notify import delete_telegram_message

                    delete_telegram_message(int(message_id))
                except Exception:
                    pass
            return handle_slash("gc", "")
        if action == "clear":
            return handle_slash("clear", "", message_id=message_id, thread_id=1)
        if action == "remove_all_confirm":
            kb = [
                [
                    {"text": "⚠️ confirm remove all", "callback_data": "fleetopt:remove_all"},
                    {"text": "✖️ cancel", "callback_data": "fleetopt:close"},
                ]
            ]
            if message_id:
                from fleet.cards import format_ephemeral_card_with_bar
                from fleet.notify import edit_telegram_message, register_ephemeral_bar

                ttl_s = _live_timer("fleet_options_ttl_s", _FLEET_OPTIONS_TTL_S, _FLEET_TIMEOUTS.fleet_options_ttl_s)
                c_body = "⚠️ **Remove all forum topics?**\nThis removes every session topic."
                _tg_hook("edit_telegram_message", edit_telegram_message)(
                    int(message_id),
                    format_ephemeral_card_with_bar(c_body, ttl_s, ttl_s),
                    keyboard=kb,
                )
                register_ephemeral_bar(
                    int(message_id),
                    base_text=c_body,
                    total_s=ttl_s,
                    keyboard=kb,
                    kind="countdown",
                )
            return "fleetopt:remove_all_confirm"
        if action == "remove_all":
            if message_id:
                try:
                    from fleet.notify import delete_telegram_message

                    delete_telegram_message(int(message_id))
                except Exception:
                    pass
            return handle_slash("remove_all_topics", "")

    if raw == "sessions:open":
        send_sessions_card(page=0, needle="")
        return "sessions"

    if raw == "sessions:all" or raw.startswith("sessions:") or raw.startswith("go:"):
        try:
            from fleet.notify import (
                delete_telegram_message,
                finalize_ephemeral_messages,
                is_sessions_panel_message,
                retire_sessions_panels,
            )

            if message_id and is_sessions_panel_message(int(message_id)):
                delete_telegram_message(int(message_id))
            retire_sessions_panels(0.0)
            finalize_ephemeral_messages()
        except Exception:
            pass

    if raw == "sessions:all" or raw.startswith("sessions:"):
        if raw == "sessions:inactive":
            send_sessions_card(page=0, needle="", view="inactive")
            return "sessions"
        if raw in ("sessions:next", "sessions:page:next"):
            send_sessions_card(page=_SESSIONS_PAGE + 1, view="inactive")
            return "sessions"
        if raw in ("sessions:prev", "sessions:page:prev"):
            send_sessions_card(page=max(0, _SESSIONS_PAGE - 1), view="inactive")
            return "sessions"
        send_sessions_card(page=0, needle="", view="auto")
        return "sessions"

    if raw.startswith("go:"):
        try:
            idx = int(raw[3:].strip() or "0")
        except ValueError:
            idx = 0
        return handle_sessions_pick(idx)

    if raw.startswith("maxturns:"):
        parts = raw.split(":", 2)
        if len(parts) == 3:
            _, act, sess = parts
            if act == "yes" and sess:
                from fleet.notify import edit_telegram_reply_markup
                tel = _tg_hook("_get_telemetry", _get_telemetry)(sess)
                sha = str(tel.get("sha") or "-")
                res = _tg_hook("handle_swipe_reply", handle_swipe_reply)(sess, sha, "Yes", message_id=message_id)
                if message_id:
                    edit_telegram_reply_markup(message_id, keyboard=[])
                return f"maxturns:{res}"

    if raw.startswith("appr:"):
        parts = raw.split(":", 2)
        if len(parts) == 3:
            _, act, sess = parts
            return _tg_hook("handle_approval_callback", handle_approval_callback)(sess, act, message_id=message_id)

    if raw.startswith("qst:"):
        parts = raw.split(":", 2)
        if len(parts) == 3:
            _, act, sess = parts
            return _tg_hook("handle_question_callback", handle_question_callback)(sess, act, message_id=message_id)

    if raw.startswith("reopen:"):
        rest = raw[7:]
        parts = rest.split(":", 1)
        session = (parts[0] or "").strip()
        sha = (parts[1] if len(parts) > 1 else "-") or "-"
        if session:
            try:
                from fleet.cards import _balance_md_code, _md_quote_block, _ready_summary_lines, _strip_wrapping_quotes
                from fleet.notify import (
                    cancel_kill_autoclose,
                    get_or_create_forum_topic,
                    session_user_and_ready_excerpts,
                    update_forum_topic_status,
                    upsert_topic_record,
                )

                cancel_kill_autoclose(session)
                upsert_topic_record(
                    session,
                    state="working",
                    manual_attach=True,
                    closed_at=None,
                    last_active_at=time.time(),
                    thread_id=0,
                )
                get_or_create_forum_topic(session, icon="🔄", suffix="Reopened")
                update_forum_topic_status(session, icon="🔄", suffix="Reopened")
                user_ex, ready_ex = session_user_and_ready_excerpts(session)
                user_bit = _balance_md_code(_strip_wrapping_quotes(user_ex[:800])) if user_ex else ""
                recap_parts = [
                    "👤 last request",
                    _md_quote_block(user_bit or "—"),
                    "",
                    *_ready_summary_lines(ready_ex),
                ]
                body = "\n".join(recap_parts).strip()
                _tg_hook("_send_telegram", _send_telegram)(
                    session,
                    sha,
                    body,
                    extra={"mode": "turn", "footer": f"▶️ Resumed · {_display_session(session)}"},
                )
                rec = _sessions_topic_meta(session, sha)
                url = _topic_deeplink(int(rec.get("thread_id") or 0))
                gen_extra: Dict[str, Any] = {"mode": "system"}
                if url:
                    gen_extra["keyboard"] = [[{"text": f"↗️ open {_display_session(session)}", "url": url}]]
                _tg_hook("_send_telegram", _send_telegram)(
                    FLEET_SESSION_NAME,
                    sha,
                    f"▶️ Resumed `{_display_session(session)}`",
                    extra=gen_extra,
                )
                bump_general_guide()
                # Silent resume: await user's real follow-up.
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
                md_text = ""
                try:
                    from sessions.cli import session_markdown_dump

                    md_text = session_markdown_dump(session) or (
                        session_markdown_dump(sha) if (sha and sha != "-") else ""
                    ) or ""
                except Exception:
                    md_text = ""
                if not md_text.strip():
                    md_text = f"# Log for `{session}`\n\n```\n{_session_log_excerpt(session, sha)}\n```\n"
                safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", session).strip("._") or "session"
                out_dir = Path("/tmp/atools_logs")
                out_dir.mkdir(parents=True, exist_ok=True)
                md_path = out_dir / f"{safe_name}.md"
                md_path.write_text(md_text, encoding="utf-8")
                from fleet.notify import dedicated_topic_id, send_telegram_document

                has_open_topic = bool(dedicated_topic_id(session))
                from_general = (thread_id is not None and int(thread_id) <= 1) or not has_open_topic
                doc_target = FLEET_SESSION_NAME if from_general else session
                doc_mode = "system" if from_general else "turn"
                sent_doc = _tg_hook("send_telegram_document", send_telegram_document)(
                    doc_target,
                    md_path,
                    caption=f"📜 {session}.md",
                    extra={"mode": doc_mode},
                )
                try:
                    md_path.unlink(missing_ok=True)
                except Exception:
                    pass
                if not sent_doc:
                    from fleet.transports.telegram.keyboards import build_purged_topic_keyboard

                    excerpt = _session_log_excerpt(session, sha)
                    _tg_hook("_send_telegram", _send_telegram)(
                        FLEET_SESSION_NAME,
                        sha,
                        f"📜 Log for `{session}`:\n\n{excerpt}",
                        extra={"mode": "system", "keyboard": build_purged_topic_keyboard(session, sha)},
                    )
            except Exception:
                pass
        return "log"

    if raw == "ps:refresh":
        send_sessions_card()
        return "sessions"

    if raw.startswith("screen:") or raw.startswith("screen_refresh:"):
        is_refresh = raw.startswith("screen_refresh:")
        rest = raw[15:] if is_refresh else raw[7:]
        parts = rest.split(":", 1)
        session = parts[0] if parts else ""
        sha = parts[1] if len(parts) > 1 else "-"
        base_body = format_live_screen_body(session)
        ttl_s = _LIVE_SCREEN_TTL_S
        kb = [
            [
                {"text": "🔄 refresh", "callback_data": f"screen_refresh:{session}:{sha}"[:64]},
                {"text": "✖️ close", "callback_data": "fleetopt:close"},
            ]
        ]
        from fleet.cards import format_ephemeral_card_with_bar
        from fleet.notify import dedicated_topic_id, edit_telegram_message, register_ephemeral_bar

        rendered = format_ephemeral_card_with_bar(base_body, ttl_s, ttl_s)
        if is_refresh and message_id:
            _tg_hook("edit_telegram_message", edit_telegram_message)(
                int(message_id),
                rendered,
                keyboard=kb,
            )
            try:
                register_ephemeral_bar(
                    int(message_id),
                    base_text=base_body,
                    total_s=ttl_s,
                    keyboard=kb,
                    kind="countdown",
                    live_session=session,
                )
            except Exception:
                pass
            return "screen_refresh"
        extra_send: Dict[str, Any] = {"mode": "system", "ttl_s": ttl_s, "keyboard": kb}
        if session:
            try:
                tid = dedicated_topic_id(session)
                if tid:
                    extra_send["message_thread_id"] = int(tid)
            except Exception:
                pass
        mid = _tg_hook("_send_telegram", _send_telegram)(
            session or "fleet",
            sha,
            rendered,
            extra=extra_send,
        )
        if isinstance(mid, int) and not isinstance(mid, bool) and mid > 0:
            try:
                register_ephemeral_bar(
                    int(mid),
                    base_text=base_body,
                    total_s=ttl_s,
                    keyboard=kb,
                    kind="countdown",
                    live_session=session,
                )
            except Exception:
                pass
        return "screen"

    if raw.startswith("diff:"):
        rest = raw[5:]
        parts = rest.split(":", 1)
        session = parts[0] if parts else ""
        sha = parts[1] if len(parts) > 1 else ""
        body = _git_diff_excerpt(session, sha)
        _tg_hook("_send_telegram", _send_telegram)(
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
        tel = _tg_hook("_get_telemetry", _get_telemetry)(session) or _tg_hook("_get_telemetry", _get_telemetry)(sha)
        tools = tel.get("recent_tools") or []
        tools_s = ", ".join(str(t) for t in tools) if isinstance(tools, list) and tools else "(no tool calls recorded)"
        _tg_hook("_send_telegram", _send_telegram)(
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
                from fleet.notify import begin_telegram_kill

                _tg_hook("kill_session", kill_session)(session)
                begin_telegram_kill(session)
            except Exception:
                pass
        return "kill"

    if raw.startswith("keep:"):
        session = raw[5:].strip()
        if session:
            try:
                from fleet.notify import set_topic_keep

                set_topic_keep(session)
                rec_keep = False
                try:
                    from fleet.notify import get_topic_record

                    rec_keep = bool((get_topic_record(session) or {}).get("keep"))
                except Exception:
                    rec_keep = False
                flag = "📌 saved" if rec_keep else "unpinned"
                _tg_hook("_send_telegram", _send_telegram)(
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
                from fleet.notify import delete_forum_topic

                delete_forum_topic(session)
                _tg_hook("_send_telegram", _send_telegram)(
                    FLEET_SESSION_NAME,
                    "-",
                    f"🗑 Removed topic `{session}`.",
                    extra={"mode": "system"},
                )
            except Exception:
                pass
        return "deltopic"

    if raw.startswith("think:"):
        parts = raw.split(":")
        sub = (parts[1] if len(parts) > 1 else "").strip().lower()
        session = (parts[2] if len(parts) > 2 else "").strip()
        sha = (parts[3] if len(parts) > 3 else "-") or "-"
        if session:
            try:
                from fleet.notify import (
                    edit_telegram_reply_markup,
                    forward_thinking_enabled,
                    get_topic_record,
                    set_topic_forward_thinking,
                )
                from fleet.transports.telegram.keyboards import build_options_keyboard

                if sub == "off":
                    set_topic_forward_thinking(session, False)
                    eff = False
                elif sub == "on":
                    set_topic_forward_thinking(session, True)
                    eff = True
                elif sub == "default":
                    set_topic_forward_thinking(session, None)
                    eff = forward_thinking_enabled(session)
                else:
                    eff = not forward_thinking_enabled(session)
                    set_topic_forward_thinking(session, eff)

                if sub == "toggle" and message_id:
                    is_starred = bool((get_topic_record(session) or {}).get("keep"))
                    kb = build_options_keyboard(session, sha, starred=is_starred, thoughts_enabled=eff)
                    _tg_hook("edit_telegram_reply_markup", edit_telegram_reply_markup)(
                        int(message_id), keyboard=kb
                    )
                elif message_id and sub in ("on", "off"):
                    next_btn = (
                        {"text": "🔕 mute thoughts", "callback_data": f"think:off:{session}"[:64]}
                        if eff
                        else {"text": "🔔 unmute thoughts", "callback_data": f"think:on:{session}"[:64]}
                    )
                    _tg_hook("edit_telegram_reply_markup", edit_telegram_reply_markup)(
                        int(message_id), keyboard=[[next_btn]]
                    )
                    state_txt = "ON" if eff else "OFF (muted for this topic)"
                    _tg_hook("_send_telegram", _send_telegram)(
                        session,
                        sha,
                        f"💭 Silent thinking cards: **{state_txt}**.",
                        extra={"mode": "status", "category": "lifecycle_controls", "disable_notification": True, "keyboard": []},
                    )
                return f"think:{'on' if eff else 'off'}"
            except Exception:
                pass
        return "think"

    if raw.startswith("opts:"):
        rest = raw[5:]
        parts = rest.split(":", 1)
        session = (parts[0] or "").strip()
        sha = (parts[1] if len(parts) > 1 else "-") or "-"
        if session:
            try:
                from fleet.notify import (
                    edit_telegram_reply_markup,
                    forward_thinking_enabled,
                    get_topic_record,
                )
                from fleet.transports.telegram.keyboards import build_options_keyboard

                is_starred = bool((get_topic_record(session) or {}).get("keep"))
                th_on = forward_thinking_enabled(session)
                kb = build_options_keyboard(session, sha, starred=is_starred, thoughts_enabled=th_on)
                if message_id:
                    _tg_hook("edit_telegram_reply_markup", edit_telegram_reply_markup)(
                        int(message_id), keyboard=kb
                    )
                else:
                    _tg_hook("_send_telegram", _send_telegram)(
                        session,
                        sha,
                        f"⚙️ Options · `{session}`",
                        extra={"mode": "turn", "keyboard": kb},
                    )
            except Exception:
                pass
        return "opts"

    if raw.startswith("params:"):
        rest = raw[7:]
        parts = rest.split(":", 1)
        session = (parts[0] or "").strip()
        sha = (parts[1] if len(parts) > 1 else "-") or "-"
        if session:
            try:
                body = _session_params_text(session, sha)
                _tg_hook("_send_telegram", _send_telegram)(
                    session,
                    sha,
                    body,
                    extra={"mode": "turn", "footer": f"⚙️ Params · {session}"},
                )
            except Exception:
                pass
        return "params"

    if raw.startswith("star:"):
        session = raw[5:].strip()
        if session:
            try:
                from fleet.notify import set_topic_keep, get_topic_record
                set_topic_keep(session)
                rec_keep = bool((get_topic_record(session) or {}).get("keep"))
                shown = _display_session(session)
                if rec_keep:
                    msg_text = f"⭐ `{shown}` won't be removed"
                else:
                    msg_text = f"☆ `{shown}` is subject to timed removal"
                _tg_hook("_send_telegram", _send_telegram)(
                    session,
                    "-",
                    msg_text,
                    extra={"mode": "status", "category": "lifecycle_controls"},
                )
            except Exception:
                pass
        return "star"

    if raw.startswith("letgo:"):
        session = raw[6:].strip()
        if session:
            try:
                from fleet.notify import begin_telegram_let_go

                begin_telegram_let_go(session)
            except Exception:
                pass
        return "letgo"

    if raw.startswith("abort:"):
        session = raw[6:].strip()
        if session:
            try:
                from fleet.notify import cancel_let_go_autoclose

                cancel_let_go_autoclose(session)
                _tg_hook("_send_telegram", _send_telegram)(
                    session,
                    "-",
                    f"✋ Aborted let-go for `{session}`.",
                    extra={"mode": "turn", "footer": "✋ Aborted"},
                )
            except Exception:
                pass
        return "abort"

    return "unknown"


def _normalize_telegram_cli_text(raw: str) -> str:
    """Normalize mobile/desktop smart quotes and smart-dash flags without mangling prose."""
    text = (raw or "").strip()
    if not text:
        return ""
    text = text.translate(
        str.maketrans(
            {
                "\u201c": '"',
                "\u201d": '"',
                "\u201e": '"',
                "\u201f": '"',
                "\u2018": "'",
                "\u2019": "'",
                "\u201a": "'",
                "\u201b": "'",
            }
        )
    )
    # Convert leading em-dash / en-dash / minus directly attached to a flag name (e.g. —label -> --label)
    text = re.sub(r"(^|\s)[\u2014\u2013\u2212](?=[A-Za-z][A-Za-z0-9_-]*)", r"\1--", text)
    return text


def _tokenize_telegram_launch_args(raw: str) -> List[str]:
    norm = _normalize_telegram_cli_text(raw)
    if not norm:
        return []
    try:
        tokens = shlex.split(norm)
    except ValueError:
        tokens = norm.split()
    return [t for t in tokens if t]


def _resolve_tier_cmd(tier: str, name: str, prompt: str) -> List[str]:
    arouter = shutil.which("arouter") or "/root/atools/bin/arouter"
    tokens = _tokenize_telegram_launch_args(prompt)
    if not tokens:
        return [arouter, "--detach", "--name", name, tier]
    return [arouter, "--detach", "--name", name, tier, *tokens]


def _delete_slash_command_msg(message_id: Optional[int]) -> None:
    if isinstance(message_id, int) and message_id > 0:
        try:
            from fleet.notify import delete_telegram_message

            delete_telegram_message(int(message_id))
        except Exception:
            pass


def handle_slash(
    command: str,
    args: str,
    message_id: Optional[int] = None,
    thread_id: Optional[int] = None,
) -> str:
    cmd = (command or "").strip().lstrip("/").split("@", 1)[0].lower()
    arg = (args or "").strip()

    if cmd in (
        "remove_all_topics",
        "remove-all-topics",
        "remove_inactive_topics",
        "remove-inactive-topics",
        "nuke_topics",
        "cleartopics",
        "ps",
        "sessions",
        "topics",
        "cheap",
        "balanced",
        "smart",
        "garbage-collector",
        "garbage_collector",
        "gc",
        "gctopics",
        "kill",
    ):
        _delete_slash_command_msg(message_id)

    if cmd in ("thoughts", "thinking"):
        from fleet.notify import (
            forward_thinking_enabled,
            global_forward_thinking_enabled,
            resolve_session_by_topic,
            set_global_forward_thinking,
            set_topic_forward_thinking,
            topic_forward_thinking_override,
        )

        target_sess = ""
        if isinstance(thread_id, int) and thread_id > 1:
            target_sess = resolve_session_by_topic(thread_id) or ""

        low_arg = arg.lower()
        if not target_sess:
            if low_arg in ("on", "1", "true", "enable"):
                val = set_global_forward_thinking(True)
            elif low_arg in ("off", "0", "false", "disable", "mute"):
                val = set_global_forward_thinking(False)
            elif low_arg in ("toggle", ""):
                val = set_global_forward_thinking(not global_forward_thinking_enabled())
            else:
                val = global_forward_thinking_enabled()
            _tg_hook("_send_telegram", _send_telegram)(
                FLEET_SESSION_NAME,
                "-",
                f"💭 Global silent thinking cards: **{'ON' if val else 'OFF'}**.",
                extra={"mode": "system", "category": "lifecycle_controls", "disable_notification": True},
            )
            return f"thoughts:global:{'on' if val else 'off'}"

        if low_arg in ("on", "1", "true", "enable"):
            set_topic_forward_thinking(target_sess, True)
        elif low_arg in ("off", "0", "false", "disable", "mute"):
            set_topic_forward_thinking(target_sess, False)
        elif low_arg in ("default", "reset", "inherit"):
            set_topic_forward_thinking(target_sess, None)
        elif low_arg in ("toggle", ""):
            set_topic_forward_thinking(target_sess, not forward_thinking_enabled(target_sess))
        eff = forward_thinking_enabled(target_sess)
        ovr = topic_forward_thinking_override(target_sess)
        scope_note = "topic override" if isinstance(ovr, bool) else "inherits #General"
        _tg_hook("_send_telegram", _send_telegram)(
            target_sess,
            "-",
            f"💭 Silent thinking cards for `{target_sess}`: **{'ON' if eff else 'OFF'}** ({scope_note}).",
            extra={"mode": "status", "category": "lifecycle_controls", "disable_notification": True, "keyboard": []},
        )
        return f"thoughts:topic:{'on' if eff else 'off'}"

    if cmd in ("clear", "cls"):
        from fleet.notify import (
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
        if target_sess == FLEET_SESSION_NAME:
            post_general_readme_card(pin=False)
        return f"clear: {deleted}"

    if cmd in ("readme", "help"):
        _delete_slash_command_msg(message_id)
        post_general_readme_card(pin=False)
        return "readme"

    if cmd in ("remove_all_topics", "remove-all-topics", "nuke_topics", "cleartopics"):
        from fleet.notify import delete_all_forum_topics, delete_telegram_message
        if isinstance(message_id, int) and message_id > 0:
            try:
                delete_telegram_message(int(message_id))
            except Exception:
                pass
        removed_tids = delete_all_forum_topics(include_kept=True)
        _tg_hook("_send_telegram", _send_telegram)(
            FLEET_SESSION_NAME,
            "-",
            f"🧹 Removed {len(removed_tids)} forum topic(s).",
            extra={"mode": "system"},
        )
        return f"remove_all_topics: {len(removed_tids)}"

    if cmd in ("remove_inactive_topics", "remove-inactive-topics"):
        from fleet.cards import format_removed_inactive_summary_chunks
        from fleet.notify import (
            delete_forum_topic,
            load_topics_registry,
            session_user_and_ready_excerpts,
        )

        running_names = {
            str(e.get("session") or e.get("name") or "")
            for e in (_tg_hook("get_running_sessions", get_running_sessions)() or [])
            if isinstance(e, dict)
        }
        try:
            from router.process import list_active_tmux_sessions
            running_names |= set(list_active_tmux_sessions() or [])
        except Exception:
            pass
        topics = (load_topics_registry().get("topics") or {})
        removed_entries: List[Dict[str, Any]] = []
        for name, rec in list(topics.items()):
            if not isinstance(rec, dict):
                continue
            sess = str(rec.get("session") or name)
            if not sess or sess == FLEET_SESSION_NAME or sess in running_names:
                continue
            if str(rec.get("state") or "") == "purged" or rec.get("keep"):
                continue
            try:
                if delete_forum_topic(sess):
                    try:
                        user_ex, ready_ex = session_user_and_ready_excerpts(sess)
                    except Exception:
                        user_ex, ready_ex = "", ""
                    removed_entries.append(
                        {
                            "session": sess,
                            "sha": str(rec.get("sha") or "-")[:8],
                            "user": user_ex,
                            "ready": ready_ex,
                        }
                    )
            except Exception:
                pass
        if not removed_entries:
            _tg_hook("_send_telegram", _send_telegram)(
                FLEET_SESSION_NAME,
                "-",
                "No inactive topics to remove.",
                extra={
                    "mode": "system",
                    "category": "lifecycle_controls",
                    "ttl_s": _live_timer("empty_sweep_ttl_s", _EMPTY_SWEEP_TTL_S, _FLEET_TIMEOUTS.empty_sweep_ttl_s),
                },
            )
            return "remove_inactive_topics: 0"
        batch_id = _store_removed_batch(removed_entries)
        summary_chunks = format_removed_inactive_summary_chunks(
            removed_entries,
            display_label_fn=_display_session,
        )
        for idx, chunk in enumerate(summary_chunks):
            extra_rem: Dict[str, Any] = {"mode": "system", "category": "lifecycle_controls"}
            if idx == len(summary_chunks) - 1:
                extra_rem["keyboard"] = [[{"text": "options", "callback_data": f"remopts:{batch_id}"[:64]}]]
            _tg_hook("_send_telegram", _send_telegram)(
                FLEET_SESSION_NAME,
                "-",
                chunk,
                extra=extra_rem,
            )
        bump_general_guide()
        return f"remove_inactive_topics: {len(removed_entries)}"

    if cmd in ("ps", "sessions", "topics"):
        return handle_sessions_query(arg)

    if cmd in ("cheap", "balanced", "smart", "acheap", "abalanced", "asmart"):
        tier = cmd[1:] if cmd.startswith("a") else cmd
        if not arg:
            _tg_hook("_send_telegram", _send_telegram)(FLEET_SESSION_NAME, "-", f"Usage: /{cmd} <prompt>", extra={"mode": "system"})
            return f"usage: /{cmd} <prompt>"
        name = f"tg-{tier}-{int(time.time())}"
        argv = _resolve_tier_cmd(tier, name, arg)
        try:
            res = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            if res.returncode == 0:
                stdout_txt = str(getattr(res, "stdout", "") or "")
                m_sess = re.search(r"Detached session '([^']+)' spawned", stdout_txt)
                resolved_name = m_sess.group(1).strip() if m_sess else name
                m_cid = re.search(r"canonical ID:\s*([A-Za-z0-9_-]+)", stdout_txt)
                spawn_sha = m_cid.group(1)[:8] if m_cid else "-"
                m_prompt = re.search(r"\[arouter\] Prompt:\s*(.+)", stdout_txt)
                resolved_prompt = m_prompt.group(1).strip() if m_prompt else arg
                # Record user prompt in state & user_stamp so the initial prompt shows once at the top of the new topic
                sess_state = _WATCH_STATE.setdefault(resolved_name, {})
                sess_state["last_tg_user_prompt"] = resolved_prompt
                from fleet.notify import remember_user_prompt, send_chat_action

                remember_user_prompt(resolved_name, resolved_prompt)
                send_chat_action(resolved_name, action="typing")
                try:
                    rec = _sessions_topic_meta(resolved_name, spawn_sha)
                    tid = int(rec.get("thread_id") or 0)
                    if tid and _topic_deeplink(tid):
                        _send_open_topic_banner(
                            resolved_name,
                            spawn_sha,
                            f"⚡ Started `{_display_session(resolved_name)}`",
                            thread_id=tid,
                        )
                except Exception:
                    pass
                return f"spawned {tier}:{resolved_name}"
            err = (res.stderr or res.stdout or "").strip().splitlines()
            hint = err[-1] if err else f"exit {res.returncode}"
            _tg_hook("_send_telegram", _send_telegram)(FLEET_SESSION_NAME, "-", f"⚠️ Failed to spawn {name}: {hint}", extra={"mode": "system"})
            return f"spawn failed {cmd}:{name}: {hint}"
        except Exception as exc:
            return f"spawn failed {cmd}:{name}: {exc}"

    if cmd == "topics":
        try:
            from fleet.notify import load_topics_registry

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
        _tg_hook("_send_telegram", _send_telegram)(FLEET_SESSION_NAME, "-", "\n".join(parts), extra={"mode": "system"})
        return "topics"

    if cmd in ("garbage-collector", "garbage_collector", "gc", "gctopics"):
        try:
            summary = _tg_hook("reconcile_forum_topics", reconcile_forum_topics)()
        except Exception as exc:
            _tg_hook("_send_telegram", _send_telegram)(FLEET_SESSION_NAME, "-", f"⚠️ Garbage Collector failed: {exc}", extra={"mode": "system"})
            return "garbage-collector failed"
        text = (
            f"♻️ Garbage Collector: closed {len(summary.get('closed') or [])}, "
            f"purged {len(summary.get('purged') or [])}, "
            f"reopened {len(summary.get('reopened') or [])}"
        )
        _tg_hook("_send_telegram", _send_telegram)(FLEET_SESSION_NAME, "-", text, extra={"mode": "system"})
        return "garbage-collector"

    if cmd == "kill":
        session = arg.split()[0] if arg else ""
        if not session:
            _tg_hook("_send_telegram", _send_telegram)(FLEET_SESSION_NAME, "-", "Usage: /kill <session>", extra={"mode": "system"})
            return "usage: /kill <session>"
        try:
            code = _tg_hook("kill_session", kill_session)(session)
            # close_forum_topic permanently disabled
        except Exception as exc:
            return f"kill failed: {exc}"
        if code == 0:
            try:
                from fleet.notify import begin_telegram_kill
                begin_telegram_kill(session)
            except Exception:
                pass
        msg = f"🛑 `{session}` was killed." if code == 0 else f"⚠️ Kill status {code}: `{session}`"
        _tg_hook("_send_telegram", _send_telegram)(FLEET_SESSION_NAME, "-", msg, extra={"mode": "system"})
        return f"killed {session}" if code == 0 else f"kill status {code}: {session}"

    return f"unknown command: /{cmd}"


_BOT_COMMANDS: List[Dict[str, str]] = [
    {"command": "sessions", "description": "List active & recent sessions"},
    {"command": "cheap", "description": "Spawn cheap tier session [--label X] [--timeout 1h]"},
    {"command": "balanced", "description": "Spawn balanced tier session [--label X] [--timeout 1h]"},
    {"command": "smart", "description": "Spawn smart tier session [--label X] [--timeout 1h]"},
    {"command": "clear", "description": "Clear General topic bot messages"},
    {"command": "remove_all_topics", "description": "Remove all session forum topics"},
    {"command": "remove_inactive_topics", "description": "Remove inactive forum topics (keeps active sessions)"},
    {"command": "gc", "description": "Run garbage collector on stale sessions"},
    {"command": "kill", "description": "Kill a running session by label"},
]


def sync_bot_commands() -> bool:
    """Register slash commands so Telegram autocompletes when you type /."""
    import json
    from fleet.notify import _load_notify_cfg, _post, _telegram_creds

    cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    if not token:
        return False
    url = f"https://api.telegram.org/bot{token}/setMyCommands"
    headers = {"Content-Type": "application/json; charset=utf-8"}
    scopes: List[Optional[Dict[str, Any]]] = [None, {"type": "all_group_chats"}]
    if chat_id:
        scopes.append({"type": "chat", "chat_id": chat_id})
    ok = False
    for scope in scopes:
        payload: Dict[str, Any] = {"commands": _BOT_COMMANDS}
        if scope:
            payload["scope"] = scope
        try:
            _post(url, json.dumps(payload).encode("utf-8"), headers, timeout=8.0)
            ok = True
        except Exception:
            pass
    return ok


def parse_slash_spawn_args(arg: str) -> tuple[str, str, str]:
    """Parse `/balanced [--label name] [--timeout 1h] prompt` into (label, timeout, prompt)."""
    import shlex

    raw = (arg or "").strip()
    if not raw:
        return "", "", ""
    try:
        tokens = shlex.split(raw, posix=True)
    except ValueError:
        tokens = raw.split()
    label = ""
    timeout = ""
    prompt_parts: List[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("-l", "--label", "-n", "--name") and i + 1 < len(tokens):
            label = tokens[i + 1]
            i += 2
            continue
        if tok.startswith("--label=") or tok.startswith("--name="):
            label = tok.split("=", 1)[1]
            i += 1
            continue
        if tok in ("-t", "--timeout") and i + 1 < len(tokens):
            timeout = tokens[i + 1]
            i += 2
            continue
        if tok.startswith("--timeout="):
            timeout = tok.split("=", 1)[1]
            i += 1
            continue
        prompt_parts.append(tok)
        i += 1
    return label.strip(), timeout.strip(), " ".join(prompt_parts).strip()
