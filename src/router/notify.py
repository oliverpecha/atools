"""Push a finished arouter session to phones/desktops (ntfy or webhook)."""

from __future__ import annotations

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
                if data.get("notify_url") and "url" not in cfg:
                    cfg["url"] = data.get("notify_url")
    except Exception:
        pass
    env_url = (os.environ.get("ATOOLS_NOTIFY_URL") or "").strip()
    if env_url:
        cfg["url"] = env_url
    env_token = (os.environ.get("ATOOLS_NOTIFY_TOKEN") or "").strip()
    if env_token:
        cfg["token"] = env_token
    return cfg


def _stamp_path(session_name: str) -> Path:
    from router.process import get_exit_path

    return get_exit_path(session_name).with_suffix(".notified")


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
