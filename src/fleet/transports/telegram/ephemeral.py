"""Ephemeral Telegram message deletion and delayed reaction scheduling."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

REACTION_DELAY_S = 1.0
SESSION_PANEL_TTL_S = 30.0
SESSION_PANEL_SAFETY_S = 2.0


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
    delay = REACTION_DELAY_S if delay_s is None else float(delay_s)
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
    delay = SESSION_PANEL_TTL_S if ttl_s is None else float(ttl_s)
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


def finalize_ephemeral_messages(
    now: Optional[float] = None,
    *,
    meta_dir_fn: Callable[[], Path],
    react_fn: Callable[..., Any],
    delete_fn: Callable[[int], Any],
) -> List[int]:
    ts = time.time() if now is None else float(now)
    rows = load_ephemeral_messages(meta_dir_fn=meta_dir_fn)
    keep: List[Dict[str, Any]] = []
    gone: List[int] = []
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
            else:
                attempts = int(row.get("attempts") or 0) + 1
                if attempts < 3 and age_past_due <= 300.0:
                    row["attempts"] = attempts
                    keep.append(row)
        else:
            keep.append(row)
    save_ephemeral_messages(keep, meta_dir_fn=meta_dir_fn)
    return gone
