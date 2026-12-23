"""Ephemeral Telegram message deletion and delayed reaction scheduling."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fleet.timeouts import DEFAULT_TIMEOUTS as _FLEET_TIMEOUTS, load_fleet_timeouts

REACTION_DELAY_S = _FLEET_TIMEOUTS.reaction_delay_s
SESSION_PANEL_TTL_S = _FLEET_TIMEOUTS.session_panel_ttl_s
SESSION_PANEL_SAFETY_S = _FLEET_TIMEOUTS.session_panel_safety_s


def ephemeral_messages_path(*, meta_dir_fn: Callable[[], Path]) -> Path:
    return meta_dir_fn() / "tg_ephemeral.json"


def load_ephemeral_messages(*, meta_dir_fn: Callable[[], Path]) -> List[Dict[str, Any]]:
    path = ephemeral_messages_path(meta_dir_fn=meta_dir_fn)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    rows = data.get("messages") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return []
    out: List[Dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            mid = int(row.get("id") or 0)
            delete_at = float(row.get("delete_at") or 0.0)
        except (TypeError, ValueError):
            continue
        if mid > 0:
            item = {
                "id": mid,
                "delete_at": delete_at,
                "kind": str(row.get("kind") or "panel"),
            }
            if row.get("emoji"):
                item["emoji"] = str(row.get("emoji"))
            try:
                attempts = int(row.get("attempts") or 0)
            except (TypeError, ValueError):
                attempts = 0
            if attempts > 0:
                item["attempts"] = attempts
            if isinstance(row.get("bar_text"), str) and row.get("bar_text"):
                item["bar_text"] = row["bar_text"]
                try:
                    item["bar_total_s"] = max(1.0, float(row.get("bar_total_s") or 1.0))
                except (TypeError, ValueError):
                    item["bar_total_s"] = 30.0
                if isinstance(row.get("bar_keyboard"), list):
                    item["bar_keyboard"] = row["bar_keyboard"]
                if isinstance(row.get("bar_live_session"), str) and row.get("bar_live_session").strip():
                    item["bar_live_session"] = row["bar_live_session"].strip()
                if isinstance(row.get("on_timeout_callback"), str) and row.get("on_timeout_callback").strip():
                    item["on_timeout_callback"] = row["on_timeout_callback"].strip()
                try:
                    item["bar_last_filled"] = int(row.get("bar_last_filled", 8))
                except (TypeError, ValueError):
                    item["bar_last_filled"] = 8
                try:
                    nea = float(row.get("bar_next_edit_at") or 0.0)
                except (TypeError, ValueError):
                    nea = 0.0
                if nea > 0:
                    item["bar_next_edit_at"] = nea
            out.append(item)
    return out


def save_ephemeral_messages(
    rows: List[Dict[str, Any]],
    *,
    meta_dir_fn: Callable[[], Path],
) -> None:
    path = ephemeral_messages_path(meta_dir_fn=meta_dir_fn)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"messages": rows}, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


def schedule_telegram_message_delete(
    message_id: int,
    delay_s: float,
    *,
    kind: str = "panel",
    now: Optional[float] = None,
    meta_dir_fn: Callable[[], Path],
) -> None:
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        return
    if mid <= 0:
        return
    ts = time.time() if now is None else float(now)
    delete_at = ts + max(0.0, float(delay_s))
    rows = load_ephemeral_messages(meta_dir_fn=meta_dir_fn)
    found = False
    want_kind = str(kind or "panel")
    for row in rows:
        if int(row.get("id") or 0) != mid:
            continue
        if str(row.get("kind") or "panel") != want_kind:
            continue
        found = True
        prev = float(row.get("delete_at") or 0.0)
        row["delete_at"] = delete_at if prev <= 0 else min(prev, delete_at)
        row["kind"] = want_kind
    if not found:
        rows.append({"id": mid, "delete_at": delete_at, "kind": want_kind})
    save_ephemeral_messages(rows, meta_dir_fn=meta_dir_fn)


def schedule_telegram_reaction(
    message_id: int,
    emoji: str = "⚡",
    delay_s: Optional[float] = None,
    *,
    now: Optional[float] = None,
    meta_dir_fn: Callable[[], Path],
) -> None:
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        return
    if mid <= 0:
        return
    ts = time.time() if now is None else float(now)
    if delay_s is None:
        delay = (
            float(REACTION_DELAY_S)
            if REACTION_DELAY_S != _FLEET_TIMEOUTS.reaction_delay_s
            else float(load_fleet_timeouts().reaction_delay_s)
        )
    else:
        delay = float(delay_s)
    fire_at = ts + max(0.0, delay)
    want = str(emoji or "⚡").replace("\uFE0F", "") or "⚡"
    rows = load_ephemeral_messages(meta_dir_fn=meta_dir_fn)
    found = False
    for row in rows:
        if int(row.get("id") or 0) != mid:
            continue
        if str(row.get("kind") or "") != "react":
            continue
        found = True
        row["emoji"] = want
        prev = float(row.get("delete_at") or 0.0)
        if prev <= 0:
            row["delete_at"] = fire_at
    if not found:
        rows.append({"id": mid, "delete_at": fire_at, "kind": "react", "emoji": want})
    save_ephemeral_messages(rows, meta_dir_fn=meta_dir_fn)


def note_sessions_panel(
    message_id: int,
    ttl_s: Optional[float] = None,
    now: Optional[float] = None,
    *,
    meta_dir_fn: Callable[[], Path],
) -> None:
    if ttl_s is None:
        delay = (
            float(SESSION_PANEL_TTL_S)
            if SESSION_PANEL_TTL_S != _FLEET_TIMEOUTS.session_panel_ttl_s
            else float(load_fleet_timeouts().session_panel_ttl_s)
        )
    else:
        delay = float(ttl_s)
    schedule_telegram_message_delete(message_id, delay, kind="panel", now=now, meta_dir_fn=meta_dir_fn)


def retire_sessions_panels(
    delay_s: Optional[float] = None,
    now: Optional[float] = None,
    *,
    meta_dir_fn: Callable[[], Path],
) -> None:
    delay = SESSION_PANEL_SAFETY_S if delay_s is None else float(delay_s)
    ts = time.time() if now is None else float(now)
    rows = load_ephemeral_messages(meta_dir_fn=meta_dir_fn)
    if not rows:
        return
    for row in rows:
        if str(row.get("kind") or "panel") != "panel":
            continue
        prev = float(row.get("delete_at") or 0.0)
        soon = ts + max(0.0, delay)
        row["delete_at"] = soon if prev <= 0 else min(prev, soon)
    save_ephemeral_messages(rows, meta_dir_fn=meta_dir_fn)



def unregister_ephemeral_message(
    message_id: int,
    *,
    meta_dir_fn: Callable[[], Path],
) -> bool:
    """Remove a deleted message_id from tg_ephemeral.json so countdown bars stop ticking."""
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        return False
    if mid <= 0:
        return False
    rows = load_ephemeral_messages(meta_dir_fn=meta_dir_fn)
    if not rows:
        return False
    kept = [r for r in rows if int(r.get("id") or 0) != mid]
    if len(kept) == len(rows):
        return False
    save_ephemeral_messages(kept, meta_dir_fn=meta_dir_fn)
    return True


def register_ephemeral_bar(
    message_id: int,
    *,
    base_text: str,
    total_s: float,
    keyboard: Optional[List[List[Dict[str, str]]]] = None,
    kind: str = "countdown",
    now: Optional[float] = None,
    live_session: str = "",
    preserve_deadline: bool = False,
    on_timeout_callback: str = "",
    meta_dir_fn: Callable[[], Path],
) -> None:
    """Attach (or refresh) an animated auto-close progress bar on an ephemeral message."""
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        return
    if mid <= 0 or not base_text:
        return
    tot = max(1.0, float(total_s))
    ts = time.time() if now is None else float(now)
    delete_at = ts + tot
    want_kind = str(kind or "countdown")
    rows = load_ephemeral_messages(meta_dir_fn=meta_dir_fn)
    found = False
    for row in rows:
        if int(row.get("id") or 0) != mid:
            continue
        if str(row.get("kind") or "") == "react":
            continue
        found = True
        prev_del = float(row.get("delete_at") or 0.0)
        if preserve_deadline and prev_del > ts:
            eff_del = prev_del
            eff_tot = max(1.0, float(row.get("bar_total_s") or tot))
            rem = max(0.0, eff_del - ts)
            filled = max(0, min(8, int(round((min(rem, eff_tot) / eff_tot) * 8))))
            row["delete_at"] = eff_del
            row["bar_total_s"] = eff_tot
            row["bar_last_filled"] = filled
        else:
            row["delete_at"] = delete_at
            row["bar_total_s"] = tot
            row["bar_last_filled"] = 8
        row["bar_text"] = base_text
        row.pop("bar_next_edit_at", None)
        if keyboard is not None:
            row["bar_keyboard"] = keyboard
        else:
            row.pop("bar_keyboard", None)
        if live_session:
            row["bar_live_session"] = str(live_session)
        else:
            row.pop("bar_live_session", None)
        if on_timeout_callback:
            row["on_timeout_callback"] = str(on_timeout_callback)
        else:
            row.pop("on_timeout_callback", None)
        break
    if not found:
        item: Dict[str, Any] = {
            "id": mid,
            "delete_at": delete_at,
            "kind": want_kind,
            "bar_text": base_text,
            "bar_total_s": tot,
            "bar_last_filled": 8,
        }
        if keyboard is not None:
            item["bar_keyboard"] = keyboard
        if live_session:
            item["bar_live_session"] = str(live_session)
        if on_timeout_callback:
            item["on_timeout_callback"] = str(on_timeout_callback)
        rows.append(item)
    save_ephemeral_messages(rows, meta_dir_fn=meta_dir_fn)


def finalize_ephemeral_messages(
    now: Optional[float] = None,
    *,
    meta_dir_fn: Callable[[], Path],
    react_fn: Callable[..., Any],
    delete_fn: Callable[[int], Any],
    edit_fn: Optional[Callable[..., Any]] = None,
    on_timeout_fn: Optional[Callable[[str, int], Any]] = None,
) -> List[int]:
    ts = time.time() if now is None else float(now)
    rows = load_ephemeral_messages(meta_dir_fn=meta_dir_fn)
    keep: List[Dict[str, Any]] = []
    gone: List[int] = []
    expired_callbacks: List[tuple[str, int]] = []
    for row in rows:
        try:
            mid = int(row.get("id") or 0)
            delete_at = float(row.get("delete_at") or 0.0)
        except (TypeError, ValueError):
            continue
        if mid <= 0:
            continue
        if delete_at > 0 and ts >= delete_at:
            kind = str(row.get("kind") or "panel")
            age_past_due = ts - delete_at
            # Drop ancient missed reactions without hammering Telegram with HTTP 400s
            if kind == "react" and age_past_due > 300.0:
                continue
            succeeded = False
            try:
                if kind == "react":
                    res = react_fn(mid, emoji=str(row.get("emoji") or "⚡"))
                else:
                    res = delete_fn(mid)
                succeeded = res is not False
            except Exception:
                succeeded = False
            if succeeded:
                gone.append(mid)
                timeout_cb = str(row.get("on_timeout_callback") or "").strip()
                if timeout_cb and on_timeout_fn is not None:
                    expired_callbacks.append((timeout_cb, mid))
            else:
                attempts = int(row.get("attempts") or 0) + 1
                if attempts < 3 and age_past_due <= 300.0:
                    row["attempts"] = attempts
                    keep.append(row)
        else:
            bar_text = row.get("bar_text")
            if (
                edit_fn is not None
                and isinstance(bar_text, str)
                and bar_text
                and delete_at > ts
            ):
                try:
                    next_edit_at = float(row.get("bar_next_edit_at") or 0.0)
                except (TypeError, ValueError):
                    next_edit_at = 0.0
                if next_edit_at <= ts:
                    tot_s = max(1.0, float(row.get("bar_total_s") or 30.0))
                    rem_s = max(0.0, delete_at - ts)
                    filled = max(1, min(8, int(round((min(tot_s, rem_s) / tot_s) * 8))))
                    last_filled = int(row.get("bar_last_filled", 8))
                    if filled < last_filled and rem_s >= 1.0:
                        from fleet.cards import format_ephemeral_card_with_bar

                        live_sess = str(row.get("bar_live_session") or "").strip()
                        if live_sess:
                            try:
                                from fleet.core.commands import format_live_screen_body

                                fresh_body = format_live_screen_body(live_sess)
                                if fresh_body:
                                    bar_text = fresh_body
                                    row["bar_text"] = fresh_body
                            except Exception:
                                pass
                        rendered = format_ephemeral_card_with_bar(bar_text, rem_s, tot_s)
                        try:
                            ok = edit_fn(mid, rendered, keyboard=row.get("bar_keyboard"))
                        except Exception:
                            ok = False
                        if ok:
                            row["bar_last_filled"] = filled
                            row.pop("bar_next_edit_at", None)
                        else:
                            row["bar_next_edit_at"] = ts + 3.0
            keep.append(row)
    save_ephemeral_messages(keep, meta_dir_fn=meta_dir_fn)
    for cb_data, cb_mid in expired_callbacks:
        try:
            on_timeout_fn(cb_data, cb_mid)
        except Exception:
            pass
    return gone


def is_sessions_panel_message(
    message_id: int,
    *,
    meta_dir_fn: Callable[[], Path],
) -> bool:
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        return False
    if mid <= 0:
        return False
    for row in load_ephemeral_messages(meta_dir_fn=meta_dir_fn):
        if int(row.get("id") or 0) == mid and str(row.get("kind") or "panel") == "panel":
            return True
    return False
