from __future__ import annotations
from typing import Any, Dict, Optional
"""Telegram card formatters and TUI chrome strippers for arouter fleet."""


import re
import time
from typing import Callable, List

from fleet.formatting import excerpt as _excerpt

from fleet.timeouts import DEFAULT_TIMEOUTS as _FLEET_TIMEOUTS, load_fleet_timeouts

KILL_AUTOCLOSE_S = _FLEET_TIMEOUTS.kill_autoclose_s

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


def _split_thought_heading_and_body(text: str) -> tuple[str, str]:
    raw = (text or "").strip()
    if not raw:
        return "", ""
    lines = [ln.rstrip() for ln in raw.splitlines()]
    first = lines[0].strip()
    m = re.match(r"^\*\*(.+?)\*\*\s*(.*)$", first)
    if m:
        title = m.group(1).strip()
        rest_first = m.group(2).strip()
        body_lines = ([rest_first] if rest_first else []) + lines[1:]
        return title, "\n".join(body_lines).strip()
    if len(lines) > 1 and len(first) <= 72 and not first.endswith((".", "!", "?", ":")):
        return first, "\n".join(lines[1:]).strip()
    return "", raw


def format_thinking_card_body(thought_text: str, limit: int = 900) -> str:
    """Format a native model thinking block cleanly for a silent Telegram card."""
    raw = (thought_text or "").strip()
    if not raw:
        return ""
    title, body = _split_thought_heading_and_body(raw)
    if title and body:
        clipped = _excerpt(body, limit=max(120, limit - len(title) - 16))
        return f"**{title}**\n{_md_quote_block(clipped)}"
    clipped = _excerpt(body or title, limit=limit)
    return _md_quote_block(clipped)


def _compact_thought_step(text: str, body_limit: int = 165) -> str:
    title, body = _split_thought_heading_and_body(text)
    flat_body = re.sub(r"\s+", " ", (body or "").strip())
    if len(flat_body) > body_limit:
        flat_body = flat_body[: body_limit - 1].rstrip() + "…"
    if title and flat_body:
        return f"**{title}** — {flat_body}"
    if title:
        return f"**{title}**"
    flat = re.sub(r"\s+", " ", (text or "").strip())
    if len(flat) > body_limit:
        flat = flat[: body_limit - 1].rstrip() + "…"
    return flat


def format_approval_reasoning_section(
    turn_thoughts: Optional[List[str]] = None,
    prev_turn_thoughts: Optional[List[str]] = None,
    *,
    already_emitted_count: int = 0,
    thoughts_enabled: bool = False,
) -> str:
    """Build a scannable, non-redundant reasoning block for approval & max-turns cards."""
    cur = [str(t or "").strip() for t in (turn_thoughts or []) if str(t or "").strip()]
    prev = [str(t or "").strip() for t in (prev_turn_thoughts or []) if str(t or "").strip()]

    if thoughts_enabled:
        unemitted = cur[max(0, int(already_emitted_count)) :]
        if not unemitted:
            return ""
        latest = _compact_thought_step(unemitted[-1], body_limit=220)
        return f"──────\n💭 **Latest thought**\n{_md_quote_block(latest)}"

    quote_lines: List[str] = []
    used_prev = False
    if len(cur) < 2 and prev:
        used_prev = True
        tail_prev = prev[-2:]
        quote_lines.append("↩️ _Prior turn context:_")
        for p_item in tail_prev:
            quote_lines.append(f"• {_compact_thought_step(p_item, body_limit=140)}")
        if cur:
            quote_lines.append("")

    if cur:
        total = len(cur)
        if total <= 4:
            for idx, item in enumerate(cur, 1):
                quote_lines.append(f"{idx}. {_compact_thought_step(item)}")
        else:
            skipped = total - 4
            quote_lines.append(f"1. {_compact_thought_step(cur[0])}")
            quote_lines.append(f"… _({skipped} earlier step{'s' if skipped != 1 else ''} omitted)_ …")
            for offset, item in enumerate(cur[-3:], total - 2):
                quote_lines.append(f"{offset}. {_compact_thought_step(item)}")

    if not quote_lines:
        return ""

    step_n = len(cur)
    if step_n > 0 and used_prev:
        meta = f"{step_n} step{'s' if step_n != 1 else ''} + prior turn"
    elif step_n > 0:
        meta = f"{step_n} step{'s' if step_n != 1 else ''}"
    else:
        meta = "prior turn"
    body = "\n".join(quote_lines)
    hint = " · tap to expand" if len(body) > 280 else ""
    return f"──────\n💭 **Agent Reasoning** _({meta}{hint})_\n{_md_quote_block(body)}"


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


def _effective_kill_autoclose_s() -> float:
    if KILL_AUTOCLOSE_S != _FLEET_TIMEOUTS.kill_autoclose_s:
        return float(KILL_AUTOCLOSE_S)
    return float(load_fleet_timeouts().kill_autoclose_s)


