"""Telegram Forum Topic registry, TTL policy, and message-id tracking store.

DEV POLICY NOTE (#General Control-Plane Contract):
#General is an interactive workaround to manage fleet prior to a dedicated app.
Do NOT manually pin messages, rename #General/the group, or alter group members
(Telegram service notices cannot be bot-deleted or consolidated). Any non-archived
tracked #General message aging past 48h is a bug and is logged to
arouter-fleet.general_anomalies.json.
"""

from __future__ import annotations

import fcntl
import json
import os
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

_MAX_TOPIC_MSG_IDS = 4000


def topic_path(session_name: str, *, meta_dir_fn: Callable[[], Path]) -> Path:
    return meta_dir_fn() / f"{session_name}.tg_topic"


def topics_registry_path(*, meta_dir_fn: Callable[[], Path]) -> Path:
    return meta_dir_fn() / "arouter-fleet.topics.json"


def topic_ttl_seconds(
    cfg: Optional[Dict[str, Any]] = None,
    *,
    cfg_loader: Callable[[], Dict[str, Any]],
) -> float:
    """Hours -> seconds. Configured via fleet.timeouts / ATOOLS_TOPIC_TTL_HOURS; <= 0 disables."""
    from fleet.timeouts import load_fleet_timeouts

    effective_cfg = cfg_loader() if cfg is None else cfg
    hours = float(load_fleet_timeouts(cfg=effective_cfg).topic_ttl_hours)
    if hours <= 0:
        return 0.0
    return hours * 3600.0


def load_topics_registry(*, meta_dir_fn: Callable[[], Path]) -> Dict[str, Any]:
    path = topics_registry_path(meta_dir_fn=meta_dir_fn)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            topics = data.get("topics")
            if not isinstance(topics, dict):
                data["topics"] = {}
            return data
    except Exception:
        pass
    return {"topics": {}}


def _registry_lock_path(*, meta_dir_fn: Callable[[], Path]) -> Path:
    return topics_registry_path(meta_dir_fn=meta_dir_fn).with_suffix(".json.lock")


def _save_topics_registry_unlocked(data: Dict[str, Any], *, meta_dir_fn: Callable[[], Path]) -> None:
    path = topics_registry_path(meta_dir_fn=meta_dir_fn)
    payload = data if isinstance(data, dict) else {"topics": {}}
    if not isinstance(payload.get("topics"), dict):
        payload["topics"] = {}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def save_topics_registry(data: Dict[str, Any], *, meta_dir_fn: Callable[[], Path]) -> None:
    lock_path = _registry_lock_path(meta_dir_fn=meta_dir_fn)
    lock_fh = None
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fh = lock_path.open("w", encoding="utf-8")
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        _save_topics_registry_unlocked(data, meta_dir_fn=meta_dir_fn)
    except Exception:
        pass
    finally:
        if lock_fh is not None:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                lock_fh.close()
            except Exception:
                pass


def get_topic_record(
    session_name: str,
    *,
    meta_dir_fn: Callable[[], Path],
) -> Optional[Dict[str, Any]]:
    if not session_name:
        return None
    rec = (load_topics_registry(meta_dir_fn=meta_dir_fn).get("topics") or {}).get(session_name)
    return dict(rec) if isinstance(rec, dict) else None


def upsert_topic_record(
    session_name: str,
    *,
    meta_dir_fn: Callable[[], Path],
    **fields: Any,
) -> Dict[str, Any]:
    if not session_name:
        return {}
    lock_path = _registry_lock_path(meta_dir_fn=meta_dir_fn)
    lock_fh = None
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fh = lock_path.open("w", encoding="utf-8")
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        data = load_topics_registry(meta_dir_fn=meta_dir_fn)
        topics = data.setdefault("topics", {})
        rec = topics.get(session_name)
        now = time.time()
        if not isinstance(rec, dict):
            rec = {
                "session": session_name,
                "thread_id": 0,
                "sha": "",
                "full_id": "",
                "state": "working",
                "exit_code": None,
                "keep": False,
                "created_at": now,
                "last_active_at": now,
                "closed_at": None,
            }
        rec.update(fields)
        rec["session"] = session_name
        topics[session_name] = rec
        _save_topics_registry_unlocked(data, meta_dir_fn=meta_dir_fn)
        return dict(rec)
    finally:
        if lock_fh is not None:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                lock_fh.close()
            except Exception:
                pass


