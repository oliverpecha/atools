"""Telegram Forum Topic lifecycle, status updates, and session binding."""

from __future__ import annotations

import fcntl
import json
import sys
import time
import urllib.error
import urllib.error
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

_FORUM_ICON_COLOR_GREEN = 9367192  # 0x8EEE98


def fetch_forum_topic_icon_ids(
    cfg: Optional[Dict[str, Any]] = None,
    *,
    cfg_loader: Callable[[], Dict[str, Any]],
    creds_fn: Callable[[Dict[str, Any]], Tuple[str, str]],
    post_fn: Callable[..., bytes],
) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if cfg is None:
        cfg = cfg_loader()
    token, _chat = creds_fn(cfg)
    if not token:
        return out
    url = f"https://api.telegram.org/bot{token}/getForumTopicIconStickers"
    try:
        raw = post_fn(url, b"{}", {"Content-Type": "application/json; charset=utf-8"}, timeout=5.0)
        data = json.loads(raw.decode("utf-8", errors="replace"))
        for sticker in data.get("result") or []:
            if not isinstance(sticker, dict):
                continue
            em = str(sticker.get("emoji") or "")
            cid = str(sticker.get("custom_emoji_id") or "")
            if em and cid and em not in out:
                out[em] = cid
    except Exception:
        pass
    return out


def forum_icon_custom_emoji_id(
    status_icon: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    sticker_map: Dict[str, str],
    icon_ids_fn: Callable[[Optional[Dict[str, Any]]], Dict[str, str]],
) -> Optional[str]:
    sticker_emoji = sticker_map.get(status_icon) or status_icon
    ids = icon_ids_fn(cfg)
    return ids.get(sticker_emoji) or ids.get(status_icon)


def launch_forum_icon_and_suffix(
    origin: str = "",
    *,
    custom_emoji_id_fn: Callable[[str], Optional[str]],
) -> Tuple[str, str]:
    """Chip prefers ⚡️ when Telegram exposes it; tab suffix stays Phone/VPS."""
    phone = str(origin or "").strip().lower() == "telegram"
    suffix = "Phone" if phone else "VPS"
    fallback = "📱" if phone else "👤"
    if custom_emoji_id_fn("⚡️"):
        return "⚡️", suffix
    if custom_emoji_id_fn("🚀"):
        return "🚀", suffix
    return fallback, suffix


def forum_topic_title(
    session_name: str,
    icon: str = "",
    suffix: str = "",
    *,
    display_label_fn: Callable[[str], str],
) -> str:
    """Forum tab text: `{name} · {status}`. Chip emoji is `icon_custom_emoji_id` only."""
    _ = icon
    name = display_label_fn(session_name)
    su = (suffix or "").strip()
    if name and su:
        title = f"{name} · {su}"
    else:
        title = name or su
    return title[:120]


