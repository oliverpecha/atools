from __future__ import annotations
from typing import Any, Dict, Optional
"""Telegram card formatters and TUI chrome strippers for arouter fleet."""


import re
import time
from typing import Callable, List

from fleet.formatting import excerpt as _excerpt

KILL_AUTOCLOSE_S = 8.0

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
    m = _WRAP_QUOTES_RE.match(raw)
    return (m.group(1).strip() if m else raw).strip()


def _md_quote_block(text: str) -> str:
    lines = (text or "—").splitlines() or ["—"]
    return "\n".join(f"> {ln}" if ln.strip() else ">" for ln in lines)


def session_run_seconds(session_name: str) -> float:
    try:
        from router.process import load_session_metadata

        meta = load_session_metadata(session_name) or {}
        start = float(meta.get("start_time") or 0.0)
        if start > 0:
            return max(0.0, time.time() - start)
    except Exception:
        pass
    return 0.0


def format_launch_header(
    session_name: str,
    source: str = "vps",
    *,
    display_label_fn: Callable[[str], str],
) -> str:
    shown = display_label_fn(session_name)
    phone = str(source or "").strip().lower() == "phone"
    origin_bit = "Phone📱" if phone else "VPS ☁️"
    return f"{origin_bit}\n{shown} • started ⚡️"


def format_launch_prompt_body(prompt: str) -> str:
    inner = _strip_wrapping_quotes(prompt)
    quoted = f"“{inner}”" if inner else ""
    if quoted:
        return f"👤\n{quoted}"
    return "👤"


def format_launch_card(
    session_name: str,
    prompt: str,
    source: str = "vps",
    *,
    display_label_fn: Callable[[str], str],
) -> str:
    head = format_launch_header(session_name, source, display_label_fn=display_label_fn)
    body = format_launch_prompt_body(prompt)
    return f"{head}\n──────\n{body}".strip()


def format_vps_followup_card(prompt: str) -> str:
    inner = _strip_wrapping_quotes(prompt)
    quoted = f'"{inner}"' if inner else '""'
    return f"VPS ☁️\n──────\n👤\n{quoted}"


def format_hijacked_card(
    session_name: str,
    elapsed_s: float = 0.0,
    *,
    display_label_fn: Callable[[str], str],
) -> str:
    from core.duration import format_pretty_span

    shown = display_label_fn(session_name)
    span = format_pretty_span(elapsed_s) if elapsed_s > 0 else "its watchdog"
    return (
        f"🏴‍☠️ **{shown}** was hijacked at the end of **{span}**.\n\n"
        "Resume by sending a follow-up message."
    )


def format_kill_autoclose_card() -> str:
    secs = int(KILL_AUTOCLOSE_S)
    return (
        f"⏱ **Auto-close in {secs}s**\n"
        "This topic will be removed unless you resume it."
    )


def format_let_go_autoclose_card() -> str:
    secs = int(KILL_AUTOCLOSE_S)
    return (
        f"💨 **Letting go in {secs}s**\n"
        "This topic will be removed unless you abort."
    )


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
                or _NOISE_ONLY_RE.match(s)
                or _HUD_LINE_RE.match(s)
                or _READY_FOOTER_LINE_RE.match(s)
            ):
                continue
        elif (
            s.startswith("▎")
            or s.startswith("─")
            or s.startswith("→")
            or s.startswith("❯")
            or _NOISE_ONLY_RE.match(s)
            or _TOOL_HEADER_RE.match(s)
            or _TOOL_TRACE_RE.match(s)
            or _ACTIVITY_SUMMARY_RE.match(s)
            or _HUD_LINE_RE.match(s)
            or _READY_FOOTER_LINE_RE.match(s)
        ):
            continue
        buf.append(ln.rstrip())
    if buf:
        chunks.append("\n".join(buf))
    kept = []
    for chunk in chunks:
        head = chunk.lstrip()[:240]
        if _TOOL_PAYLOAD_RE.search(head) or (head.startswith("{") and "tool_use" in head):
            continue
        kept.append(chunk)
    return "\n\n".join(kept).strip()


def is_usable_turn_text(text: str) -> bool:
    """False only for empty leftovers after TUI chrome is stripped."""
    body = strip_tui_chrome_lines(text)
    if not body:
        return False
    return not bool(_READY_FOOTER_LINE_RE.match(body.splitlines()[0].strip()))


