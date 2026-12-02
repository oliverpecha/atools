"""Watchdog duration parsing shared by arouter and asessions.

Matches bin/arouter parse_duration:
  bare integer -> minutes
  Ns / Nm / Nh / Nd (optional fractional for the single-unit form)
  combined 1h30m -> total seconds
  0 / off -> watchdog disabled
"""

from __future__ import annotations

import re
import time

_SINGLE_UNIT = re.compile(r"^[0-9]+(\.[0-9]+)?[smhd]$")
_BARE_INT = re.compile(r"^[0-9]+$")


def parse_duration(raw: str) -> str:
    s = (raw or "").strip().lower()
    if s in ("0", "off"):
        return "off"
    if not s:
        raise ValueError("empty duration")
    if _BARE_INT.fullmatch(s):
        return f"{s}m"
    if _SINGLE_UNIT.fullmatch(s):
        return s
    total = 0
    matched = False
    for unit, mul in (("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        m = re.search(rf"([0-9]+){unit}", s)
        if m:
            total += int(m.group(1)) * mul
            matched = True
    if matched:
        return f"{total}s"
    return s


_UNIT1_W = 3
_UNIT2_W = 3
DURATION_CELL_W = _UNIT1_W + 1 + _UNIT2_W  # 7: " 2h 00m" / " 5m 12s"


def duration_unit_pair(seconds: float) -> tuple[str, str]:
    """Biggest two units: (days, hours) | (hours, min) | (min, sec) | (sec, '')."""
    secs = int(max(0, seconds))
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, s = divmod(rem, 60)
    if days > 0:
        return f"{days}d", f"{hours}h"
    if hours > 0:
        return f"{hours}h", f"{minutes:02d}m"
    if minutes > 0:
        return f"{minutes}m", f"{s:02d}s"
    return f"{s}s", ""


def duration_shows_seconds(seconds: float) -> bool:
    """True when the visible second unit is seconds (duration under 1 hour)."""
    a, b = duration_unit_pair(seconds)
    return a.endswith("s") or b.endswith("s")


def format_two_col_duration(seconds: float) -> str:
    """Fixed two-unit columns for explorer elapsed/left (always 7 visible cols)."""
    a, b = duration_unit_pair(seconds)
    return f"{a:>{_UNIT1_W}} {b:<{_UNIT2_W}}"


def format_duration_cell(raw: str) -> str:
    """Pad an already-formatted two-unit string (or now/dash) into fixed columns."""
    text = (raw or "").strip()
    if not text or text in ("-", "—", "N/A"):
        return f"{'—':>{_UNIT1_W}} {'':<{_UNIT2_W}}"
    if text.lower() == "now":
        return f"{'now':>{_UNIT1_W}} {'':<{_UNIT2_W}}"
    parts = text.split()
    a = parts[0] if parts else "—"
    b = parts[1] if len(parts) > 1 else ""
    return f"{a:>{_UNIT1_W}} {b:<{_UNIT2_W}}"


def format_compact_duration(seconds: float) -> str:
    """Two-unit wall clock: min+sec, hours+min, or days+hours."""
    a, b = duration_unit_pair(seconds)
    return f"{a} {b}".strip()


def format_pretty_span(seconds: float) -> str:
    """Human span: 45s, 1m 30s, 1h 20m, 2d 3h. Never 80m."""
    secs = int(max(0, float(seconds or 0)))
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, s = divmod(rem, 60)
    if days:
        return f"{days}d {hours}h" if hours else f"{days}d"
    if hours:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    if minutes:
        return f"{minutes}m {s}s" if s else f"{minutes}m"
    return f"{secs}s"


def format_live_duration(seconds: float) -> str:
    """Active elapsed/left: two units, fixed columns."""
    return format_two_col_duration(seconds)


def duration_to_seconds(raw: str) -> int | None:
    """Watchdog string to seconds. None if off/invalid."""
    try:
        parsed = parse_duration(raw)
    except ValueError:
        return None
    if parsed in ("off", "0"):
        return None
    m = _SINGLE_UNIT.fullmatch(parsed)
    if m:
        n = float(m.group(0)[:-1])
        unit = m.group(0)[-1]
        return int(n * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit])
    if parsed.isdigit():
        return int(parsed)
    return None


def format_until_clock(start_ts: float, watchdog: str, now: float | None = None) -> str:
    """Time left on a watchdog using two compact units, or empty if there is no timer."""
    secs = duration_to_seconds(watchdog)
    if not secs:
        return ""
    deadline = float(start_ts) + secs
    current = time.time() if now is None else now
    remaining = deadline - current
    if remaining <= 0:
        return "now"
    return format_compact_duration(remaining)
