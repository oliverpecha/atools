"""One-way Bark push notifier."""

from __future__ import annotations

import json
import os
import urllib.error
from typing import Any, Callable, Dict, Optional

from router.fleet.formatting import excerpt as _default_excerpt


def bark_url(bark: Any) -> str:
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


def send_bark(
    title: str,
    message: str,
    extra: Optional[Dict[str, Any]] = None,
    *,
    cfg_loader: Callable[[], Dict[str, Any]],
    post_fn: Callable[[str, bytes, Dict[str, str]], Any],
    excerpt_fn: Callable[..., str] = _default_excerpt,
) -> bool:
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    cfg = cfg_loader()
    url = bark_url(cfg.get("bark"))
    if not url:
        return False
    extra = extra or {}
    payload: Dict[str, Any] = {
        "title": title,
        "body": excerpt_fn(message, limit=600),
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
        post_fn(url, json.dumps(payload).encode("utf-8"), headers)
        return True
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError):
        return False
