"""Telegram Bot API wire-layer primitives."""

from __future__ import annotations

import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

_REACTION_EMOJI = ("⚡", "🔥", "👍", "👀", "❤", "🎉")


def _default_is_pytest() -> bool:
    return bool(
        os.environ.get("PYTEST_CURRENT_TEST")
        or os.environ.get("ATOOLS_TEST_MODE") == "1"
        or os.environ.get("ATOOLS_RUST_TEST") == "1"
        or "pytest" in sys.modules
    )


def _is_loopback_url(url: str) -> bool:
    from urllib.parse import urlsplit

    host = (urlsplit(url).hostname or "").strip().lower()
    return host in ("127.0.0.1", "localhost", "::1")


def is_live_outbound_blocked(
    url: str,
    *,
    is_pytest_fn: Callable[[], bool] = _default_is_pytest,
) -> bool:
    if not url or _is_loopback_url(url):
        return False
    if not is_pytest_fn():
        return False
    return os.environ.get("ATOOLS_ALLOW_LIVE_TG_IN_PYTEST") != "1"


def telegram_creds(cfg: Dict[str, Any]) -> Tuple[str, str]:
    tg = cfg.get("telegram")
    if not isinstance(tg, dict):
        return "", ""
    token = (tg.get("bot_token") or tg.get("token") or "").strip()
    chat_id = tg.get("chat_id")
    chat = str(chat_id).strip() if chat_id is not None else ""
    return token, chat


from fleet.transports.telegram.wiretap import audit_telegram_wire as _audit_telegram_wire

def post(
    url: str,
    body: bytes,
    headers: Dict[str, str],
    timeout: float = 8.0,
    *,
    is_pytest_fn: Callable[[], bool] = _default_is_pytest,
) -> bytes:
    if is_live_outbound_blocked(url, is_pytest_fn=is_pytest_fn):
        target = "api.telegram.org" if "api.telegram.org" in url else "outbound notification"
        raise urllib.error.URLError(f"Live {target} calls are blocked under pytest")
    req = urllib.request.Request(url, data=body, method="POST")
    for k, v in headers.items():
        req.add_header(k, v)
    status_code: Optional[int] = None
    raw = b""
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status_code = getattr(resp, "status", None) or resp.getcode()
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        err_raw = b""
        try:
            err_raw = exc.read()
        except Exception:
            pass
        # Rewind HTTPError stream (CPython HTTPError caches self.read = fp.read on init)
        try:
            _buf = io.BytesIO(err_raw)
            exc.fp = _buf
            exc.read = _buf.read  # type: ignore[method-assign]
            exc.readline = _buf.readline  # type: ignore[method-assign]
            exc.readlines = _buf.readlines  # type: ignore[method-assign]
        except Exception:
            pass
        _audit_telegram_wire(
            url, body, headers, status=exc.code, raw_response=err_raw, error=str(exc)
        )
        raise
    except Exception as exc:
        _audit_telegram_wire(url, body, headers, status=None, error=str(exc))
        raise
    _audit_telegram_wire(url, body, headers, status=status_code, raw_response=raw)
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except Exception:
        return raw
    if isinstance(data, dict) and data.get("ok") is False:
        desc = str(data.get("description") or "telegram ok=false")
        raise urllib.error.URLError(desc)
    return raw


def telegram_message_id(raw: bytes) -> Optional[int]:
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
        mid = (data.get("result") or {}).get("message_id")
        return int(mid) if mid else None
    except Exception:
        return None


def edit_telegram_reply_markup(
    message_id: int,
    keyboard: Optional[List[List[Dict[str, str]]]] = None,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    cfg_loader: Callable[[], Dict[str, Any]],
    creds_fn: Callable[[Dict[str, Any]], Tuple[str, str]],
    post_fn: Callable[..., bytes],
) -> bool:
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        mid = 0
    if mid <= 0:
        return False
    if cfg is None:
        cfg = cfg_loader()
    token, chat_id = creds_fn(cfg)
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/editMessageReplyMarkup"
    # Telegram 400s if reply_markup is omitted. Empty inline_keyboard strips buttons.
    payload: Dict[str, Any] = {
        "chat_id": chat_id,
        "message_id": mid,
        "reply_markup": {"inline_keyboard": keyboard or []},
    }
    try:
        post_fn(
            url,
            json.dumps(payload).encode("utf-8"),
            {"Content-Type": "application/json; charset=utf-8"},
            timeout=5.0,
        )
        return True
    except Exception as exc:
        try:
            body_snip = ""
            if isinstance(exc, urllib.error.HTTPError):
                body_snip = exc.read().decode("utf-8", errors="replace")[:180]
            combined = f"{exc} {body_snip}".lower()
            if "message is not modified" in combined:
                return True
            from fleet.supervisor import _fleet_log

            _fleet_log(f"editMessageReplyMarkup failed mid={mid} err={exc} body={body_snip!r}")
        except Exception:
            pass
        return False


