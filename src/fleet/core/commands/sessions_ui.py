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
from fleet.timeouts import DEFAULT_TIMEOUTS as _FLEET_TIMEOUTS, load_fleet_timeouts

def _commands_facade():
    mod = sys.modules.get("fleet.core.commands")
    if mod is None:
        import fleet.core.commands as mod
    return mod


_SESSIONS_PICKS: List[Dict[str, Any]] = []

_SESSIONS_PICK_CAP = 10  # 🔟 is the last Telegram keycap; buttons stay 1–10

_SESSIONS_BTN_ROW = 5

_SESSIONS_QUERY_W = 42

_SESSIONS_LABEL_W = 18

_SESSIONS_HISTORY_PAGE = 10

_SESSIONS_PAGE = 0

_SESSIONS_NEEDLE = ""

_SESSIONS_CATALOG_TTL_S: float = 8.0

_CATALOG_CACHE: Dict[str, Any] = {"ts": 0.0, "hook_sig": None, "data": None}


def invalidate_sessions_cache(*, clear_excerpts: bool = False) -> None:
    """Drop the short-lived /sessions catalog. Optionally drop excerpt previews."""
    _CATALOG_CACHE["ts"] = 0.0
    _CATALOG_CACHE["hook_sig"] = None
    _CATALOG_CACHE["data"] = None
    if clear_excerpts:
        try:
            from fleet.debrief import invalidate_excerpt_cache

            invalidate_excerpt_cache()
        except Exception:
            pass


def _copy_sessions_catalog(data: Dict[str, List[Dict[str, Any]]]) -> Dict[str, List[Dict[str, Any]]]:
    return {k: [dict(row) for row in (rows or [])] for k, rows in (data or {}).items()}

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
    raw = _commands_facade().re.sub(r"\s+", " ", (text or "").strip())
    if len(raw) <= width:
        return raw
    return raw[: max(1, width - 1)].rstrip() + "…"

def _topic_deeplink(thread_id: int) -> str:
    from fleet.transports.telegram import _configured_chat_id

    cid = (_commands_facade()._tg_hook("_configured_chat_id", _configured_chat_id)() or "").strip()
    if not cid or int(thread_id or 0) <= 0:
        return ""
    if cid.startswith("-100"):
        internal = cid[4:]
    else:
        internal = cid.lstrip("-")
    if not internal:
        return ""
    return f"https://t.me/c/{internal}/{int(thread_id)}"

def _build_topics_index() -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Tuple[str, Dict[str, Any]]]]:
    from fleet.notify import load_topics_registry

    raw_topics = (load_topics_registry().get("topics") or {})
    by_name: Dict[str, Dict[str, Any]] = {}
    by_sha: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    for name, item in raw_topics.items():
        if not isinstance(item, dict):
            continue
        by_name[str(name)] = item
        item_sha8 = str(item.get("sha") or "")[:8]
        if item_sha8 and item_sha8 not in by_sha:
            by_sha[item_sha8] = (str(item.get("session") or name), item)
        name_s = str(name)
        if name_s and name_s not in by_sha:
            by_sha[name_s] = (str(item.get("session") or name), item)
    return by_name, by_sha


def _sessions_topic_meta_indexed(
    session: str,
    sha: str,
    by_name: Dict[str, Dict[str, Any]],
    by_sha: Dict[str, Tuple[str, Dict[str, Any]]],
) -> Dict[str, Any]:
    rec = by_name.get(session) or {}
    if not rec and sha:
        hit = by_sha.get(str(sha)[:8]) or by_sha.get(str(sha))
        if hit is not None:
            session, rec = hit
    try:
        tid = int(rec.get("thread_id") or 0)
    except (TypeError, ValueError):
        tid = 0
    if not tid and session in by_name:
        try:
            tid = int((by_name.get(session) or {}).get("thread_id") or 0)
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


def _build_topics_index() -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Tuple[str, Dict[str, Any]]]]:
    from fleet.notify import load_topics_registry

    raw_topics = (load_topics_registry().get("topics") or {})
    by_name: Dict[str, Dict[str, Any]] = {}
    by_sha: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    for name, item in raw_topics.items():
        if not isinstance(item, dict):
            continue
        by_name[str(name)] = item
        item_sha8 = str(item.get("sha") or "")[:8]
        if item_sha8 and item_sha8 not in by_sha:
            by_sha[item_sha8] = (str(item.get("session") or name), item)
        name_s = str(name)
        if name_s and name_s not in by_sha:
            by_sha[name_s] = (str(item.get("session") or name), item)
    return by_name, by_sha


