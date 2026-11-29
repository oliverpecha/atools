"""Fleet operational control-plane state: outbox dedup, user-prompt claims, and session flags."""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Set

_OUTBOX_CACHE: Dict[str, Set[str]] = {}


def session_meta_dir() -> Path:
    env_dir = os.environ.get("ATOOLS_SESSION_DIR")
    if env_dir:
        return Path(env_dir)
    from sessions.storage import get_sessions_root
    return get_sessions_root()


def stamp_path(session_name: str, *, meta_dir_fn: Callable[[], Path] = session_meta_dir) -> Path:
    from router.process import get_exit_path

    p = get_exit_path(session_name).with_suffix(".notified")
    if p.parent.is_dir():
        return p
    return meta_dir_fn() / f"{session_name}.notified"


def turn_stamp_path(session_name: str, *, meta_dir_fn: Callable[[], Path] = session_meta_dir) -> Path:
    return meta_dir_fn() / f"{session_name}.turn_stamp"


def origin_path(session_name: str, *, meta_dir_fn: Callable[[], Path] = session_meta_dir) -> Path:
    return meta_dir_fn() / f"{session_name}.origin"


def killed_path(session_name: str, *, meta_dir_fn: Callable[[], Path] = session_meta_dir) -> Path:
    return meta_dir_fn() / f"{session_name}.killed"


def user_stamp_path(session_name: str, *, meta_dir_fn: Callable[[], Path] = session_meta_dir) -> Path:
    return meta_dir_fn() / f"{session_name}.user_stamp"


def set_session_origin(
    session_name: str,
    origin: str,
    *,
    meta_dir_fn: Callable[[], Path] = session_meta_dir,
) -> None:
    raw = str(origin or "").strip().lower()
    if not session_name or not raw:
        return
    path = origin_path(session_name, meta_dir_fn=meta_dir_fn)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(raw + "\n", encoding="utf-8")
    except Exception:
        pass


def get_session_origin(
    session_name: str,
    *,
    meta_dir_fn: Callable[[], Path] = session_meta_dir,
) -> str:
    if session_name:
        try:
            path = origin_path(session_name, meta_dir_fn=meta_dir_fn)
            if path.is_file():
                return path.read_text(encoding="utf-8").strip().lower()
        except Exception:
            pass
    return str(os.environ.get("ATOOLS_SESSION_ORIGIN") or "").strip().lower()


def is_session_killed(
    session_name: str,
    *,
    meta_dir_fn: Callable[[], Path] = session_meta_dir,
    get_topic_record_fn: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
) -> bool:
    if not session_name:
        return False
    if get_topic_record_fn is not None:
        rec = get_topic_record_fn(session_name) or {}
        if str(rec.get("state") or "") == "killed":
            return True
    try:
        return killed_path(session_name, meta_dir_fn=meta_dir_fn).is_file()
    except Exception:
        return False


def mark_session_killed(
    session_name: str,
    *,
    meta_dir_fn: Callable[[], Path] = session_meta_dir,
) -> None:
    if not session_name:
        return
    path = killed_path(session_name, meta_dir_fn=meta_dir_fn)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("1\n", encoding="utf-8")
    except Exception:
        pass


def clear_session_killed(
    session_name: str,
    *,
    meta_dir_fn: Callable[[], Path] = session_meta_dir,
) -> None:
    if not session_name:
        return
    try:
        killed_path(session_name, meta_dir_fn=meta_dir_fn).unlink()
    except Exception:
        pass


def user_prompt_hash(text: str) -> str:
    norm = re.sub(r"\s+", " ", (text or "").strip())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def outbox_path(session_name: str, *, meta_dir_fn: Callable[[], Path] = session_meta_dir) -> Path:
    return meta_dir_fn() / f"{session_name}.outbox"