def delete_telegram_message(
    message_id: int,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    cfg_loader: Callable[[], Dict[str, Any]],
    creds_fn: Callable[[Dict[str, Any]], Tuple[str, str]],
    post_fn: Callable[..., bytes],
) -> bool:
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        return False
    if mid <= 0:
        return False
    if cfg is None:
        cfg = cfg_loader()
    token, chat_id = creds_fn(cfg)
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/deleteMessage"
    payload = {"chat_id": chat_id, "message_id": mid}
    try:
        post_fn(
            url,
            json.dumps(payload).encode("utf-8"),
            {"Content-Type": "application/json; charset=utf-8"},
            timeout=5.0,
        )
        return True
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        err_s = f"{exc} {body}".lower()
        if (
            "message to delete not found" in err_s
            or "message_id_invalid" in err_s
            or "message can't be deleted" in err_s
        ):
            return True
        return False
    except Exception as exc:
        err_s = str(exc).lower()
        if (
            "message to delete not found" in err_s
            or "message_id_invalid" in err_s
            or "message can't be deleted" in err_s
        ):
            return True
        return False


def delete_telegram_messages_ids(
    message_ids: List[int],
    cfg: Optional[Dict[str, Any]] = None,
    *,
    cfg_loader: Callable[[], Dict[str, Any]],
    creds_fn: Callable[[Dict[str, Any]], Tuple[str, str]],
    post_fn: Callable[..., bytes],
    delete_single_fn: Callable[..., bool],
) -> List[int]:
    """Batch-delete Telegram messages; returns list of confirmed-deleted message IDs."""
    cleaned: List[int] = []
    seen: Set[int] = set()
    for item in message_ids or []:
        try:
            mid = int(item)
        except (TypeError, ValueError):
            continue
        if mid > 0 and mid not in seen:
            seen.add(mid)
            cleaned.append(mid)
    if not cleaned:
        return []
    if cfg is None:
        cfg = cfg_loader()
    token, chat_id = creds_fn(cfg)
    if not token or not chat_id:
        return []
    # Fast path: batch deleteMessages (up to 100 IDs/request). If a batch fails,
    # fall back to per-ID delete_single_fn so unconfirmed IDs remain tracked for retry.
    url = f"https://api.telegram.org/bot{token}/deleteMessages"
    headers = {"Content-Type": "application/json; charset=utf-8"}
    confirmed: List[int] = []
    for i in range(0, len(cleaned), 100):
        batch = cleaned[i : i + 100]
        if len(batch) == 1:
            if delete_single_fn(batch[0], cfg=cfg):
                confirmed.append(batch[0])
            continue
        try:
            raw = post_fn(
                url,
                json.dumps({"chat_id": chat_id, "message_ids": batch}).encode("utf-8"),
                headers,
                timeout=8.0,
            )
            data = json.loads(raw.decode("utf-8", "replace")) if raw else {}
            if isinstance(data, dict) and data.get("ok"):
                confirmed.extend(batch)
                continue
        except Exception:
            pass
        for mid in batch:
            if delete_single_fn(mid, cfg=cfg):
                confirmed.append(mid)
    return confirmed


def delete_telegram_messages(
    message_ids: List[int],
    cfg: Optional[Dict[str, Any]] = None,
    *,
    cfg_loader: Callable[[], Dict[str, Any]],
    creds_fn: Callable[[Dict[str, Any]], Tuple[str, str]],
    post_fn: Callable[..., bytes],
    delete_single_fn: Callable[..., bool],
) -> int:
    """Batch-delete Telegram messages; returns how many deletes succeeded."""
    cleaned: List[int] = []
    seen: Set[int] = set()
    for item in message_ids or []:
        try:
            mid = int(item)
        except (TypeError, ValueError):
            continue
        if mid > 0 and mid not in seen:
            seen.add(mid)
            cleaned.append(mid)
    if not cleaned:
        return 0
    if cfg is None:
        cfg = cfg_loader()
    token, chat_id = creds_fn(cfg)
    if not token or not chat_id:
        return 0
    deleted = 0
    headers = {"Content-Type": "application/json; charset=utf-8"}
    for i in range(0, len(cleaned), 100):
        chunk = cleaned[i : i + 100]
        url = f"https://api.telegram.org/bot{token}/deleteMessages"
        payload = {"chat_id": chat_id, "message_ids": chunk}
        try:
            post_fn(url, json.dumps(payload).encode("utf-8"), headers, timeout=8.0)
            deleted += len(chunk)
            continue
        except Exception:
            pass
        for mid in chunk:
            if delete_single_fn(mid, cfg=cfg):
                deleted += 1
    return deleted