def get_fleet_setting(
    key: str,
    default: Any = None,
    *,
    meta_dir_fn: Callable[[], Path],
) -> Any:
    if not key:
        return default
    settings = load_topics_registry(meta_dir_fn=meta_dir_fn).get("settings")
    if isinstance(settings, dict) and key in settings:
        return settings[key]
    return default


def set_fleet_setting(
    key: str,
    value: Any,
    *,
    meta_dir_fn: Callable[[], Path],
) -> Any:
    if not key:
        return value
    lock_path = _registry_lock_path(meta_dir_fn=meta_dir_fn)
    lock_fh = None
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fh = lock_path.open("w", encoding="utf-8")
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        data = load_topics_registry(meta_dir_fn=meta_dir_fn)
        settings = data.get("settings")
        if not isinstance(settings, dict):
            settings = {}
            data["settings"] = settings
        if value is None:
            settings.pop(key, None)
        else:
            settings[key] = value
        _save_topics_registry_unlocked(data, meta_dir_fn=meta_dir_fn)
        return value
    finally:
        if lock_fh is not None:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                lock_fh.close()
            except Exception:
                pass


def get_topic_forward_thinking(
    session_name: str,
    *,
    meta_dir_fn: Callable[[], Path],
) -> Optional[bool]:
    rec = get_topic_record(session_name, meta_dir_fn=meta_dir_fn)
    if not isinstance(rec, dict):
        return None
    val = rec.get("forward_thinking")
    return val if isinstance(val, bool) else None


def set_topic_forward_thinking(
    session_name: str,
    value: Optional[bool],
    *,
    meta_dir_fn: Callable[[], Path],
) -> Optional[bool]:
    if not session_name:
        return None
    norm = bool(value) if isinstance(value, bool) else None
    upsert_topic_record(session_name, meta_dir_fn=meta_dir_fn, forward_thinking=norm)
    return norm


def clamp_stale_topic_timestamps(
    session_name: str,
    rec: Optional[Dict[str, Any]] = None,
    *,
    meta_dir_fn: Callable[[], Path],
    last_activity_fn: Callable[[str], float],
) -> Dict[str, Any]:
    """If registry stamps are newer than filesystem activity, pull them back to real mtime."""
    if rec is None:
        rec = get_topic_record(session_name, meta_dir_fn=meta_dir_fn)
    if not isinstance(rec, dict) or not session_name:
        return dict(rec) if isinstance(rec, dict) else {}
    rec = dict(rec)
    activity = last_activity_fn(session_name)
    try:
        reopened_at = float(rec.get("reopened_at") or 0.0)
    except (TypeError, ValueError):
        reopened_at = 0.0
    if reopened_at > activity:
        activity = reopened_at
    if activity <= 0:
        return rec
    fields: Dict[str, Any] = {}
    for key in ("last_active_at", "closed_at"):
        raw = rec.get(key)
        if raw is None or raw == "":
            continue
        try:
            val = float(raw)
        except (TypeError, ValueError):
            continue
        if val > activity + 60.0:
            fields[key] = activity
            rec[key] = activity
    if fields:
        upsert_topic_record(session_name, meta_dir_fn=meta_dir_fn, **fields)
    return rec


def sync_tg_topic_file(
    session_name: str,
    thread_id: int,
    *,
    meta_dir_fn: Callable[[], Path],
) -> None:
    if not session_name or not thread_id:
        return
    tpath = topic_path(session_name, meta_dir_fn=meta_dir_fn)
    try:
        tpath.parent.mkdir(parents=True, exist_ok=True)
        tpath.write_text(f"{int(thread_id)}\n", encoding="utf-8")
    except Exception:
        pass