def get_or_create_forum_topic(
    session_name: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    icon: str = "⏳",
    suffix: str = "vibing",
    transmit_allowed_fn: Callable[[str], bool],
    topic_path_fn: Callable[[str], Path],
    ensure_registry_fn: Callable[..., None],
    get_record_fn: Callable[[str], Optional[Dict[str, Any]]],
    sync_topic_file_fn: Callable[[str, int], None],
    cfg_loader: Callable[[], Dict[str, Any]],
    creds_fn: Callable[[Dict[str, Any]], Tuple[str, str]],
    meta_dir_fn: Callable[[], Path],
    topic_title_fn: Callable[[str, str, str], str],
    custom_emoji_id_fn: Callable[[str, Optional[Dict[str, Any]]], Optional[str]],
    post_fn: Callable[..., bytes],
    append_ledger_fn: Callable[..., None],
    upsert_record_fn: Callable[..., Dict[str, Any]],
) -> Optional[int]:
    if not session_name or session_name in ("arouter-fleet", "notify-test", "fleet"):
        return None
    if not transmit_allowed_fn(session_name):
        return None
    tpath = topic_path_fn(session_name)
    if tpath.is_file():
        try:
            val = int(tpath.read_text(encoding="utf-8").strip())
            if val > 0:
                ensure_registry_fn(session_name, val)
                return val
        except Exception:
            pass
    rec = get_record_fn(session_name)
    if rec and rec.get("state") != "purged":
        try:
            existing = int(rec.get("thread_id") or 0)
        except (TypeError, ValueError):
            existing = 0
        if existing > 0:
            sync_topic_file_fn(session_name, existing)
            return existing

    if cfg is None:
        cfg = cfg_loader()
    tg = cfg.get("telegram")
    if not isinstance(tg, dict):
        return None

    static_topic = tg.get("topic_id") or tg.get("message_thread_id")
    if static_topic is not None and not tg.get("auto_topics"):
        try:
            return int(static_topic)
        except (ValueError, TypeError):
            return None

    token, chat_id = creds_fn(cfg)
    if not token or not chat_id:
        return None

    auto_topics = tg.get("auto_topics")
    if auto_topics is False:
        return None
    if not auto_topics and not str(chat_id).startswith("-100"):
        return None

    lock_path = meta_dir_fn() / f"{session_name}.tg_topic.lock"
    lock_fh = None
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fh = lock_path.open("w", encoding="utf-8")
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)

        if tpath.is_file():
            try:
                val = int(tpath.read_text(encoding="utf-8").strip())
                if val > 0:
                    ensure_registry_fn(session_name, val)
                    return val
            except Exception:
                pass
        rec2 = get_record_fn(session_name)
        if rec2 and rec2.get("state") != "purged":
            try:
                existing2 = int(rec2.get("thread_id") or 0)
            except (TypeError, ValueError):
                existing2 = 0
            if existing2 > 0:
                sync_topic_file_fn(session_name, existing2)
                return existing2

        url = f"https://api.telegram.org/bot{token}/createForumTopic"
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "name": topic_title_fn(session_name, icon, suffix),
            "icon_color": _FORUM_ICON_COLOR_GREEN,
        }
        custom = custom_emoji_id_fn(icon, cfg)
        if custom:
            payload["icon_custom_emoji_id"] = custom
        try:
            raw = post_fn(
                url,
                json.dumps(payload).encode("utf-8"),
                {"Content-Type": "application/json; charset=utf-8"},
                timeout=25.0,
            )
        except Exception as exc:
            sys.stderr.write(
                f"[arouter notify] createForumTopic failed for {session_name!r} (chat={chat_id}): {exc}\n"
            )
            raise
        data = json.loads(raw.decode("utf-8", errors="replace"))
        thread_id = (data.get("result") or {}).get("message_thread_id")
        if isinstance(thread_id, int) and thread_id > 0:
            append_ledger_fn(
                "created",
                str(chat_id),
                thread_id,
                session_name,
                title=str(payload.get("name") or ""),
            )
            tpath.parent.mkdir(parents=True, exist_ok=True)
            tpath.write_text(f"{thread_id}\n", encoding="utf-8")
            upsert_record_fn(
                session_name,
                thread_id=thread_id,
                state="working",
                closed_at=None,
                last_active_at=time.time(),
                last_topic_name=str(payload.get("name") or "")[:120],
                last_topic_icon=str(payload.get("icon_custom_emoji_id") or ""),
                tg_closed=False,
            )
            return thread_id
    except Exception:
        pass
    finally:
        if lock_fh is not None:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                lock_fh.close()
            except Exception:
                pass
    return None