def send_chat_action(
    session_name: str,
    action: str = "typing",
    cfg: Optional[Dict[str, Any]] = None,
    *,
    dedicated_topic_id_fn: Callable[[str], Optional[int]],
    cfg_loader: Callable[[], Dict[str, Any]],
    creds_fn: Callable[[Dict[str, Any]], Tuple[str, str]],
    post_fn: Callable[..., bytes],
) -> bool:
    """Send 'typing' only inside a dedicated per-session topic (never the shared chat)."""
    thread_id = dedicated_topic_id_fn(session_name)
    if thread_id is None:
        return False
    if cfg is None:
        cfg = cfg_loader()
    token, chat_id = creds_fn(cfg)
    if not token or not chat_id:
        return False
    payload: Dict[str, Any] = {
        "chat_id": chat_id,
        "action": action,
        "message_thread_id": thread_id,
    }
    url = f"https://api.telegram.org/bot{token}/sendChatAction"
    try:
        post_fn(
            url,
            json.dumps(payload).encode("utf-8"),
            {"Content-Type": "application/json; charset=utf-8"},
            timeout=2.0,
        )
        return True
    except Exception:
        return False


def react_to_message(
    message_id: int,
    emoji: str = "⚡",
    cfg: Optional[Dict[str, Any]] = None,
    *,
    cfg_loader: Callable[[], Dict[str, Any]],
    creds_fn: Callable[[Dict[str, Any]], Tuple[str, str]],
    post_fn: Callable[..., bytes],
    fallback_emojis: Sequence[str] = _REACTION_EMOJI,
) -> bool:
    """Place a native emoji reaction on an incoming prompt (user / VPS / phone)."""
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        mid = 0
    if mid <= 0:
        return False
    if cfg is None:
        cfg = cfg_loader()
    token, chat_id = creds_fn(cfg)
    if not token or not chat_id:
        return False
    wanted = str(emoji or "⚡").replace("\uFE0F", "")
    tried: List[str] = []
    for cand in (wanted, *fallback_emojis):
        if not cand or cand in tried:
            continue
        tried.append(cand)
        url = f"https://api.telegram.org/bot{token}/setMessageReaction"
        payload = {
            "chat_id": chat_id,
            "message_id": mid,
            "reaction": [{"type": "emoji", "emoji": cand}],
        }
        try:
            post_fn(
                url,
                json.dumps(payload).encode("utf-8"),
                {"Content-Type": "application/json; charset=utf-8"},
                timeout=5.0,
            )
            return True
        except Exception:
            continue
    return False


def pin_telegram_message(
    message_id: int,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    cfg_loader: Callable[[], Dict[str, Any]],
    creds_fn: Callable[[Dict[str, Any]], Tuple[str, str]],
    post_fn: Callable[..., bytes],
) -> bool:
    """Pin an incoming prompt in its Forum Topic (disable_notification to skip pin spam)."""
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        mid = 0
    if mid <= 0:
        return False
    if cfg is None:
        cfg = cfg_loader()
    token, chat_id = creds_fn(cfg)
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/pinChatMessage"
    payload = {
        "chat_id": chat_id,
        "message_id": mid,
        "disable_notification": True,
    }
    try:
        post_fn(
            url,
            json.dumps(payload).encode("utf-8"),
            {"Content-Type": "application/json; charset=utf-8"},
            timeout=5.0,
        )
        return True
    except Exception:
        return False


def _remember_with_general_meta(
    remember_topic_message_fn: Callable[..., None],
    session_name: str,
    mid: int,
    thread_id: Any,
    body_text: str,
    extra: Dict[str, Any],
    *,
    is_ephemeral: bool,
) -> None:
    is_general = not thread_id or (isinstance(thread_id, int) and thread_id <= 1)
    if is_general:
        try:
            from fleet.transports.telegram.general_consolidator import classify_general_message
            meta = classify_general_message(
                session_name, body_text, extra=extra, is_ephemeral=is_ephemeral
            )
            remember_topic_message_fn(session_name, mid, thread_id=thread_id, meta=meta)
            return
        except TypeError:
            pass
        except Exception:
            pass
    remember_topic_message_fn(session_name, mid, thread_id=thread_id)