def ensure_topic_registry(
    session_name: str,
    thread_id: int,
    *,
    meta_dir_fn: Callable[[], Path],
    **extra: Any,
) -> None:
    if not session_name or not thread_id:
        return
    rec = get_topic_record(session_name, meta_dir_fn=meta_dir_fn)
    fields: Dict[str, Any] = {"thread_id": int(thread_id)}
    if rec is None:
        fields["state"] = extra.get("state") or "working"
        fields["created_at"] = time.time()
        fields["last_active_at"] = time.time()
    elif int(rec.get("thread_id") or 0) != int(thread_id):
        fields["thread_id"] = int(thread_id)
    fields.update(extra)
    upsert_topic_record(session_name, meta_dir_fn=meta_dir_fn, **fields)


def dedicated_topic_id(
    session_name: str,
    *,
    meta_dir_fn: Callable[[], Path],
) -> Optional[int]:
    """Return the per-session Forum Topic id written to *.tg_topic, if any."""
    if not session_name:
        return None
    tpath = topic_path(session_name, meta_dir_fn=meta_dir_fn)
    if tpath.is_file():
        try:
            val = int(tpath.read_text(encoding="utf-8").strip())
        except Exception:
            val = 0
        if val > 0:
            ensure_topic_registry(session_name, val, meta_dir_fn=meta_dir_fn)
            return val
    rec = get_topic_record(session_name, meta_dir_fn=meta_dir_fn)
    if rec and rec.get("state") != "purged":
        try:
            val = int(rec.get("thread_id") or 0)
        except (TypeError, ValueError):
            val = 0
        if val > 0:
            sync_tg_topic_file(session_name, val, meta_dir_fn=meta_dir_fn)
            return val
    return None


def is_dedicated_topic(
    session_name: str,
    thread_id: Any,
    *,
    dedicated_topic_id_fn: Callable[[str], Optional[int]],
) -> bool:
    if thread_id is None or thread_id == "":
        return False
    stored = dedicated_topic_id_fn(session_name)
    if stored is None:
        return False
    try:
        return int(thread_id) == stored
    except (TypeError, ValueError):
        return False


def topic_msgs_path(session_name: str, *, meta_dir_fn: Callable[[], Path]) -> Path:
    return meta_dir_fn() / f"{session_name}.tg_msgs"


def load_topic_message_records(
    session_name: str,
    *,
    meta_dir_fn: Callable[[], Path],
) -> List[Dict[str, int]]:
    if not session_name:
        return []
    try:
        data = json.loads(topic_msgs_path(session_name, meta_dir_fn=meta_dir_fn).read_text(encoding="utf-8"))
    except Exception:
        return []
    rows: List[Any]
    if isinstance(data, dict) and isinstance(data.get("messages"), list):
        rows = data["messages"]
    elif isinstance(data, dict) and isinstance(data.get("ids"), list):
        threads = data.get("threads") if isinstance(data.get("threads"), dict) else {}
        rows = [{"id": item, "thread": threads.get(str(item), 0)} for item in data["ids"]]
    elif isinstance(data, list):
        rows = data
    else:
        return []
    out: List[Dict[str, int]] = []
    seen: Set[int] = set()
    for item in rows:
        if isinstance(item, dict):
            try:
                mid = int(item.get("id") or 0)
                thread = int(item.get("thread") or 0)
            except (TypeError, ValueError):
                continue
        else:
            try:
                mid = int(item)
            except (TypeError, ValueError):
                continue
            thread = 0
        if mid > 0 and mid not in seen:
            seen.add(mid)
            rec_out: Dict[str, Any] = {"id": mid, "thread": thread if thread > 0 else 0}
            if isinstance(item, dict):
                if item.get("ts") is not None:
                    try:
                        ts_val = float(item.get("ts") or 0.0)
                        if ts_val > 0.0:
                            rec_out["ts"] = ts_val
                    except (TypeError, ValueError):
                        pass
                if isinstance(item.get("group"), str) and item["group"].strip():
                    rec_out["group"] = item["group"].strip()
                if isinstance(item.get("summary"), str) and item["summary"].strip():
                    rec_out["summary"] = item["summary"].strip()
                if item.get("is_digest"):
                    rec_out["is_digest"] = True
                if item.get("archived"):
                    rec_out["archived"] = True
                if isinstance(item.get("items"), list):
                    rec_out["items"] = [str(x) for x in item["items"] if str(x).strip()]
            out.append(rec_out)
    return out


