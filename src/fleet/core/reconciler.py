"""Forum topic lifecycle reconciliation and inbound ledger self-healing."""

from __future__ import annotations

import re
import sys
import time
from typing import Any, Dict, List, Optional

from fleet.supervisor import FLEET_SESSION_NAME, _fleet_log
from router.process import get_running_sessions, list_active_tmux_sessions, read_exit_code


def _tg_hook(name: str, default):
    mod = sys.modules.get("fleet")
    if mod is not None:
        return getattr(mod, name, default)
    return default


def _session_name_from_topic_title(title: str) -> Optional[str]:
    """Extract session name from a forum topic title like '🟢 cp1-cur-195921 · VPS'."""
    t = str(title or "").strip()
    if not t:
        return None
    # Strip leading status emoji/whitespace
    t = re.sub(r"^[^A-Za-z0-9_.-]+", "", t).strip()
    # Split off trailing ' · ...' suffix
    if " · " in t:
        t = t.split(" · ", 1)[0].strip()
    elif "·" in t:
        t = t.split("·", 1)[0].strip()
    if not t or " " in t:
        return None
    return t


def reconcile_inbound_topic(message: Dict[str, Any], chat_id: Any) -> Optional[str]:
    """Self-heal topic ledger/registry from inbound Telegram forum_topic_created/edited or unknown thread_id."""
    if not isinstance(message, dict):
        return None
    thread_id = message.get("message_thread_id")
    if not isinstance(thread_id, int) or thread_id <= 0:
        return None

    from fleet.notify import (
        _append_topic_ledger,
        resolve_session_by_topic,
        upsert_topic_record,
    )

    existing = resolve_session_by_topic(thread_id)
    if existing:
        return existing

    # Check forum_topic_created / forum_topic_edited (including reply_to_message root header)
    title = ""
    ftc = message.get("forum_topic_created")
    fte = message.get("forum_topic_edited")
    rtm = message.get("reply_to_message") if isinstance(message.get("reply_to_message"), dict) else {}
    r_ftc = rtm.get("forum_topic_created") if isinstance(rtm, dict) else None
    if isinstance(ftc, dict) and ftc.get("name"):
        title = str(ftc.get("name") or "")
    elif isinstance(fte, dict) and fte.get("name"):
        title = str(fte.get("name") or "")
    elif isinstance(r_ftc, dict) and r_ftc.get("name"):
        title = str(r_ftc.get("name") or "")

    sess = _session_name_from_topic_title(title) if title else None
    if not sess and thread_id > 1:
        from fleet.notify import load_topics_registry
        reg_topics = (load_topics_registry().get("topics") or {})
        for rname, rrec in reg_topics.items():
            if isinstance(rrec, dict) and int(rrec.get("thread_id") or 0) == thread_id:
                sess = str(rrec.get("session") or rname)
                if not title:
                    title = str(rrec.get("title") or "")
                break
    if not sess:
        return None

    _append_topic_ledger("created", str(chat_id), thread_id, sess, title=title)
    revived_state = "working" if (isinstance(ftc, dict) or isinstance(fte, dict)) else "closed"
    upsert_topic_record(sess, thread_id=thread_id, state=revived_state, title=title)
    return sess


