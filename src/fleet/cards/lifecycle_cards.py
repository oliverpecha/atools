from __future__ import annotations
from typing import Any, Dict, Optional
import re
import time
from typing import Callable, List
from fleet.formatting import excerpt as _excerpt
from fleet.timeouts import DEFAULT_TIMEOUTS as _FLEET_TIMEOUTS, load_fleet_timeouts
import sys

def _cards_facade():
    mod = sys.modules.get("fleet.cards")
    if mod is None:
        import fleet.cards as mod
    return mod


KILL_AUTOCLOSE_S = _FLEET_TIMEOUTS.kill_autoclose_s

def _effective_kill_autoclose_s() -> float:
    if _cards_facade().KILL_AUTOCLOSE_S != _cards_facade()._FLEET_TIMEOUTS.kill_autoclose_s:
        return float(_cards_facade().KILL_AUTOCLOSE_S)
    return float(_cards_facade().load_fleet_timeouts().kill_autoclose_s)

def format_kill_autoclose_card(
    remaining_s: Optional[float] = None,
    total_s: Optional[float] = None,
) -> str:
    tot = _cards_facade()._effective_kill_autoclose_s() if total_s is None else max(1.0, float(total_s))
    rem = tot if remaining_s is None else max(0.0, float(remaining_s))
    bar = _cards_facade().format_autoclose_bar(rem, tot)
    return (
        f"⏱ **Auto-close in {int(round(rem))}s**\n"
        f"{bar}\n"
        "This topic will be removed unless you resume it."
    )

def format_let_go_autoclose_card(
    remaining_s: Optional[float] = None,
    total_s: Optional[float] = None,
) -> str:
    tot = _cards_facade()._effective_kill_autoclose_s() if total_s is None else max(1.0, float(total_s))
    rem = tot if remaining_s is None else max(0.0, float(remaining_s))
    bar = _cards_facade().format_autoclose_bar(rem, tot)
    return (
        f"💨 **Letting go in {int(round(rem))}s**\n"
        f"{bar}\n"
        "This topic will be removed unless you abort."
    )

def format_removal_header(shown: str, reason: str, emoji: str) -> str:
    """Standardized 2-line header for all topic removal cards."""
    return f"`{shown}` •\nremoved after {reason} {emoji}"

def _format_removal_recap_card(
    session_name: str,
    reason: str,
    emoji: str,
    user: str = "",
    ready: str = "",
    *,
    display_label_fn: Callable[[str], str],
) -> str:
    shown = display_label_fn(session_name)
    user_bit = _cards_facade()._balance_md_code(_cards_facade()._strip_wrapping_quotes(_cards_facade()._excerpt(user, limit=800))) if user else ""
    parts = [
        _cards_facade().format_removal_header(shown, reason, emoji),
        "",
        "👤 last request",
        _cards_facade()._md_quote_block(user_bit or "—"),
        "",
        *_cards_facade()._ready_summary_lines(ready),
    ]
    return "\n".join(parts).strip()

def format_killed_topic_closed_card(
    session_name: str,
    user: str = "",
    ready: str = "",
    *,
    display_label_fn: Callable[[str], str],
) -> str:
    return _cards_facade()._format_removal_recap_card(
        session_name,
        "killed",
        "🛑",
        user=user,
        ready=ready,
        display_label_fn=display_label_fn,
    )

def format_let_go_topic_closed_card(
    session_name: str,
    user: str = "",
    ready: str = "",
    *,
    display_label_fn: Callable[[str], str],
) -> str:
    return _cards_facade()._format_removal_recap_card(
        session_name,
        "letting it go",
        "💨",
        user=user,
        ready=ready,
        display_label_fn=display_label_fn,
    )

def format_inactive_topic_purged_card(
    session_name: str,
    user: str = "",
    ready: str = "",
    inactive_seconds: float = 0.0,
    *,
    display_label_fn: Callable[[str], str],
) -> str:
    hours = max(0.0, float(inactive_seconds or 0.0)) / 3600.0
    return _cards_facade()._format_removal_recap_card(
        session_name,
        f"{hours:.1f}h inactivity",
        "🧹",
        user=user,
        ready=ready,
        display_label_fn=display_label_fn,
    )