def load_topic_message_ids(
    session_name: str,
    *,
    meta_dir_fn: Callable[[], Path],
) -> List[int]:
    return [row["id"] for row in load_topic_message_records(session_name, meta_dir_fn=meta_dir_fn)]


_TELEGRAM_MAX_DELETE_AGE_S = 48.0 * 3600.0
_MAX_GENERAL_ANOMALIES = 500


def general_anomalies_path(*, meta_dir_fn: Callable[[], Path]) -> Path:
    return meta_dir_fn() / "arouter-fleet.general_anomalies.json"


def load_general_expiry_anomalies(*, meta_dir_fn: Callable[[], Path]) -> List[Dict[str, Any]]:
    path = general_anomalies_path(meta_dir_fn=meta_dir_fn)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        rows = data.get("anomalies") if isinstance(data, dict) else data
        if isinstance(rows, list):
            return [r for r in rows if isinstance(r, dict)]
    except Exception:
        pass
    return []


def record_general_expiry_anomalies(
    entries: List[Dict[str, Any]],
    *,
    meta_dir_fn: Callable[[], Path],
) -> int:
    if not entries:
        return 0
    existing = load_general_expiry_anomalies(meta_dir_fn=meta_dir_fn)
    seen_ids = {int(r.get("id") or 0) for r in existing if int(r.get("id") or 0) > 0}
    added = 0
    for item in entries:
        try:
            mid = int(item.get("id") or 0)
        except (TypeError, ValueError, AttributeError):
            continue
        if mid <= 0 or mid in seen_ids:
            continue
        seen_ids.add(mid)
        existing.append(dict(item))
        added += 1
    if len(existing) > _MAX_GENERAL_ANOMALIES:
        existing = existing[-_MAX_GENERAL_ANOMALIES:]
    try:
        path = general_anomalies_path(meta_dir_fn=meta_dir_fn)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"anomalies": existing}, indent=2) + "\n", encoding="utf-8"
        )
    except Exception:
        pass
    return added


def _partition_ids_by_age(
    ids: List[int],
    ts_by_id: Dict[int, float],
    *,
    now: Optional[float] = None,
) -> tuple[List[int], List[int]]:
    """Split message IDs into (deletable_recent_ids, expired_over_48h_ids)."""
    cur = time.time() if now is None else float(now)
    recent: List[int] = []
    expired: List[int] = []
    for mid in ids:
        ts = float(ts_by_id.get(mid, 0.0) or 0.0)
        if ts > 0.0 and (cur - ts) >= _TELEGRAM_MAX_DELETE_AGE_S:
            expired.append(mid)
        else:
            recent.append(mid)
    return recent, expired


def prune_topic_message_id(
    session_name: str,
    message_id: int,
    *,
    meta_dir_fn: Callable[[], Path],
) -> bool:
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        return False
    if not session_name or mid <= 0:
        return False
    rows = load_topic_message_records(session_name, meta_dir_fn=meta_dir_fn)
    kept = [r for r in rows if int(r.get("id") or 0) != mid]
    if len(kept) == len(rows):
        return False
    save_topic_message_records(session_name, kept, meta_dir_fn=meta_dir_fn)
    return True


