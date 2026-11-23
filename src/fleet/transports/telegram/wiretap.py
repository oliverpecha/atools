"""Opt-in Telegram Bot API wiretap logger (ATOOLS_TELEGRAM_AUDIT_LOG)."""

from __future__ import annotations

import fcntl
import json
import os
import re
import time
from typing import Any, Dict, Optional

_TG_BOT_TOKEN_RE = re.compile(r"(/bot)([^/]+)(/)")


def audit_telegram_wire(
    url: str,
    body: bytes,
    headers: Dict[str, str],
    *,
    status: Optional[int],
    raw_response: bytes = b"",
    error: str = "",
) -> None:
    """Append a token-redacted JSONL record of an outbound Telegram API call."""
    audit_path = (os.environ.get("ATOOLS_TELEGRAM_AUDIT_LOG") or "").strip()
    if not audit_path or "api.telegram.org" not in url:
        return
    try:
        sanitized_url = _TG_BOT_TOKEN_RE.sub(r"\1<REDACTED>\3", url)
        method = sanitized_url.rstrip("/").rsplit("/", 1)[-1].split("?", 1)[0]
        ctype = ""
        for k, v in (headers or {}).items():
            if k.lower() == "content-type":
                ctype = str(v).lower()
                break
        if "application/json" in ctype:
            try:
                req_payload: Any = json.loads(body.decode("utf-8", errors="replace"))
            except Exception:
                req_payload = {"_raw_len": len(body)}
        else:
            req_payload = {"_multipart_bytes": len(body), "_content_type": ctype}
        resp_payload: Any = None
        if raw_response:
            try:
                resp_payload = json.loads(raw_response.decode("utf-8", errors="replace"))
            except Exception:
                resp_payload = raw_response[:512].decode("utf-8", errors="replace")
        rec = {
            "ts": round(time.time(), 3),
            "method": method,
            "url": sanitized_url,
            "request": req_payload,
            "status": status,
            "response": resp_payload,
            "error": error or None,
        }
        line = json.dumps(rec, ensure_ascii=False) + "\n"
        os.makedirs(os.path.dirname(os.path.abspath(audit_path)), exist_ok=True)
        with open(audit_path, "a", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                fh.write(line)
                fh.flush()
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except Exception:
        pass
