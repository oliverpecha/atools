"""Push a finished or turn-ready arouter session to phones/desktops (Bark, Telegram, ntfy/webhook).

Supports:
- Tail-preserving excerpts so final conclusions/tables are never chopped off
- Distinct timeout / error exit notifications that are never suppressed by .turn_stamp
- Clean header formatting and content-aware Telegram inline keyboards
- Dynamic Telegram Forum Topics (createForumTopic per session when forum topics are enabled)
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.config import ROUTER_CONFIG_PATH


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


def _topic_path(session_name: str) -> Path:
    return _session_meta_dir() / f"{session_name}.tg_topic"


def _turn_fingerprint(telemetry: Dict[str, Any]) -> str:
    sha = str(telemetry.get("sha") or "")
    turns = telemetry.get("assistant_turns")
    turns_s = "" if turns is None else str(turns)
    last_msg = str(telemetry.get("last_msg") or "")
    if last_msg:
        msg_part = hashlib.sha256(last_msg.encode("utf-8")).hexdigest()[:16]
    else:
        msg_part = ""
    mtime = telemetry.get("mtime")
    mtime_s = "" if mtime is None else str(mtime)
    blob = f"{sha}|{turns_s}|{msg_part}|{mtime_s}"
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _excerpt(text: str, limit: int = 3200) -> str:
    """Preserve the END (conclusion/summary) of long outputs rather than the top scrollback."""
    raw = (text or "").strip()
    if not raw:
        return ""
    if len(raw) <= limit:
        return raw
    # Keep the first 400 chars (opening headline) + the final (limit - 450) chars (conclusion/verdict)
    if limit >= 1000:
        head_len = 450
        tail_len = limit - head_len - 40
        head = raw[:head_len].rstrip()
        tail = raw[-tail_len:].lstrip()
        return f"{head}\n\n… [middle truncated] …\n\n{tail}"
    return "…" + raw[-(limit - 1) :].lstrip()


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
    tpath = _topic_path(session_name)
    if tpath.is_file():
        try:
            val = int(tpath.read_text(encoding="utf-8").strip())
            if val > 0:
                return val
        except Exception:
            pass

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
        "name": f"🤖 {session_name}"[:120],
        "icon_color": 9367192,
    }
    try:
        raw = _post(url, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json; charset=utf-8"})
        data = json.loads(raw.decode("utf-8", errors="replace"))
        thread_id = (data.get("result") or {}).get("message_thread_id")
        if isinstance(thread_id, int) and thread_id > 0:
            tpath.parent.mkdir(parents=True, exist_ok=True)
            tpath.write_text(f"{thread_id}\n", encoding="utf-8")
            return thread_id
    except Exception:
        pass
    return None


def close_forum_topic(session_name: str, cfg: Optional[Dict[str, Any]] = None) -> bool:
    tpath = _topic_path(session_name)
    if not tpath.is_file():
        return False
    try:
        thread_id = int(tpath.read_text(encoding="utf-8").strip())
    except Exception:
        return False
    if cfg is None:
        cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/closeForumTopic"
    payload = {"chat_id": chat_id, "message_thread_id": thread_id}
    try:
        _post(url, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json; charset=utf-8"})
        return True
    except Exception:
        return False


def resolve_session_by_topic(thread_id: int) -> Optional[str]:
    if not thread_id or thread_id <= 0:
        return None
    meta_dir = _session_meta_dir()
    if not meta_dir.is_dir():
        return None
    for p in meta_dir.glob("*.tg_topic"):
        try:
            val = int(p.read_text(encoding="utf-8").strip())
            if val == int(thread_id):
                return p.name[: -len(".tg_topic")]
        except Exception:
            continue
    return None


def build_context_keyboard(
    session_name: str,
    sha: str,
    mode: str = "turn",
    telemetry: Optional[Dict[str, Any]] = None,
) -> List[List[Dict[str, str]]]:
    if mode in ("system", "none") or session_name == "arouter-fleet":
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
        return [row] if row else []

    row.append({"text": "📺 Screen", "callback_data": f"screen:{session_name}:{sha_s}"})
    row.append({"text": "🛑 Kill", "callback_data": f"kill:{session_name}"})
    return [row]


def format_telegram_header(session_name: str, sha: str, mode: str = "turn") -> str:
    if mode in ("system", "ps", "none") or session_name == "arouter-fleet":
        return ""
    sha_clean = (sha or "").strip()
    if not sha_clean or sha_clean == "-":
        return f"[{session_name}]"
    return f"[{session_name} | {sha_clean}]"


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

    if "mode" not in extra and telemetry is None:
        header = f"[{session_name} | {sha or ''}]"
    else:
        header = format_telegram_header(session_name, sha, mode=mode)

    body = f"{header}\n\n{text}".strip() if header else (text or "").strip()
    payload: Dict[str, Any] = {
        "chat_id": chat_id,
        "text": body,
        "disable_web_page_preview": True,
    }

    keyboard = extra.get("keyboard")
    if keyboard is None:
        keyboard = build_context_keyboard(session_name, sha, mode=mode, telemetry=telemetry)
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}

    thread_id = extra.get("message_thread_id")
    if thread_id is None and mode not in ("system", "ps", "none"):
        thread_id = get_or_create_forum_topic(session_name, cfg=cfg)
    if thread_id:
        payload["message_thread_id"] = int(thread_id)

    if extra.get("parse_mode"):
        payload["parse_mode"] = extra["parse_mode"]

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        headers = {"Content-Type": "application/json; charset=utf-8"}
        _post(url, json.dumps(payload).encode("utf-8"), headers)
        return True
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError):
        return False


def notify_turn_ready(session_name: str, telemetry: Dict[str, Any]) -> bool:
    """Notify when a turn is ready for follow-up. Idempotent via .turn_stamp fingerprint."""
    cfg = _load_notify_cfg()
    if not _configured(cfg):
        return False

    telemetry = telemetry or {}
    fingerprint = _turn_fingerprint(telemetry)
    stamp = _turn_stamp_path(session_name)
    try:
        if stamp.exists() and stamp.read_text(encoding="utf-8").strip() == fingerprint:
            return False
    except Exception:
        pass

    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text(fingerprint + "\n", encoding="utf-8")
    except Exception:
        pass

    sha = str(telemetry.get("sha") or "")
    excerpt = _excerpt(str(telemetry.get("last_msg") or ""), limit=3200) or "(Turn complete — waiting at follow-up prompt)"
    ok = False

    if send_telegram(
        session_name,
        sha,
        f"🟢 Turn complete — swipe-reply to continue:\n\n{excerpt}",
        extra={"mode": "turn", "telemetry": telemetry},
    ):
        ok = True
    if send_bark(
        f"arouter turn: {session_name}",
        excerpt,
        extra={"copy": f"asessions {sha or session_name}"},
    ):
        ok = True
    if (cfg.get("url") or "").strip():
        if send_push(
            f"arouter turn: {session_name}",
            excerpt,
            extra={"tags": "speech_balloon", "session": session_name},
        ):
            ok = True
    return ok


def notify_session_finished(session_name: str, exit_code: Optional[int] = None) -> bool:
    """Idempotent: one push per session after the runner writes .exit."""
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

    # If transcript final_msg is missing, scrape the clean conclusion from the session log file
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
    if exit_code in (124, 137):
        status = "TIMED OUT"
        badge = f"🚨 Session `{session_name}` TIMED OUT (exit {exit_code}) — swipe-reply to resume:"
    elif exit_code not in (None, 0):
        status = f"exited {exit_code}"
        badge = f"⚠️ Session `{session_name}` exited ({exit_code}) — swipe-reply to resume:"
    else:
        status = "finished"
        badge = f"🏁 Session `{session_name}` finished — swipe-reply to resume:"

    # Only skip duplicate body if exit was clean (0) AND .turn_stamp already sent the exact same final message
    turn_stamp = _turn_stamp_path(session_name)
    if exit_code in (None, 0) and turn_stamp.exists() and telemetry.get("last_msg"):
        try:
            if turn_stamp.read_text(encoding="utf-8").strip() == _turn_fingerprint(telemetry):
                close_forum_topic(session_name, cfg=cfg)
                return True
        except Exception:
            pass

    title = f"arouter {status}: {session_name}"
    lines = [badge]
    if final_msg:
        lines.append("")
        lines.append(_excerpt(final_msg, limit=3200))
    else:
        lines.append(f"Open with: asessions {target}")

    body_text = "\n".join(lines)
    ok = False
    if send_telegram(
        session_name,
        str(sha or ""),
        body_text,
        extra={"mode": "finished", "telemetry": telemetry},
    ):
        ok = True
    if send_bark(
        title,
        _excerpt(final_msg, limit=500) if final_msg else body_text,
        extra={"session": session_name, "copy": f"asessions {target}"},
    ):
        ok = True
    if (cfg.get("url") or "").strip():
        if send_push(
            title,
            body_text,
            extra={"tags": "white_check_mark" if exit_code in (None, 0) else "warning", "session": session_name},
        ):
            ok = True
    close_forum_topic(session_name, cfg=cfg)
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