def update_forum_topic_status(
    session_name: str,
    icon: str = "✅",
    suffix: str = "",
    cfg: Optional[Dict[str, Any]] = None,
    *,
    dedicated_topic_id_fn: Callable[[str], Optional[int]],
    topic_path_fn: Callable[[str], Path],
    cfg_loader: Callable[[], Dict[str, Any]],
    creds_fn: Callable[[Dict[str, Any]], Tuple[str, str]],
    topic_title_fn: Callable[[str, str, str], str],
    custom_emoji_id_fn: Callable[[str, Optional[Dict[str, Any]]], Optional[str]],
    get_record_fn: Callable[[str], Optional[Dict[str, Any]]],
    upsert_record_fn: Callable[..., Dict[str, Any]],
    post_fn: Callable[..., bytes],
) -> bool:
    """Update Forum Topic title (text only) and chip (sticker emoji)."""
    thread_id = dedicated_topic_id_fn(session_name)
    if not thread_id:
        tpath = topic_path_fn(session_name)
        if not tpath.is_file():
            return False
        try:
            thread_id = int(tpath.read_text(encoding="utf-8").strip())
        except Exception:
            return False
        if thread_id <= 0:
            return False
    if cfg is None:
        cfg = cfg_loader()
    token, chat_id = creds_fn(cfg)
    if not token or not chat_id:
        return False
    existing_rec = get_record_fn(session_name) or {}
    if str(existing_rec.get("state") or "") == "purged":
        return False
    label = topic_title_fn(session_name, icon, suffix)
    want_name = label[:120]
    custom = custom_emoji_id_fn(icon, cfg)
    want_icon = str(custom or "")
    url = f"https://api.telegram.org/bot{token}/editForumTopic"
    payload: Dict[str, Any] = {
        "chat_id": chat_id,
        "message_thread_id": thread_id,
        "name": want_name,
    }
    if custom:
        payload["icon_custom_emoji_id"] = custom

    def _record_state() -> None:
        rec = get_record_fn(session_name) or {}
        state = rec.get("state") or "working"
        if icon in ("✅", "🟢"):
            state = "ready"
        elif icon == "🔄" and str(suffix or "").strip().lower() == "reopened":
            state = "reopened" if state != "purged" else state
        elif icon in ("⏳", "⚡️", "🧠", "✍️", "💻", "🔐", "💡", "👤", "📱", "🔄", "💭", "🖥", "🚀"):
            state = "working"
        elif icon in ("⚠️", "❗️") or str(suffix or "").strip().lower() == "error":
            state = "error" if state != "purged" else state
        elif icon in ("🏁", "‼️", "🚨", "🛑", "🏴‍☠️"):
            state = "closed" if state != "purged" else state
        upsert_record_fn(
            session_name,
            thread_id=thread_id,
            last_active_at=time.time(),
            state=state,
            last_topic_name=want_name,
            last_topic_icon=want_icon,
        )

    try:
        cached_tid = int(existing_rec.get("thread_id") or 0)
    except (TypeError, ValueError):
        cached_tid = 0
    if (
        cached_tid == thread_id
        and existing_rec.get("last_topic_name") == want_name
        and str(existing_rec.get("last_topic_icon") or "") == want_icon
    ):
        _record_state()
        return True

    try:
        post_fn(url, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json; charset=utf-8"}, timeout=5.0)
        _record_state()
        return True
    except urllib.error.HTTPError as exc:
        try:
            err_body = exc.read().decode("utf-8", "replace")
        except Exception:
            err_body = ""
        err_low = err_body.lower()
        if exc.code == 400 and ("topic_not_modified" in err_low or "not modified" in err_low):
            _record_state()
            return True
        if exc.code == 400 and any(
            k in err_low for k in ("not found", "topic_id_invalid", "topic_deleted", "message_thread_not_found")
        ):
            try:
                topic_path_fn(session_name).unlink(missing_ok=True)
            except Exception:
                pass
            upsert_record_fn(
                session_name,
                thread_id=0,
                state="purged",
                closed_at=None,
                last_topic_name="",
                last_topic_icon="",
            )
            return False
        return False
    except Exception:
        return False


def close_forum_topic(session_name: str, icon: str = "🏁", cfg: Optional[Dict[str, Any]] = None) -> bool:
    # TOPIC CLOSING IS PERMANENTLY DISABLED BY DESIGN
    del session_name, icon, cfg
    return False


def reopen_forum_topic(
    session_name: str,
    icon: str = "🔄",
    suffix: str = "Reopened",
    cfg: Optional[Dict[str, Any]] = None,
    state: str = "working",
    *,
    transmit_allowed_fn: Callable[[str], bool],
    dedicated_topic_id_fn: Callable[[str], Optional[int]],
    get_record_fn: Callable[[str], Optional[Dict[str, Any]]],
    cfg_loader: Callable[[], Dict[str, Any]],
    creds_fn: Callable[[Dict[str, Any]], Tuple[str, str]],
    post_fn: Callable[..., bytes],
    sync_topic_file_fn: Callable[[str, int], None],
    upsert_record_fn: Callable[..., Dict[str, Any]],
    update_status_fn: Callable[..., bool],
) -> bool:
    if not transmit_allowed_fn(session_name):
        return False
    thread_id = dedicated_topic_id_fn(session_name)
    if thread_id is None:
        rec = get_record_fn(session_name)
        try:
            thread_id = int((rec or {}).get("thread_id") or 0) or None
        except (TypeError, ValueError):
            thread_id = None
    if not thread_id:
        return False
    if cfg is None:
        cfg = cfg_loader()
    token, chat_id = creds_fn(cfg)
    rec_before = get_record_fn(session_name) or {}
    ok = False
    dead_topic = False
    # close_forum_topic is permanently disabled, so calling /reopenForumTopic on an
    # already-open topic triggers Telegram HTTP 400. Only call it if explicitly closed.
    if token and chat_id and rec_before.get("tg_closed") is True:
        url = f"https://api.telegram.org/bot{token}/reopenForumTopic"
        payload = {"chat_id": chat_id, "message_thread_id": thread_id}
        try:
            post_fn(url, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json; charset=utf-8"})
            ok = True
        except Exception as exc:
            err_body = ""
            if isinstance(exc, urllib.error.HTTPError):
                try:
                    err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
                except Exception:
                    err_body = ""
            err_s = f"{exc} {err_body}".lower()
            if "topic_not_modified" in err_s or "not modified" in err_s:
                ok = True
            elif any(k in err_s for k in ("not found", "topic_id_invalid", "topic_deleted", "message_thread_not_found")):
                dead_topic = True
            ok = ok and not dead_topic
    if dead_topic:
        upsert_record_fn(
            session_name,
            thread_id=0,
            state="purged",
            closed_at=None,
            last_topic_name="",
            last_topic_icon="",
            tg_closed=False,
        )
        return False
    now_ts = time.time()
    upsert_record_fn(
        session_name,
        thread_id=thread_id,
        state=state,
        closed_at=None,
        last_active_at=now_ts,
        reopened_at=now_ts if state == "reopened" else None,
        tg_closed=False,
    )
    status_ok = bool(update_status_fn(session_name, icon=icon, suffix=suffix, cfg=cfg))
    if not status_ok:
        after_rec = get_record_fn(session_name) or {}
        if str(after_rec.get("state") or "") == "purged":
            return False
    if ok or status_ok:
        sync_topic_file_fn(session_name, thread_id)
    return bool(ok or status_ok)


def delete_forum_topic(
    session_name: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    dedicated_topic_id_fn: Callable[[str], Optional[int]],
    get_record_fn: Callable[[str], Optional[Dict[str, Any]]],
    load_unclosed_fn: Callable[..., Dict[int, Dict[str, Any]]],
    cfg_loader: Callable[[], Dict[str, Any]],
    creds_fn: Callable[[Dict[str, Any]], Tuple[str, str]],
    post_fn: Callable[..., bytes],
    append_ledger_fn: Callable[..., None],
    aliases_for_thread_fn: Callable[[int], List[str]],
    topic_path_fn: Callable[[str], Path],
    upsert_record_fn: Callable[..., Dict[str, Any]],
) -> bool:
    thread_id = dedicated_topic_id_fn(session_name)
    if thread_id is None:
        rec = get_record_fn(session_name)
        try:
            thread_id = int((rec or {}).get("thread_id") or 0) or None
        except (TypeError, ValueError):
            thread_id = None
    if not thread_id:
        for ltid, lrec in load_unclosed_fn().items():
            if str(lrec.get("session") or "") == session_name and ltid > 1:
                thread_id = ltid
    if not thread_id:
        return False
    if cfg is None:
        cfg = cfg_loader()
    token, chat_id = creds_fn(cfg)
    ok = False
    confirmed_gone = False
    if token and chat_id:
        url = f"https://api.telegram.org/bot{token}/deleteForumTopic"
        payload = {"chat_id": chat_id, "message_thread_id": thread_id}
        try:
            post_fn(url, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json; charset=utf-8"})
            ok = True
            confirmed_gone = True
            append_ledger_fn("deleted", str(chat_id), int(thread_id), session_name)
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            err_s = f"{exc} {body}"
            if "TOPIC_ID_INVALID" in err_s or "TOPIC_DELETED" in err_s:
                append_ledger_fn("invalid", str(chat_id), int(thread_id), session_name)
                confirmed_gone = True
            ok = False
        except Exception as exc:
            err_s = str(exc)
            if "TOPIC_ID_INVALID" in err_s or "TOPIC_DELETED" in err_s:
                append_ledger_fn("invalid", str(chat_id), int(thread_id), session_name)
                confirmed_gone = True
            ok = False
    if confirmed_gone:
        aliases = aliases_for_thread_fn(thread_id)
        if session_name not in aliases:
            aliases.append(session_name)
        for alias in aliases:
            tpath = topic_path_fn(alias)
            try:
                if tpath.is_file():
                    tpath.unlink()
            except Exception:
                pass
            upsert_record_fn(alias, thread_id=0, state="purged", kill_close_at=None, close_kind=None, last_topic_name="", last_topic_icon="")
    return confirmed_gone


def purge_deep_level_topics(
    cfg: Optional[Dict[str, Any]] = None,
    *,
    cfg_loader: Callable[[], Dict[str, Any]],
    load_registry_fn: Callable[[], Dict[str, Any]],
    meta_dir_fn: Callable[[], Path],
    transmit_allowed_fn: Callable[[str], bool],
    get_record_fn: Callable[[str], Optional[Dict[str, Any]]],
    topic_path_fn: Callable[[str], Path],
    delete_topic_fn: Callable[..., bool],
    upsert_record_fn: Callable[..., Dict[str, Any]],
) -> List[str]:
    """Swipe Telegram Forum Topics for labels ending -L{n} with n > 1."""
    if cfg is None:
        cfg = cfg_loader()
    purged: List[str] = []
    seen: set[str] = set()
    names: List[str] = []
    for name, rec in (load_registry_fn().get("topics") or {}).items():
        if isinstance(rec, dict):
            if str(rec.get("state") or "") == "purged":
                continue
            names.append(str(rec.get("session") or name))
        else:
            names.append(str(name))
    meta = meta_dir_fn()
    if meta.is_dir():
        for p in meta.glob("*.tg_topic"):
            names.append(p.name[: -len(".tg_topic")])
    for session in names:
        if not session or session in seen:
            continue
        seen.add(session)
        if transmit_allowed_fn(session):
            continue
        rec = get_record_fn(session) or {}
        if str(rec.get("state") or "") == "purged" and not topic_path_fn(session).is_file():
            try:
                tid = int(rec.get("thread_id") or 0)
            except (TypeError, ValueError):
                tid = 0
            if tid <= 0:
                continue
        try:
            confirmed = bool(delete_topic_fn(session, cfg=cfg))
        except Exception:
            continue
        if confirmed:
            purged.append(session)
    return purged


def topic_tab_icon_suffix(
    rec: Optional[Dict[str, Any]] = None,
    *,
    keep: Optional[bool] = None,
    exit_code_int_fn: Callable[[Dict[str, Any]], Optional[int]],
) -> Tuple[str, str]:
    """Chip + tab suffix. Starred topics are ⭐️ starred — Hijacked/Finished drop off."""
    rec = rec or {}
    state = str(rec.get("state") or "closed")
    kept = bool(rec.get("keep") if keep is None else keep)
    code = exit_code_int_fn(rec)
    if state == "working":
        icon, base = "⏳", "vibing"
    elif state == "ready":
        icon, base = "✅", "ready"
    elif code in (124, 137):
        icon, base = "🏴‍☠️", "Hijacked"
    else:
        icon, base = "🏁", "Finished"
    if kept:
        return "⭐️", "starred"
    return icon, base


def set_topic_keep(
    session_name: str,
    keep: Optional[bool] = None,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    get_record_fn: Callable[[str], Optional[Dict[str, Any]]],
    dedicated_topic_id_fn: Callable[[str], Optional[int]],
    cancel_let_go_fn: Callable[[str], Any],
    exit_code_int_fn: Callable[[Dict[str, Any]], Optional[int]],
    upsert_record_fn: Callable[..., Dict[str, Any]],
    aliases_for_thread_fn: Callable[[int], List[str]],
    tab_icon_suffix_fn: Callable[..., Tuple[str, str]],
    update_status_fn: Callable[..., bool],
) -> bool:
    rec = get_record_fn(session_name)
    thread_id = dedicated_topic_id_fn(session_name)
    if thread_id is None and rec:
        try:
            thread_id = int(rec.get("thread_id") or 0) or None
        except (TypeError, ValueError):
            thread_id = None
    if rec is None and not thread_id:
        return False
    if str((rec or {}).get("state") or "") == "letting_go":
        cancel_let_go_fn(session_name)
        rec = get_record_fn(session_name) or rec
    if rec is not None and exit_code_int_fn(rec) is None:
        try:
            from router.process import read_exit_code
            code = read_exit_code(session_name)
        except Exception:
            code = None
        if code is not None:
            upsert_record_fn(session_name, exit_code=code)
            rec = dict(rec)
            rec["exit_code"] = code
    current = bool((rec or {}).get("keep"))
    new_keep = (not current) if keep is None else bool(keep)
    names = aliases_for_thread_fn(thread_id) if thread_id else [session_name]
    if session_name not in names:
        names.append(session_name)
    for name in names:
        fields: Dict[str, Any] = {"keep": new_keep}
        if thread_id:
            fields["thread_id"] = thread_id
        upsert_record_fn(name, **fields)
    rec = get_record_fn(session_name) or {}
    icon, suffix = tab_icon_suffix_fn(rec, keep=new_keep)
    update_status_fn(session_name, icon=icon, suffix=suffix, cfg=cfg)
    return True


def bind_resumed_topic(
    new_session: str,
    resumed_from: str,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    transmit_allowed_fn: Callable[[str], bool],
    load_registry_fn: Callable[[], Dict[str, Any]],
    topic_path_fn: Callable[[str], Path],
    dedicated_topic_id_fn: Callable[[str], Optional[int]],
    sync_topic_file_fn: Callable[[str, int], None],
    upsert_record_fn: Callable[..., Dict[str, Any]],
    reopen_topic_fn: Callable[..., bool],
) -> Optional[int]:
    rf = (resumed_from or "").strip()
    if not new_session or not rf:
        return None
    if not transmit_allowed_fn(new_session):
        return None
    def _is_id_token(val: str) -> bool:
        s = (val or "").strip()
        return bool(s) and 8 <= len(s) <= 64 and all(c in "0123456789abcdefABCDEF-_" for c in s) and any(c in "0123456789abcdefABCDEF" for c in s) and ("-" not in s or len(s) >= 32)

    found_tid: Optional[int] = None
    matched_rec: Optional[Dict[str, Any]] = None
    data = load_registry_fn()
    best_rank = (-1, -1.0)
    for name, rec in (data.get("topics") or {}).items():
        if not isinstance(rec, dict) or rec.get("state") == "purged":
            continue
        session = str(rec.get("session") or name)
        sha = str(rec.get("sha") or "").strip()
        full_id = str(rec.get("full_id") or "").strip()
        sha_valid = len(sha) >= 6 and sha != "-"
        fid_valid = len(full_id) >= 8 and full_id != "-"
        exact = (
            session == rf
            or (fid_valid and full_id == rf)
            or (sha_valid and sha == rf)
        )
        prefix = False
        if not exact:
            prefix = (
                (sha_valid and _is_id_token(rf) and (sha == rf[:8] or rf.startswith(sha)))
                or (fid_valid and _is_id_token(rf) and (full_id.startswith(rf) or rf.startswith(full_id)))
            )
        if not (exact or prefix):
            continue
        try:
            tid = int(rec.get("thread_id") or 0)
        except (TypeError, ValueError):
            continue
        if tid <= 0:
            continue
        ts = float(rec.get("last_active_at") or rec.get("created_at") or 0.0)
        rank = (2 if exact else 1, ts)
        if rank >= best_rank:
            found_tid = tid
            matched_rec = rec
            best_rank = rank
    if found_tid is None:
        tpath = topic_path_fn(rf)
        if tpath.is_file():
            try:
                tid = int(tpath.read_text(encoding="utf-8").strip())
                if tid > 0:
                    found_tid = tid
            except Exception:
                found_tid = None
        if found_tid is None:
            file_id = dedicated_topic_id_fn(rf)
            if file_id:
                found_tid = file_id
    if not found_tid:
        return None
    sync_topic_file_fn(new_session, found_tid)
    was_tg_closed = bool(isinstance(matched_rec, dict) and matched_rec.get("tg_closed") is True)
    upsert_kw: Dict[str, Any] = {
        "thread_id": found_tid,
        "state": "working",
        "closed_at": None,
        "last_active_at": time.time(),
        "reopened_at": None,
    }
    if was_tg_closed:
        upsert_kw["tg_closed"] = True
    if _is_id_token(rf) and rf != new_session:
        upsert_kw["sha"] = rf[:8]
        if len(rf) > 8:
            upsert_kw["full_id"] = rf
    elif isinstance(matched_rec, dict):
        m_sha = str(matched_rec.get("sha") or "").strip()
        m_fid = str(matched_rec.get("full_id") or "").strip()
        if m_sha and m_sha != "-":
            upsert_kw["sha"] = m_sha
        if m_fid and m_fid != "-":
            upsert_kw["full_id"] = m_fid
    upsert_record_fn(new_session, **upsert_kw)
    # Keep topic binding presentation-neutral: never emit a 🔄 Reopened title edit
    # on an already-open topic. Only invoke reopen_topic_fn if Telegram had closed it.
    if was_tg_closed:
        try:
            reopen_topic_fn(new_session, icon="⏳", suffix="vibing", cfg=cfg)
        except TypeError:
            reopen_topic_fn(new_session, cfg=cfg)
    return found_tid


def resolve_session_by_topic(
    thread_id: int,
    *,
    load_registry_fn: Callable[[], Dict[str, Any]],
    meta_dir_fn: Callable[[], Path],
    get_record_fn: Callable[[str], Optional[Dict[str, Any]]],
) -> Optional[str]:
    if not thread_id or thread_id <= 0:
        return None
    try:
        tid = int(thread_id)
    except (TypeError, ValueError):
        return None
    best_name: Optional[str] = None
    best_ts = -1.0
    for name, rec in (load_registry_fn().get("topics") or {}).items():
        if not isinstance(rec, dict) or rec.get("state") == "purged":
            continue
        try:
            if int(rec.get("thread_id") or 0) != tid:
                continue
        except (TypeError, ValueError):
            continue
        ts = float(rec.get("last_active_at") or rec.get("created_at") or 0.0)
        if ts >= best_ts:
            best_name = str(rec.get("session") or name)
            best_ts = ts
    meta_dir = meta_dir_fn()
    if meta_dir.is_dir():
        for p in meta_dir.glob("*.tg_topic"):
            try:
                val = int(p.read_text(encoding="utf-8").strip())
            except Exception:
                continue
            if val != tid:
                continue
            name = p.name[: -len(".tg_topic")]
            rec = get_record_fn(name)
            if rec and rec.get("state") != "purged":
                ts = float(rec.get("last_active_at") or rec.get("created_at") or 0.0)
                if ts >= best_ts:
                    best_name = name
                    best_ts = ts
            elif best_name is None:
                best_name = name
    return best_name