def send_telegram(
    session_name: str,
    sha: str,
    text: str,
    extra: Optional[Dict[str, Any]] = None,
    *,
    cfg_loader: Callable[[], Dict[str, Any]],
    creds_fn: Callable[[Dict[str, Any]], Tuple[str, str]],
    transmit_allowed_fn: Callable[[str], bool],
    get_or_create_topic_fn: Callable[..., Optional[int]],
    notify_fail_fn: Callable[[str], None],
    strip_legacy_fn: Callable[[str], str],
    chunk_text_fn: Callable[..., List[str]],
    build_keyboard_fn: Callable[..., Any],
    format_turn_fn: Callable[..., str],
    md_to_html_fn: Callable[[str], str],
    utf16_len_fn: Callable[[str], int],
    post_fn: Callable[..., bytes],
    message_id_fn: Callable[[bytes], Optional[int]],
    remember_topic_message_fn: Callable[..., None],
    acknowledge_fn: Callable[..., Any],
    schedule_delete_fn: Optional[Callable[..., None]] = None,
) -> Any:
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    cfg = cfg_loader()
    token, chat_id = creds_fn(cfg)
    if not token or not chat_id:
        return False

    from fleet.transports.telegram.taxonomy import policy_for, resolve_category

    extra = extra or {}
    mode = str(extra.get("mode") or "turn")
    category = resolve_category(mode, explicit=extra.get("category"))
    cat_policy = policy_for(category)
    telemetry = extra.get("telemetry")

    thread_id = extra.get("message_thread_id")
    skip_topic = mode in ("system", "ps") or session_name in (
        "arouter-fleet",
        "notify-test",
        "fleet",
    )
    if not skip_topic and not transmit_allowed_fn(session_name):
        return False
    if thread_id is None and not skip_topic:
        thread_id = get_or_create_topic_fn(session_name, cfg=cfg)
    if not skip_topic and not thread_id:
        notify_fail_fn(f"send_telegram no forum thread session={session_name}")
        return False

    footer = str(extra.get("footer") or "").strip()
    header = str(extra.get("header") or "").strip()
    body_text = strip_legacy_fn(text or "")
    chunks = chunk_text_fn(body_text, max_chars=3600)
    keyboard = extra.get("keyboard")
    if keyboard is None:
        keyboard = build_keyboard_fn(session_name, sha, mode=mode, telemetry=telemetry)

    forced_parse = extra.get("parse_mode")
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    headers = {"Content-Type": "application/json; charset=utf-8"}
    ok = False
    last_mid: Optional[int] = None
    for idx, chunk in enumerate(chunks):
        is_last = idx == len(chunks) - 1
        use_header = header if idx == 0 else ""
        use_footer = footer if is_last else ""
        plain = (
            format_turn_fn(chunk, use_footer, header=use_header)
            if (use_header or use_footer)
            else chunk
        )
        html_body = md_to_html_fn(plain)
        use_html = bool(html_body) and utf16_len_fn(html_body) <= 4096
        if forced_parse and forced_parse != "HTML":
            use_html = False
            send_text = plain
            send_mode = str(forced_parse)
        elif use_html:
            send_text = html_body
            send_mode = "HTML"
        else:
            send_text = plain
            send_mode = ""

        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "text": send_text,
            "disable_web_page_preview": True,
        }
        if thread_id:
            payload["message_thread_id"] = int(thread_id)
        if is_last and keyboard:
            payload["reply_markup"] = {"inline_keyboard": keyboard}
        if send_mode:
            payload["parse_mode"] = send_mode
        if extra.get("disable_notification"):
            payload["disable_notification"] = True
        try:
            raw = post_fn(url, json.dumps(payload).encode("utf-8"), headers)
            ok = True
            mid = message_id_fn(raw)
            if mid:
                last_mid = mid
                if cat_policy.track_in_tg_msgs:
                    _remember_with_general_meta(
                        remember_topic_message_fn,
                        session_name,
                        mid,
                        thread_id,
                        plain,
                        extra,
                        is_ephemeral=(cat_policy.persistence == "ephemeral" or extra.get("ttl_s") is not None),
                    )
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            err = str(getattr(exc, "reason", "") or exc)
            err_body = ""
            retry_after = 0.0
            if isinstance(exc, urllib.error.HTTPError):
                try:
                    err_body = exc.read().decode("utf-8", "replace") if exc.fp else ""
                except Exception:
                    err_body = ""
                if exc.code == 429:
                    try:
                        parsed_err = json.loads(err_body) if err_body else {}
                        retry_after = float((parsed_err.get("parameters") or {}).get("retry_after") or 1.0)
                    except Exception:
                        retry_after = 1.0
                    time.sleep(min(max(retry_after, 0.5), 35.0))
                else:
                    payload.pop("parse_mode", None)
                    err_low = f"{err} {err_body}".lower()
                    if any(k in err_low for k in ("reply_markup", "inline_keyboard", "button_")):
                        payload.pop("reply_markup", None)
                    payload["text"] = plain
            else:
                payload.pop("parse_mode", None)
                payload["text"] = plain
            try:
                raw = post_fn(url, json.dumps(payload).encode("utf-8"), headers)
                ok = True
                mid = message_id_fn(raw)
                if mid:
                    last_mid = mid
                    if cat_policy.track_in_tg_msgs:
                        _remember_with_general_meta(
                            remember_topic_message_fn,
                            session_name,
                            mid,
                            thread_id,
                            plain,
                            extra,
                            is_ephemeral=(cat_policy.persistence == "ephemeral" or extra.get("ttl_s") is not None),
                        )
                continue
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError) as exc2:
                notify_fail_fn(
                    f"sendMessage failed session={session_name} thread={thread_id} "
                    f"err={err} body={err_body[:180]!r} retry={exc2}"
                )
                return False
    if last_mid and mode == "user_turn":
        try:
            acknowledge_fn(last_mid, emoji="⚡", cfg=cfg)
        except Exception:
            pass
    if last_mid and schedule_delete_fn is not None:
        ttl_val = extra.get("ttl_s")
        if ttl_val is None and cat_policy.persistence == "ephemeral":
            if cat_policy.ephemeral_kind == "panel":
                from fleet.timeouts import load_fleet_timeouts
            
                ttl_val = float(load_fleet_timeouts().session_panel_ttl_s)
            else:
                ttl_val = cat_policy.default_ttl_s
        if ttl_val is not None:
            try:
                schedule_delete_fn(
                    last_mid,
                    float(ttl_val),
                    kind=cat_policy.ephemeral_kind or "panel",
                )
            except Exception:
                pass
    if last_mid:
        return last_mid
    return ok