def save_topic_message_records(
    session_name: str,
    rows: List[Dict[str, int]],
    *,
    meta_dir_fn: Callable[[], Path],
) -> None:
    if not session_name:
        return
    uniq: List[Dict[str, int]] = []
    seen: Set[int] = set()
    for item in rows or []:
        try:
            mid = int(item.get("id") or 0)
            thread = int(item.get("thread") or 0)
        except (TypeError, ValueError, AttributeError):
            continue
        if mid > 0 and mid not in seen:
            seen.add(mid)
            rec_save: Dict[str, Any] = {"id": mid, "thread": thread if thread > 0 else 0}
            if isinstance(item, dict):
                if item.get("ts") is not None:
                    try:
                        ts_val = float(item.get("ts") or 0.0)
                        if ts_val > 0.0:
                            rec_save["ts"] = ts_val
                    except (TypeError, ValueError):
                        pass
                if isinstance(item.get("group"), str) and item["group"].strip():
                    rec_save["group"] = item["group"].strip()
                if isinstance(item.get("summary"), str) and item["summary"].strip():
                    rec_save["summary"] = item["summary"].strip()
                if item.get("is_digest"):
                    rec_save["is_digest"] = True
                if item.get("archived"):
                    rec_save["archived"] = True
                if isinstance(item.get("items"), list):
                    rec_save["items"] = [str(x) for x in item["items"] if str(x).strip()]
            uniq.append(rec_save)
    if len(uniq) > _MAX_TOPIC_MSG_IDS:
        uniq = uniq[-_MAX_TOPIC_MSG_IDS:]
    try:
        path = topic_msgs_path(session_name, meta_dir_fn=meta_dir_fn)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"messages": uniq}) + "\n", encoding="utf-8")
    except Exception:
        pass


def save_topic_message_ids(
    session_name: str,
    ids: List[int],
    *,
    meta_dir_fn: Callable[[], Path],
) -> None:
    existing = {
        row["id"]: row.get("thread", 0)
        for row in load_topic_message_records(session_name, meta_dir_fn=meta_dir_fn)
    }
    rows = [{"id": int(mid), "thread": int(existing.get(int(mid), 0) or 0)} for mid in ids]
    save_topic_message_records(session_name, rows, meta_dir_fn=meta_dir_fn)


def remember_topic_message(
    session_name: str,
    message_id: int,
    thread_id: Optional[int] = None,
    *,
    meta_dir_fn: Callable[[], Path],
    meta: Optional[Dict[str, Any]] = None,
    now: Optional[float] = None,
) -> None:
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        return
    if not session_name or mid <= 0:
        return
    thread = 0
    if thread_id is not None:
        try:
            thread = int(thread_id)
        except (TypeError, ValueError):
            thread = 0
        if thread < 0:
            thread = 0
    ts_now = time.time() if now is None else float(now)
    rows = load_topic_message_records(session_name, meta_dir_fn=meta_dir_fn)
    for row in rows:
        if row["id"] == mid:
            changed = False
            if thread_id is not None and row.get("thread") != thread:
                row["thread"] = thread
                changed = True
            if isinstance(meta, dict):
                for k in ("group", "summary", "is_digest", "archived", "items"):
                    if k in meta and meta[k] is not None:
                        row[k] = meta[k]
                        changed = True
            if not row.get("ts"):
                row["ts"] = ts_now
                changed = True
            if changed:
                save_topic_message_records(session_name, rows, meta_dir_fn=meta_dir_fn)
            return
    entry: Dict[str, Any] = {"id": mid, "thread": thread, "ts": ts_now}
    if isinstance(meta, dict):
        for k in ("group", "summary", "is_digest", "archived", "items"):
            if k in meta and meta[k] is not None:
                entry[k] = meta[k]
    rows.append(entry)
    save_topic_message_records(session_name, rows, meta_dir_fn=meta_dir_fn)


