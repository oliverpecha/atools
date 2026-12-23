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


_WRAP_QUOTES_RE = re.compile(
    r"^[\s]*[\"“”«»„‟](.+?)[\"“”«»„‟][\s]*$",
    re.S,
)

_MAX_TURNS_PROMPT_RE = re.compile(
    r"I've reached the maximum number of actions I can do without user input\.?\s*Would you like me to continue\?",
    re.I,
)

_LEGACY_TURN_PREFIX_RE = re.compile(
    r"^(?:🟢\s*)?Turn complete[^\n]*swipe-reply[^\n]*\n+",
    re.I,
)

_LEGACY_BRACKET_HEADER_RE = re.compile(
    r"^\[\s*[^|\]]+(?:\s*\|\s*[^\]]+)?\s*\]\s*\n+",
)

_NOISE_ONLY_RE = re.compile(r"^[\s▎▍▌▋▊▉█│┃┤├┌┐└┘─━═•·.]+$")

_TOOL_HEADER_RE = re.compile(
    r"^(?:Edited|Read|Grepped|Globbed|Searched|Listed|Monitored)\s+\S+",
    re.I,
)

_TOOL_TRACE_RE = re.compile(
    r"^(?:"
    r"(?:WebSearch|WebFetch|Read|Grep|Glob|Shell|CallDynamicTool|GetDynamicTools|"
    r"Wrote|StrReplace|Ran(?!\s+into\s+this\s+error\b))\b.*"
    r"|Found\s+\d+\s+references?"
    r")$",
    re.I,
)

_ACTIVITY_SUMMARY_RE = re.compile(
    r"^(?:"
    r"(?:Read|Edited|Grepped|Globbed|Searched|Listed|Monitored)"
    r"(?:,\s*(?:read|edited|grepped|globbed|searched|listed|monitored))+\b.*"
    r"|…?\s*\d+\s+earlier items hidden.*"
    r")$",
    re.I,
)

_HUD_LINE_RE = re.compile(
    r"^(?:"
    r".*\bAuto-review\b.*"
    r"|.*\d+(?:\.\d+)?%\s*·.*"
    r"|.*\d+\s+files?\s+edited.*"
    r"|~\s*"
    r"|Grok\s+[\d.]+\s+\w+.*"
    r"|>\s*Enter to send\s*·\s*Ctrl\+J newline.*"
    r"|Enter to send\s*·\s*Ctrl\+J newline.*"
    r"|[━╌─]+\s+\d+%\s+\d+(?:\.\d+)?[kKmM]?/\d+(?:\.\d+)?[kKmM]?.*"
    r"|⏱\s*\d+[ms].*"
    r")$",
    re.I,
)

_TOOL_PAYLOAD_RE = re.compile(
    r"['\"]type['\"]\s*:\s*['\"]tool_use['\"]",
    re.I,
)

_READY_FOOTER_LINE_RE = re.compile(
    r"^(?:🟢|✅)\s*Ready\b.*·",
    re.I,
)

def _strip_wrapping_quotes(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    m = _cards_facade()._WRAP_QUOTES_RE.match(raw)
    return (m.group(1).strip() if m else raw).strip()

def _md_quote_block(text: str) -> str:
    lines = (text or "—").splitlines() or ["—"]
    return "\n".join(f"> {ln}" if ln.strip() else ">" for ln in lines)

def strip_tui_chrome_lines(text: str, engine: str = "") -> str:
    """Drop tool-diff carets, HUD, activity summaries, and tool_use dumps from a turn body."""
    eng = str(engine or "").strip().lower()
    chunks: List[str] = []
    buf: List[str] = []
    for ln in (text or "").splitlines():
        s = ln.strip()
        if not s:
            if buf:
                chunks.append("\n".join(buf))
                buf = []
            continue
        if eng == "goose":
            if (
                s.startswith("─")
                or _cards_facade()._NOISE_ONLY_RE.match(s)
                or _cards_facade()._HUD_LINE_RE.match(s)
                or _cards_facade()._READY_FOOTER_LINE_RE.match(s)
            ):
                continue
        elif (
            s.startswith("▎")
            or s.startswith("─")
            or s.startswith("→")
            or s.startswith("❯")
            or _cards_facade()._NOISE_ONLY_RE.match(s)
            or _cards_facade()._TOOL_HEADER_RE.match(s)
            or _cards_facade()._TOOL_TRACE_RE.match(s)
            or _cards_facade()._ACTIVITY_SUMMARY_RE.match(s)
            or _cards_facade()._HUD_LINE_RE.match(s)
            or _cards_facade()._READY_FOOTER_LINE_RE.match(s)
        ):
            continue
        buf.append(ln.rstrip())
    if buf:
        chunks.append("\n".join(buf))
    kept = []
    for chunk in chunks:
        head = chunk.lstrip()[:240]
        if _cards_facade()._TOOL_PAYLOAD_RE.search(head) or (head.startswith("{") and "tool_use" in head):
            continue
        kept.append(chunk)
    return "\n\n".join(kept).strip()

def is_usable_turn_text(text: str) -> bool:
    """False only for empty leftovers after TUI chrome is stripped."""
    body = _cards_facade().strip_tui_chrome_lines(text)
    if not body:
        return False
    return not bool(_cards_facade()._READY_FOOTER_LINE_RE.match(body.splitlines()[0].strip()))

def strip_legacy_turn_chrome(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    prev = None
    while prev != raw:
        prev = raw
        raw = _cards_facade()._LEGACY_BRACKET_HEADER_RE.sub("", raw)
        raw = _cards_facade()._LEGACY_TURN_PREFIX_RE.sub("", raw)
        raw = raw.strip()
    return raw

def _balance_md_code(text: str) -> str:
    """Ensure middle-truncated excerpts never leave unbalanced ``` or ` spans."""
    if not text:
        return text
    out = text
    # Close unbalanced fenced code blocks first
    if out.count("```") % 2 == 1:
        out = out.rstrip() + "\n```"
    # Balance inline backticks outside fenced blocks
    parts = out.split("```")
    for i in range(0, len(parts), 2):
        if parts[i].count("`") % 2 == 1:
            parts[i] = parts[i].replace("`", "'")
    return "```".join(parts)

def is_max_turns_prompt_text(text: str) -> bool:
    return bool(_cards_facade()._MAX_TURNS_PROMPT_RE.search(str(text or "")))
