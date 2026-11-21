"""One-way generic webhook / ntfy push notifier."""

from __future__ import annotations

import json
import os
import urllib.error
from typing import Any, Callable, Dict, Optional


def send_push(
    title: str,
    message: str,
    extra: Optional[Dict[str, str]] = None,
    *,
    cfg_loader: Callable[[], Dict[str, Any]],
    post_fn: Callable[[str, bytes, Dict[str, str]], Any],
) -> bool:
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    cfg = cfg_loader()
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
            post_fn(url, json.dumps(payload).encode("utf-8"), headers)
            return True

        headers = {
            "Title": title[:120],
            "Tags": extra.get("tags", "robot_face"),
            "Priority": extra.get("priority", "default"),
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        post_fn(url, message.encode("utf-8"), headers)
        return True
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError):
        return False