def reconcile_forum_topics(
    now: Optional[float] = None,
    state: Optional[dict] = None,
    *,
    max_purges: int = 5,
) -> Dict[str, List[str]]:
    """Sync Forum Topics to asessions: adopt/reopen live, close exited, purge expired."""
    from fleet.notify import (
        bind_resumed_topic,
        clamp_stale_topic_timestamps,
        close_forum_topic,
        dedicated_topic_id,
        delete_forum_topic,
        get_topic_record,
        load_topics_registry,
        notify_session_finished,
        notify_topic_purged,
        purge_deep_level_topics,
        reopen_forum_topic,
        session_last_activity_ts,
        telegram_transmit_allowed,
        upsert_topic_record,
        _session_meta_dir,
        _topic_path,
        _topic_ttl_seconds,
    )

    ts = time.time() if now is None else float(now)
    result: Dict[str, List[str]] = {"adopted": [], "reopened": [], "closed": [], "purged": []}

    try:
        for name in purge_deep_level_topics():
            result["purged"].append(name)
    except Exception:
        pass

    try:
        sessions = _tg_hook("get_running_sessions", get_running_sessions)()
    except Exception:
        sessions = []

    running_names: set[str] = set()
    live_by_name: Dict[str, Dict[str, Any]] = {}
    for entry in sessions:
        if not isinstance(entry, dict):
            continue
        session = str(entry.get("session") or entry.get("name") or "")
        if not session or session == FLEET_SESSION_NAME:
            continue
        running_names.add(session)
        live_by_name[session] = entry

    for session, entry in live_by_name.items():
        if not telegram_transmit_allowed(session):
            continue
        resumed_from = str(entry.get("resumed_from") or "").strip()
        has_file = _topic_path(session).is_file()
        if resumed_from and not has_file:
            try:
                tid = bind_resumed_topic(session, resumed_from)
            except Exception:
                tid = None
            if tid:
                result["adopted"].append(session)
                has_file = True
        rec = get_topic_record(session)
        rec_active = isinstance(rec, dict) and str(rec.get("state") or "") != "purged"
        has_topic = has_file or dedicated_topic_id(session) is not None or rec_active
        if not has_topic:
            continue
        tel: Dict[str, Any] = {}
        try:
            tel = _tg_hook("_get_telemetry", lambda _s: {})(session) or {}
        except Exception:
            tel = {}
        sha = str(tel.get("sha") or entry.get("sha") or (rec or {}).get("sha") or "")
        full_id = str(tel.get("full_id") or entry.get("full_id") or (rec or {}).get("full_id") or "")
        prev_state = str((rec or {}).get("state") or "")
        fields: Dict[str, Any] = {"last_active_at": ts, "exit_code": None}
        if sha:
            fields["sha"] = sha
        if full_id:
            fields["full_id"] = full_id
        tid = dedicated_topic_id(session)
        if tid:
            fields["thread_id"] = tid
        if prev_state == "closed":
            # close_forum_topic is permanently disabled, so calling reopenForumTopic
            # on an already-open topic triggers Telegram HTTP 400.
            fields["state"] = "working"
            fields["closed_at"] = None
            result["reopened"].append(session)
        elif prev_state not in ("working", "ready", "error"):
            fields["state"] = "working"
            if prev_state == "reopened":
                fields["reopened_at"] = None
        upsert_topic_record(session, **fields)

    live_tids: set[int] = set()
    for name in running_names:
        rec = get_topic_record(name)
        try:
            if rec:
                live_tids.add(int(rec.get("thread_id") or 0))
        except (TypeError, ValueError):
            pass
        tid = dedicated_topic_id(name)
        if tid:
            live_tids.add(int(tid))
    live_tids.discard(0)

    candidates: set[str] = set()
    reg_topics = load_topics_registry().get("topics") or {}
    meta = _session_meta_dir()
    if meta.is_dir():
        for p in meta.glob("*.tg_topic"):
            cname = p.name[: -len(".tg_topic")]
            crec = reg_topics.get(cname) if isinstance(reg_topics, dict) else None
            if isinstance(crec, dict) and crec.get("state") in ("closed", "purged", "killed", "letting_go", "reopened"):
                continue
            candidates.add(cname)
    for name, rec in reg_topics.items():
        if isinstance(rec, dict) and rec.get("state") in ("working", "ready"):
            candidates.add(str(rec.get("session") or name))

    try:
        active_tmux = set(_tg_hook("list_active_tmux_sessions", list_active_tmux_sessions)() or [])
    except Exception:
        active_tmux = set()

    for session in sorted(candidates):
        if session == FLEET_SESSION_NAME or session in running_names or session in active_tmux:
            continue
        rec = clamp_stale_topic_timestamps(session, get_topic_record(session) or {})
        try:
            alias_tid = int(rec.get("thread_id") or 0)
        except (TypeError, ValueError):
            alias_tid = 0
        if not alias_tid:
            tid_file = dedicated_topic_id(session)
            alias_tid = int(tid_file or 0)
        if alias_tid and alias_tid in live_tids:
            continue
        try:
            code = _tg_hook("read_exit_code", read_exit_code)(session)
        except Exception:
            code = None
        if code is None:
            # Startup grace window: do not prematurely fire Finished if the topic was
            # just created (< 30s) and no .exit file has been written yet.
            try:
                created_ref = float(rec.get("created_at") or rec.get("last_active_at") or 0.0)
            except (TypeError, ValueError):
                created_ref = 0.0
            tpath = _topic_path(session)
            if created_ref <= 0 and tpath.is_file():
                try:
                    created_ref = float(tpath.stat().st_mtime)
                except Exception:
                    created_ref = 0.0
            if created_ref > 0 and (ts - created_ref) < 30.0:
                continue
        try:
            notify_session_finished(session, exit_code=code)
        except Exception:
            pass
        pass  # close_forum_topic permanently disabled
        rec = get_topic_record(session) or {}
        activity = session_last_activity_ts(session)
        closed_at = rec.get("closed_at")
        try:
            closed_f = float(closed_at) if closed_at is not None else 0.0
        except (TypeError, ValueError):
            closed_f = 0.0
        if activity > 0 and (closed_f <= 0 or closed_f > activity + 60.0):
            closed_at = activity
        elif not closed_at:
            closed_at = ts
        upsert_topic_record(
            session,
            state="closed",
            closed_at=closed_at,
            last_active_at=activity or rec.get("last_active_at") or ts,
            exit_code=code,
        )
        result["closed"].append(session)

    ttl = _topic_ttl_seconds()
    if ttl > 0:
        purged_this_tick = 0
        for session, rec in list((load_topics_registry().get("topics") or {}).items()):
            if max_purges > 0 and purged_this_tick >= max_purges:
                break
            if not isinstance(rec, dict) or rec.get("keep") or rec.get("state") == "purged":
                continue
            if session == FLEET_SESSION_NAME or session in running_names:
                continue
            state_name = str(rec.get("state") or "")
            if state_name not in ("closed", "working", "ready"):
                continue
            if state_name != "closed":
                rec = clamp_stale_topic_timestamps(session, rec)
            try:
                tid = int(rec.get("thread_id") or 0)
            except (TypeError, ValueError):
                tid = 0
            if tid and tid in live_tids and state_name not in ("working", "ready"):
                continue
            try:
                activity = session_last_activity_ts(session, include_transcript=(state_name != "closed"))
            except TypeError:
                activity = session_last_activity_ts(session)
            try:
                closed_ref = float(rec.get("closed_at") or rec.get("last_active_at") or rec.get("created_at") or 0.0)
            except (TypeError, ValueError):
                closed_ref = 0.0
            try:
                reopened_at = float(rec.get("reopened_at") or 0.0)
            except (TypeError, ValueError):
                reopened_at = 0.0
            ref_candidates = [v for v in (activity, closed_ref) if v and v > 0]
            ref_ts = min(ref_candidates) if ref_candidates else 0.0
            if reopened_at > ref_ts:
                ref_ts = reopened_at
            idle_long = ref_ts > 0 and (ts - ref_ts) >= ttl
            if not idle_long:
                continue
            if tid <= 0 and not _topic_path(session).is_file():
                upsert_topic_record(session, state="purged", kill_close_at=None, close_kind=None)
                result["purged"].append(session)
                purged_this_tick += 1
                continue
            deleted = False
            try:
                deleted = bool(delete_forum_topic(session))
            except Exception:
                deleted = False
            result["purged"].append(session)
            purged_this_tick += 1
            if deleted:
                sha = str(rec.get("sha") or "")
                try:
                    notify_topic_purged(session, sha=sha, inactive_seconds=ts - ref_ts)
                except Exception:
                    pass

    if state is not None:
        for stale in list(state.keys()):
            if stale not in running_names:
                state.pop(stale, None)
    return result