def format_kill_autoclose_card(
    remaining_s: Optional[float] = None,
    total_s: Optional[float] = None,
) -> str:
    tot = _effective_kill_autoclose_s() if total_s is None else max(1.0, float(total_s))
    rem = tot if remaining_s is None else max(0.0, float(remaining_s))
    bar = format_autoclose_bar(rem, tot)
    return (
        f"⏱ **Auto-close in {int(round(rem))}s**\n"
        f"{bar}\n"
        "This topic will be removed unless you resume it."
    )


def format_let_go_autoclose_card(
    remaining_s: Optional[float] = None,
    total_s: Optional[float] = None,
) -> str:
    tot = _effective_kill_autoclose_s() if total_s is None else max(1.0, float(total_s))
    rem = tot if remaining_s is None else max(0.0, float(remaining_s))
    bar = format_autoclose_bar(rem, tot)
    return (
        f"💨 **Letting go in {int(round(rem))}s**\n"
        f"{bar}\n"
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


def _format_removed_inactive_entry_block(
    item: Dict[str, Any],
    *,
    display_label_fn: Callable[[str], str],
) -> str:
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
    return "\n".join(lines)


def format_removed_inactive_summary_chunks(
    entries: List[Dict[str, Any]],
    *,
    display_label_fn: Callable[[str], str],
    max_chars: int = 3200,
) -> List[str]:
    """Build topic-boundary-safe General recap chunks for /remove_inactive_topics."""
    if not entries:
        return ["No inactive topics to remove."]
    header = f"🧹 Removed {len(entries)} inactive forum topic(s)."
    sep = "\n\n──────\n\n"
    chunks: List[str] = []
    current = header
    for item in entries:
        block = _format_removed_inactive_entry_block(item, display_label_fn=display_label_fn)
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
        format_removed_inactive_summary_chunks(
            entries,
            display_label_fn=display_label_fn,
            max_chars=1_000_000,
        )
    )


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

    effort = _na(m.get("thinking") or m.get("thinking_effort") or m.get("reasoning_effort"))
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


def format_autoclose_bar(remaining_s: float, total_s: float = KILL_AUTOCLOSE_S, width: int = 8) -> str:
    """Render a shrinking progress bar for topic auto-close countdowns."""
    tot = max(1.0, float(total_s or KILL_AUTOCLOSE_S))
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
    bar = format_autoclose_bar(remaining_s, total_s, width=width)
    return f"{(body_text or '').rstrip()}\n\n──────\n⏱ Auto-close · {bar}"


def format_general_readme_card() -> str:
    """Brief #General guide card for operating arouter fleet from Telegram."""
    return (
        "#General Guide 🧭\n"
        "──────\n"
        "- **📚 readme**:\n"
        "How fleet works simply.\n"
        "\n"
        "- **⚙️ options**:\n"
        "Fleet control and actions.\n"
        "\n"
        "- **📋 sessions**:\n"
        "Browse and resume sessions (or `/sessions`).\n"
        "\n"
        "- **⚡ start**:\n"
        "Opens a new topic and runs a session for agent communication (or run `/cheap`, `/balanced`, `/smart <prompt>`)."
    )


def format_general_wiki_card() -> str:
    """Topics card explaining forum topics and their tab status chips."""
    return (
        "Topics 🗂️\n"
        "Each forum topic represents one agent session; reply inside it to send live follow-ups or auto-resume.\n"
        "──────\n"
        "- ⚡️ created:\n"
        "session just launched.\n"
        "\n"
        "- ☕️ vibing:\n"
        "agent is working.\n"
        "\n"
        "- ✅ ready:\n"
        "turn complete, awaiting follow-up.\n"
        "\n"
        "- 🏁 Finished:\n"
        "session exited cleanly.\n"
        "\n"
        "- ⭐️ starred:\n"
        "preserves from timed hijack & removals.\n"
        "\n"
        "- 🏴‍☠️ Hijacked:\n"
        "session stopped by watchdog timeout.\n"
        "\n"
        "- 🧹 Removed:\n"
        "auto-removed after an inactive period.\n"
        "\n"
        "- ‼️ Killed:\n"
        "manually terminated session.\n"
        "\n"
        "- 📣 Reopened:\n"
        "resumed from history or a removal.\n"
        "\n"
        "- 🪪 Approvals:\n"
        "waiting for your confirmation.\n"
        "\n"
        "- ❗️ errors:\n"
        "engine or API errors."
    )


def format_general_engines_card() -> str:
    """Engines card explaining available agent runtimes."""
    return (
        "🛠️ Engines\n"
        "Choose which agent runtime executes your session.\n"
        "──────\n"
        "- ➤ Cursor:\n"
        "native Cursor agent CLI with fast code editing and free-tier `auto` routing.\n"
        "\n"
        "- 🦆 Goose:\n"
        "flexible open-source agent runtime supporting NVIDIA, Google Gemini, and OpenRouter models."
    )