def bubble_fingerprint(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


def outbox_has(
    session: str,
    event_id: str,
    *,
    meta_dir_fn: Callable[[], Path] = session_meta_dir,
) -> bool:
    """True when this (session, event_id) was already delivered."""
    if not session or not event_id:
        return False
    path = outbox_path(session, meta_dir_fn=meta_dir_fn)
    key = str(path)
    ids = _OUTBOX_CACHE.get(key)
    if ids is None:
        ids = set()
        try:
            if path.is_file():
                for line in path.read_text(encoding="utf-8").splitlines():
                    item = line.strip()
                    if item:
                        ids.add(item)
        except Exception:
            pass
        _OUTBOX_CACHE[key] = ids
    if event_id in ids:
        return True
    parts = event_id.split(":")
    if len(parts) >= 4 and parts[0] in ("ready", "pretool", "draft", "milestone"):
        ev_sha = parts[1]
        suffix = ":" + ":".join(parts[2:])
        prefix = parts[0] + ":"
        for existing in ids:
            if existing.startswith(prefix) and existing.endswith(suffix):
                ex_parts = existing.split(":")
                ex_sha = ex_parts[1] if len(ex_parts) >= 4 else ""
                if ev_sha in ("", "-", "None") or ex_sha in ("", "-", "None"):
                    return True
    return False


def outbox_record(
    session: str,
    event_id: str,
    *,
    meta_dir_fn: Callable[[], Path] = session_meta_dir,
) -> None:
    """Append event_id after a successful send. No-op if already recorded."""
    if not session or not event_id:
        return
    if outbox_has(session, event_id, meta_dir_fn=meta_dir_fn):
        return
    path = outbox_path(session, meta_dir_fn=meta_dir_fn)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fp:
            fp.write(event_id + "\n")
        _OUTBOX_CACHE.setdefault(str(path), set()).add(event_id)
    except Exception:
        pass


def ready_outbox_id(telemetry: Dict[str, Any]) -> str:
    tel = telemetry or {}
    sha = str(tel.get("sha") or "")
    user_turns = tel.get("user_turns") or 0
    bubbles = tel.get("turn_bubbles")
    if isinstance(bubbles, list) and bubbles:
        final = str(bubbles[-1] or "")
    else:
        final = str(tel.get("last_msg") or "")
    return f"ready:{sha}:{user_turns}:{bubble_fingerprint(final.strip())}"


def prompts_match(a: str, b: str) -> bool:
    na = re.sub(r"\s+", " ", (a or "").strip())
    nb = re.sub(r"\s+", " ", (b or "").strip())
    if not na or not nb:
        return False
    if na == nb:
        return True
    return len(na) > 40 and len(nb) > 40 and (na in nb or nb in na)


def remember_user_prompt(
    session_name: str,
    user_text: str,
    *,
    meta_dir_fn: Callable[[], Path] = session_meta_dir,
) -> bool:
    """Record that this prompt is already in Telegram (sent by us, or typed there)."""
    clean_u = (user_text or "").strip()
    if not session_name or not clean_u:
        return False
    ustamp = user_stamp_path(session_name, meta_dir_fn=meta_dir_fn)
    try:
        ustamp.parent.mkdir(parents=True, exist_ok=True)
        ustamp.write_text(user_prompt_hash(clean_u) + "\n", encoding="utf-8")
        return True
    except Exception:
        return False


def launch_prompt_already_mirrored(
    session_name: str,
    *,
    meta_dir_fn: Callable[[], Path] = session_meta_dir,
) -> bool:
    """True when this session already posted its VPS launch prompt."""
    if not session_name:
        return False
    try:
        return user_stamp_path(session_name, meta_dir_fn=meta_dir_fn).is_file()
    except Exception:
        return False


def user_turn_claim_path(
    session_name: str,
    user_text: str,
    *,
    meta_dir_fn: Callable[[], Path] = session_meta_dir,
) -> Path:
    return meta_dir_fn() / f"{session_name}.user_turn.{user_prompt_hash(user_text)}"


def user_prompt_recorded(
    session_name: str,
    user_text: str,
    *,
    meta_dir_fn: Callable[[], Path] = session_meta_dir,
) -> bool:
    clean_u = (user_text or "").strip()
    if not clean_u:
        return True
    if launch_prompt_already_mirrored(session_name, meta_dir_fn=meta_dir_fn):
        ustamp = user_stamp_path(session_name, meta_dir_fn=meta_dir_fn)
        try:
            stored = ustamp.read_text(encoding="utf-8").strip()
        except Exception:
            stored = ""
        if stored == user_prompt_hash(clean_u):
            return True
    try:
        return user_turn_claim_path(session_name, clean_u, meta_dir_fn=meta_dir_fn).is_file()
    except Exception:
        return False


def claim_user_prompt(
    session_name: str,
    user_text: str,
    *,
    meta_dir_fn: Callable[[], Path] = session_meta_dir,
) -> bool:
    """Atomically claim a VPS prompt so spawn and fleet cannot both post it."""
    clean_u = (user_text or "").strip()
    if not session_name or not clean_u:
        return False
    if user_prompt_recorded(session_name, clean_u, meta_dir_fn=meta_dir_fn):
        return False
    marker = user_turn_claim_path(session_name, clean_u, meta_dir_fn=meta_dir_fn)
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(marker), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        os.write(fd, b"1\n")
        os.close(fd)
    except FileExistsError:
        return False
    except Exception:
        return False
    remember_user_prompt(session_name, clean_u, meta_dir_fn=meta_dir_fn)
    return True


def release_user_prompt(
    session_name: str,
    user_text: str,
    *,
    meta_dir_fn: Callable[[], Path] = session_meta_dir,
) -> None:
    """Drop a failed claim so a later tick can post the same VPS prompt."""
    clean_u = (user_text or "").strip()
    if not session_name or not clean_u:
        return
    try:
        user_turn_claim_path(session_name, clean_u, meta_dir_fn=meta_dir_fn).unlink()
    except Exception:
        pass
    ustamp = user_stamp_path(session_name, meta_dir_fn=meta_dir_fn)
    try:
        if ustamp.is_file() and ustamp.read_text(encoding="utf-8").strip() == user_prompt_hash(clean_u):
            ustamp.unlink()
    except Exception:
        pass


def turn_fingerprint(telemetry: Dict[str, Any]) -> str:
    sha = str(telemetry.get("sha") or "")
    last_msg = str(telemetry.get("last_msg") or "")
    if last_msg:
        msg_part = hashlib.sha256(last_msg.encode("utf-8")).hexdigest()[:16]
    else:
        msg_part = ""
    try:
        user_turns = int(telemetry.get("user_turns") or 0)
    except (TypeError, ValueError):
        user_turns = 0
    if user_turns > 0:
        blob = f"{sha}|u{user_turns}|{msg_part}"
    else:
        blob = f"{sha}|{msg_part}"
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def turn_already_notified(
    session_name: str,
    telemetry: Dict[str, Any],
    *,
    meta_dir_fn: Callable[[], Path] = session_meta_dir,
) -> bool:
    """True when this answer was already sent as Ready (survives fleet restart)."""
    try:
        stamp = turn_stamp_path(session_name, meta_dir_fn=meta_dir_fn)
        if not stamp.is_file():
            return False
        return stamp.read_text(encoding="utf-8").strip() == turn_fingerprint(telemetry or {})
    except Exception:
        return False
def file_mtime(path: Path) -> float:
    try:
        if path.is_file():
            return float(path.stat().st_mtime)
    except Exception:
        pass
    return 0.0


def session_last_activity_ts(
    session_name: str,
    *,
    meta_dir_fn: Callable[[], Path] = session_meta_dir,
    topic_path_fn: Optional[Callable[[str], Path]] = None,
    include_transcript: bool = True,
) -> float:
    """Last conversational activity, not adoption/.tg_topic/log-pipe stamps."""
    import json
    from typing import List

    if not session_name:
        return 0.0
    conv: List[float] = []
    transcript_mtime = 0.0
    if include_transcript:
        try:
            from sessions.reader import get_session_turn_telemetry

            tel = get_session_turn_telemetry(session_name) or {}
            sha = str(tel.get("sha") or "")
            full_id = str(tel.get("full_id") or "")
            chat_id = ""
            meta_path = meta_dir_fn() / f"{session_name}.json"
            if meta_path.is_file():
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    if isinstance(meta, dict):
                        chat_id = str(meta.get("chat_id") or meta.get("resumed_from") or "")
                except Exception:
                    chat_id = ""
            matched = bool(
                (sha and (session_name == sha or session_name.startswith(sha) or sha.startswith(session_name)))
                or (
                    full_id
                    and (
                        session_name == full_id
                        or session_name.startswith(full_id[:8])
                        or full_id.startswith(session_name)
                    )
                )
                or (chat_id and sha and (chat_id.startswith(sha) or sha.startswith(chat_id[:8])))
                or (chat_id and full_id and (full_id.startswith(chat_id) or chat_id.startswith(full_id[:8])))
            )
            transcript_mtime = float(tel.get("mtime") or 0.0) if matched else 0.0
            if transcript_mtime > 0:
                conv.append(transcript_mtime)
        except Exception:
            transcript_mtime = 0.0

    mt = file_mtime(meta_dir_fn() / f"{session_name}.turn_stamp")
    if mt > 0:
        conv.append(mt)
    meta_path = meta_dir_fn() / f"{session_name}.json"
    if meta_path.is_file():
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                start = float(data.get("start_time") or 0.0)
                if start > 0:
                    conv.append(start)
        except Exception:
            pass
    if include_transcript:
        try:
            from router.process import load_session_metadata
            cmeta = load_session_metadata(session_name) or {}
            cstart = float(cmeta.get("start_time") or 0.0)
            if cstart > 0:
                conv.append(cstart)
        except Exception:
            pass
    if conv:
        return max(conv)

    fallback: List[float] = []
    exit_mtime = file_mtime(meta_dir_fn() / f"{session_name}.exit")
    if exit_mtime <= 0 and include_transcript:
        try:
            from router.process import get_exit_path
            exit_mtime = file_mtime(get_exit_path(session_name))
        except Exception:
            exit_mtime = 0.0
    if exit_mtime > 0:
        fallback.append(exit_mtime)
    json_mtime = file_mtime(meta_path)
    if json_mtime <= 0 and include_transcript:
        try:
            from router.process import get_metadata_path
            json_mtime = file_mtime(get_metadata_path(session_name))
        except Exception:
            json_mtime = 0.0
    if json_mtime > 0:
        fallback.append(json_mtime)
    if include_transcript:
        try:
            from router.process import get_log_path

            log_mtime = file_mtime(get_log_path(session_name))
            if log_mtime > 0:
                fallback.append(log_mtime)
        except Exception:
            pass
    if fallback:
        return max(fallback)
    tpath = topic_path_fn(session_name) if topic_path_fn is not None else (meta_dir_fn() / f"{session_name}.tg_topic")
    topic_mtime = file_mtime(tpath)
    if exit_mtime > 0 and topic_mtime > 0:
        return min(topic_mtime, exit_mtime)
    return topic_mtime