def _format_removed_inactive_entry_block(
    item: Dict[str, Any],
    *,
    display_label_fn: Callable[[str], str],
) -> str:
    sess = str(item.get("session") or "")
    shown = display_label_fn(sess)
    user = str(item.get("user") or "")
    ready = str(item.get("ready") or "")
    user_bit = _cards_facade()._balance_md_code(_cards_facade()._strip_wrapping_quotes(_cards_facade()._excerpt(user, limit=400))) if user else ""
    ready_raw = _cards_facade()._excerpt(_cards_facade().strip_tui_chrome_lines(ready), limit=600) if ready else ""
    if not ready_raw and ready:
        ready_raw = _cards_facade()._excerpt(ready, limit=600)
    ready_bit = _cards_facade()._balance_md_code(ready_raw)
    lines = [
        f"`{shown}` •",
        "👤 last request",
        _cards_facade()._md_quote_block(user_bit or "—"),
    ]
    if ready_bit:
        lines.extend(["✅ last ready", _cards_facade()._md_quote_block(ready_bit)])
    else:
        lines.append("☑️ no last ready")
    return "\n".join(lines)

def format_removed_inactive_summary_chunks(
    entries: List[Dict[str, Any]],
    *,
    display_label_fn: Callable[[str], str],
    max_chars: int = 3200,
    header: Optional[str] = None,
) -> List[str]:
    """Build topic-boundary-safe General recap chunks for /remove_inactive_topics."""
    if not entries:
        return ["No inactive topics to remove."]
    n = len(entries)
    word = "topic" if n == 1 else "topics"
    if header is None:
        header = f"🧹 Removed {n} inactive forum {word}."
    sep = "\n\n──────\n\n"
    chunks: List[str] = []
    current = header
    for item in entries:
        block = _cards_facade()._format_removed_inactive_entry_block(item, display_label_fn=display_label_fn)
        candidate = f"{current}{sep}{block}" if current else block
        if current and len(candidate) > max_chars:
            chunks.append(current.strip())
            current = block
        else:
            current = candidate
    if current:
        chunks.append(current.strip())
    return chunks

def format_removed_inactive_summary_card(
    entries: List[Dict[str, Any]],
    *,
    display_label_fn: Callable[[str], str],
) -> str:
    """Rich General summary card for /remove_inactive_topics."""
    return "\n\n──────\n\n".join(
        _cards_facade().format_removed_inactive_summary_chunks(
            entries,
            display_label_fn=display_label_fn,
            max_chars=1_000_000,
        )
    )

def format_autoclose_bar(remaining_s: float, total_s: float = KILL_AUTOCLOSE_S, width: int = 8) -> str:
    """Render a shrinking progress bar for topic auto-close countdowns."""
    tot = max(1.0, float(total_s or _cards_facade().KILL_AUTOCLOSE_S))
    rem = max(0.0, min(tot, float(remaining_s)))
    filled = int(round((rem / tot) * width))
    return f"`{'▓' * filled}{'░' * (width - filled)}` {int(round(rem))}s"

def format_ephemeral_card_with_bar(
    body_text: str,
    remaining_s: float,
    total_s: float,
    *,
    width: int = 8,
) -> str:
    """Append a compact auto-close progress bar footer to a transient card."""
    bar = _cards_facade().format_autoclose_bar(remaining_s, total_s, width=width)
    return f"{(body_text or '').rstrip()}\n\n──────\n⏱ Auto-close · {bar}"


def format_removed_all_summary_chunks(
    entries: List[Dict[str, Any]],
    *,
    display_label_fn: Callable[[str], str],
    max_chars: int = 3200,
) -> List[str]:
    """Build topic-boundary-safe General recap chunks for /remove_all_topics."""
    if not entries:
        return ["No forum topics to remove."]
    n = len(entries)
    header = f"🗑️ All {n} {'topic has' if n == 1 else 'topics have'} been removed."
    return format_removed_inactive_summary_chunks(
        entries,
        display_label_fn=display_label_fn,
        max_chars=max_chars,
        header=header,
    )