def topic_owned_message_ids(
    *,
    meta_dir_fn: Callable[[], Path],
    dedicated_topic_id_fn: Callable[[str], Optional[int]],
) -> Set[int]:
    owned: Set[int] = set()
    meta = meta_dir_fn()
    names: Set[str] = set()
    if meta.is_dir():
        for path in meta.glob("*.tg_msgs"):
            name = path.name[: -len(".tg_msgs")]
            if name and name not in ("arouter-fleet", "notify-test", "fleet"):
                names.add(name)
    for name in names:
        try:
            skip = int(dedicated_topic_id_fn(name) or 0)
        except (TypeError, ValueError):
            skip = 0
        if skip > 0:
            owned.add(skip)
        for row in load_topic_message_records(name, meta_dir_fn=meta_dir_fn):
            if int(row.get("thread") or 0) > 1:
                owned.add(int(row["id"]))
    return owned


def clear_forum_topic_messages(
    session_name: str,
    extra_ids: Optional[List[int]] = None,
    cfg: Optional[Dict[str, Any]] = None,
    *,
    meta_dir_fn: Callable[[], Path],
    cfg_loader: Callable[[], Dict[str, Any]],
    dedicated_topic_id_fn: Callable[[str], Optional[int]],
    delete_messages_fn: Callable[..., Any],
    load_ephemeral_fn: Callable[[], List[Dict[str, Any]]],
    save_ephemeral_fn: Callable[[List[Dict[str, Any]]], None],
) -> int:
    """Delete tracked messages in a Forum Topic tab; keep the topic itself."""
    if not session_name:
        return 0
    if cfg is None:
        cfg = cfg_loader()
    extras: List[int] = []
    for extra in extra_ids or []:
        try:
            mid = int(extra)
        except (TypeError, ValueError):
            continue
        if mid > 0:
            extras.append(mid)
    general = session_name in ("arouter-fleet", "notify-test", "fleet")
    if general:
        skip_owned = topic_owned_message_ids(
            meta_dir_fn=meta_dir_fn,
            dedicated_topic_id_fn=dedicated_topic_id_fn,
        )
        wipe: List[int] = []
        seen: Set[int] = set()
        other_general_files: List[str] = []
        for row in load_topic_message_records(session_name, meta_dir_fn=meta_dir_fn):
            mid = int(row["id"])
            thread = int(row.get("thread") or 0)
            if mid in skip_owned or thread > 1:
                continue
            if mid not in seen:
                seen.add(mid)
                wipe.append(mid)
        try:
            meta_d = meta_dir_fn()
            if meta_d.is_dir():
                for mf in meta_d.glob("*.tg_msgs"):
                    sname = mf.name[: -len(".tg_msgs")]
                    if sname == session_name:
                        continue
                    has_gen = False
                    for row in load_topic_message_records(sname, meta_dir_fn=meta_dir_fn):
                        mid = int(row["id"])
                        thread = int(row.get("thread") or 0)
                        if mid in skip_owned or thread > 1:
                            continue
                        has_gen = True
                        if mid not in seen:
                            seen.add(mid)
                            wipe.append(mid)
                    if has_gen:
                        other_general_files.append(sname)
        except Exception:
            pass
        for row in load_ephemeral_fn():
            try:
                mid = int(row.get("id") or 0)
            except (TypeError, ValueError):
                continue
            if mid > 0 and mid not in skip_owned and mid not in seen:
                seen.add(mid)
                wipe.append(mid)
        for mid in extras:
            if mid not in skip_owned and mid not in seen:
                seen.add(mid)
                wipe.append(mid)
        ts_map: Dict[int, float] = {}
        row_meta_map: Dict[int, Tuple[str, Dict[str, Any]]] = {}
        for _sname in ([session_name] + other_general_files):
            for _row in load_topic_message_records(_sname, meta_dir_fn=meta_dir_fn):
                _mid = int(_row.get("id") or 0)
                _ts = float(_row.get("ts") or 0.0)
                if _mid > 0 and _ts > 0.0:
                    ts_map.setdefault(_mid, _ts)
                    row_meta_map.setdefault(_mid, (_sname, _row))
        now_ts = time.time()
        wipe_recent, wipe_expired = _partition_ids_by_age(wipe, ts_map, now=now_ts)
        if wipe_expired:
            anom_rows = []
            for _emid in wipe_expired:
                _esname, _erow = row_meta_map.get(_emid, (session_name, {}))
                _egroup = str(_erow.get("group") or "unknown")
                if bool(_erow.get("archived")) or _egroup == "archived_digest":
                    # Archived overflow cards stay fixed past 48h by design; prune locally without anomaly
                    continue
                _ets = float(ts_map.get(_emid, 0.0) or 0.0)
                anom_rows.append(
                    {
                        "id": _emid,
                        "session": _esname,
                        "group": _egroup,
                        "age_h": round((now_ts - _ets) / 3600.0, 2) if _ets > 0 else 48.0,
                        "summary": str(_erow.get("summary") or ""),
                        "detected_at": now_ts,
                        "source": "clear",
                    }
                )
            if anom_rows:
                record_general_expiry_anomalies(anom_rows, meta_dir_fn=meta_dir_fn)
                try:
                    from fleet.supervisor import _fleet_log
                    _fleet_log(
                        f"BUG: /clear encountered {len(anom_rows)} #General message(s) aged >=48h "
                        f"(mids={[a['id'] for a in anom_rows[:10]]}; skipped deleteMessage and logged anomaly)"
                    )
                except Exception:
                    pass
        res = delete_messages_fn(wipe_recent, cfg=cfg) if wipe_recent else []
        if isinstance(res, (list, set, tuple)):
            confirmed_wiped = {int(x) for x in res if int(x) in set(wipe_recent)}
            deleted = len(confirmed_wiped)
        else:
            deleted = int(res or 0)
            confirmed_wiped = set(wipe_recent) if (wipe_recent and deleted >= len(wipe_recent)) else set()
        prune_set = set(confirmed_wiped) | set(wipe_expired)
        if prune_set:
            remaining = [
                row
                for row in load_topic_message_records(session_name, meta_dir_fn=meta_dir_fn)
                if row["id"] not in prune_set
            ]
            save_topic_message_records(session_name, remaining, meta_dir_fn=meta_dir_fn)
            for sname in other_general_files:
                rem_other = [
                    row
                    for row in load_topic_message_records(sname, meta_dir_fn=meta_dir_fn)
                    if row["id"] not in prune_set
                ]
                save_topic_message_records(sname, rem_other, meta_dir_fn=meta_dir_fn)
            keep_eph = []
            for row in load_ephemeral_fn():
                if int(row.get("id") or 0) not in prune_set:
                    keep_eph.append(row)
            save_ephemeral_fn(keep_eph)
        return deleted
    skip = 0
    try:
        skip = int(dedicated_topic_id_fn(session_name) or 0)
    except (TypeError, ValueError):
        skip = 0
    recs = load_topic_message_records(session_name, meta_dir_fn=meta_dir_fn)
    have = {row["id"] for row in recs}
    for mid in extras:
        if mid not in have:
            recs.append({"id": mid, "thread": skip})
            have.add(mid)
    wipe = [row["id"] for row in recs if row["id"] != skip]
    res = delete_messages_fn(wipe, cfg=cfg)
    wipe_set = set(wipe)
    if isinstance(res, (list, set, tuple)):
        wiped = {int(x) for x in res if int(x) in wipe_set}
        deleted = len(wiped)
    else:
        deleted = int(res or 0)
        wiped = wipe_set if (wipe and deleted >= len(wipe)) else set()
    remaining = [row for row in recs if row["id"] not in wiped]
    save_topic_message_records(session_name, remaining, meta_dir_fn=meta_dir_fn)
    return deleted