def _sessions_topic_meta_indexed(
    session: str,
    sha: str,
    by_name: Dict[str, Dict[str, Any]],
    by_sha: Dict[str, Tuple[str, Dict[str, Any]]],
) -> Dict[str, Any]:
    rec = by_name.get(session) or {}
    if not rec and sha:
        hit = by_sha.get(str(sha)[:8]) or by_sha.get(str(sha))
        if hit is not None:
            session, rec = hit
    try:
        tid = int(rec.get("thread_id") or 0)
    except (TypeError, ValueError):
        tid = 0
    if not tid and session in by_name:
        try:
            tid = int((by_name.get(session) or {}).get("thread_id") or 0)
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

    return _commands_facade()._clip_tg(_strip_wrapping_quotes(raw), _commands_facade()._SESSIONS_QUERY_W)

def _sessions_catalog(*, refresh: bool = False) -> Dict[str, List[Dict[str, Any]]]:
    from sessions.cli import (
        explorer_is_main_depth,
        explorer_is_sub_depth,
        get_all_history_records,
        take_recent_main_history,
    )

    running_fn = _commands_facade()._tg_hook(
        "get_running_sessions", _commands_facade().get_running_sessions
    )
    hook_sig = (
        id(running_fn),
        id(get_all_history_records),
        os.environ.get("ATOOLS_SESSION_DIR", ""),
        os.environ.get("ATOOLS_SESSIONS_ROOT", ""),
    )
    now = _commands_facade().time.monotonic()
    try:
        ttl_s = float(_commands_facade()._SESSIONS_CATALOG_TTL_S)
    except Exception:
        ttl_s = _SESSIONS_CATALOG_TTL_S
    cached = _CATALOG_CACHE.get("data")
    if (
        not refresh
        and isinstance(cached, dict)
        and _CATALOG_CACHE.get("hook_sig") == hook_sig
        and (now - float(_CATALOG_CACHE.get("ts") or 0.0)) < ttl_s
    ):
        return _copy_sessions_catalog(cached)

    try:
        running = [
            e
            for e in (running_fn() or [])
            if isinstance(e, dict)
        ]
    except Exception:
        running = []
    topic_meta_fn = _commands_facade()._sessions_topic_meta
    use_indexed_topics = topic_meta_fn is _sessions_topic_meta
    topics_by_name: Dict[str, Dict[str, Any]] = {}
    topics_by_sha: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    if use_indexed_topics:
        try:
            topics_by_name, topics_by_sha = _build_topics_index()
        except Exception:
            use_indexed_topics = False

    def _lookup_topic_meta(sess_name: str, sess_sha: str) -> Dict[str, Any]:
        if use_indexed_topics:
            return _sessions_topic_meta_indexed(sess_name, sess_sha, topics_by_name, topics_by_sha)
        return topic_meta_fn(sess_name, sess_sha)

    live: List[Dict[str, Any]] = []
    for entry in running:
        name = str(entry.get("session") or entry.get("name") or "").strip()
        if not name or name == _commands_facade().FLEET_SESSION_NAME:
            continue
        sha = str(entry.get("chat_id") or entry.get("sha") or "")[:8]
        meta = _lookup_topic_meta(name, sha)
        query = str(entry.get("followup") or entry.get("prompt") or "")
        live.append(
            {
                "session": name,
                "sha": meta.get("sha") or sha or "-",
                "query": _commands_facade()._sessions_query_of(query),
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
    active_eng_ids = set()
    for x in live:
        sess_full = str(x.get("session") or "").strip().lower()
        if sess_full:
            active_keys.add(sess_full)
        sha = str(x.get("sha") or "").strip()
        if sha and sha != "-":
            active_keys.add(sha[:8].lower())
        ent = x.get("entry") or {}
        for k in ("id", "canonical_id", "uuid"):
            val = str(ent.get(k) or "").strip()
            if val and val != "-":
                active_keys.add(val[:8].lower())
                active_keys.add(val.lower())
        for k in ("chat_id", "engine_session_id"):
            val = str(ent.get(k) or "").strip()
            if val and val != "-":
                active_eng_ids.add(val.lower())

    history: List[Dict[str, Any]] = []
    try:
        try:
            all_hist_recs = get_all_history_records(limit=None, strict=False)
        except TypeError:
            all_hist_recs = get_all_history_records(limit=None)
    except Exception:
        all_hist_recs = []
    seen_hist_keys: set[str] = set()
    for rec in all_hist_recs or []:
        if not isinstance(rec, dict):
            continue
        uid_full = str(rec.get("full_id") or rec.get("uuid") or rec.get("id") or "").strip()
        uid8 = uid_full[:8].lower()
        cid8 = str(rec.get("canonical_id") or "")[:8].lower()
        eng_full = str(rec.get("engine_session_id") or "").strip().lower()
        lbl_low = str(rec.get("label") or rec.get("session") or "").strip().lower()
        is_sub_rec = bool(explorer_is_sub_depth(rec))
        eng_active_hit = bool(eng_full and eng_full in active_eng_ids and not cid8 and not is_sub_rec)
        if (
            (uid8 and uid8 in active_keys)
            or (cid8 and cid8 in active_keys)
            or eng_active_hit
            or (lbl_low and lbl_low in active_keys)
        ):
            continue
        cid_full = str(rec.get("canonical_id") or rec.get("uuid") or "").strip().lower()
        dedup_key = cid_full or uid_full.lower() or f"lbl:{lbl_low}:{rec.get('finished') or ''}"
        if dedup_key in seen_hist_keys:
            continue
        seen_hist_keys.add(dedup_key)
        name = str(rec.get("label") or rec.get("name") or rec.get("uuid") or "").strip()
        if not name or name in ("—", "-", "N/A"):
            name = str(rec.get("uuid") or "")
        sha = uid_full[:8] if uid_full else ""
        meta = _lookup_topic_meta(name, sha)
        is_sub = bool(explorer_is_sub_depth(rec))
        history.append(
            {
                "session": name,
                "sha": meta.get("sha") or sha or "-",
                "full_id": uid_full,
                "is_sub": is_sub,
                "query": _commands_facade()._sessions_query_of(str(rec.get("query") or "")),
                "tier": str(rec.get("tier") or "—"),
                "when": str(rec.get("elapsed") or rec.get("duration") or rec.get("finished") or ""),
                "finished": str(rec.get("finished") or "").strip(),
                "duration": str(rec.get("duration") or rec.get("elapsed") or "").strip(),
                "thread_id": meta.get("thread_id") or 0,
                "open": bool(meta.get("open")),
                "live": False,
                "engine": str(rec.get("engine") or ""),
            }
        )
    built = {"main": main, "sub": sub, "history": history}
    # Stamp after the scan so a multi-second rebuild stays warm for a full TTL.
    _CATALOG_CACHE["ts"] = _commands_facade().time.monotonic()
    _CATALOG_CACHE["hook_sig"] = hook_sig
    _CATALOG_CACHE["data"] = built
    return _copy_sessions_catalog(built)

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
        out[key] = [item for item in (rows or []) if q in _commands_facade()._sessions_item_blob(item)]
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
    first_hist = max(0, _commands_facade()._SESSIONS_PICK_CAP - len(live))
    if page <= 0:
        hist_slice = history[:first_hist]
        rows = live[: _commands_facade()._SESSIONS_PICK_CAP] + [dict(item, section="history") for item in hist_slice]
        start = 0
        has_more = total > len(hist_slice)
        return rows, 0, total, start, start + len(hist_slice), has_more
    start = first_hist + (page - 1) * _commands_facade()._SESSIONS_PICK_CAP
    if total and start >= total:
        leftover = max(0, total - first_hist)
        max_page = 1 + max(0, (leftover - 1) // _commands_facade()._SESSIONS_PICK_CAP) if leftover else 0
        page = max(1, max_page)
        start = first_hist + (page - 1) * _commands_facade()._SESSIONS_PICK_CAP
    hist_slice = history[start : start + _commands_facade()._SESSIONS_PICK_CAP]
    rows = [dict(item, section="history") for item in hist_slice]
    has_more = start + len(hist_slice) < total
    return rows, page, total, start, start + len(hist_slice), has_more

def format_sessions_card(
    catalog: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    page: Optional[int] = None,
    needle: Optional[str] = None,
    *,
    refresh: bool = False,
) -> Tuple[str, List[List[Dict[str, str]]]]:
    """asessions-style General card + numbered pick buttons (Telegram width)."""
    pass
    if needle is not None:
        _commands_facade()._SESSIONS_NEEDLE = str(needle or "")
    if catalog is None:
        try:
            catalog = _commands_facade()._sessions_catalog(refresh=refresh)
        except TypeError:
            catalog = _commands_facade()._sessions_catalog()
    catalog = _commands_facade()._filter_sessions_catalog(catalog, _commands_facade()._SESSIONS_NEEDLE)
    hist_page = _commands_facade()._SESSIONS_PAGE if page is None else int(page)
    picks, hist_page, hist_total, hist_from, hist_to, hist_more = _commands_facade()._sessions_pick_rows(
        catalog, hist_page
    )
    _commands_facade()._SESSIONS_PAGE = hist_page
    _commands_facade()._SESSIONS_PICKS = picks
    numbered = list(enumerate(picks, 1))
    by_section: Dict[str, List[Tuple[int, Dict[str, Any]]]] = {"main": [], "sub": [], "history": []}
    for n, item in numbered:
        by_section.setdefault(str(item.get("section") or "history"), []).append((n, item))

    lines: List[str] = ["📋 **Sessions**"]
    if _commands_facade()._SESSIONS_NEEDLE:
        lines.append(f"_filter:_ `{_commands_facade()._clip_tg(_commands_facade()._SESSIONS_NEEDLE, 24)}`")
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
            label = _commands_facade()._clip_tg(_commands_facade()._display_session(str(item.get("session") or "")), _commands_facade()._SESSIONS_LABEL_W)
            cap = _commands_facade()._KEYCAP.get(n, str(n))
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
        if len(row) >= _commands_facade()._SESSIONS_BTN_ROW:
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
    *,
    refresh: bool = False,
) -> List[Tuple[str, List[List[Dict[str, str]]]]]:
    """Active-first /sessions: shows Active (+ Inactive button) if any active, else Inactive only."""
    pass
    if needle is not None:
        _commands_facade()._SESSIONS_NEEDLE = str(needle or "")
    if catalog is None:
        try:
            catalog = _commands_facade()._sessions_catalog(refresh=refresh)
        except TypeError:
            catalog = _commands_facade()._sessions_catalog()
    cat = _commands_facade()._filter_sessions_catalog(catalog, _commands_facade()._SESSIONS_NEEDLE)
    main = [dict(item, section="main") for item in (cat.get("main") or [])]
    sub = [dict(item, section="sub") for item in (cat.get("sub") or [])]
    active_all = (main + sub)[:_commands_facade()._SESSIONS_PICK_CAP]
    history = list(cat.get("history") or [])
    total = len(history)
    hist_page = max(0, int(_commands_facade()._SESSIONS_PAGE if page is None else (page or 0)))
    start = hist_page * _commands_facade()._SESSIONS_PICK_CAP
    if total and start >= total:
        hist_page = max(0, (total - 1) // _commands_facade()._SESSIONS_PICK_CAP)
        start = hist_page * _commands_facade()._SESSIONS_PICK_CAP
    hist_slice = [dict(item, section="history") for item in history[start : start + _commands_facade()._SESSIONS_PICK_CAP]]
    hist_to = start + len(hist_slice)
    hist_more = hist_to < total
    _commands_facade()._SESSIONS_PAGE = hist_page
    show_active = (view == "active") or (view == "auto" and bool(active_all))
    _commands_facade()._SESSIONS_PICKS = active_all if show_active else hist_slice

    def _render_items(items: List[Tuple[int, Dict[str, Any]]]) -> List[str]:
        out: List[str] = []
        for n, item in items:
            label = _commands_facade()._clip_tg(_commands_facade()._display_session(str(item.get("session") or "")), _commands_facade()._SESSIONS_LABEL_W)
            cap = _commands_facade()._KEYCAP.get(n, str(n))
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
            if len(row) >= _commands_facade()._SESSIONS_BTN_ROW:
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
            label = _commands_facade()._clip_tg(_commands_facade()._display_session(sess), _commands_facade()._SESSIONS_LABEL_W)
            cap = _commands_facade()._KEYCAP.get(n, str(n))
            tier = str(item.get("tier") or "").strip()
            sub_badge = "🧩 " if (not active and item.get("is_sub")) else ""
            head = f"{cap} {sub_badge}**{label}**"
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
                try:
                    last_u, last_r = session_user_and_ready_excerpts(
                        sess,
                        full_id=str(item.get("full_id") or ""),
                        engine=str(item.get("engine") or ""),
                    )
                except TypeError:
                    last_u, last_r = session_user_and_ready_excerpts(sess)
            except Exception:
                last_u, last_r = "", ""
            last_u_clean = _commands_facade()._clip_tg(_strip_wrapping_quotes(last_u), 160) if last_u else ""
            if last_u_clean and last_u_clean.lower()[:30] != start_q.lower()[:30]:
                out.append("👤 last request")
                out.append(f"> {_balance_md_code(last_u_clean)}")
            last_r_clean = _commands_facade()._clip_tg(last_r, 200) if last_r else ""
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
        if _commands_facade()._SESSIONS_NEEDLE:
            a_lines.append(f"_filter:_ `{_commands_facade()._clip_tg(_commands_facade()._SESSIONS_NEEDLE, 24)}`")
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
        a_kb = _num_rows(list(range(1, len(active_all) + 1)))
        nav_a: List[Dict[str, str]] = []
        if total > 0:
            nav_a.append({"text": "📜 Inactive", "callback_data": "sessions:inactive"})
        nav_a.append({"text": "🔄 refresh", "callback_data": "sessions:all"})
        a_kb.append(nav_a)
        panels.append(("\n".join(a_lines).strip(), a_kb))
        return panels

    # Inactive sessions (decreasing order, extra blank line between sessions, decreasing buttons)
    h_lines: List[str] = ["📜 **Inactive sessions** ·"]
    if _commands_facade()._SESSIONS_NEEDLE:
        h_lines.append(f"_filter:_ `{_commands_facade()._clip_tg(_commands_facade()._SESSIONS_NEEDLE, 24)}`")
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
    h_kb = _num_rows(list(range(1, len(hist_slice) + 1)))
    nav: List[Dict[str, str]] = []
    if active_all:
        nav.append({"text": "🟢 Active", "callback_data": "sessions:active"})
    if hist_page > 0:
        nav.append({"text": "◀️ prev", "callback_data": "sessions:prev"})
    nav.append({"text": "🔄 refresh", "callback_data": "sessions:refresh:inactive"})
    if hist_more:
        nav.append({"text": "next ➡️", "callback_data": "sessions:next"})
    h_kb.append(nav)
    panels.append(("\n".join(h_lines).strip(), h_kb))
    return panels

def send_sessions_card(
    page: Optional[int] = None,
    needle: Optional[str] = None,
    view: str = "auto",
    *,
    edit_message_id: Optional[int] = None,
    preserve_timer: bool = False,
    refresh: bool = False,
) -> str:
    try:
        panels = _commands_facade().format_sessions_panels(
            page=page, needle=needle, view=view, refresh=refresh
        )
    except TypeError:
        panels = _commands_facade().format_sessions_panels(page=page, needle=needle, view=view)
    from fleet.cards import format_ephemeral_card_with_bar
    from fleet.notify import edit_telegram_message, register_ephemeral_bar
    from fleet.state import session_meta_dir as _session_meta_dir
    from fleet.transports.telegram.ephemeral import load_ephemeral_messages

    panel_ttl_s = float(_commands_facade().load_fleet_timeouts().session_panel_ttl_s)
    if edit_message_id and int(edit_message_id) > 0 and len(panels) == 1:
        mid_edit = int(edit_message_id)
        text, keyboard = panels[0]
        rem_s = panel_ttl_s
        tot_s = panel_ttl_s
        if preserve_timer:
            try:
                now_ts = _commands_facade().time.time()
                for row in load_ephemeral_messages(meta_dir_fn=_session_meta_dir) or []:
                    if int(row.get("id") or 0) == mid_edit and str(row.get("kind") or "") != "react":
                        del_at = float(row.get("delete_at") or 0.0)
                        if del_at > now_ts:
                            tot_s = max(1.0, float(row.get("bar_total_s") or panel_ttl_s))
                            rem_s = min(tot_s, max(1.0, del_at - now_ts))
                        break
            except Exception:
                rem_s = panel_ttl_s
                tot_s = panel_ttl_s
        rendered = format_ephemeral_card_with_bar(text, rem_s, tot_s)
        edited = False
        try:
            edited = bool(
                _commands_facade()._tg_hook("edit_telegram_message", edit_telegram_message)(
                    mid_edit, rendered, keyboard=keyboard
                )
            )
        except Exception:
            edited = False
        if edited:
            try:
                register_ephemeral_bar(
                    mid_edit,
                    base_text=text,
                    total_s=tot_s,
                    keyboard=keyboard,
                    kind="panel",
                    preserve_deadline=preserve_timer,
                )
            except TypeError:
                register_ephemeral_bar(
                    mid_edit,
                    base_text=text,
                    total_s=tot_s,
                    keyboard=keyboard,
                    kind="panel",
                )
            return f"sessions: {len(_commands_facade()._SESSIONS_PICKS)}"

    try:
        from fleet.notify import finalize_ephemeral_messages, retire_sessions_panels

        retire_sessions_panels(0.0)
        finalize_ephemeral_messages()
    except Exception:
        pass
    for text, keyboard in panels:
        rendered = format_ephemeral_card_with_bar(text, panel_ttl_s, panel_ttl_s)
        mid = _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
            _commands_facade().FLEET_SESSION_NAME,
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
    return f"sessions: {len(_commands_facade()._SESSIONS_PICKS)}"

def handle_sessions_query(arg: str) -> str:
    """`/sessions 3` picks; `/sessions flys` filters or opens a unique label."""
    raw = (arg or "").strip()
    if not raw:
        return _commands_facade().send_sessions_card(page=0, needle="")
    if raw.isdigit():
        return _commands_facade().handle_sessions_pick(int(raw))
    catalog = _commands_facade()._filter_sessions_catalog(_commands_facade()._sessions_catalog(), raw)
    hits: List[Dict[str, Any]] = []
    for key in ("main", "sub", "history"):
        hits.extend(catalog.get(key) or [])
    if len(hits) == 1:
        pass
        _commands_facade()._SESSIONS_PICKS = hits
        return _commands_facade().handle_sessions_pick(1)
    return _commands_facade().send_sessions_card(page=0, needle=raw)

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
        rec = _commands_facade()._sessions_topic_meta(session_name, sha)
        tid = int(rec.get("thread_id") or 0)
    url = _commands_facade()._topic_deeplink(tid) if tid else ""
    kb = [[{"text": f"↗️ open {_commands_facade()._display_session(session_name)}", "url": url}]] if url else None
    try:
        from fleet.cards import format_ephemeral_card_with_bar
    except Exception:
        from fleet.transports.telegram.ephemeral import format_ephemeral_card_with_bar
    rendered = format_ephemeral_card_with_bar(title, ttl_s, ttl_s)
    extra: Dict[str, Any] = {"mode": "system", "ttl_s": ttl_s}
    if kb:
        extra["keyboard"] = kb
    mid = _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
        _commands_facade().FLEET_SESSION_NAME,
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
    if index < 1 or index > len(_commands_facade()._SESSIONS_PICKS):
        _commands_facade().send_sessions_card()
        return "sessions"
    item = _commands_facade()._SESSIONS_PICKS[index - 1]
    session = str(item.get("session") or "").strip()
    sha = str(item.get("sha") or "-")
    tid = int(item.get("thread_id") or 0)
    if item.get("open") and tid:
        _commands_facade()._send_open_topic_banner(
            session,
            sha,
            f"↗️ `{_commands_facade()._display_session(session)}` is already open.",
            thread_id=tid,
        )
        return "go-open"

    if not session:
        return "go"
    picked_full_id = str(item.get("full_id") or "").strip()
    reopen_session_topic(session, sha=sha, full_id=picked_full_id)
    return "go-reopen"


def reopen_session_topic(session: str, *, sha: str = "-", full_id: str = "") -> int:
    """Unified reopen flow for closed history records and silent -l2 subsessions.

    1. Marks manual_attach=True and state='reopened' BEFORE topic creation so -l2
       subsessions pass the Telegram gate and reconciler does not flip to 'finished'.
    2. Posts in order: session params -> resumed recap -> topic label Reopened -> prompt-request card.
    3. Posts the #General open-topic banner and bumps the Guide.
    """
    tid_new = 0
    try:
        from fleet.cards import _balance_md_code, _md_quote_block, _ready_summary_lines, _strip_wrapping_quotes
        from fleet.notify import (
            cancel_kill_autoclose,
            get_or_create_forum_topic,
            get_topic_record,
            reopen_forum_topic,
            session_user_and_ready_excerpts,
            update_forum_topic_status,
            upsert_topic_record,
        )

        cancel_kill_autoclose(session)
        # L2 pods use a strict FILES:/TASK:/VERIFY: contract and are inspection-only from Telegram:
        # post their recap directly in #General without opening/reopening a forum topic.
        try:
            from router.process import load_session_metadata

            _l2_meta = load_session_metadata(session) or (load_session_metadata(full_id) if full_id else None) or {}
            if str(_l2_meta.get("execution_class") or "").strip().upper() == "L2":
                shown_l2 = _commands_facade()._display_session(session)
                try:
                    user_ex, ready_ex = session_user_and_ready_excerpts(session, full_id=full_id)
                except TypeError:
                    user_ex, ready_ex = session_user_and_ready_excerpts(session)
                user_bit = _balance_md_code(_strip_wrapping_quotes(user_ex[:800])) if user_ex else ""
                l2_parts = [
                    f"🧩 **`{shown_l2}`** (L2 pod — read-only inspection)",
                    "──────",
                    "👤 last request",
                    _md_quote_block(user_bit or "—"),
                    "",
                    *_ready_summary_lines(ready_ex),
                    "",
                    "ℹ️ L2 pods require a strict `FILES:` / `TASK:` / `VERIFY:` contract and cannot be resumed interactively from Telegram. Start a `*-L1` session if you want L2 delegation.",
                ]
                _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                    _commands_facade().FLEET_SESSION_NAME,
                    sha or "-",
                    "\n".join(l2_parts).strip(),
                    extra={"mode": "system", "footer": f"🧩 L2 Recap · {shown_l2}"},
                )
                _commands_facade().bump_general_guide()
                return 0
        except Exception:
            pass
        # L2 pods use a strict FILES:/TASK:/VERIFY: contract and are inspection-only from Telegram:
        # post their recap directly in #General without opening/reopening a forum topic.
        try:
            from router.process import load_session_metadata

            _l2_meta = load_session_metadata(session) or (load_session_metadata(full_id) if full_id else None) or {}
            if str(_l2_meta.get("execution_class") or "").strip().upper() == "L2":
                shown_l2 = _commands_facade()._display_session(session)
                try:
                    user_ex, ready_ex = session_user_and_ready_excerpts(session, full_id=full_id)
                except TypeError:
                    user_ex, ready_ex = session_user_and_ready_excerpts(session)
                user_bit = _balance_md_code(_strip_wrapping_quotes(user_ex[:800])) if user_ex else ""
                l2_parts = [
                    f"🧩 **`{shown_l2}`** (L2 pod — read-only inspection)",
                    "──────",
                    "👤 last request",
                    _md_quote_block(user_bit or "—"),
                    "",
                    *_ready_summary_lines(ready_ex),
                    "",
                    "ℹ️ L2 pods require a strict `FILES:` / `TASK:` / `VERIFY:` contract and cannot be resumed interactively from Telegram. Start a `*-L1` session if you want L2 delegation.",
                ]
                _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                    _commands_facade().FLEET_SESSION_NAME,
                    sha or "-",
                    "\n".join(l2_parts).strip(),
                    extra={"mode": "system", "footer": f"🧩 L2 Recap · {shown_l2}"},
                )
                _commands_facade().bump_general_guide()
                return 0
        except Exception:
            pass
        now_ts = _commands_facade().time.time()
        prev_rec = get_topic_record(session) or {}
        prev_tid = int(prev_rec.get("thread_id") or 0)
        is_purged = str(prev_rec.get("state") or "") == "purged" or prev_tid <= 0

        pre_extra: Dict[str, Any] = {}
        if full_id:
            pre_extra["full_id"] = full_id
            pre_extra["sha"] = full_id[:8]
        elif sha and sha != "-":
            pre_extra["sha"] = sha[:8]
        if is_purged:
            # Clear deleted/purged thread_id so get_or_create_forum_topic creates a fresh topic
            pre_extra["thread_id"] = 0
            try:
                from fleet.notify import _topic_path

                tp = _topic_path(session)
                if tp.is_file():
                    tp.unlink()
            except Exception:
                pass
        # Set manual_attach=True & state='reopened' BEFORE creating/reopening topic so -l2 passes gate
        upsert_topic_record(
            session,
            state="reopened",
            manual_attach=True,
            closed_at=None,
            last_active_at=now_ts,
            reopened_at=now_ts,
            **pre_extra,
        )

        reopened_live = False
        if not is_purged:
            try:
                try:
                    reopened_live = bool(reopen_forum_topic(session, icon="🔄", suffix="Reopened", state="reopened"))
                except TypeError:
                    reopened_live = bool(reopen_forum_topic(session, icon="🔄", suffix="Reopened"))
            except Exception:
                reopened_live = False
        if not reopened_live:
            tid_new = int(get_or_create_forum_topic(session, icon="🔄", suffix="Reopened") or 0)
            update_forum_topic_status(session, icon="🔄", suffix="Reopened")
        else:
            tid_new = prev_tid

        post_extra: Dict[str, Any] = dict(pre_extra)
        if tid_new > 0:
            post_extra["thread_id"] = tid_new
        upsert_topic_record(
            session,
            state="reopened",
            manual_attach=True,
            closed_at=None,
            last_active_at=now_ts,
            reopened_at=now_ts,
            **post_extra,
        )

        shown = _commands_facade()._display_session(session)
        # 1. Session parameters card
        try:
            params_body = _commands_facade()._session_params_text(session, sha)
            if params_body:
                _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                    session,
                    sha,
                    params_body,
                    extra={"mode": "status", "category": "lifecycle_controls", "footer": f"⚙️ Params · {shown}"},
                )
        except Exception:
            pass

        # 2. Resumed recap card (last request + last ready)
        try:
            try:
                user_ex, ready_ex = session_user_and_ready_excerpts(session, full_id=full_id)
            except TypeError:
                user_ex, ready_ex = session_user_and_ready_excerpts(session)
            user_bit = _balance_md_code(_strip_wrapping_quotes(user_ex[:800])) if user_ex else ""
            recap_parts = [
                "👤 last request",
                _md_quote_block(user_bit or "—"),
                "",
                *_ready_summary_lines(ready_ex),
            ]
            body = "\n".join(recap_parts).strip()
            _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
                session,
                sha,
                body,
                extra={"mode": "turn", "footer": f"▶️ Resumed · {shown}"},
            )
        except Exception:
            pass

        # 3. Prompt-request card (topic status already set to 🔄 Reopened above)
        _commands_facade()._tg_hook("_send_telegram", _commands_facade()._send_telegram)(
            session,
            sha,
            f"💬 `{shown}` is reopened. Send a message below to resume this session.",
            extra={"mode": "status", "category": "lifecycle_controls"},
        )

        # 4. #General open-topic banner
        rec = _commands_facade()._sessions_topic_meta(session, sha)
        banner_tid = tid_new or int(rec.get("thread_id") or 0)
        _commands_facade()._send_open_topic_banner(
            session,
            sha,
            f"▶️ Resumed `{shown}`",
            thread_id=banner_tid,
        )
    except Exception:
        pass
    try:
        _commands_facade().invalidate_sessions_cache()
    except Exception:
        invalidate_sessions_cache()
    _commands_facade().bump_general_guide()
    return tid_new

def _sessions_all_text() -> str:
    text, _kb = _commands_facade().format_sessions_card()
    return text

def _session_params_text(session: str, sha: str = "-") -> str:
    meta: Dict[str, Any] = {}
    try:
        loaded = _commands_facade().load_session_metadata(session)
        if isinstance(loaded, dict):
            meta = loaded
    except Exception:
        meta = {}
    if not meta and sha and sha != "-":
        try:
            loaded = _commands_facade().load_session_metadata(sha)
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
                        d = _commands_facade().json.loads(mf.read_text(encoding="utf-8"))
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
        for e in (_commands_facade()._tg_hook("get_running_sessions", _commands_facade().get_running_sessions)() or []):
            if not isinstance(e, dict):
                continue
            name = str(e.get("session") or e.get("name") or "")
            if not name or name == _commands_facade().FLEET_SESSION_NAME or name in seen:
                continue
            entries.append((name, str(e.get("sha") or "-")[:8]))
            seen.add(name)
    except Exception:
        pass
    return entries[:limit]
