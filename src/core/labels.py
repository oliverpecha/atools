"""Session label helpers shared across core, sessions, router, and fleet."""

from __future__ import annotations

import re
from typing import Optional

_LABEL_DEPTH_RE = re.compile(r"-L(\d+)$", re.I)


def label_depth_level(session_name: str) -> Optional[int]:
    """Return n when the arouter label ends with -Ln; otherwise None."""
    m = _LABEL_DEPTH_RE.search(str(session_name or "").strip())
    if not m:
        return None
    return int(m.group(1))
