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


def _split_thought_heading_and_body(text: str) -> tuple[str, str]:
    raw = (text or "").strip()
    if not raw:
        return "", ""
    lines = [ln.rstrip() for ln in raw.splitlines()]
    first = lines[0].strip()
    m = _cards_facade().re.match(r"^\*\*(.+?)\*\*\s*(.*)$", first)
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
    title, body = _cards_facade()._split_thought_heading_and_body(raw)
    if title and body:
        clipped = _cards_facade()._excerpt(body, limit=max(120, limit - len(title) - 16))
        return f"**{title}**\n{_cards_facade()._md_quote_block(clipped)}"
    clipped = _cards_facade()._excerpt(body or title, limit=limit)
    return _cards_facade()._md_quote_block(clipped)

def _compact_thought_step(text: str, body_limit: int = 165) -> str:
    title, body = _cards_facade()._split_thought_heading_and_body(text)
    flat_body = _cards_facade().re.sub(r"\s+", " ", (body or "").strip())
    if len(flat_body) > body_limit:
        flat_body = flat_body[: body_limit - 1].rstrip() + "…"
    if title and flat_body:
        return f"**{title}** — {flat_body}"
    if title:
        return f"**{title}**"
    flat = _cards_facade().re.sub(r"\s+", " ", (text or "").strip())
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
        latest = _cards_facade()._compact_thought_step(unemitted[-1], body_limit=220)
        return f"──────\n💭 **Latest thought**\n{_cards_facade()._md_quote_block(latest)}"

    quote_lines: List[str] = []
    used_prev = False
    if len(cur) < 2 and prev:
        used_prev = True
        tail_prev = prev[-2:]
        quote_lines.append("↩️ _Prior turn context:_")
        for p_item in tail_prev:
            quote_lines.append(f"• {_cards_facade()._compact_thought_step(p_item, body_limit=140)}")
        if cur:
            quote_lines.append("")

    if cur:
        total = len(cur)
        if total <= 4:
            for idx, item in enumerate(cur, 1):
                quote_lines.append(f"{idx}. {_cards_facade()._compact_thought_step(item)}")
        else:
            skipped = total - 4
            quote_lines.append(f"1. {_cards_facade()._compact_thought_step(cur[0])}")
            quote_lines.append(f"… _({skipped} earlier step{'s' if skipped != 1 else ''} omitted)_ …")
            for offset, item in enumerate(cur[-3:], total - 2):
                quote_lines.append(f"{offset}. {_cards_facade()._compact_thought_step(item)}")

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
    return f"──────\n💭 **Agent Reasoning** _({meta}{hint})_\n{_cards_facade()._md_quote_block(body)}"

def session_run_seconds(session_name: str) -> float:
    try:
        from router.process import load_session_metadata

        meta = load_session_metadata(session_name) or {}
        start = float(meta.get("start_time") or 0.0)
        if start > 0:
            return max(0.0, _cards_facade().time.time() - start)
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
    inner = _cards_facade()._strip_wrapping_quotes(prompt)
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
    head = _cards_facade().format_launch_header(session_name, source, display_label_fn=display_label_fn)
    body = _cards_facade().format_launch_prompt_body(prompt)
    return f"{head}\n──────\n{body}".strip()

def format_vps_followup_card(prompt: str) -> str:
    inner = _cards_facade()._strip_wrapping_quotes(prompt)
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

def _ready_summary_lines(ready: str) -> List[str]:
    ready_bit = _cards_facade()._excerpt(_cards_facade().strip_tui_chrome_lines(ready or ""), limit=1200) if ready else ""
    if not ready_bit and ready:
        ready_bit = _cards_facade()._excerpt(ready, limit=1200)
    ready_bit = _cards_facade()._balance_md_code(ready_bit)
    if ready_bit:
        return ["✅ last ready", _cards_facade()._md_quote_block(ready_bit)]
    return ["☑️ no last ready"]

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
    core = _cards_facade().strip_legacy_turn_chrome(answer_text or "")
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
            ("type", "one-shot run" if m.get("single_shot") else "session"),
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
