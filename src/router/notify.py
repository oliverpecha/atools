"""Push a finished or turn-ready arouter session to phones/desktops (Bark, Telegram, ntfy/webhook).

WI-TOOLS-18 UX Features:
- Message-First Layout: puts the assistant's actual response first and a compact status bar at the bottom.
- No [session | sha] chrome: identity lives in the compact footer (and the Forum Topic tab).
- Markdown → Telegram HTML so bold/code/links render on the phone.
- Full User + Assistant Turn Mirroring: mirrors CLI/SSH user prompts ('👤 ...') into the session's topic thread.
- Auto-Chunking: splits long responses (>3600 chars) into sequential messages instead of truncating the middle.
- Dynamic Forum Topic Status Icons: updates topic name between ⏳ (working), 🟢 (ready), and 🏁/🚨 (finished).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.config import ROUTER_CONFIG_PATH

# Depth is encoded only in the arouter label (session id / -l). Telegram has no
# separate label field. -L{n} with n > 1 stays off Telegram; -L1 and labels
# without the suffix (including default sha / arun-*) still transmit.
_LABEL_DEPTH_RE = re.compile(r"-L(\d+)$")


def label_depth_level(session_name: str) -> Optional[int]:
    """Return n when the arouter label ends with -Ln; otherwise None."""
    m = _LABEL_DEPTH_RE.search(str(session_name or "").strip())
    if not m:
        return None
    return int(m.group(1))


def telegram_transmit_allowed(session_name: str) -> bool:
    """Gate Forum Topics / TG posts by arouter label. -L{n} with n > 1 → False."""
    level = label_depth_level(session_name)
    return level is None or level <= 1


def _load_notify_cfg() -> Dict[str, Any]:
    cfg: Dict[str, Any] = {}
    try:
        if ROUTER_CONFIG_PATH.exists():
            data = json.loads(ROUTER_CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                nested = data.get("notify")
                if isinstance(nested, dict):
                    cfg.update(nested)
                if data.get("notify_url") and not (cfg.get("url") or "").strip():
                    cfg["url"] = data.get("notify_url")
    except Exception:
        pass

    env_url = (os.environ.get("ATOOLS_NOTIFY_URL") or "").strip()
    if env_url:
        cfg["url"] = env_url
    env_token = (os.environ.get("ATOOLS_NOTIFY_TOKEN") or "").strip()
    if env_token:
        cfg["token"] = env_token

    env_bark = (os.environ.get("ATOOLS_BARK_URL") or "").strip()
    if env_bark:
        bark = cfg.get("bark")
        if isinstance(bark, dict):
            bark = dict(bark)
            bark["url"] = env_bark
            cfg["bark"] = bark
        else:
            cfg["bark"] = env_bark

    env_tg_token = (os.environ.get("ATOOLS_TG_BOT_TOKEN") or "").strip()
    env_tg_chat = (os.environ.get("ATOOLS_TG_CHAT_ID") or "").strip()
    if env_tg_token or env_tg_chat:
        tg = cfg.get("telegram")
        tg = dict(tg) if isinstance(tg, dict) else {}
        if env_tg_token:
            tg["bot_token"] = env_tg_token
        if env_tg_chat:
            tg["chat_id"] = env_tg_chat
        cfg["telegram"] = tg

    return cfg


def _bark_url(bark: Any) -> str:
    if isinstance(bark, str):
        return bark.strip()
    if not isinstance(bark, dict):
        return ""
    url = (bark.get("url") or "").strip()
    if not url:
        return ""
    device_key = (bark.get("device_key") or bark.get("key") or "").strip()
    if device_key:
        tail = url.rstrip("/").rsplit("/", 1)[-1]
        if tail != device_key:
            url = url.rstrip("/") + "/" + device_key
    return url


def _telegram_creds(cfg: Dict[str, Any]) -> tuple[str, str]:
    tg = cfg.get("telegram")
    if not isinstance(tg, dict):
        return "", ""
    token = (tg.get("bot_token") or tg.get("token") or "").strip()
    chat_id = tg.get("chat_id")
    chat = str(chat_id).strip() if chat_id is not None else ""
    return token, chat


def _configured(cfg: Optional[Dict[str, Any]] = None) -> bool:
    if cfg is None:
        cfg = _load_notify_cfg()
    if (cfg.get("url") or "").strip():
        return True
    if _bark_url(cfg.get("bark")):
        return True
    token, chat = _telegram_creds(cfg)
    return bool(token and chat)


def _stamp_path(session_name: str) -> Path:
    from router.process import get_exit_path

    return get_exit_path(session_name).with_suffix(".notified")


def _session_meta_dir() -> Path:
    env_dir = os.environ.get("ATOOLS_SESSION_DIR")
    return Path(env_dir) if env_dir else (Path.home() / ".cursor" / "sessions")


def _turn_stamp_path(session_name: str) -> Path:
    return _session_meta_dir() / f"{session_name}.turn_stamp"


def _user_stamp_path(session_name: str) -> Path:
    return _session_meta_dir() / f"{session_name}.user_stamp"


def _topic_path(session_name: str) -> Path:
    return _session_meta_dir() / f"{session_name}.tg_topic"


def _topics_registry_path() -> Path:
    return _session_meta_dir() / "arouter-fleet.topics.json"


def _topic_ttl_seconds(cfg: Optional[Dict[str, Any]] = None) -> float:
    """Hours → seconds. Env ATOOLS_TOPIC_TTL_HOURS wins; <= 0 disables auto-purge."""
    hours: Optional[float] = None
    env_raw = os.environ.get("ATOOLS_TOPIC_TTL_HOURS")
    if env_raw is not None and str(env_raw).strip() != "":
        try:
            hours = float(env_raw)
        except (TypeError, ValueError):
            hours = None
    if hours is None:
        if cfg is None:
            cfg = _load_notify_cfg()
        tg = cfg.get("telegram") if isinstance(cfg, dict) else None
        raw = tg.get("topic_ttl_hours") if isinstance(tg, dict) else None
        try:
            hours = float(raw) if raw is not None else 3.0
        except (TypeError, ValueError):
            hours = 3.0
    if hours <= 0:
        return 0.0
    return float(hours) * 3600.0


def _file_mtime(path: Path) -> float:
    try:
        if path.is_file():
            return float(path.stat().st_mtime)
    except Exception:
        pass
    return 0.0


def session_last_activity_ts(session_name: str) -> float:
    """Last conversational activity, not adoption/.tg_topic/log-pipe stamps."""
    if not session_name:
        return 0.0
    conv: List[float] = []
    transcript_mtime = 0.0
    try:
        from sessions.reader import get_session_turn_telemetry

        tel = get_session_turn_telemetry(session_name) or {}
        sha = str(tel.get("sha") or "")
        full_id = str(tel.get("full_id") or "")
        chat_id = ""
        meta_path = _session_meta_dir() / f"{session_name}.json"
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

    mt = _file_mtime(_session_meta_dir() / f"{session_name}.turn_stamp")
    if mt > 0:
        conv.append(mt)
    meta_path = _session_meta_dir() / f"{session_name}.json"
    if meta_path.is_file():
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                start = float(data.get("start_time") or 0.0)
                if start > 0:
                    conv.append(start)
        except Exception:
            pass
    if conv:
        return max(conv)

    fallback: List[float] = []
    exit_mtime = _file_mtime(_session_meta_dir() / f"{session_name}.exit")
    if exit_mtime > 0:
        fallback.append(exit_mtime)
    json_mtime = _file_mtime(meta_path)
    if json_mtime > 0:
        fallback.append(json_mtime)
    try:
        from router.process import get_log_path

        log_mtime = _file_mtime(get_log_path(session_name))
        if log_mtime > 0:
            fallback.append(log_mtime)
    except Exception:
        pass
    if fallback:
        return max(fallback)
    topic_mtime = _file_mtime(_topic_path(session_name))
    if exit_mtime > 0 and topic_mtime > 0:
        return min(topic_mtime, exit_mtime)
    return topic_mtime


def clamp_stale_topic_timestamps(session_name: str, rec: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """If registry stamps are newer than filesystem activity, pull them back to real mtime."""
    if rec is None:
        rec = get_topic_record(session_name)
    if not isinstance(rec, dict) or not session_name:
        return dict(rec) if isinstance(rec, dict) else {}
    rec = dict(rec)
    activity = session_last_activity_ts(session_name)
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
        upsert_topic_record(session_name, **fields)
    return rec


def load_topics_registry() -> Dict[str, Any]:
    path = _topics_registry_path()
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


def save_topics_registry(data: Dict[str, Any]) -> None:
    path = _topics_registry_path()
    payload = data if isinstance(data, dict) else {"topics": {}}
    if not isinstance(payload.get("topics"), dict):
        payload["topics"] = {}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def get_topic_record(session_name: str) -> Optional[Dict[str, Any]]:
    if not session_name:
        return None
    rec = (load_topics_registry().get("topics") or {}).get(session_name)
    return dict(rec) if isinstance(rec, dict) else None


def upsert_topic_record(session_name: str, **fields: Any) -> Dict[str, Any]:
    if not session_name:
        return {}
    data = load_topics_registry()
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
    save_topics_registry(data)
    return dict(rec)


def _sync_tg_topic_file(session_name: str, thread_id: int) -> None:
    if not session_name or not thread_id:
        return
    tpath = _topic_path(session_name)
    try:
        tpath.parent.mkdir(parents=True, exist_ok=True)
        tpath.write_text(f"{int(thread_id)}\n", encoding="utf-8")
    except Exception:
        pass


def _ensure_topic_registry(session_name: str, thread_id: int, **extra: Any) -> None:
    if not session_name or not thread_id:
        return
    rec = get_topic_record(session_name)
    fields: Dict[str, Any] = {"thread_id": int(thread_id)}
    if rec is None:
        fields["state"] = extra.get("state") or "working"
        fields["created_at"] = time.time()
        fields["last_active_at"] = time.time()
    elif int(rec.get("thread_id") or 0) != int(thread_id):
        fields["thread_id"] = int(thread_id)
    fields.update(extra)
    upsert_topic_record(session_name, **fields)


def _aliases_for_thread(thread_id: int) -> List[str]:
    names: List[str] = []
    try:
        tid = int(thread_id)
    except (TypeError, ValueError):
        return names
    if tid <= 0:
        return names
    meta = _session_meta_dir()
    if meta.is_dir():
        for p in meta.glob("*.tg_topic"):
            try:
                if int(p.read_text(encoding="utf-8").strip()) == tid:
                    names.append(p.name[: -len(".tg_topic")])
            except Exception:
                continue
    for name, rec in (load_topics_registry().get("topics") or {}).items():
        if not isinstance(rec, dict):
            continue
        try:
            if int(rec.get("thread_id") or 0) == tid:
                names.append(str(rec.get("session") or name))
        except (TypeError, ValueError):
            continue
    seen: set[str] = set()
    out: List[str] = []
    for n in names:
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return out


def _user_prompt_hash(text: str) -> str:
    return hashlib.sha256((text or "").strip().encode("utf-8")).hexdigest()[:16]


def _outbox_path(session_name: str) -> Path:
    return _session_meta_dir() / f"{session_name}.outbox"


_OUTBOX_CACHE: Dict[str, set] = {}


def bubble_fingerprint(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


def outbox_has(session: str, event_id: str) -> bool:
    """True when this (session, event_id) was already delivered."""
    if not session or not event_id:
        return False
    path = _outbox_path(session)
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
    return event_id in ids


def outbox_record(session: str, event_id: str) -> None:
    """Append event_id after a successful send. No-op if already recorded."""
    if not session or not event_id:
        return
    if outbox_has(session, event_id):
        return
    path = _outbox_path(session)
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


def dedicated_topic_id(session_name: str) -> Optional[int]:
    """Return the per-session Forum Topic id written to *.tg_topic, if any."""
    if not session_name:
        return None
    tpath = _topic_path(session_name)
    if tpath.is_file():
        try:
            val = int(tpath.read_text(encoding="utf-8").strip())
        except Exception:
            val = 0
        if val > 0:
            _ensure_topic_registry(session_name, val)
            return val
    rec = get_topic_record(session_name)
    if rec and rec.get("state") != "purged":
        try:
            val = int(rec.get("thread_id") or 0)
        except (TypeError, ValueError):
            val = 0
        if val > 0:
            _sync_tg_topic_file(session_name, val)
            return val
    return None


def _is_dedicated_topic(session_name: str, thread_id: Any) -> bool:
    if thread_id is None or thread_id == "":
        return False
    stored = dedicated_topic_id(session_name)
    if stored is None:
        return False
    try:
        return int(thread_id) == stored
    except (TypeError, ValueError):
        return False


def _prompts_match(a: str, b: str) -> bool:
    na = re.sub(r"\s+", " ", (a or "").strip())
    nb = re.sub(r"\s+", " ", (b or "").strip())
    if not na or not nb:
        return False
    if na == nb:
        return True
    return len(na) > 40 and len(nb) > 40 and (na in nb or nb in na)


def remember_user_prompt(session_name: str, user_text: str) -> bool:
    """Record that this prompt is already in Telegram (sent by us, or typed there)."""
    clean_u = (user_text or "").strip()
    if not session_name or not clean_u:
        return False
    ustamp = _user_stamp_path(session_name)
    try:
        ustamp.parent.mkdir(parents=True, exist_ok=True)
        ustamp.write_text(_user_prompt_hash(clean_u) + "\n", encoding="utf-8")
        return True
    except Exception:
        return False


def _user_prompt_recorded(session_name: str, user_text: str) -> bool:
    clean_u = (user_text or "").strip()
    if not clean_u:
        return True
    ustamp = _user_stamp_path(session_name)
    try:
        return ustamp.is_file() and ustamp.read_text(encoding="utf-8").strip() == _user_prompt_hash(clean_u)
    except Exception:
        return False


def _turn_fingerprint(telemetry: Dict[str, Any]) -> str:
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


def turn_already_notified(session_name: str, telemetry: Dict[str, Any]) -> bool:
    """True when this answer was already sent as Ready (survives fleet restart)."""
    try:
        stamp = _turn_stamp_path(session_name)
        if not stamp.is_file():
            return False
        return stamp.read_text(encoding="utf-8").strip() == _turn_fingerprint(telemetry or {})
    except Exception:
        return False


def _excerpt(text: str, limit: int = 3400) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    if len(raw) <= limit:
        return raw
    if limit >= 1000:
        head_len = 450
        tail_len = limit - head_len - 40
        head = raw[:head_len].rstrip()
        tail = raw[-tail_len:].lstrip()
        return f"{head}\n\n… [middle truncated] …\n\n{tail}"
    return "…" + raw[-(limit - 1) :].lstrip()


def _utf16_len(text: str) -> int:
    """Telegram message limits are counted in UTF-16 code units, not Python chars."""
    return len((text or "").encode("utf-16-le")) // 2


def _split_utf16(text: str, max_chars: int) -> List[str]:
    parts: List[str] = []
    buf: List[str] = []
    n = 0
    for ch in text:
        cl = 1 if ord(ch) <= 0xFFFF else 2
        if n + cl > max_chars and buf:
            parts.append("".join(buf))
            buf = [ch]
            n = cl
        else:
            buf.append(ch)
            n += cl
    if buf:
        parts.append("".join(buf))
    return parts or [""]


def _chunk_text(text: str, max_chars: int = 3600) -> List[str]:
    """Split long text on line boundaries so full tables/logs arrive intact across 1-3 messages."""
    raw = (text or "").strip()
    if not raw:
        return [""]
    if _utf16_len(raw) <= max_chars:
        return [raw]
    chunks: List[str] = []
    current: List[str] = []
    cur_len = 0
    for line in raw.splitlines():
        line_len = _utf16_len(line)
        if line_len > max_chars:
            if current:
                chunks.append("\n".join(current))
                current = []
                cur_len = 0
            chunks.extend(_split_utf16(line, max_chars))
            continue
        # +1 for the newline that join() will reinsert
        if current and cur_len + 1 + line_len > max_chars:
            chunks.append("\n".join(current))
            current = [line]
            cur_len = line_len
        else:
            if current:
                cur_len += 1 + line_len
            else:
                cur_len = line_len
            current.append(line)
    if current:
        chunks.append("\n".join(current))
    # Cap at 4 chunks max so runaway logs don't flood Telegram
    if len(chunks) > 4:
        return chunks[:1] + ["… [middle chunks omitted] …"] + chunks[-2:]
    return chunks


def _post(url: str, body: bytes, headers: Dict[str, str], timeout: float = 8.0) -> bytes:
    req = urllib.request.Request(url, data=body, method="POST")
    for k, v in headers.items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _git_dirty_count(cwd: Optional[str] = None) -> int:
    work_dir = cwd if (cwd and os.path.isdir(cwd)) else "/root/atools"
    if not os.path.isdir(work_dir):
        return 0
    try:
        res = subprocess.run(
            ["git", "-C", work_dir, "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=False,
            timeout=3,
        )
        if res.returncode != 0:
            return 0
        lines = [ln for ln in (res.stdout or "").splitlines() if ln.strip()]
        return len(lines)
    except Exception:
        return 0


def get_or_create_forum_topic(session_name: str, cfg: Optional[Dict[str, Any]] = None) -> Optional[int]:
    if not session_name or session_name in ("arouter-fleet", "notify-test", "fleet"):
        return None
    if not telegram_transmit_allowed(session_name):
        return None
    tpath = _topic_path(session_name)
    if tpath.is_file():
        try:
            val = int(tpath.read_text(encoding="utf-8").strip())
            if val > 0:
                _ensure_topic_registry(session_name, val)
                return val
        except Exception:
            pass
    rec = get_topic_record(session_name)
    if rec and rec.get("state") != "purged":
        try:
            existing = int(rec.get("thread_id") or 0)
        except (TypeError, ValueError):
            existing = 0
        if existing > 0:
            _sync_tg_topic_file(session_name, existing)
            return existing

    if cfg is None:
        cfg = _load_notify_cfg()
    tg = cfg.get("telegram")
    if not isinstance(tg, dict):
        return None

    static_topic = tg.get("topic_id") or tg.get("message_thread_id")
    if static_topic is not None and not tg.get("auto_topics"):
        try:
            return int(static_topic)
        except (ValueError, TypeError):
            return None

    token, chat_id = _telegram_creds(cfg)
    if not token or not chat_id:
        return None

    auto_topics = tg.get("auto_topics")
    if auto_topics is False:
        return None
    if not auto_topics and not str(chat_id).startswith("-100"):
        return None

    url = f"https://api.telegram.org/bot{token}/createForumTopic"
    payload = {
        "chat_id": chat_id,
        "name": f"⏳ {session_name}"[:120],
        "icon_color": 9367192,
    }
    try:
        raw = _post(url, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json; charset=utf-8"})
        data = json.loads(raw.decode("utf-8", errors="replace"))
        thread_id = (data.get("result") or {}).get("message_thread_id")
        if isinstance(thread_id, int) and thread_id > 0:
            tpath.parent.mkdir(parents=True, exist_ok=True)
            tpath.write_text(f"{thread_id}\n", encoding="utf-8")
            upsert_topic_record(
                session_name,
                thread_id=thread_id,
                state="working",
                closed_at=None,
                last_active_at=time.time(),
            )
            return thread_id
    except Exception:
        pass
    return None


def update_forum_topic_status(session_name: str, icon: str = "🟢", suffix: str = "", cfg: Optional[Dict[str, Any]] = None) -> bool:
    """Update the Forum Topic tab title to reflect live state (⏳ working, 🟢 ready, 🏁 finished)."""
    thread_id = dedicated_topic_id(session_name)
    if not thread_id:
        tpath = _topic_path(session_name)
        if not tpath.is_file():
            return False
        try:
            thread_id = int(tpath.read_text(encoding="utf-8").strip())
        except Exception:
            return False
        if thread_id <= 0:
            return False
    if cfg is None:
        cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    if not token or not chat_id:
        return False
    label = f"{icon} {session_name}" + (f" · {suffix}" if suffix else "")
    url = f"https://api.telegram.org/bot{token}/editForumTopic"
    payload = {"chat_id": chat_id, "message_thread_id": thread_id, "name": label[:120]}
    try:
        _post(url, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json; charset=utf-8"}, timeout=5.0)
        rec = get_topic_record(session_name) or {}
        state = rec.get("state") or "working"
        if icon == "🟢":
            state = "ready"
        elif icon in ("⏳", "💭", "✍️", "🖥", "🔐") and state in ("closed", "purged", None, ""):
            state = "working"
        upsert_topic_record(session_name, thread_id=thread_id, last_active_at=time.time(), state=state)
        return True
    except Exception:
        return False


def send_chat_action(session_name: str, action: str = "typing", cfg: Optional[Dict[str, Any]] = None) -> bool:
    """Send 'typing' only inside a dedicated per-session topic (never the shared chat)."""
    thread_id = dedicated_topic_id(session_name)
    if thread_id is None:
        return False
    if cfg is None:
        cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    if not token or not chat_id:
        return False
    payload: Dict[str, Any] = {
        "chat_id": chat_id,
        "action": action,
        "message_thread_id": thread_id,
    }
    url = f"https://api.telegram.org/bot{token}/sendChatAction"
    try:
        _post(url, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json; charset=utf-8"}, timeout=4.0)
        return True
    except Exception:
        return False


def react_to_message(message_id: int, emoji: str = "⚡", cfg: Optional[Dict[str, Any]] = None) -> bool:
    """Place a native emoji reaction on a user's Telegram message instead of a noisy confirmation bubble."""
    if not message_id:
        return False
    if cfg is None:
        cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/setMessageReaction"
    payload = {
        "chat_id": chat_id,
        "message_id": int(message_id),
        "reaction": [{"type": "emoji", "emoji": emoji}],
    }
    try:
        _post(url, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json; charset=utf-8"}, timeout=5.0)
        return True
    except Exception:
        return False


def close_forum_topic(session_name: str, icon: str = "🏁", cfg: Optional[Dict[str, Any]] = None) -> bool:
    thread_id = dedicated_topic_id(session_name)
    if thread_id is None:
        rec = get_topic_record(session_name)
        try:
            thread_id = int((rec or {}).get("thread_id") or 0) or None
        except (TypeError, ValueError):
            thread_id = None
    if not thread_id:
        return False
    if cfg is None:
        cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    ok = False
    if token and chat_id:
        update_forum_topic_status(session_name, icon=icon, cfg=cfg)
        url = f"https://api.telegram.org/bot{token}/closeForumTopic"
        payload = {"chat_id": chat_id, "message_thread_id": thread_id}
        try:
            _post(url, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json; charset=utf-8"})
            ok = True
        except Exception:
            ok = False
    rec = get_topic_record(session_name) or {}
    upsert_topic_record(
        session_name,
        thread_id=thread_id,
        state="closed",
        closed_at=rec.get("closed_at") or time.time(),
        last_active_at=rec.get("last_active_at") or time.time(),
    )
    return ok


def reopen_forum_topic(
    session_name: str,
    icon: str = "⏳",
    suffix: str = "Processing",
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    if not telegram_transmit_allowed(session_name):
        return False
    thread_id = dedicated_topic_id(session_name)
    if thread_id is None:
        rec = get_topic_record(session_name)
        try:
            thread_id = int((rec or {}).get("thread_id") or 0) or None
        except (TypeError, ValueError):
            thread_id = None
    if not thread_id:
        return False
    if cfg is None:
        cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    ok = False
    if token and chat_id:
        url = f"https://api.telegram.org/bot{token}/reopenForumTopic"
        payload = {"chat_id": chat_id, "message_thread_id": thread_id}
        try:
            _post(url, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json; charset=utf-8"})
            ok = True
        except Exception:
            ok = False
    _sync_tg_topic_file(session_name, thread_id)
    upsert_topic_record(
        session_name,
        thread_id=thread_id,
        state="working",
        closed_at=None,
        last_active_at=time.time(),
    )
    update_forum_topic_status(session_name, icon=icon, suffix=suffix, cfg=cfg)
    return ok


def delete_forum_topic(session_name: str, cfg: Optional[Dict[str, Any]] = None) -> bool:
    thread_id = dedicated_topic_id(session_name)
    if thread_id is None:
        rec = get_topic_record(session_name)
        try:
            thread_id = int((rec or {}).get("thread_id") or 0) or None
        except (TypeError, ValueError):
            thread_id = None
    if not thread_id:
        return False
    if cfg is None:
        cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    ok = False
    if token and chat_id:
        url = f"https://api.telegram.org/bot{token}/deleteForumTopic"
        payload = {"chat_id": chat_id, "message_thread_id": thread_id}
        try:
            _post(url, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json; charset=utf-8"})
            ok = True
        except Exception:
            ok = False
    aliases = _aliases_for_thread(thread_id)
    if session_name not in aliases:
        aliases.append(session_name)
    for alias in aliases:
        tpath = _topic_path(alias)
        try:
            if tpath.is_file():
                tpath.unlink()
        except Exception:
            pass
        upsert_topic_record(alias, thread_id=thread_id, state="purged")
    return ok


def purge_deep_level_topics(cfg: Optional[Dict[str, Any]] = None) -> List[str]:
    """Swipe Telegram Forum Topics for labels ending -L{n} with n > 1.

    Leaves -L1 and non-level labels alone. Marks registry rows purged even when
    Telegram delete fails so fleet stops reopening them.
    """
    if cfg is None:
        cfg = _load_notify_cfg()
    purged: List[str] = []
    seen: set[str] = set()
    names: List[str] = []
    for name, rec in (load_topics_registry().get("topics") or {}).items():
        if isinstance(rec, dict):
            names.append(str(rec.get("session") or name))
        else:
            names.append(str(name))
    meta = _session_meta_dir()
    if meta.is_dir():
        for p in meta.glob("*.tg_topic"):
            names.append(p.name[: -len(".tg_topic")])
    for session in names:
        if not session or session in seen:
            continue
        seen.add(session)
        if telegram_transmit_allowed(session):
            continue
        rec = get_topic_record(session) or {}
        if str(rec.get("state") or "") == "purged" and not _topic_path(session).is_file():
            try:
                tid = int(rec.get("thread_id") or 0)
            except (TypeError, ValueError):
                tid = 0
            if tid <= 0:
                continue
        try:
            delete_forum_topic(session, cfg=cfg)
        except Exception:
            upsert_topic_record(session, state="purged")
            tpath = _topic_path(session)
            try:
                if tpath.is_file():
                    tpath.unlink()
            except Exception:
                pass
        purged.append(session)
    return purged


def set_topic_keep(
    session_name: str,
    keep: Optional[bool] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    rec = get_topic_record(session_name)
    thread_id = dedicated_topic_id(session_name)
    if thread_id is None and rec:
        try:
            thread_id = int(rec.get("thread_id") or 0) or None
        except (TypeError, ValueError):
            thread_id = None
    if rec is None and not thread_id:
        return False
    current = bool((rec or {}).get("keep"))
    new_keep = (not current) if keep is None else bool(keep)
    names = _aliases_for_thread(thread_id) if thread_id else [session_name]
    if session_name not in names:
        names.append(session_name)
    for name in names:
        fields: Dict[str, Any] = {"keep": new_keep}
        if thread_id:
            fields["thread_id"] = thread_id
        upsert_topic_record(name, **fields)
    rec = get_topic_record(session_name) or {}
    state = rec.get("state") or "closed"
    if new_keep:
        suffix = "📌 saved"
        icon = "📌"
        if state == "working":
            icon = "⏳"
        elif state == "ready":
            icon = "🟢"
        elif state == "closed":
            icon = "🏁"
    else:
        suffix = "ready" if state == "ready" else ("Processing" if state == "working" else "")
        icon = "🟢" if state == "ready" else ("⏳" if state == "working" else "🏁")
    update_forum_topic_status(session_name, icon=icon, suffix=suffix, cfg=cfg)
    return True


def bind_resumed_topic(
    new_session: str,
    resumed_from: str,
    cfg: Optional[Dict[str, Any]] = None,
) -> Optional[int]:
    rf = (resumed_from or "").strip()
    if not new_session or not rf:
        return None
    if not telegram_transmit_allowed(new_session):
        return None
    found_tid: Optional[int] = None
    data = load_topics_registry()
    best_ts = -1.0
    for name, rec in (data.get("topics") or {}).items():
        if not isinstance(rec, dict) or rec.get("state") == "purged":
            continue
        session = str(rec.get("session") or name)
        sha = str(rec.get("sha") or "")
        full_id = str(rec.get("full_id") or "")
        matched = (
            session == rf
            or (sha and (sha == rf or sha == rf[:8] or rf.startswith(sha)))
            or (full_id and (full_id == rf or full_id.startswith(rf) or rf.startswith(full_id)))
        )
        if not matched:
            continue
        try:
            tid = int(rec.get("thread_id") or 0)
        except (TypeError, ValueError):
            continue
        if tid <= 0:
            continue
        ts = float(rec.get("last_active_at") or rec.get("created_at") or 0.0)
        if ts >= best_ts:
            found_tid = tid
            best_ts = ts
    if found_tid is None:
        tpath = _topic_path(rf)
        if tpath.is_file():
            try:
                tid = int(tpath.read_text(encoding="utf-8").strip())
                if tid > 0:
                    found_tid = tid
            except Exception:
                found_tid = None
        if found_tid is None:
            file_id = dedicated_topic_id(rf)
            if file_id:
                found_tid = file_id
    if not found_tid:
        return None
    _sync_tg_topic_file(new_session, found_tid)
    upsert_topic_record(
        new_session,
        thread_id=found_tid,
        state="working",
        closed_at=None,
        last_active_at=time.time(),
        sha=rf[:8],
        full_id=rf if len(rf) > 8 else "",
    )
    reopen_forum_topic(new_session, cfg=cfg)
    return found_tid


def resolve_session_by_topic(thread_id: int) -> Optional[str]:
    if not thread_id or thread_id <= 0:
        return None
    try:
        tid = int(thread_id)
    except (TypeError, ValueError):
        return None
    best_name: Optional[str] = None
    best_ts = -1.0
    for name, rec in (load_topics_registry().get("topics") or {}).items():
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
    meta_dir = _session_meta_dir()
    if meta_dir.is_dir():
        for p in meta_dir.glob("*.tg_topic"):
            try:
                val = int(p.read_text(encoding="utf-8").strip())
            except Exception:
                continue
            if val != tid:
                continue
            name = p.name[: -len(".tg_topic")]
            rec = get_topic_record(name)
            if rec and rec.get("state") != "purged":
                ts = float(rec.get("last_active_at") or rec.get("created_at") or 0.0)
                if ts >= best_ts:
                    best_name = name
                    best_ts = ts
            elif best_name is None:
                best_name = name
    return best_name


def build_purged_topic_keyboard(session_name: str, sha: str = "-") -> List[List[Dict[str, str]]]:
    sha_s = sha or "-"
    return [
        [
            {"text": "▶️ Reopen", "callback_data": f"reopen:{session_name}:{sha_s}"[:64]},
            {"text": "📜 See Log", "callback_data": f"log:{session_name}:{sha_s}"[:64]},
            {"text": "📋 All Sessions", "callback_data": "sessions:all"},
        ]
    ]


def notify_topic_purged(
    session_name: str,
    sha: str = "-",
    inactive_seconds: float = 0.0,
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    """Post a General-topic card after an inactive Forum Topic is deleted."""
    del cfg
    hours = max(0.0, float(inactive_seconds or 0.0)) / 3600.0
    sha_s = str(sha or "-")
    sha_bit = f" · `{sha_s[:8]}`" if sha_s and sha_s not in ("-", "") else ""
    text = f"🧹 Deleted inactive topic `{session_name}`{sha_bit} (idle {hours:.1f}h)."
    return send_telegram(
        "arouter-fleet",
        sha_s or "-",
        text,
        extra={
            "mode": "system",
            "keyboard": build_purged_topic_keyboard(session_name, sha_s or "-"),
        },
    )


def build_context_keyboard(
    session_name: str,
    sha: str,
    mode: str = "turn",
    telemetry: Optional[Dict[str, Any]] = None,
) -> List[List[Dict[str, str]]]:
    if mode in ("system", "none", "status", "user_turn") or session_name == "arouter-fleet":
        if mode == "ps":
            return [[{"text": "🔄 Refresh /ps", "callback_data": "ps:refresh"}]]
        return []

    sha_s = str(sha or "-")
    if telemetry is None and mode == "turn":
        return [
            [
                {"text": "diff", "callback_data": f"diff:{session_name}:{sha_s}"},
                {"text": "tools", "callback_data": f"tools:{session_name}:{sha_s}"},
                {"text": "kill", "callback_data": f"kill:{session_name}"},
            ]
        ]

    tel = telemetry or {}
    cwd = tel.get("cwd") or "/root/atools"
    dirty = tel.get("dirty_files")
    if dirty is None:
        dirty = _git_dirty_count(cwd)
    tools = tel.get("recent_tools") or []
    row: List[Dict[str, str]] = []

    if mode == "spawn":
        row.append({"text": "📺 Screen", "callback_data": f"screen:{session_name}:{sha_s}"})
        row.append({"text": "🛑 Kill", "callback_data": f"kill:{session_name}"})
        return [row]

    if dirty and int(dirty) > 0:
        row.append({"text": f"📊 Diff ({dirty})", "callback_data": f"diff:{session_name}:{sha_s}"})
    if tools:
        row.append({"text": f"🛠 Tools ({len(tools)})", "callback_data": f"tools:{session_name}:{sha_s}"})

    if mode == "finished":
        row.append({"text": "📜 Log", "callback_data": f"screen:{session_name}:{sha_s}"})
        row.append({"text": "📌 Keep", "callback_data": f"keep:{session_name}"})
        row.append({"text": "🗑 Delete", "callback_data": f"deltopic:{session_name}"})
        return [row] if row else []

    row.append({"text": "📺 Screen", "callback_data": f"screen:{session_name}:{sha_s}"})
    row.append({"text": "🛑 Kill", "callback_data": f"kill:{session_name}"})
    return [row]


def format_telegram_header(session_name: str, sha: str, mode: str = "turn", in_topic: bool = False) -> str:
    """Visible [session | sha] chrome is never used; identity belongs in the footer / topic tab."""
    return ""


def format_turn_message_first(
    answer_text: str,
    status_footer: str,
    header: str = "",
) -> str:
    """Place the actual message/answer FIRST, followed by the compact status footer at the bottom."""
    core = _strip_legacy_turn_chrome(answer_text or "")
    footer = (status_footer or "").strip()
    parts: List[str] = []
    if header:
        parts.append(header)
    if core:
        parts.append(core)
    if footer:
        parts.append(f"────────────────────\n{footer}")
    return "\n\n".join(parts).strip()


_LEGACY_TURN_PREFIX_RE = re.compile(
    r"^(?:🟢\s*)?Turn complete[^\n]*swipe-reply[^\n]*\n+",
    re.I,
)
_LEGACY_BRACKET_HEADER_RE = re.compile(
    r"^\[\s*[^|\]]+(?:\s*\|\s*[^\]]+)?\s*\]\s*\n+",
)


_NOISE_ONLY_RE = re.compile(r"^[\s▎▍▌▋▊▉█│┃┤├┌┐└┘─━═•·.]+$")
_TOOL_HEADER_RE = re.compile(
    r"^(?:Edited|Read|Grepped|Globbed|Searched|Listed|Monitored)\s+\S+",
    re.I,
)
_TOOL_TRACE_RE = re.compile(
    r"^(?:"
    r"(?:WebSearch|WebFetch|Read|Grep|Glob|Shell|CallDynamicTool|GetDynamicTools|"
    r"Wrote|StrReplace|Ran)\b.*"
    r"|Found\s+\d+\s+references?"
    r")$",
    re.I,
)
_ACTIVITY_SUMMARY_RE = re.compile(
    r"^(?:"
    r"(?:Read|Edited|Grepped|Globbed|Searched|Listed|Monitored)"
    r"(?:,\s*(?:read|edited|grepped|globbed|searched|listed|monitored))+\b.*"
    r"|…?\s*\d+\s+earlier items hidden.*"
    r")$",
    re.I,
)
_HUD_LINE_RE = re.compile(
    r"^(?:"
    r".*\bAuto-review\b.*"
    r"|.*\d+(?:\.\d+)?%\s*·.*"
    r"|.*\d+\s+files?\s+edited.*"
    r"|~\s*"
    r"|Grok\s+[\d.]+\s+\w+.*"
    r")$",
    re.I,
)
_TOOL_PAYLOAD_RE = re.compile(
    r"['\"]type['\"]\s*:\s*['\"]tool_use['\"]",
    re.I,
)
_READY_FOOTER_LINE_RE = re.compile(
    r"^🟢\s*Ready\b.*·",
    re.I,
)


def strip_tui_chrome_lines(text: str) -> str:
    """Drop tool-diff carets, HUD, activity summaries, and tool_use dumps from a turn body."""
    chunks: List[str] = []
    buf: List[str] = []
    for ln in (text or "").splitlines():
        s = ln.strip()
        if not s:
            if buf:
                chunks.append("\n".join(buf))
                buf = []
            continue
        if (
            s.startswith("▎")
            or s.startswith("─")
            or s.startswith("→")
            or s.startswith("❯")
            or _NOISE_ONLY_RE.match(s)
            or _TOOL_HEADER_RE.match(s)
            or _TOOL_TRACE_RE.match(s)
            or _ACTIVITY_SUMMARY_RE.match(s)
            or _HUD_LINE_RE.match(s)
            or _READY_FOOTER_LINE_RE.match(s)
        ):
            continue
        buf.append(ln.rstrip())
    if buf:
        chunks.append("\n".join(buf))
    kept = []
    for chunk in chunks:
        head = chunk.lstrip()[:240]
        if _TOOL_PAYLOAD_RE.search(head) or (head.startswith("{") and "tool_use" in head):
            continue
        kept.append(chunk)
    return "\n\n".join(kept).strip()


def is_usable_turn_text(text: str) -> bool:
    """False for empty, tool-diff chrome (▎), Ready-footer echoes, or TUI noise."""
    body = strip_tui_chrome_lines(text)
    if not body or _READY_FOOTER_LINE_RE.match(body.splitlines()[0].strip()):
        return False
    alnum = re.sub(r"[^0-9A-Za-z\u00c0-\u024f]+", "", body)
    return len(alnum) >= 8


def _strip_legacy_turn_chrome(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    prev = None
    while prev != raw:
        prev = raw
        raw = _LEGACY_BRACKET_HEADER_RE.sub("", raw)
        raw = _LEGACY_TURN_PREFIX_RE.sub("", raw)
        raw = raw.strip()
    return raw


def _html_esc(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def markdown_to_telegram_html(text: str) -> str:
    """Convert common Markdown (bold/italic/code/links/headings) to Telegram HTML."""
    raw = text or ""
    if not raw:
        return ""
    saved: List[str] = []

    def stash(fragment: str) -> str:
        saved.append(fragment)
        return f"\x00PH{len(saved) - 1}\x00"

    def fence_sub(match: re.Match[str]) -> str:
        body = match.group(1).rstrip("\n")
        return stash(f"<pre><code>{_html_esc(body)}</code></pre>")

    s = re.sub(r"```[^\n`]*\n(.*?)```", fence_sub, raw, flags=re.S)

    def code_sub(match: re.Match[str]) -> str:
        return stash(f"<code>{_html_esc(match.group(1))}</code>")

    s = re.sub(r"`([^`\n]+)`", code_sub, s)

    def link_sub(match: re.Match[str]) -> str:
        href = match.group(2).replace('"', "%22")
        return stash(f'<a href="{_html_esc(href)}">{_html_esc(match.group(1))}</a>')

    s = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", link_sub, s)
    s = re.sub(
        r"^(#{1,6})\s+(.+)$",
        lambda m: stash(f"<b>{_html_esc(m.group(2).strip())}</b>"),
        s,
        flags=re.M,
    )
    s = re.sub(r"^(\s*)[*+-]\s+", r"\1• ", s, flags=re.M)

    def bold_sub(match: re.Match[str]) -> str:
        inner = match.group(1) if match.group(1) is not None else match.group(2)
        return stash(f"<b>{_html_esc(inner)}</b>")

    s = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", bold_sub, s)
    s = re.sub(r"~~(.+?)~~", lambda m: stash(f"<s>{_html_esc(m.group(1))}</s>"), s)
    s = re.sub(
        r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)",
        lambda m: stash(f"<i>{_html_esc(m.group(1))}</i>"),
        s,
    )
    s = re.sub(
        r"(?<![A-Za-z0-9_])_(?!_)(.+?)(?<!_)_(?![A-Za-z0-9_])",
        lambda m: stash(f"<i>{_html_esc(m.group(1))}</i>"),
        s,
    )
    s = _html_esc(s)
    for i, frag in enumerate(saved):
        s = s.replace(f"\x00PH{i}\x00", frag)
    return s


def send_push(title: str, message: str, extra: Optional[Dict[str, str]] = None) -> bool:
    cfg = _load_notify_cfg()
    url = (cfg.get("url") or "").strip()
    if not url:
        return False
    token = (cfg.get("token") or "").strip()
    kind = (cfg.get("kind") or os.environ.get("ATOOLS_NOTIFY_KIND") or "").strip().lower()
    extra = extra or {}

    try:
        if kind == "json" or url.rstrip("/").endswith("/json"):
            payload = {"title": title, "message": message, **extra}
            headers = {"Content-Type": "application/json"}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            _post(url, json.dumps(payload).encode("utf-8"), headers)
            return True

        headers = {
            "Title": title[:120],
            "Tags": extra.get("tags", "robot_face"),
            "Priority": extra.get("priority", "default"),
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        _post(url, message.encode("utf-8"), headers)
        return True
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError):
        return False


def send_bark(title: str, message: str, extra: Optional[Dict[str, Any]] = None) -> bool:
    cfg = _load_notify_cfg()
    url = _bark_url(cfg.get("bark"))
    if not url:
        return False
    extra = extra or {}
    payload: Dict[str, Any] = {
        "title": title,
        "body": _excerpt(message, limit=600),
        "group": extra.get("group", "arouter"),
        "isArchive": extra.get("isArchive", 1),
    }
    if extra.get("copy"):
        payload["copy"] = str(extra["copy"])
    if extra.get("subtitle"):
        payload["subtitle"] = str(extra["subtitle"])
    bark = cfg.get("bark")
    if isinstance(bark, dict):
        for key in ("sound", "icon", "level", "volume", "badge", "category", "call"):
            if key in bark and key not in payload:
                payload[key] = bark[key]
    try:
        headers = {"Content-Type": "application/json; charset=utf-8"}
        _post(url, json.dumps(payload).encode("utf-8"), headers)
        return True
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError):
        return False


def send_telegram(
    session_name: str,
    sha: str,
    text: str,
    extra: Optional[Dict[str, Any]] = None,
) -> bool:
    cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    if not token or not chat_id:
        return False

    extra = extra or {}
    mode = str(extra.get("mode") or "turn")
    telemetry = extra.get("telemetry")

    thread_id = extra.get("message_thread_id")
    skip_topic = mode in ("system", "ps") or session_name in (
        "arouter-fleet",
        "notify-test",
        "fleet",
    )
    if not skip_topic and not telegram_transmit_allowed(session_name):
        return False
    if thread_id is None and not skip_topic:
        thread_id = get_or_create_forum_topic(session_name, cfg=cfg)
    if not skip_topic and not thread_id:
        return False

    footer = str(extra.get("footer") or "").strip()
    body_text = _strip_legacy_turn_chrome(text or "")
    chunks = _chunk_text(body_text, max_chars=3600)
    keyboard = extra.get("keyboard")
    if keyboard is None:
        keyboard = build_context_keyboard(session_name, sha, mode=mode, telemetry=telemetry)

    forced_parse = extra.get("parse_mode")
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    headers = {"Content-Type": "application/json; charset=utf-8"}
    ok = False
    for idx, chunk in enumerate(chunks):
        is_last = idx == len(chunks) - 1
        plain = chunk
        if is_last and footer:
            plain = format_turn_message_first(chunk, footer, header="")
        html_body = markdown_to_telegram_html(plain)
        use_html = bool(html_body) and _utf16_len(html_body) <= 4096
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
        try:
            _post(url, json.dumps(payload).encode("utf-8"), headers)
            ok = True
        except urllib.error.HTTPError:
            if send_mode:
                payload.pop("parse_mode", None)
                payload["text"] = plain
                try:
                    _post(url, json.dumps(payload).encode("utf-8"), headers)
                    ok = True
                    continue
                except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError):
                    return False
            return False
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            return False
    return ok


def mirror_user_turn_if_needed(
    session_name: str,
    user_text: str,
    sha: str = "",
    skip_text: Optional[str] = None,
) -> bool:
    """Mirror a user prompt (from CLI/SSH/initial launch) into the Telegram thread once per turn."""
    clean_u = (user_text or "").strip()
    if not clean_u:
        return False
    # If the user typed this prompt inside Telegram, don't echo it back at them.
    if skip_text and _prompts_match(clean_u, skip_text):
        remember_user_prompt(session_name, clean_u)
        return False
    if _user_prompt_recorded(session_name, clean_u):
        return False

    ok = send_telegram(
        session_name,
        sha,
        f"👤 {clean_u}",
        extra={"mode": "user_turn"},
    )
    if ok:
        remember_user_prompt(session_name, clean_u)
    return ok


def notify_turn_ready(session_name: str, telemetry: Dict[str, Any]) -> bool:
    """Notify when a turn is ready for follow-up. Message comes first; status footer comes after."""
    cfg = _load_notify_cfg()
    if not _configured(cfg):
        return False

    telemetry = telemetry or {}
    bubbles = telemetry.get("turn_bubbles")
    if isinstance(bubbles, list) and bubbles:
        source_msg = str(bubbles[-1] or "")
    else:
        source_msg = str(telemetry.get("last_msg") or "")
    raw_msg = strip_tui_chrome_lines(_strip_legacy_turn_chrome(source_msg))
    if not is_usable_turn_text(raw_msg):
        return False

    fingerprint = _turn_fingerprint(telemetry)
    stamp = _turn_stamp_path(session_name)
    try:
        if stamp.exists() and stamp.read_text(encoding="utf-8").strip() == fingerprint:
            return False
    except Exception:
        pass

    event_id = ready_outbox_id(telemetry)
    if outbox_has(session_name, event_id):
        return False

    sha = str(telemetry.get("sha") or "")
    turns = telemetry.get("assistant_turns") or 1
    model = telemetry.get("model") or ""
    meta_bits = [f"🟢 Ready · turn {turns}"]
    if model and model != "N/A":
        meta_bits.append(str(model))
    meta_bits.append(session_name)
    if sha:
        meta_bits.append(sha[:8])
    footer = " · ".join(meta_bits)

    token, chat_id = _telegram_creds(cfg)
    telegram_ok = False
    tg_allowed = telegram_transmit_allowed(session_name)
    if token and chat_id and tg_allowed:
        if not send_telegram(
            session_name,
            sha,
            raw_msg,
            extra={"mode": "turn", "telemetry": telemetry, "footer": footer},
        ):
            return False
        telegram_ok = True

    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(fingerprint + "\n", encoding="utf-8")
    except Exception:
        pass
    outbox_record(session_name, event_id)

    if telegram_ok:
        update_forum_topic_status(session_name, icon="🟢", suffix="ready", cfg=cfg)
    send_bark(
        f"arouter turn: {session_name}",
        _excerpt(raw_msg, limit=500),
        extra={"copy": f"asessions {sha or session_name}"},
    )
    if (cfg.get("url") or "").strip():
        send_push(
            f"arouter turn: {session_name}",
            _excerpt(raw_msg, limit=700),
            extra={"tags": "speech_balloon", "session": session_name},
        )
    return True


def notify_session_finished(session_name: str, exit_code: Optional[int] = None) -> bool:
    """Idempotent: one push per session after the runner writes .exit. Message first, status footer after."""
    cfg = _load_notify_cfg()
    if not _configured(cfg):
        return False

    stamp = _stamp_path(session_name)
    try:
        if stamp.exists():
            return False
        stamp.write_text("1\n", encoding="utf-8")
    except Exception:
        pass

    sha = None
    final_msg = None
    telemetry: Dict[str, Any] = {}
    try:
        from sessions.reader import get_session_completion_and_sha, get_session_turn_telemetry

        sha, final_msg = get_session_completion_and_sha(session_name)
        telemetry = get_session_turn_telemetry(session_name) or {}
    except Exception:
        pass

    if not final_msg:
        try:
            from router.process import get_log_path
            from router.tg_daemon import extract_pane_answer
            from core.terminal import _ANSI_ALL_RE

            log_p = get_log_path(session_name)
            if log_p.is_file():
                raw_log = _ANSI_ALL_RE.sub("", log_p.read_text(encoding="utf-8", errors="replace"))
                final_msg = extract_pane_answer(raw_log)
        except Exception:
            pass

    if exit_code is None:
        try:
            from router.process import read_exit_code

            exit_code = read_exit_code(session_name)
        except Exception:
            exit_code = None

    target = sha or session_name
    sha_s = str(sha or "")[:8]
    if exit_code in (124, 137):
        status = "TIMED OUT"
        topic_icon = "🚨"
        footer = f"🚨 Timed out (exit {exit_code}) · {session_name} · {sha_s or target}"
    elif exit_code not in (None, 0):
        status = f"exited {exit_code}"
        topic_icon = "⚠️"
        footer = f"⚠️ Exited ({exit_code}) · {session_name} · {sha_s or target}"
    else:
        status = "finished"
        topic_icon = "🏁"
        footer = f"🏁 Finished · {session_name} · {sha_s or target}"

    turn_stamp = _turn_stamp_path(session_name)
    if exit_code in (None, 0) and turn_stamp.exists() and telemetry.get("last_msg"):
        try:
            if turn_stamp.read_text(encoding="utf-8").strip() == _turn_fingerprint(telemetry):
                close_forum_topic(session_name, icon=topic_icon, cfg=cfg)
                return True
        except Exception:
            pass

    last_u = telemetry.get("last_user_msg") or ""
    tg_allowed = telegram_transmit_allowed(session_name)
    if last_u and tg_allowed:
        mirror_user_turn_if_needed(session_name, str(last_u), sha=str(sha or ""))

    title = f"arouter {status}: {session_name}"
    message_first_body = _strip_legacy_turn_chrome(str(final_msg or "")) or (
        f"Session {session_name} {status}.\nOpen with: asessions {target}"
    )

    ok = False
    if tg_allowed and send_telegram(
        session_name,
        str(sha or ""),
        message_first_body,
        extra={"mode": "finished", "telemetry": telemetry, "footer": footer},
    ):
        ok = True
    if send_bark(
        title,
        _excerpt(message_first_body, limit=500),
        extra={"session": session_name, "copy": f"asessions {target}"},
    ):
        ok = True
    if (cfg.get("url") or "").strip():
        if send_push(
            title,
            f"{message_first_body}\n\n{footer}",
            extra={"tags": "white_check_mark" if exit_code in (None, 0) else "warning", "session": session_name},
        ):
            ok = True
    if tg_allowed:
        close_forum_topic(session_name, icon=topic_icon, cfg=cfg)
    elif dedicated_topic_id(session_name) or get_topic_record(session_name):
        delete_forum_topic(session_name, cfg=cfg)
    return ok


def main() -> int:
    import time

    if len(sys.argv) < 2:
        print("Usage: python3 -m router.notify <session> [exit_code]", file=sys.stderr)
        return 2
    session = sys.argv[1]
    code = None
    if len(sys.argv) > 2:
        try:
            code = int(sys.argv[2])
        except ValueError:
            code = None
    time.sleep(0.4)
    notify_session_finished(session, exit_code=code)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