def format_general_tiers_card() -> str:
    """Tiers card explaining model quality/speed tiers."""
    return (
        "Tiers 🤖\n"
        "Tiers map your prompt to the configured model for speed, cost, and reasoning depth.\n"
        "──────\n"
        "- ✨ auto:\n"
        "lets the engine pick the best available default model automatically.\n"
        "\n"
        "- 🏷 cheap:\n"
        "fastest, lowest-cost model for quick questions and routine tasks.\n"
        "\n"
        "- 🎯 balanced:\n"
        "everyday coding and analysis with solid reasoning.\n"
        "\n"
        "- 💡 smart:\n"
        "highest-capability model for complex architecture and debugging."
    )


def format_general_sessions_guide_card() -> str:
    """Sessions card explaining the /sessions picker sections."""
    return (
        "Sessions 📋\n"
        "Tap a number to open — or `/sessions label`\n"
        "──────\n"
        "- 📜 Inactive sessions:\n"
        "completed or stopped sessions from history; tap a number to resume.\n"
        "\n"
        "- 🟢 Active sessions:\n"
        "currently running top-level sessions; tap a number to jump into their topic.\n"
        "\n"
        "- 🧩 Subsessions:\n"
        "active worker subsessions (`-L2`), hidden by default until you manually attach."
    )


def format_general_modes_card() -> str:
    """Modes card explaining budget modes and their engine/model mappings."""
    try:
        from router.config import load_modes_config

        modes = load_modes_config()
    except Exception:
        modes = {
            "zero": {"label": "🆓 zero mode", "engine": "goose", "model": "nvidia:mistralai/mistral-large-4-1t-a52b", "description": "Free NVIDIA Mistral on Goose"},
            "pennies": {"label": "🪙 pennies mode", "engine": "cursor", "model": "auto", "description": "Cursor auto low-cost routing"},
            "drink": {"label": "🥤 drink mode", "engine": "cursor", "model": "cursor-grok-4.6-medium", "description": "Cursor Grok 4.6 balanced coding"},
            "lunch": {"label": "🌮 lunch mode", "engine": "goose", "model": "gemini-3.8-flash", "description": "Goose Gemini Neon smart reasoning"},
            "expert": {"label": "🎓 expert mode", "engine": "", "model": "", "description": "Manual engine & tier selection"},
        }
    lines = [
        "Modes 🎨",
        "Modes pair a budget level with a concrete engine and model.",
        "──────",
    ]
    for key in ("zero", "pennies", "drink", "lunch", "expert"):
        m = modes.get(key)
        if not m:
            continue
        lbl = str(m.get("label") or key)
        eng = str(m.get("engine") or "").strip()
        mod = str(m.get("model") or "").strip()
        desc = str(m.get("description") or "").strip()
        detail = f"`{eng}/{mod}`" if (eng and mod) else "manual engine & tier"
        lines.append(f"- {lbl}: {detail}" + (f" — {desc}" if desc else ""))
    return "\n".join(lines)


def format_general_expert_card() -> str:
    """Expert README explaining manual wizard flow, slash parser, and launch flags."""
    return (
        "Expert 🎓\n"
        "Start sessions manually via the wizard or slash-command parser.\n"
        "──────\n"
        "- 🧙 Wizard (`⚡ start` → `🎓 expert mode`):\n"
        "pick **engine** → **tier** → send a custom **label** (or tap `⏭️ skip`), then enter your prompt inside the new topic.\n"
        "\n"
        "- ⌨️ Slash parser (`/cheap`, `/balanced`, `/smart` or `/acheap`, `/abalanced`, `/asmart`):\n"
        "parses shell-style args and auto-normalizes mobile smart quotes (`“…”`) and em-dashes (`—label` → `--label`).\n"
        "\n"
        "- 🚩 Launch flags:\n"
        "  • `--label <name>` (or `--name`): custom topic/session label\n"
        "  • `--engine <cursor|goose>`: override default engine\n"
        "  • `--model <id>`: pin a specific model\n"
        "\n"
        "- 💡 Example:\n"
        '`/acheap --label api-fix --engine goose "check auth middleware"`'
    )


def format_general_options_card() -> str:
    """#General Fleet Options card."""
    return (
        "Options ⚙️\n"
        "Manage `#General` and clean up forum topics across your fleet.\n"
        "──────\n"
        "- 🧽 clear General:\n"
        "clears tracked messages here and reposts the Guide.\n"
        "\n"
        "- 🧹 remove inactive topics:\n"
        "removes unstarred topics (ready or finished).\n"
        "\n"
        "- 🗑 remove all topics:\n"
        "removes every session topic in this group."
    )
