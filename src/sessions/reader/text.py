import datetime
import re
from typing import Any, List, Optional


def parse_embedded_timestamp(raw_str: str):
    if not raw_str:
        return None
    raw_clean = re.sub(r"\(UTC\)", "", raw_str, flags=re.I).strip()
    try:
        return datetime.datetime.fromisoformat(raw_clean.replace("Z", "+00:00"))
    except Exception:
        pass
    for fmt in (
        "%A, %b %d, %Y, %I:%M %p",
        "%A, %B %d, %Y, %I:%M %p",
        "%a, %b %d, %Y, %I:%M %p",
        "%Y-%m-%d %H:%M:%S",
        "%Y/%m/%d %H:%M:%S",
    ):
        try:
            return datetime.datetime.strptime(raw_clean, fmt).replace(tzinfo=datetime.timezone.utc)
        except Exception:
            pass
    return None

def format_pretty_utc(ms) -> str:
    if not ms:
        return "N/A"
    dt = datetime.datetime.fromtimestamp(ms / 1000, tz=datetime.timezone.utc)
    return dt.strftime("%a, %b %d, %Y · %H:%M:%S UTC") if dt.second > 0 else dt.strftime("%a, %b %d, %Y · %H:%M UTC")

def format_table_clock(ms) -> str:
    """UTC clock for tables/explorer: '23:25'."""
    if not ms:
        return "N/A"
    dt = datetime.datetime.fromtimestamp(ms / 1000, tz=datetime.timezone.utc)
    return dt.strftime("%H:%M")

def format_table_utc(ms) -> str:
    """Compact UTC date for tables/explorer: \"Oct 27 '26\"."""
    if not ms:
        return "N/A"
    dt = datetime.datetime.fromtimestamp(ms / 1000, tz=datetime.timezone.utc)
    return dt.strftime("%b %d")

def display_model(model: str) -> str:
    """Normalize Cursor's 'default' dispatch label to arouter's 'auto'."""
    raw = (model or "-").strip()
    return "auto" if raw.lower() == "default" else raw

def _is_tool_block(block: Any) -> bool:
    if not isinstance(block, dict):
        return False
    btype = str(block.get("type") or "")
    if btype in ("tool_use", "tool_call", "tool_result"):
        return True
    return "input" in block and isinstance(block.get("name"), str)

def _looks_like_tool_payload(text: str) -> bool:
    head = (text or "").lstrip()[:240]
    if not head:
        return False
    if re.search(r"['\"]type['\"]\s*:\s*['\"]tool_use['\"]", head):
        return True
    return head.startswith("{") and "tool_use" in head

def clean_text(raw) -> str:
    while isinstance(raw, (dict, list)):
        if isinstance(raw, dict):
            if _is_tool_block(raw):
                raw = ""
                break
            raw = raw.get("content", raw.get("text", raw.get("message", "")))
        elif isinstance(raw, list):
            bits: List[str] = []
            for b in raw:
                if _is_tool_block(b):
                    continue
                if isinstance(b, dict):
                    piece = b.get("text", b.get("content", ""))
                    if isinstance(piece, str) and piece.strip():
                        bits.append(piece)
                elif isinstance(b, str) and b.strip():
                    bits.append(b)
            raw = "\n".join(bits)
    raw = str(raw or "")
    raw = re.sub(r"<timestamp>.*?</timestamp>", "", raw, flags=re.DOTALL)
    raw = re.sub(r"</?user_query>", "", raw)
    if "Context / Input:" in raw:
        raw = raw.split("Context / Input:")[0]
    return raw.strip()