def edit_telegram_message(
    message_id: int,
    text: str,
    keyboard: Optional[List[List[Dict[str, str]]]] = None,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    cfg_loader: Callable[[], Dict[str, Any]],
    creds_fn: Callable[[Dict[str, Any]], Tuple[str, str]],
    md_to_html_fn: Callable[[str], str],
    post_fn: Callable[..., bytes],
) -> bool:
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        mid = 0
    if mid <= 0:
        return False
    if cfg is None:
        cfg = cfg_loader()
    token, chat_id = creds_fn(cfg)
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/editMessageText"
    html_body = md_to_html_fn(text or "")
    payload: Dict[str, Any] = {
        "chat_id": chat_id,
        "message_id": mid,
        "text": html_body or (text or ""),
        "disable_web_page_preview": True,
    }
    if html_body:
        payload["parse_mode"] = "HTML"
    if keyboard is not None:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    _encoded = json.dumps(payload).encode("utf-8")
    _headers = {"Content-Type": "application/json; charset=utf-8"}
    try:
        try:
            post_fn(url, _encoded, _headers, timeout=10.0)
            return True
        except Exception as exc_first:
            if isinstance(exc_first, TimeoutError) or "timed out" in str(exc_first).lower():
                post_fn(url, _encoded, _headers, timeout=10.0)
                return True
            raise
    except Exception as exc:
        err_body = ""
        if isinstance(exc, urllib.error.HTTPError):
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
        err_l = f"{exc} {err_body}".lower()
        if "message is not modified" in err_l:
            return True
        if "message to edit not found" in err_l or "message_id_invalid" in err_l:
            return False
        if payload.get("parse_mode") == "HTML":
            plain_payload: Dict[str, Any] = {
                "chat_id": chat_id,
                "message_id": mid,
                "text": (text or "")[:4096],
                "disable_web_page_preview": True,
            }
            if keyboard is not None:
                plain_payload["reply_markup"] = {"inline_keyboard": keyboard}
            try:
                post_fn(
                    url,
                    json.dumps(plain_payload).encode("utf-8"),
                    {"Content-Type": "application/json; charset=utf-8"},
                    timeout=10.0,
                )
                return True
            except Exception as exc2:
                err2_body = ""
                if isinstance(exc2, urllib.error.HTTPError):
                    try:
                        err2_body = exc2.read().decode("utf-8", errors="replace")
                    except Exception:
                        pass
                if "message is not modified" in f"{exc2} {err2_body}".lower():
                    return True
        return False
