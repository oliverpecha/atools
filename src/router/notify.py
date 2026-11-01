"""Push a finished arouter session to phones/desktops (ntfy or webhook).

Also supports per-turn Bark / Telegram notify for the notify-fleet watcher.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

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
                # Top-level notify_url fills url when nested notify.url is absent.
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
        if not isinstance(tg, dict):
            tg = {}
        else:
            tg = dict(tg)
        if env_tg_token:
            tg["bot_token"] = env_tg_token
        if env_tg_chat:
            tg["chat_id"] = env_tg_chat
        cfg["telegram"] = tg

    return cfg


def _bark_url(bark: Any) -> str:
    """Resolve Bark POST URL from string or dict config."""
    if isinstance(bark, str):
        url = bark.strip()
        return url
    if not isinstance(bark, dict):
        return ""
    url = (bark.get("url") or "").strip()
    if not url:
        return ""
    device_key = (bark.get("device_key") or bark.get("key") or "").strip()
    if device_key:
        # Append device key when the base URL does not already end with it
        # (e.g. https://api.day.app + key -> https://api.day.app/<key>).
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
    """True if any notify channel (url / bark / telegram) is configured."""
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


def _turn_fingerprint(telemetry: Dict[str, Any]) -> str:
    sha = str(telemetry.get("sha") or "")
    turns = telemetry.get("assistant_turns")
    turns_s = "" if turns is None else str(turns)
    last_msg = str(telemetry.get("last_msg") or "")
    # Prefer a short hash of last_msg; fall back to a truncated prefix.
    if last_msg:
        msg_part = hashlib.sha256(last_msg.encode("utf-8")).hexdigest()[:16]
    else:
        msg_part = last_msg[:80]
    mtime = telemetry.get("mtime")
    mtime_s = "" if mtime is None else str(mtime)
    blob = f"{sha}|{turns_s}|{msg_part}|{mtime_s}"
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _excerpt(text: str, limit: int = 700) -> str:
    compact = " ".join((text or "").split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1].rstrip() + "…"


def _post(url: str, body: bytes, headers: Dict[str, str], timeout: float = 8.0) -> None:
    req = urllib.request.Request(url, data=body, method="POST")
    for k, v in headers.items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        resp.read()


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
    """POST JSON to a Bark-compatible push URL. Fast no-op if unconfigured."""
    cfg = _load_notify_cfg()
    url = _bark_url(cfg.get("bark"))
    if not url:
        return False
    extra = extra or {}
    payload: Dict[str, Any] = {
        "title": title,
        "body": message,
        "group": extra.get("group", "arouter"),
    }
    # Pass through optional Bark fields from dict cfg (sound, icon, level, …).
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
    """Send a Telegram message with session header + inline keyboard. No network if unconfigured."""
    cfg = _load_notify_cfg()
    token, chat_id = _telegram_creds(cfg)
    if not token or not chat_id:
        return False

    sha_s = str(sha or "")
    header = f"[{session_name} | {sha_s}]"
    body = f"{header}\n\n{text}"
    payload: Dict[str, Any] = {
        "chat_id": chat_id,
        "text": body,
        "disable_web_page_preview": True,
        "reply_markup": {
            "inline_keyboard": [
                [
                    {"text": "diff", "callback_data": f"diff:{session_name}:{sha_s}"},
                    {"text": "tools", "callback_data": f"tools:{session_name}:{sha_s}"},
                    {"text": "kill", "callback_data": f"kill:{session_name}"},
                ]
            ]
        },
    }
    extra = extra or {}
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
    excerpt = _excerpt(str(telemetry.get("last_msg") or ""))
    ok = False

    if send_telegram(session_name, sha, excerpt):
        ok = True
    if send_bark(f"arouter turn: {session_name}", excerpt):
        ok = True
    if (cfg.get("url") or "").strip():
        if send_push(
            f"arouter turn: {session_name}",
            excerpt or f"Turn ready: {session_name}",
            extra={"tags": "speech_balloon", "session": session_name},
        ):
            ok = True
    return ok


def notify_session_finished(session_name: str, exit_code: Optional[int] = None) -> bool:
    """Idempotent: one push per session after the runner writes .exit."""
    cfg = _load_notify_cfg()
    if not (cfg.get("url") or "").strip():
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
    try:
        from sessions.reader import get_session_completion_and_sha

        sha, final_msg = get_session_completion_and_sha(session_name)
    except Exception:
        pass

    if exit_code is None:
        try:
            from router.process import read_exit_code

            exit_code = read_exit_code(session_name)
        except Exception:
            exit_code = None

    target = sha or session_name
    status = "finished"
    if exit_code in (124, 137):
        status = "timed out"
    elif exit_code not in (None, 0):
        status = f"exited {exit_code}"

    title = f"arouter {status}: {session_name}"
    lines = [f"Session {session_name} {status}."]
    if sha:
        lines.append(f"asessions {sha}")
    if final_msg:
        lines.append("")
        lines.append(_excerpt(final_msg))
    else:
        lines.append(f"Open with: asessions {target}")
    return send_push(
        title,
        "\n".join(lines),
        extra={"tags": "white_check_mark" if exit_code in (None, 0) else "warning", "session": session_name},
    )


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
    # Transcript can lag the process exit by a beat.
    time.sleep(0.4)
    notify_session_finished(session, exit_code=code)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