def strip_legacy_turn_chrome(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    prev = None
    while prev != raw:
        prev = raw
        raw = _LEGACY_BRACKET_HEADER_RE.sub("", raw)
        raw = _LEGACY_TURN_PREFIX_RE.sub("", raw)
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


def _ready_summary_lines(ready: str) -> List[str]:
    ready_bit = _excerpt(strip_tui_chrome_lines(ready or ""), limit=1200) if ready else ""
    if not ready_bit and ready:
        ready_bit = _excerpt(ready, limit=1200)
    ready_bit = _balance_md_code(ready_bit)
    if ready_bit:
        return ["✅ last ready", _md_quote_block(ready_bit)]
    return ["☑️ no last ready"]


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
    user_bit = _balance_md_code(_strip_wrapping_quotes(_excerpt(user, limit=800))) if user else ""
    parts = [
        format_removal_header(shown, reason, emoji),
        "",
        "👤 last request",
        _md_quote_block(user_bit or "—"),
        "",
        *_ready_summary_lines(ready),
    ]
    return "\n".join(parts).strip()


def format_killed_topic_closed_card(
    session_name: str,
    user: str = "",
    ready: str = "",
    *,
    display_label_fn: Callable[[str], str],
) -> str:
    return _format_removal_recap_card(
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
    return _format_removal_recap_card(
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
    return _format_removal_recap_card(
        session_name,
        f"{hours:.1f}h inactivity",
        "🧹",
        user=user,
        ready=ready,
        display_label_fn=display_label_fn,
    )


def format_removed_inactive_summary_card(
    entries: List[Dict[str, Any]],
    *,
    display_label_fn: Callable[[str], str],
) -> str:
    """Rich General summary card for /remove_inactive_topics."""
    if not entries:
        return "🧹 Removed 0 inactive forum topic(s)."
    blocks: List[str] = [f"🧹 Removed {len(entries)} inactive forum topic(s)."]
    for item in entries:
        sess = str(item.get("session") or "")
        shown = display_label_fn(sess)
        user = str(item.get("user") or "")
        ready = str(item.get("ready") or "")
        user_bit = _balance_md_code(_strip_wrapping_quotes(_excerpt(user, limit=400))) if user else ""
        ready_raw = _excerpt(strip_tui_chrome_lines(ready), limit=600) if ready else ""
        if not ready_raw and ready:
            ready_raw = _excerpt(ready, limit=600)
        ready_bit = _balance_md_code(ready_raw)
        lines = [
            f"`{shown}` •",
            "👤 last request",
            _md_quote_block(user_bit or "—"),
        ]
        if ready_bit:
            lines.extend(["✅ last ready", _md_quote_block(ready_bit)])
        else:
            lines.append("☑️ no last ready")
        blocks.append("\n".join(lines))
    return "\n\n──────\n\n".join(blocks).strip()


def is_max_turns_prompt_text(text: str) -> bool:
    return bool(_MAX_TURNS_PROMPT_RE.search(str(text or "")))


def format_telegram_header(session_name: str, sha: str, mode: str = "turn", in_topic: bool = False) -> str:
    """Visible [session | sha] chrome is never used; identity belongs in the footer / topic tab."""
    del session_name, sha, mode, in_topic
    return ""


def format_turn_message_first(
    answer_text: str,
    status_footer: str,
    header: str = "",
) -> str:
    """Message body with optional header (above) and/or compact status footer (below)."""
    core = strip_legacy_turn_chrome(answer_text or "")
    footer = (status_footer or "").strip()
    head = (header or "").strip()
    parts: List[str] = []
    if head:
        parts.append(f"{head}\n──────")
    if core:
        parts.append(core)
    if footer:
        parts.append(f"──────\n{footer}")
    return "\n\n".join(parts).strip()


def format_params_card(
    session_name: str,
    meta: Optional[Dict[str, Any]] = None,
    sha: str = "",
) -> str:
    m = meta if isinstance(meta, dict) else {}

    def _na(val: Any) -> str:
        s = str(val if val is not None else "").strip()
        return s if s and s != "-" else "n/a"

    raw_model = str(m.get("model") or "").strip()
    provider = str(m.get("provider") or "").strip()
    vendor = str(m.get("vendor") or "").strip()

    model_body = raw_model
    if ":" in model_body:
        pref, rest = model_body.split(":", 1)
        if not provider:
            provider = pref.strip()
        model_body = rest.strip()
    if "/" in model_body:
        v_pref, m_rest = model_body.split("/", 1)
        if not vendor:
            vendor = v_pref.strip()
        if vendor and v_pref.strip().lower() == vendor.lower():
            model_body = m_rest.strip()

    if not vendor and provider:
        vendor = provider
    if not provider and vendor:
        provider = vendor

    effort = _na(m.get("reasoning_effort") or m.get("thinking_effort") or m.get("thinking"))
    sess_id = _na(m.get("id") or sha)
    if sess_id != "n/a":
        sess_id = sess_id[:12]
    parent_id = _na(m.get("parent_id"))
    if parent_id != "n/a":
        parent_id = parent_id[:12]

    groups = [
        [
            ("class", _na(m.get("execution_class") or "L0")),
            ("label", _na(m.get("label") or m.get("session") or session_name)),
        ],
        [
            ("tier", _na(m.get("tier"))),
            ("engine", _na(m.get("engine"))),
            ("provider", _na(provider)),
            ("vendor", _na(vendor)),
            ("model", _na(model_body)),
            ("reasoning_effort", effort),
        ],
        [
            ("max_turns", _na(m.get("max_turns"))),
            ("watchdog", _na(m.get("watchdog") or m.get("timeout"))),
            ("kill_grace", _na(m.get("kill_grace"))),
        ],
        [
            ("launch", "resumed" if m.get("resumed_from") else "new"),
            ("status", _na(m.get("status"))),
            ("id", sess_id),
            ("parent_id", parent_id),
            ("cwd", _na(m.get("cwd"))),
        ],
    ]

    blocks = ["\n".join(f"- {k}: `{v}`" for k, v in grp) for grp in groups]
    return "⚙️ Session parameters\n──────\n" + "\n\n".join(blocks)
