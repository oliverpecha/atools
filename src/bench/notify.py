"""Best-effort Telegram notifications reusing atools fleet plumbing."""
from __future__ import annotations

import os


def notify_telegram_best_effort(message: str, suite_id: str = "abench") -> bool:
    """Send a system alert via fleet.notify.send_telegram without raising."""
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return False
    session_name = f"abench-{suite_id}" if suite_id else "abench"
    sha_tag = (suite_id or "bench")[:12]
    try:
        from fleet.notify import send_telegram  # type: ignore

        res = send_telegram(
            session_name,
            sha_tag,
            message,
            extra={
                "mode": "system",
                "category": "lifecycle_controls",
                "general_group": "bench_alert",
                "ttl_s": 129600,
            },
        )
        return bool(res)
    except Exception:
        return False
