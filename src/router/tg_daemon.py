"""arouter fleet daemon: 2s turn watcher + Telegram control plane (WI-TOOLS-18).

Pane scrape still uses bottom-up extraction (WI-TOOLS-17): scan upward from
'-> Add a follow-up', stop at the last tool/diff block, and drop TUI chrome.

WI-TOOLS-18:
1. Mirror CLI/SSH user prompts ('👤 <prompt>') into the session topic.
2. Deduplicate Telegram-typed prompts (react ⚡ / 🔥 instead of echoing).
3. Dedicated Forum Topic icons (⏳ working -> 🟢 ready -> 🏁 finished) and
   typing indicators only inside per-session topics, not the shared chat.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from router.process import (
    get_running_sessions,
    kill_session,
    list_active_tmux_sessions,
    read_exit_code,
)

FLEET_SESSION_NAME = "arouter-fleet"
FLEET_UNIT = "arouter-fleet.service"

_WATCH_STATE: Dict[str, Dict[str, Any]] = {}

_IDLE_HINTS = (
    "follow-up",
    "add a follow-up",
    "auto-review",
    "enter to send",
)

_HEADER_RE = re.compile(r"\[\s*([^|\]]+?)(?:\s*\|\s*([^\]]+?))?\s*\]")
# Footer identity: "🟢 Ready · turn 1 · grok-4.6 · tg-message_edit · 5c8ba4c3"
_FOOTER_ID_RE = re.compile(
    r"·\s*([A-Za-z][A-Za-z0-9._-]{1,80})\s*·\s*([0-9a-fA-F]{7,40})\s*$"
)

_ACTIVITY_SUMMARY_RE = re.compile(
    r"^\s*(?:"
    r"(?:Read|Edited|Grepped|Globbed|Searched|Listed|Monitored)"
    r"(?:,\s*(?:read|edited|grepped|globbed|searched|listed|monitored))+\b.*"
    r"|…?\s*\d+\s+earlier items hidden.*"
    r"|…\s*\d+\s+(?:more|hidden|truncated).*"
    r")$",
    re.I,
)

_CHROME_DROP_RE = re.compile(
    r"^\s*(?:"
    r"Cursor Agent|v\d{4}\.\d+|Tip:|→\s*.*|Auto-review|~/|"
    r"\d+\s+task|Auto\s*·|[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏◐◓◑◒⠠⠛⠰]+|"
    r"▎.*|…\s*truncated.*ctrl\+r.*|…\s*\d+.*hidden.*ctrl\+o.*|"
    r"(?:Edited|Read|Grepped|Globbed|Searched|Monitored)\s+\S+.*|"
    r"\$\s+.*"
    r")$",
    re.I,
)

_TOOL_BOUNDARY_RE = re.compile(
    r"^\s*(?:"
    r"▎|…\s*truncated.*ctrl\+r|…\s*\d+.*hidden.*ctrl\+o|"
    r"(?:Edited|Read|Grepped|Globbed)\s+\S+|Monitored background tasks|"
    r"\$\s+\S+"
    r")",
    re.I,
)
_TOOL_TRACE_RE = re.compile(
    r"^\s*(?:"
    r"(?:WebSearch|WebFetch|Read|Grep|Glob|Shell|CallDynamicTool|GetDynamicTools|"
    r"Wrote|StrReplace|Ran)\b.*"
    r"|Found\s+\d+\s+references?"
    r")$",
    re.I,
)



_APPROVAL_WAIT_RE = re.compile(
    r"waiting for approval|requesting approval|needs your approval|"
    r"approve this|allow this command|allow this tool|blocked until you approve|"
    r"approval required|needs review|"
    r"run this command(?: outside the sandbox)?\?|"
    r"run this mcp tool\?|"
    r"allow this web (?:search|fetch)\?|"
    r"(?:write|read|delete) this file\?|"
    r"proceed with this edit\?|"
    r"switch to .* mode\?|"
    r"sudo authentication required",
    re.I,
)
_APPROVAL_ACTION_RE = re.compile(
    r"run \(once\)|run outside sandbox \(once\)|allow once|"
    r"skip & tell the agent|run everything|"
    r"proceed\s+\(y\)|delete\s+\(y\)|fetch\s+\(y\)|"
    r"allow search\s+\(y\)|reject & propose changes|approve mode switch|"
    r"\(y\)\s*run|\(n\)\s*skip|allow\s*\(y\)|always\s*\(tab\)|reject\s*\(n\)",
    re.I,
)
_APPROVAL_CODEISH_RE = re.compile(
    r"^\s*(?:▎|[+\-]{1,3}\s|@@\s|diff --git|index [0-9a-f]+|"
    r"assert\b|def\s+_|_APPROVAL_|monkeypatch\.|#\s|//\s|\d+:\s)",
    re.I,
)
_APPROVAL_REJECT_RE = re.compile(
    r"user rejected|rejected by user|rejected this (?:command|tool)",
    re.I,
)


_SPINNER_CHARS = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏", "◐", "◓", "◑", "◒")
# Words that appear in assistant *prose* must NOT alone mark the pane busy when
# they sit above an idle → Add a follow-up line (see prose idle test). HUD lines
# are matched separately via _RUNNING_HUD_RE / braille+status.
_ACTIVE_STATUS_WORDS = ("thinking", "generating", "streaming", "working", "running")
# Cursor Agent HUD uses miscellaneous braille spinners (not only the classic set).
_BRAILLE_RE = re.compile(r"[\u2800-\u28FF]")
# Token-count HUDs: "Running 9.16k tokens", "Reading 1.56k tokens", etc.
_RUNNING_HUD_RE = re.compile(
    r"(?:^|\s)(?:Running|Reading|Thinking|Generating|Streaming|Editing|"
    r"Grepping|Searching|Planning|Compacting|Waiting)\s+\d",
    re.I | re.M,
)
_FOLLOWUPS_PANEL_RE = re.compile(
    r"┌─\s*follow-ups|enter steer|↑ select/edit",
    re.I,
)


def _line_has_active_status_word(text: str) -> bool:
    lowered = text.lower()
    return any(re.search(rf"\b{word}\b", lowered) for word in _ACTIVE_STATUS_WORDS)


def _hud_looks_busy(text: str) -> bool:
    """True for Cursor Agent activity HUD (spinners / Running N / follow-ups panel)."""
    blob = text or ""
    if not blob.strip():
        return False
    if _FOLLOWUPS_PANEL_RE.search(blob):
        return True
    if _RUNNING_HUD_RE.search(blob):
        return True
    low_blob = blob.lower()
    if "ctrl+c to interrupt" in low_blob or "esc to interrupt" in low_blob:
        return True
    if any(ch in blob for ch in _SPINNER_CHARS):
        return True
    # Any braille in the HUD tail means an in-flight Agent status line
    # (⠠⠛ Running, ⠰⠳ Grepping, …) — even when the status word is unfamiliar.
    if _BRAILLE_RE.search(blob):
        return True
    return False



def _session_engine(session_name: str) -> str:
    try:
        from router.process import load_session_metadata
        meta = load_session_metadata(session_name) or {}
        eng = str(meta.get("engine") or "").strip().lower()
        if eng:
            return eng
    except Exception:
        pass
    try:
        from router.notify import _session_meta_dir
        p = _session_meta_dir() / f"{session_name}.json"
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return str(data.get("engine") or "").strip().lower()
    except Exception:
        pass
    return ""


def _is_goose_session(session_name: str, pane_text: str = "") -> bool:
    eng = _session_engine(session_name)
    if eng == "goose":
        return True
    if "G O O S E" in (pane_text or "") or "( O)> " in (pane_text or ""):
        return True
    return False


def composer_ready_for_inject(pane_text: str) -> bool:
    """True only for a truly idle empty follow-up box (no steer / no draft / no HUD).

    Cursor often shows → between tools while still in a turn; typing then Enter
    chains the Telegram text into the follow-ups steer list. We only inject when
    the placeholder 'Add a follow-up' is visible and the pane is idle.
    """
    if not pane_looks_idle_at_followup(pane_text):
        return False
    if _FOLLOWUPS_PANEL_RE.search(pane_text or ""):
        return False
    draft = composer_draft_from_pane(pane_text).strip()
    if not draft:
        return True
    return draft.lower() in (
        "add a follow-up",
        "add a follow up",
        "enter to send · ctrl+j newline",
        "enter to send",
    )


def _pane_nonempty_tail(pane_text: str, n: int = 20) -> List[str]:
    lines = [ln.rstrip() for ln in (pane_text or "").splitlines() if ln.strip()]
    return lines[-n:] if lines else []


def _followups_panel_open(pane_text: str) -> bool:
    return bool(_FOLLOWUPS_PANEL_RE.search(pane_text or ""))


def _followup_composer_visible(pane_text: str) -> bool:
    tail = _pane_nonempty_tail(pane_text, 12)
    for ln in tail:
        low = ln.strip().lower()
        if "add a follow-up" in low or "add a follow up" in low:
            return True
        if _is_followup_or_prompt_line(ln):
            # Ensure it's not an approval option line like '→ Run outside sandbox (once) (y)'
            if _APPROVAL_ACTION_RE.search(ln) or _APPROVAL_WAIT_RE.search(ln):
                continue
            return True
    return False


def _approval_overlay_live(pane_text: str) -> bool:
    """True only when a live Cursor DecisionSurface modal is blocking input."""
    if not pane_text:
        return False
    if _followup_composer_visible(pane_text):
        return False
    if "tell the agent what to do instead" in pane_text.lower():
        return False
    tail = [
        ln.strip()
        for ln in _pane_nonempty_tail(pane_text, 24)
        if ln.strip() and not _APPROVAL_CODEISH_RE.match(ln.strip())
    ]
    if not tail:
        return False
    joined = "\n".join(tail)
    if _APPROVAL_REJECT_RE.search(joined):
        return False
    has_wait = any(_APPROVAL_WAIT_RE.search(ln) for ln in tail)
    has_action = any(_APPROVAL_ACTION_RE.search(ln) for ln in tail)
    return bool(has_wait and (has_action or any("auto-review" in ln.lower() or ln.startswith("$ ") for ln in tail))) or bool(has_wait)


def _approval_snippet(pane_text: str) -> str:
    """Extract the command/file preview, title, Auto-review reason, and options from the live overlay."""
    tail = [
        ln.strip()
        for ln in _pane_nonempty_tail(pane_text, 24)
        if ln.strip() and not _APPROVAL_CODEISH_RE.match(ln.strip())
    ]
    if not tail:
        return ""
    title_idx = None
    for idx, ln in enumerate(tail):
        if _APPROVAL_WAIT_RE.search(ln):
            title_idx = idx
            break
    if title_idx is not None:
        start = max(0, title_idx - 3)
        window = [
            ln[:200]
            for ln in tail[start : title_idx + 6]
            if not _RUNNING_HUD_RE.search(ln)
        ]
        return "\n".join(window[:7])
    bits: List[str] = []
    for ln in tail[-12:]:
        if (
            ln.startswith("$ ")
            or "auto-review:" in ln.lower()
            or _APPROVAL_WAIT_RE.search(ln)
            or _APPROVAL_ACTION_RE.search(ln)
        ):
            bits.append(ln[:200])
    return "\n".join(bits[:6])


def _auto_approve_overlays_enabled() -> bool:
    return os.environ.get("ATOOLS_AUTO_APPROVE_OVERLAY", "").strip().lower() in ("1", "true", "yes")


def build_approval_keyboard(session_name: str) -> List[List[Dict[str, str]]]:
    return [
        [
            {"text": "allow (y)", "callback_data": f"appr:y:{session_name}"[:64]},
            {"text": "always (tab)", "callback_data": f"appr:tab:{session_name}"[:64]},
            {"text": "reject (n)", "callback_data": f"appr:n:{session_name}"[:64]},
        ]
    ]


def _is_followup_or_prompt_line(ln: str) -> bool:
    stripped = ln.strip()
    if not stripped:
        return False
    low = stripped.lower()
    # The multi-follow-up *panel* is busy chrome, not an idle composer.
    if "┌─" in stripped and "follow-up" in low:
        return False
    if "enter steer" in low:
        return False
    if "add a follow-up" in low or "follow-up" in low:
        return True
    if _APPROVAL_ACTION_RE.search(stripped) or _APPROVAL_WAIT_RE.search(stripped):
        return False
    lead = stripped.lstrip()
    return (
        lead.startswith("→")
        or lead.startswith("❯")
        or lead.startswith("›")
        or lead.startswith("»")
        or lead.startswith("( O)>")
        or lead.startswith("(O)>")
        or lead == ">"
        or lead.startswith("> ")
        or bool(re.match(r"^>\s*$", stripped))
    )


def pane_looks_idle_at_followup(pane_text: str, engine: str = "") -> bool:
    if not pane_text:
        return False
    if _approval_overlay_live(pane_text):
        return False
    lines = [ln.rstrip() for ln in pane_text.splitlines()]
    nonempty = [ln for ln in lines if ln.strip()]
    if not nonempty:
        return False

    eng = str(engine or "").strip().lower()
    if not eng and ("goose is ready" in pane_text or "__( O)>" in pane_text):
        eng = "goose"

    if eng == "goose":
        # In Goose, once a turn finishes it prints Cost: $... followed by > prompt.
        # Old spinner lines (Ctrl+C to interrupt) remain in scrollback above the answer.
        tail_goose = [ln.strip() for ln in nonempty[-6:]]
        last_ln = tail_goose[-1] if tail_goose else ""
        if _hud_looks_busy(last_ln):
            return False
        def _is_goose_footer(ln: str) -> bool:
            low_l = ln.lower()
            return (
                low_l.startswith("cost:")
                or ln.startswith("⏱")
                or bool(re.match(r"^[━╌─]+\s+\d+%", ln))
            )

        has_cost_footer = any(_is_goose_footer(ln) for ln in tail_goose)
        at_goose_prompt = (
            last_ln in (">", "❯")
            or last_ln.startswith("> ")
            or "enter to send" in last_ln.lower()
            or bool(re.match(r"^>\s*$", last_ln))
        )
        if at_goose_prompt and has_cost_footer:
            # Ensure no spinner line appears AFTER the last turn footer line
            last_cost_idx = max(i for i, ln in enumerate(tail_goose) if _is_goose_footer(ln))
            after_cost = "\n".join(tail_goose[last_cost_idx + 1 :])
            if not _hud_looks_busy(after_cost):
                return True

    # Scan a wide tail for Cursor / default TUI engines: Running / braille HUD often sits *above* the → composer.
    recent = "\n".join(nonempty[-14:])
    if _hud_looks_busy(recent):
        return False

    tail = nonempty[-10:]
    prompt_idx = None
    for idx, ln in enumerate(tail):
        if _is_followup_or_prompt_line(ln):
            prompt_idx = idx

    if prompt_idx is not None:
        hud_below = "\n".join(tail[prompt_idx + 1 :])
        if _line_has_active_status_word(hud_below) or _hud_looks_busy(hud_below):
            return False
        return True

    if _line_has_active_status_word("\n".join(nonempty[-3:])):
        return False

    last_stripped = nonempty[-1].strip()
    last_lstrip = last_stripped.lstrip()
    tail_lower = "\n".join(tail).lower()
    if (
        last_lstrip.startswith("❯")
        or last_lstrip.startswith("›")
        or last_lstrip.startswith("»")
        or last_lstrip.startswith("→")
        or last_lstrip == ">"
        or last_lstrip.startswith("> ")
        or re.match(r"^>\s*$", last_stripped)
    ):
        return True

    for hint in _IDLE_HINTS:
        if hint in tail_lower:
            return True

    for ln in reversed(tail):
        s = ln.strip()
        if s in (">", "❯") or s.startswith("❯") or re.match(r"^>\s*$", s):
            return True

    return False


_PANE_ERROR_LINE_RE = re.compile(
    r"(?i)^(?:"
    r"error:\s+ran into this error:.*"
    r"|error:\s+.*(?:rate limit|spending cap|quota|unauthorized|forbidden|api|timeout|overloaded|connection|failed|credit|billing).*"
    r"|warning:\s+.*(?:add more credits|insufficient credits|out of credits|credit balance|check your account with your provider).*"
    r"|🚨\s*\[(?:ERROR|TIMEOUT)\].*"
    r"|.*(?:Rate limit exceeded|exceeded its monthly spending cap|Quota exceeded|InsufficientQuota|AuthenticationError|PermissionDenied|add more credits|insufficient credits).*"
    r")$"
)
_RATE_LIMIT_RETRYABLE_RE = re.compile(
    r"(?i)(?:temporarily rate-limited|wait before retrying|resource_exhausted|"
    r"429\b|temporarily overloaded|503\b|too many requests)",
)
_HARD_SPEND_CAP_EXHAUSTED_RE = re.compile(
    r"(?i)(?:has exceeded its monthly spending cap|go to ai studio|add more credits|insufficient credits|out of credits|credit balance)",
)
_RATE_LIMIT_BACKOFF_SCHEDULE = (15.0, 30.0, 60.0, 120.0, 180.0)


def _is_retryable_rate_limit_error(text: str) -> bool:
    s = str(text or "")
    if _HARD_SPEND_CAP_EXHAUSTED_RE.search(s):
        return False
    return bool(_RATE_LIMIT_RETRYABLE_RE.search(s))


def extract_pane_error(pane_text: str, prompt: str = "") -> str:
    """Extract engine/API/rate-limit error block from an idle pane after the latest user prompt."""
    if not pane_text:
        return ""
    scoped = _pane_since_prompt(pane_text, prompt) if prompt else pane_text
    lines = [ln.rstrip() for ln in scoped.splitlines()]
    err_lines: List[str] = []
    capturing = False
    for ln in lines:
        s = ln.strip()
        low = s.lower()
        if not s:
            if capturing and err_lines and err_lines[-1] != "":
                err_lines.append("")
            continue
        if (
            s.startswith(">")
            or s.startswith("❯")
            or s.startswith("→")
            or s.startswith("⏱")
            or low.startswith("cost:")
            or bool(re.match(r"^[━╌─]+\s+\d+%", s))
            or "(ctrl+c to interrupt)" in low
        ):
            if capturing:
                break
            continue
        if _PANE_ERROR_LINE_RE.match(s):
            capturing = True
            err_lines.append(s)
            continue
        if capturing:
            if s.startswith("Please retry if you think"):
                err_lines.append(s)
                break
            err_lines.append(s)
    while err_lines and err_lines[-1] == "":
        err_lines.pop()
    if not err_lines:
        return ""
    body = "\n".join(err_lines).strip()
    return f"⚠️ **Engine / API Error**\n\n{body}"


def extract_pane_answer(pane_text: str, prompt: str = "", extra_stops: Optional[List[str]] = None, engine: str = "") -> str:
    if not pane_text:
        return ""
    raw_lines = [ln.rstrip() for ln in pane_text.splitlines()]

    cut_idx = len(raw_lines)
    for idx in range(len(raw_lines) - 1, -1, -1):
        stripped = raw_lines[idx].strip()
        low = stripped.lower()
        if not stripped:
            continue
        if (
            "add a follow-up" in low
            or "ctrl+c to stop" in low
            or "enter to send" in low
            or stripped.startswith("→")
            or stripped.startswith("❯")
            or stripped.startswith(">")
            or stripped.startswith("( O)>")
            or stripped.startswith("⏱")
            or bool(re.match(r"^[━╌─]+\s+\d+%", stripped))
        ):
            cut_idx = idx
            continue
        break
    body_lines = raw_lines[:cut_idx]

    stops = []
    for p in [prompt, *(extra_stops or [])]:
        n = (p or "").strip().lower()
        if n and n not in stops:
            stops.append(n)
    collected_rev: List[str] = []
    seen_prose = False

    for idx in range(len(body_lines) - 1, -1, -1):
        ln = body_lines[idx]
        s = ln.strip()
        if not s:
            if collected_rev and collected_rev[-1] != "":
                collected_rev.append("")
            continue

        if s.startswith("🚀 [") or s.startswith("ℹ️  [arouter]") or set(s) <= {"─", "═", "-"}:
            if seen_prose:
                break
            continue

        # Always stop at this turn's user text so older pane history is not chained in.
        if stops and any(_line_is_user_prompt(s, p) for p in stops):
            break

        if (
            _ACTIVITY_SUMMARY_RE.match(s)
            or _TOOL_BOUNDARY_RE.match(s)
            or _TOOL_TRACE_RE.match(s)
        ):
            if seen_prose:
                break
            continue

        if _CHROME_DROP_RE.match(s) or _ACTIVITY_SUMMARY_RE.match(s) or _TOOL_TRACE_RE.match(s):
            continue

        seen_prose = True
        collected_rev.append(ln)

    cleaned = list(reversed(collected_rev))
    while cleaned and cleaned[0] == "":
        cleaned.pop(0)
    while cleaned and cleaned[-1] == "":
        cleaned.pop()
    return "\n".join(cleaned).strip()


def _line_is_user_prompt(line: str, prompt_norm: str) -> bool:
    if _APPROVAL_ACTION_RE.search(line or '') or _APPROVAL_WAIT_RE.search(line or ''):
        return False
    sl = (line or "").strip().lower()
    sl = re.sub(r"^[→❯›»>\s]+", "", sl).strip()
    pn = (prompt_norm or "").strip().lower()
    if not sl or not pn:
        return False
    if sl == pn:
        return True
    first = pn.splitlines()[0].strip()
    if first and sl == first:
        return True
    last = pn.splitlines()[-1].strip()
    if last and sl == last:
        return True
    if len(sl) >= 24 and (sl in pn or pn.startswith(sl)):
        return True
    return False


def _is_prompt_echo(body: str, prompt: str) -> bool:
    b = (body or "").strip()
    p = (prompt or "").strip()
    if not b or not p:
        return False
    if b == p:
        return True
    last = p.splitlines()[-1].strip()
    if last and b == last:
        return True
    try:
        from router.notify import _prompts_match

        if _prompts_match(b, p):
            return True
    except Exception:
        pass
    return False


def is_usable_turn_text(text: str) -> bool:
    from router.notify import is_usable_turn_text as _usable

    return _usable(text)


def capture_pane(session_name: str) -> str:
    if not session_name or not shutil.which("tmux"):
        return ""
    try:
        res = subprocess.run(
            ["tmux", "capture-pane", "-p", "-J", "-S", "-200", "-t", session_name],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        if res.returncode != 0:
            return ""
        return res.stdout or ""
    except Exception:
        return ""


def fingerprint_turn(telemetry: Optional[Dict[str, Any]]) -> str:
    tel = telemetry or {}
    last_msg = tel.get("last_msg") or ""
    if not isinstance(last_msg, str):
        last_msg = str(last_msg)
    msg_hash = hashlib.sha256(last_msg.encode("utf-8")).hexdigest()[:16] if last_msg else ""
    # Answer text only — tool calls bump assistant_turns and must not emit extra Ready cards.
    try:
        user_turns = int(tel.get("user_turns") or 0)
    except (TypeError, ValueError):
        user_turns = 0
    sha = str(tel.get("sha") or "")
    if user_turns > 0:
        return f"{sha}|u{user_turns}|{msg_hash}"
    return f"{sha}|{msg_hash}"


def _get_telemetry(session: str, engine: str = "") -> Dict[str, Any]:
    try:
        from sessions.reader import get_session_turn_telemetry

        try:
            data = get_session_turn_telemetry(session, engine=engine)
        except TypeError:
            data = get_session_turn_telemetry(session)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _notify_turn(session: str, telemetry: Dict[str, Any]) -> bool:
    try:
        from router.notify import notify_turn_ready

        return bool(notify_turn_ready(session, telemetry))
    except Exception:
        return False


def _mirror_user_prompt(
    session: str,
    user_text: str,
    sha: str = "",
    skip_text: Optional[str] = None,
    launch: Optional[bool] = None,
) -> bool:
    try:
        from router.notify import launch_prompt_already_mirrored, mirror_user_turn_if_needed

        is_launch = launch if launch is not None else (not launch_prompt_already_mirrored(session))
        return bool(
            mirror_user_turn_if_needed(
                session,
                user_text,
                sha=sha,
                skip_text=skip_text,
                launch=bool(is_launch),
            )
        )
    except Exception:
        return False


def _pane_progress_line(pane_text: str) -> str:
    """Short Cursor HUD line (model · % · files)."""
    for ln in reversed((pane_text or "").splitlines()):
        s = ln.strip()
        if not s:
            continue
        if _ACTIVITY_SUMMARY_RE.match(s):
            return s
        if re.search(r"\d+\s+files?\s+edited", s, re.I):
            return re.sub(r"\s*Auto-review.*", "", s, flags=re.I).strip()
        if re.search(r"\d+(?:\.\d+)?%", s) and "·" in s:
            return re.sub(r"\s*Auto-review.*", "", s, flags=re.I).strip()
    return ""


def _pane_chrome_excerpt(pane_text: str, limit: int = 900) -> str:
    """VPS tool log / HUD — not the assistant conclusion."""
    taken: List[str] = []
    in_trace = False
    for ln in (pane_text or "").splitlines():
        raw = ln.rstrip()
        s = raw.strip()
        if not s:
            if in_trace:
                taken.append("")
            continue
        if _TOOL_TRACE_RE.match(s) or _ACTIVITY_SUMMARY_RE.match(s):
            taken.append(raw)
            in_trace = True
            continue
        if in_trace and re.match(r"^\s{6,}\S", ln):
            taken.append(raw)
            continue
        in_trace = False
    hud = _pane_progress_line(pane_text)
    if hud and hud not in "\n".join(taken):
        taken.append(hud)
    body = "\n".join(taken).strip()
    if len(body) > limit:
        body = body[: limit - 1].rstrip() + "…"
    return body


def _transcript_still_writing(telemetry: Dict[str, Any], ts: float, window: float = 4.0) -> bool:
    try:
        mtime = float(telemetry.get("mtime") or 0.0)
    except (TypeError, ValueError):
        return False
    return mtime > 0 and (ts - mtime) < window


def _set_topic_phase(session: str, sess_state: Dict[str, Any], icon: str, suffix: str) -> bool:
    key = f"{icon}|{suffix}"
    if sess_state.get("topic_phase") == key:
        return False
    try:
        from router.notify import dedicated_topic_id, update_forum_topic_status

        if dedicated_topic_id(session) is None:
            return False
        update_forum_topic_status(session, icon=icon, suffix=suffix)
        sess_state["topic_phase"] = key
        return True
    except Exception:
        return False


def _emit_typing(session: str, sess_state: Dict[str, Any], ts: float) -> None:
    """One typing pulse per phase change — not a 5s loop (that hangs the topic)."""
    try:
        from router.notify import dedicated_topic_id, send_chat_action

        if dedicated_topic_id(session) is None:
            return
        if sess_state.get("typed_for_phase") == sess_state.get("topic_phase"):
            return
        send_chat_action(session, action="typing")
        sess_state["typed_for_phase"] = sess_state.get("topic_phase")
        sess_state["last_typing_ts"] = ts
    except Exception:
        pass


_STATUS_PHASE = {
    "pretool": ("💭", "Thinking"),
    "draft": ("✍️", "Draft"),
    "pane": ("🖥", "Pane"),
    "approval": ("🔐", "Approval"),
}


_STATUS_FOOTER = {
    "pretool": ("💭", "Thought"),
}


def _status_footer(kind: str) -> str:
    icon, suffix = _STATUS_FOOTER.get(kind) or _STATUS_PHASE[kind]
    return f"{icon} {suffix}"


def _emit_kind_feedback(session: str, sess_state: Dict[str, Any], ts: float, kind: str) -> None:
    icon, suffix = _STATUS_PHASE[kind]
    if _set_topic_phase(session, sess_state, icon, suffix):
        _emit_typing(session, sess_state, ts)


def _emit_processing_feedback(session: str, sess_state: Dict[str, Any], ts: float) -> None:
    """Topic ⏳ Processing; typing only when we enter this phase."""
    if _set_topic_phase(session, sess_state, "⏳", "Processing"):
        _emit_typing(session, sess_state, ts)


def _plan_excerpt(text: str, limit: int = 900) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    lines = raw.splitlines()
    taken: List[str] = []
    for ln in lines[:10]:
        taken.append(ln)
        body = "\n".join(taken).strip()
        if len(taken) >= 3 and not ln.strip():
            break
        if len(body) >= limit:
            break
    body = "\n".join(taken).strip()
    if len(body) > limit:
        body = body[: limit - 1].rstrip() + "…"
    return body


def _turn_bubbles_from_telemetry(telemetry: Dict[str, Any], user_prompt: str) -> List[str]:
    if telemetry.get("is_error"):
        return []
    last_role = str(telemetry.get("last_role") or "").strip().lower()
    bubbles = telemetry.get("turn_bubbles")
    out: List[str] = []
    if isinstance(bubbles, list):
        for item in bubbles:
            text = str(item or "").strip()
            if text and not _is_prompt_echo(text, user_prompt) and "⚠️ **Engine / API Error**" not in text:
                out.append(text)
        if out:
            return out
    if last_role and last_role != "assistant":
        return []
    trans = str(telemetry.get("last_msg") or "").strip()
    if trans and not _is_prompt_echo(trans, user_prompt) and "⚠️ **Engine / API Error**" not in trans:
        return [trans]
    return []


def _emit_status_card(
    session: str,
    excerpt: str,
    sess_state: Dict[str, Any],
    telemetry: Dict[str, Any],
    kind: str,
    event_id: str,
) -> bool:
    from router.notify import outbox_has, outbox_record, send_telegram, turn_already_notified

    if not excerpt:
        return False
    if outbox_has(session, event_id):
        return False
    tel_fp = {
        "sha": telemetry.get("sha"),
        "last_msg": excerpt,
        "user_turns": telemetry.get("user_turns") or 0,
    }
    if sess_state.get("notified_fp") == fingerprint_turn(tel_fp):
        return False
    if turn_already_notified(session, tel_fp):
        return False
    try:
        ok = send_telegram(
            session,
            str(telemetry.get("sha") or ""),
            excerpt,
            extra={"mode": "status", "footer": _status_footer(kind)},
        )
    except Exception:
        return False
    if ok is False:
        return False
    outbox_record(session, event_id)
    sess_state["last_status_kind"] = kind
    return True


def _emit_plan_status(
    session: str,
    sess_state: Dict[str, Any],
    telemetry: Dict[str, Any],
    user_prompt: str = "",
) -> bool:
    """Pre-tool for the first bubble; Draft only on strict prefix growth. Not Ready."""
    from router.notify import bubble_fingerprint, is_usable_turn_text, strip_tui_chrome_lines, turn_already_notified

    from router.notify import is_max_turns_prompt_text
    bubbles = _turn_bubbles_from_telemetry(telemetry, user_prompt)
    if not bubbles:
        return False
    cleaned: List[str] = []
    for raw in bubbles:
        body = strip_tui_chrome_lines(raw)
        if is_usable_turn_text(body) and not is_max_turns_prompt_text(body):
            cleaned.append(body)
    if not cleaned:
        return False

    sha = str(telemetry.get("sha") or "")
    user_turns = telemetry.get("user_turns") or 0
    posted = False

    if sess_state.get("plan_user_turns") != user_turns:
        sess_state["plan_full"] = ""
        sess_state["plan_text"] = ""
        sess_state.pop("plan_bubble_idx", None)
        sess_state["plan_user_turns"] = user_turns

    first = cleaned[0]
    first_excerpt = _plan_excerpt(first)
    pre_id = f"pretool:{sha}:{user_turns}:{bubble_fingerprint(first_excerpt)}"
    tel_fp = {"sha": sha, "last_msg": first, "user_turns": telemetry.get("user_turns") or 0}
    already_ready = sess_state.get("notified_fp") == fingerprint_turn(tel_fp) or turn_already_notified(
        session, tel_fp
    )
    if len(cleaned) == 1 and not already_ready and sess_state.get("pretool_turn") != user_turns:
        from router.notify import outbox_has

        if outbox_has(session, pre_id):
            sess_state["pretool_turn"] = user_turns
            sess_state.setdefault("plan_full", first)
            sess_state.setdefault("plan_text", first_excerpt)
        elif _emit_status_card(session, first_excerpt, sess_state, telemetry, "pretool", pre_id):
            sess_state["pretool_turn"] = user_turns
            sess_state["plan_full"] = first
            sess_state["plan_text"] = first_excerpt
            posted = True

    active = cleaned[-1]
    cur_idx = len(cleaned) - 1
    prev_idx = sess_state.get("plan_bubble_idx")
    prev_full = str(sess_state.get("plan_full") or "").strip()
    if cur_idx != prev_idx:
        sess_state["plan_bubble_idx"] = cur_idx
        sess_state["plan_full"] = active
        sess_state["plan_text"] = _plan_excerpt(active)
    elif prev_full and active.startswith(prev_full) and len(active) > len(prev_full):
        excerpt = _plan_excerpt(active)
        draft_id = f"draft:{sha}:{user_turns}:{cur_idx}:{bubble_fingerprint(excerpt)}"
        if _emit_status_card(session, excerpt, sess_state, telemetry, "draft", draft_id):
            sess_state["plan_full"] = active
            sess_state["plan_text"] = excerpt
            posted = True
    elif not sess_state.get("plan_full"):
        sess_state["plan_full"] = first
        sess_state["plan_text"] = first_excerpt
    return posted


def _emit_pane_chrome(
    session: str,
    pane_txt: str,
    sess_state: Dict[str, Any],
    telemetry: Dict[str, Any],
) -> bool:
    excerpt = _pane_chrome_excerpt(pane_txt)
    if not excerpt or len(excerpt) < 8:
        return False
    chrome_fp = hashlib.sha256(excerpt.encode("utf-8")).hexdigest()[:16]
    last_ts = float(sess_state.get("last_chrome_ts") or 0.0)
    now = time.time()
    if sess_state.get("chrome_sent_fp") == chrome_fp or (last_ts and (now - last_ts) < 20.0):
        return False
    sess_state["chrome_sent_fp"] = chrome_fp
    sess_state["last_chrome_ts"] = now
    sess_state["last_status_kind"] = "pane"
    try:
        from router.notify import send_telegram

        send_telegram(
            session,
            str(telemetry.get("sha") or ""),
            excerpt,
            extra={"mode": "status", "footer": _status_footer("pane")},
        )
        return True
    except Exception:
        sess_state.pop("chrome_sent_fp", None)
        return False


def _pane_since_prompt(pane_txt: str, prompt: str) -> str:
    """Pane text after the latest follow-up / user line (ignore older history)."""
    pn = (prompt or "").strip().lower()
    lines = (pane_txt or "").splitlines()
    last = -1
    for i, ln in enumerate(lines):
        stripped = ln.strip()
        low = stripped.lower()
        if not stripped:
            continue
        if "add a follow-up" in low or "ctrl+c to stop" in low:
            continue
        if (stripped.startswith("→") or stripped.startswith("❯")) and not (
            _APPROVAL_ACTION_RE.search(stripped) or _APPROVAL_WAIT_RE.search(stripped)
        ):
            last = i
            continue
        if pn and _line_is_user_prompt(ln, pn):
            last = i
    if last < 0:
        return pane_txt or ""
    return "\n".join(lines[last + 1 :])


def _pane_needs_approval(pane_text: str) -> bool:
    return _approval_overlay_live(pane_text)


def _pane_approval_rejected(pane_text: str) -> bool:
    tail = [
        ln.strip()
        for ln in _pane_nonempty_tail(pane_text, 20)
        if ln.strip() and not _APPROVAL_CODEISH_RE.match(ln.strip())
    ]
    return bool(_APPROVAL_REJECT_RE.search("\n".join(tail)))


def _approval_notice_from_event(event: Dict[str, str]) -> str:
    tool = str(event.get("tool") or "").strip()
    kind = str(event.get("kind") or "")
    snippet = str(event.get("snippet") or "").strip()
    if kind == "rejected":
        if tool:
            return f"{tool} was rejected on the VPS. Telegram cannot approve or retry it."
        return "A VPS permission prompt was rejected. Telegram cannot approve or retry it."
    body = "🔐 Waiting on a permission prompt on the VPS — approve or reject below, or reply with instructions to reject & steer:"
    if tool:
        body = f"{body}\n`{tool}`"
    if snippet:
        body = f"{body}\n```\n{snippet}\n```"
    return body


def _approval_events_for_tick(
    pane_txt: str,
    telemetry: Dict[str, Any],
) -> List[Dict[str, str]]:
    from router.notify import bubble_fingerprint

    events: List[Dict[str, str]] = []
    overlay = _approval_overlay_live(pane_txt)
    raw = telemetry.get("approval_events") or []
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            kind = str(item.get("kind") or "")
            if kind == "rejected":
                events.append(
                    {
                        "id": str(item["id"]),
                        "tool": str(item.get("tool") or ""),
                        "kind": "rejected",
                    }
                )
            elif kind == "waiting" and overlay:
                events.append(
                    {
                        "id": str(item["id"]),
                        "tool": str(item.get("tool") or ""),
                        "kind": "waiting",
                        "snippet": _approval_snippet(pane_txt),
                    }
                )
    if overlay and not _pane_approval_rejected(pane_txt):
        pending = str(telemetry.get("latest_pending_tool_id") or "").strip()
        snippet = _approval_snippet(pane_txt)
        if pending and any(ev.get("id") == pending and ev.get("kind") == "waiting" for ev in events):
            pass
        elif pending and not any(ev.get("kind") == "waiting" for ev in events):
            # If pending tool id is explicitly present and not yet in events
            fp = bubble_fingerprint(snippet or "overlay")[:12]
            wait_id = pending if not snippet else f"overlay:{fp}"
            # Preserve legacy pending id when test explicitly tests jsonl tool_id survival without overlay action snippet
            if pending and not any(_APPROVAL_ACTION_RE.search(ln) for ln in _pane_nonempty_tail(pane_txt, 24)):
                wait_id = pending
            events.append(
                {
                    "id": wait_id,
                    "tool": "",
                    "kind": "waiting",
                    "snippet": snippet,
                }
            )
        elif not any(ev.get("kind") == "waiting" for ev in events):
            fp = bubble_fingerprint(snippet or "overlay")[:12]
            wait_id = f"overlay:{fp}"
            events.append(
                {
                    "id": wait_id,
                    "tool": "",
                    "kind": "waiting",
                    "snippet": snippet,
                }
            )
    return events


def _emit_approval_status(
    session: str,
    pane_txt: str,
    sess_state: Dict[str, Any],
    telemetry: Dict[str, Any],
) -> bool:
    from router.notify import bubble_fingerprint, outbox_has, outbox_record, send_telegram

    events = _approval_events_for_tick(pane_txt, telemetry)
    if not events:
        return False
    sha = str(telemetry.get("sha") or "")
    posted = False
    for event in events:
        tool_call_id = str(event.get("id") or "")
        if not tool_call_id:
            continue
        event_id = f"approval:{sha}:{tool_call_id}"
        if outbox_has(session, event_id):
            sess_state["approval_sent"] = event.get("kind")
            continue
        notice = _approval_notice_from_event(event)
        extra: Dict[str, Any] = {"mode": "status", "footer": _status_footer("approval")}
        if event.get("kind") == "waiting":
            extra["keyboard"] = build_approval_keyboard(session)
        try:
            ok = send_telegram(
                session,
                sha,
                notice,
                extra=extra,
            )
        except Exception:
            ok = False
        if ok is False:
            continue
        if isinstance(ok, int) and not isinstance(ok, bool):
            sess_state["approval_msg_id"] = int(ok)
        outbox_record(session, event_id)
        sess_state["approval_sent"] = event.get("kind")
        sess_state["approval_fp"] = bubble_fingerprint(event_id)
        sess_state["last_status_kind"] = "approval"
        sess_state["approval_notice_open"] = True
        posted = True
    return posted


def _busy_tick(
    session: str,
    sess_state: Dict[str, Any],
    telemetry: Dict[str, Any],
    pane_txt: str,
    user_prompt: str,
    ts: float,
) -> None:
    """Working only when we actually post text; otherwise stay on Processing."""
    live_pane = _pane_since_prompt(pane_txt, user_prompt)
    posted = False
    posted = _emit_approval_status(session, live_pane, sess_state, telemetry) or posted
    posted = _emit_plan_status(session, sess_state, telemetry, user_prompt) or posted
    kind = str(sess_state.get("last_status_kind") or "")
    if posted and kind in _STATUS_PHASE:
        _emit_kind_feedback(session, sess_state, ts, kind)
    else:
        _emit_processing_feedback(session, sess_state, ts)


def reconcile_forum_topics(now: Optional[float] = None, state: Optional[dict] = None) -> Dict[str, List[str]]:
    """Sync Forum Topics to asessions: adopt/reopen live, close exited, purge expired."""
    from router.notify import (
        bind_resumed_topic,
        clamp_stale_topic_timestamps,
        close_forum_topic,
        dedicated_topic_id,
        delete_forum_topic,
        get_topic_record,
        load_topics_registry,
        notify_session_finished,
        notify_topic_purged,
        purge_deep_level_topics,
        reopen_forum_topic,
        session_last_activity_ts,
        telegram_transmit_allowed,
        upsert_topic_record,
        _session_meta_dir,
        _topic_path,
        _topic_ttl_seconds,
    )

    ts = time.time() if now is None else float(now)
    result: Dict[str, List[str]] = {"adopted": [], "reopened": [], "closed": [], "purged": []}

    try:
        for name in purge_deep_level_topics():
            result["purged"].append(name)
    except Exception:
        pass

    try:
        sessions = get_running_sessions()
    except Exception:
        sessions = []

    running_names: set[str] = set()
    live_by_name: Dict[str, Dict[str, Any]] = {}
    for entry in sessions:
        if not isinstance(entry, dict):
            continue
        session = str(entry.get("session") or entry.get("name") or "")
        if not session or session == FLEET_SESSION_NAME:
            continue
        running_names.add(session)
        live_by_name[session] = entry

    for session, entry in live_by_name.items():
        if not telegram_transmit_allowed(session):
            continue
        resumed_from = str(entry.get("resumed_from") or "").strip()
        has_file = _topic_path(session).is_file()
        if resumed_from and not has_file:
            try:
                tid = bind_resumed_topic(session, resumed_from)
            except Exception:
                tid = None
            if tid:
                result["adopted"].append(session)
                has_file = True
        rec = get_topic_record(session)
        rec_active = isinstance(rec, dict) and str(rec.get("state") or "") != "purged"
        has_topic = has_file or dedicated_topic_id(session) is not None or rec_active
        if not has_topic:
            continue
        tel: Dict[str, Any] = {}
        try:
            tel = _get_telemetry(session) or {}
        except Exception:
            tel = {}
        sha = str(tel.get("sha") or entry.get("sha") or (rec or {}).get("sha") or "")
        full_id = str(tel.get("full_id") or entry.get("full_id") or (rec or {}).get("full_id") or "")
        prev_state = str((rec or {}).get("state") or "")
        fields: Dict[str, Any] = {"last_active_at": ts, "exit_code": None}
        if sha:
            fields["sha"] = sha
        if full_id:
            fields["full_id"] = full_id
        tid = dedicated_topic_id(session)
        if tid:
            fields["thread_id"] = tid
        if prev_state == "closed":
            try:
                reopen_forum_topic(session)
            except Exception:
                pass
            fields["state"] = "working"
            fields["closed_at"] = None
            result["reopened"].append(session)
        elif prev_state not in ("working", "ready", "error"):
            fields["state"] = "working"
        upsert_topic_record(session, **fields)

    live_tids: set[int] = set()
    for name in running_names:
        rec = get_topic_record(name)
        try:
            if rec:
                live_tids.add(int(rec.get("thread_id") or 0))
        except (TypeError, ValueError):
            pass
        tid = dedicated_topic_id(name)
        if tid:
            live_tids.add(int(tid))
    live_tids.discard(0)

    candidates: set[str] = set()
    reg_topics = load_topics_registry().get("topics") or {}
    meta = _session_meta_dir()
    if meta.is_dir():
        for p in meta.glob("*.tg_topic"):
            cname = p.name[: -len(".tg_topic")]
            crec = reg_topics.get(cname) if isinstance(reg_topics, dict) else None
            if isinstance(crec, dict) and crec.get("state") in ("closed", "purged", "killed", "letting_go"):
                continue
            candidates.add(cname)
    for name, rec in reg_topics.items():
        if isinstance(rec, dict) and rec.get("state") in ("working", "ready"):
            candidates.add(str(rec.get("session") or name))

    for session in sorted(candidates):
        if session == FLEET_SESSION_NAME or session in running_names:
            continue
        rec = clamp_stale_topic_timestamps(session, get_topic_record(session) or {})
        try:
            alias_tid = int(rec.get("thread_id") or 0)
        except (TypeError, ValueError):
            alias_tid = 0
        if not alias_tid:
            tid_file = dedicated_topic_id(session)
            alias_tid = int(tid_file or 0)
        if alias_tid and alias_tid in live_tids:
            continue
        try:
            code = read_exit_code(session)
        except Exception:
            code = None
        try:
            notify_session_finished(session, exit_code=code)
        except Exception:
            pass
        pass  # close_forum_topic permanently disabled
        rec = get_topic_record(session) or {}
        activity = session_last_activity_ts(session)
        closed_at = rec.get("closed_at")
        try:
            closed_f = float(closed_at) if closed_at is not None else 0.0
        except (TypeError, ValueError):
            closed_f = 0.0
        if activity > 0 and (closed_f <= 0 or closed_f > activity + 60.0):
            closed_at = activity
        elif not closed_at:
            closed_at = ts
        upsert_topic_record(
            session,
            state="closed",
            closed_at=closed_at,
            last_active_at=activity or rec.get("last_active_at") or ts,
            exit_code=code,
        )
        result["closed"].append(session)

    ttl = _topic_ttl_seconds()
    if ttl > 0:
        for session, rec in list((load_topics_registry().get("topics") or {}).items()):
            if not isinstance(rec, dict) or rec.get("keep") or rec.get("state") == "purged":
                continue
            if session == FLEET_SESSION_NAME or session in running_names:
                continue
            rec = clamp_stale_topic_timestamps(session, rec)
            try:
                tid = int(rec.get("thread_id") or 0)
            except (TypeError, ValueError):
                tid = 0
            state_name = str(rec.get("state") or "")
            if tid and tid in live_tids and state_name not in ("working", "ready"):
                continue
            activity = session_last_activity_ts(session)
            try:
                closed_ref = float(rec.get("closed_at") or rec.get("last_active_at") or rec.get("created_at") or 0.0)
            except (TypeError, ValueError):
                closed_ref = 0.0
            ref_candidates = [v for v in (activity, closed_ref) if v and v > 0]
            ref_ts = min(ref_candidates) if ref_candidates else 0.0
            if session in running_names:
                try:
                    started = float((live_by_name.get(session) or {}).get("started") or 0.0)
                except (TypeError, ValueError):
                    started = 0.0
                if started > 0:
                    ref_ts = max(ref_ts, started)
            idle_long = ref_ts > 0 and (ts - ref_ts) >= ttl
            if not idle_long:
                continue
            if state_name in ("working", "ready"):
                try:
                    if session in running_names:
                        kill_session(session)
                except Exception:
                    pass
                pass  # close_forum_topic permanently disabled
            elif state_name != "closed":
                continue
            deleted = False
            try:
                deleted = bool(delete_forum_topic(session))
            except Exception:
                deleted = False
            result["purged"].append(session)
            if deleted:
                sha = str(rec.get("sha") or "")
                try:
                    notify_topic_purged(session, sha=sha, inactive_seconds=ts - ref_ts)
                except Exception:
                    pass

    if state is not None:
        for stale in list(state.keys()):
            if stale not in running_names:
                state.pop(stale, None)
    return result


def watch_turns_once(
    now: float | None = None,
    idle_grace: float = 2.5,
    state: dict | None = None,
) -> list:
    if state is None:
        state = _WATCH_STATE
    ts = time.time() if now is None else float(now)
    notified: List[str] = []
    try:
        reconcile_forum_topics(now=ts, state=state)
    except Exception:
        pass

    try:
        sessions = get_running_sessions()
    except Exception:
        sessions = []

    seen: set[str] = set()
    for entry in sessions:
        if not isinstance(entry, dict):
            continue
        session = entry.get("session") or entry.get("name") or ""
        if not session or session == FLEET_SESSION_NAME:
            continue
        seen.add(session)

        sess_state = state.setdefault(session, {})
        _hydrate_pending(session, sess_state)
        eng_hint = str(entry.get("engine") or "").strip().lower()
        pane_txt = capture_pane(session)
        if not eng_hint and _is_goose_session(session, pane_txt):
            eng_hint = "goose"
        pane_idle = pane_looks_idle_at_followup(pane_txt, engine=eng_hint)
        try:
            telemetry = dict(_get_telemetry(session, engine=eng_hint) or {})
        except TypeError:
            telemetry = dict(_get_telemetry(session) or {})
        if not eng_hint and telemetry.get("engine"):
            eng_hint = str(telemetry.get("engine") or "").strip().lower()
        try:
            cur_user_turns = int(telemetry.get("user_turns") or 0)
        except (TypeError, ValueError):
            cur_user_turns = 0
        init_prompt = str(entry.get("prompt") or "").strip()
        followup = str(entry.get("followup") or "").strip()
        resumed_from = str(entry.get("resumed_from") or "").strip()
        # Resume metadata.prompt is the original launch query, not this turn.
        if not telemetry.get("last_user_msg"):
            if followup:
                telemetry["last_user_msg"] = followup
            elif init_prompt and not resumed_from:
                telemetry["last_user_msg"] = init_prompt
        if sess_state.get("last_tg_user_prompt"):
            telemetry["last_tg_user_prompt"] = sess_state["last_tg_user_prompt"]

        last_role = (telemetry.get("last_role") or "").strip()
        if (
            sess_state.get("armed_user_turns") is not None
            and cur_user_turns > int(sess_state["armed_user_turns"])
            and last_role == "assistant"
            and telemetry.get("turn_bubbles")
        ):
            sess_state.pop("await_change_from", None)
        sess_state["last_seen_user_turns"] = cur_user_turns
        bubbles = telemetry.get("turn_bubbles")
        if isinstance(bubbles, list) and bubbles:
            telemetry["last_msg"] = bubbles[-1]
        tg_prompt = str(sess_state.get("last_tg_user_prompt") or "").strip()
        user_prompt = tg_prompt or str(telemetry.get("last_user_msg") or followup or init_prompt).strip()

        # Mirror VPS user prompts into the session Telegram topic for follow-up turns
        # (initial launch prompt with non-empty entry.prompt is announced at spawn).
        prev_mirrored_turns = sess_state.get("last_mirrored_user_turns")
        sha = str(telemetry.get("sha") or "")
        last_u = str(telemetry.get("last_user_msg") or "").strip()
        if prev_mirrored_turns is None:
            # First tick for this session in this daemon run
            if cur_user_turns > 1 or resumed_from:
                sess_state["last_mirrored_user_turns"] = cur_user_turns
            elif cur_user_turns == 1 and not init_prompt and last_u:
                _mirror_user_prompt(session, last_u, sha=sha, skip_text=tg_prompt)
                sess_state["last_mirrored_user_turns"] = 1
            else:
                sess_state["last_mirrored_user_turns"] = 1 if init_prompt else 0
        elif cur_user_turns > prev_mirrored_turns:
            is_vps_turn = (cur_user_turns > 1) or (cur_user_turns == 1 and not init_prompt)
            if is_vps_turn and last_u and not (resumed_from and last_u in (init_prompt, followup)):
                _mirror_user_prompt(session, last_u, sha=sha, skip_text=tg_prompt)
            sess_state["last_mirrored_user_turns"] = cur_user_turns

        live_pane = _pane_since_prompt(pane_txt, user_prompt)
        overlay = _approval_overlay_live(live_pane)
        if _emit_approval_status(session, live_pane, sess_state, telemetry):
            _emit_kind_feedback(session, sess_state, ts, "approval")
        if overlay and _auto_approve_overlays_enabled():
            _unstall_approval_prompt(session, sess_state)
        if overlay and not _pane_approval_rejected(live_pane):
            sess_state.pop("idle_since", None)
            _busy_tick(session, sess_state, telemetry, pane_txt, user_prompt, ts)
            continue

        # Detect live CLI/API errors (e.g. rate limits / spending caps) when pane drops back to idle prompt
        pane_err = extract_pane_error(pane_txt, prompt=user_prompt) if pane_idle else ""
        if pane_err and (last_role != "assistant" or not str(telemetry.get("last_msg") or "").strip() or "⚠️ **Engine / API Error**" in str(telemetry.get("last_msg") or "")):
            last_role = "assistant"
            telemetry["last_role"] = "assistant"
            telemetry["last_msg"] = pane_err
            telemetry["is_error"] = True
            telemetry["turn_bubbles"] = [pane_err]
            if cur_user_turns <= 0:
                telemetry["user_turns"] = 1
                cur_user_turns = 1

        # Auto-Backoff & Retry on transient API Rate Limit / Spending Cap errors
        err_candidate = str(pane_err or (telemetry.get("last_msg") if telemetry.get("is_error") else "") or "")
        if pane_idle and _is_retryable_rate_limit_error(err_candidate):
            max_rl_retries = int(os.environ.get("ATOOLS_RATE_LIMIT_MAX_RETRIES", "5"))
            rl_turn_key = f"u{cur_user_turns}:a{telemetry.get('assistant_turns', 0)}"
            if sess_state.get("rl_turn_key") != rl_turn_key:
                sess_state["rl_turn_key"] = rl_turn_key
                sess_state["rl_retries"] = 0
                sess_state.pop("rl_retry_at", None)
            rl_retries = int(sess_state.get("rl_retries") or 0)
            if rl_retries < max_rl_retries:
                retry_at = sess_state.get("rl_retry_at")
                if retry_at is None:
                    delay_s = _RATE_LIMIT_BACKOFF_SCHEDULE[min(rl_retries, len(_RATE_LIMIT_BACKOFF_SCHEDULE) - 1)]
                    sess_state["rl_retry_at"] = ts + delay_s
                    _set_topic_phase(session, sess_state, "⏳", f"backoff {int(delay_s)}s ({rl_retries + 1}/{max_rl_retries})")
                    _fleet_log(f"rate-limit backoff scheduled session={session} attempt={rl_retries + 1}/{max_rl_retries} delay={delay_s}s")
                    continue
                if ts < float(retry_at):
                    continue
                # Backoff timer elapsed: auto-inject continuation prompt
                sess_state.pop("rl_retry_at", None)
                sess_state["rl_retries"] = rl_retries + 1
                retry_prompt = "Continue from where you left off."
                if inject_live_reply(session, retry_prompt):
                    _arm_live_followup(sess_state, retry_prompt)
                    _set_topic_phase(session, sess_state, "⏳", "Processing")
                    _fleet_log(f"rate-limit auto-retry injected session={session} attempt={rl_retries + 1}/{max_rl_retries}")
                    continue

        if (
            _is_goose_session(session, pane_txt)
            and pane_idle
            and not telemetry.get("last_msg")
            and last_role != "assistant"
        ):
            scraped_goose = extract_pane_answer(pane_txt, prompt=user_prompt)
            if scraped_goose and not _is_prompt_echo(scraped_goose, user_prompt):
                last_role = "assistant"
                telemetry["last_role"] = "assistant"
                telemetry["last_msg"] = scraped_goose
                telemetry["turn_bubbles"] = [scraped_goose]
                telemetry["user_turns"] = 1
                cur_user_turns = 1
        idle = (last_role == "assistant") and pane_idle
        body_now = str(telemetry.get("last_msg") or "")
        # If awaiting a newly injected turn, wait until user_turns advances past armed_user_turns (when armed_user_turns > 0)
        armed_ut = sess_state.get("armed_user_turns")
        turn_not_advanced = bool(
            sess_state.get("await_assistant")
            and armed_ut is not None
            and int(armed_ut) > 0
            and cur_user_turns <= int(armed_ut)
        )
        if sess_state.get("await_assistant") and (
            not idle or _is_prompt_echo(body_now, user_prompt) or not body_now.strip() or turn_not_advanced
        ):
            armed_at = float(sess_state.get("armed_at") or 0.0)
            if pane_idle and armed_at > 0 and (ts - armed_at) > 15.0 and sess_state.get("pending_followups"):
                sess_state.pop("await_assistant", None)
                _flush_pending_followup(session, sess_state, str(telemetry.get("sha") or ""))
            sess_state.pop("idle_since", None)
            _busy_tick(session, sess_state, telemetry, pane_txt, user_prompt, ts)
            continue
        if sess_state.get("await_assistant") and idle and not _is_prompt_echo(body_now, user_prompt) and not turn_not_advanced:
            sess_state.pop("await_assistant", None)

        if not idle:
            sess_state.pop("idle_since", None)
            _busy_tick(session, sess_state, telemetry, pane_txt, user_prompt, ts)
            continue

        fp = fingerprint_turn(telemetry)
        force_ready = False
        if sess_state.get("await_change_from") == fp:
            if sess_state.get("notified_fp") != fp:
                force_ready = True
                sess_state.pop("await_change_from", None)
            else:
                _emit_processing_feedback(session, sess_state, ts)
                continue
        else:
            sess_state.pop("await_change_from", None)

        if sess_state.get("fp") != fp:
            sess_state["fp"] = fp
            sess_state["idle_since"] = ts

        if sess_state.get("idle_since") is None:
            sess_state["idle_since"] = ts

        still_writing = _transcript_still_writing(telemetry, ts)
        in_grace = (ts - float(sess_state["idle_since"])) < float(idle_grace)
        if (in_grace or still_writing) and not force_ready:
            _emit_processing_feedback(session, sess_state, ts)
            continue

        if sess_state.get("notified_fp") == fp:
            _flush_pending_followup(session, sess_state, str(telemetry.get("sha") or ""))
            continue

        from router.notify import is_usable_turn_text as _usable_turn, outbox_has, ready_outbox_id

        ready_body = str(telemetry.get("last_msg") or "")
        if not _usable_turn(ready_body) or _is_prompt_echo(ready_body, user_prompt):
            _emit_processing_feedback(session, sess_state, ts)
            continue

        ready_id = ready_outbox_id(telemetry)
        if outbox_has(session, ready_id):
            sess_state["notified_fp"] = fp
            _flush_pending_followup(session, sess_state, str(telemetry.get("sha") or ""))
            continue

        sess_state.pop("topic_working_icon", None)
        sess_state.pop("topic_phase", None)
        if _notify_turn(session, telemetry):
            sess_state["notified_fp"] = fp
            notified.append(session)
        _flush_pending_followup(session, sess_state, str(telemetry.get("sha") or ""))

    for stale in list(state.keys()):
        if stale not in seen:
            state.pop(stale, None)

    return notified


def _same_turn_answer(transcript: str, scraped: str) -> bool:
    """True when pane scrape is the TUI rendering of the same markdown transcript turn."""

    def norm(value: str) -> str:
        compact = re.sub(r"[*_`#>\[\]()]+", "", value or "")
        return re.sub(r"\s+", " ", compact).strip().lower()

    left = norm(transcript)
    right = norm(scraped)
    if not left or not right:
        return False
    return right[-160:] in left or left[-160:] in right


def parse_session_sha_header(text: str) -> tuple[Optional[str], Optional[str]]:
    """
    Extract (session_name, sha) from:
    1. Standard bracket headers: [session | sha]
    2. Shared topic card footers: · <session> · <sha>
    """
    if not text:
        return None, None
    s = str(text)
    # 1. Bracket style [session | sha]
    m = re.search(r"\[\s*[*`]*([A-Za-z0-9._-]+)[*`]*\s*\|\s*[*`]*([A-Za-z0-9_-]{6,64})[*`]*\s*\]", s)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    # 2. Topic footer style (· <session> · <sha>)
    m2 = re.search(r"·\s*([A-Za-z][A-Za-z0-9._-]{1,80})\s*·\s*([0-9a-fA-F]{7,40})", s)
    if m2:
        return m2.group(1).strip(), m2.group(2).strip()
    return None, None




def tmux_session_attached(session_name: str) -> bool:
    """True when a human client is attached to this tmux session."""
    if not session_name or not shutil.which("tmux"):
        return False
    try:
        res = subprocess.run(
            ["tmux", "list-clients", "-t", session_name],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        return res.returncode == 0 and bool((res.stdout or "").strip())
    except Exception:
        return False


def composer_draft_from_pane(pane_text: str) -> str:
    """Text currently in the Agent follow-up box (not prior transcript)."""
    lines = [ln.rstrip() for ln in (pane_text or "").splitlines()]
    start = None
    for idx, ln in enumerate(lines):
        if _is_followup_or_prompt_line(ln):
            start = idx
    if start is None:
        return ""
    chunk: List[str] = []
    for ln in lines[start:]:
        s = ln.strip()
        if not s:
            if chunk:
                break
            continue
        low = s.lower()
        if "ctrl+c to stop" in low:
            s = re.sub(r"(?i)ctrl\+c to stop.*", "", s).strip()
            if not s:
                continue
        if (
            _line_has_active_status_word(s)
            or "auto-review" in low
            or s.startswith("🟢")
            or s.startswith("~")
            or re.match(r"^\d+\s+task", low)
        ):
            break
        chunk.append(s)
    if not chunk:
        return ""
    first = re.sub(r"^[→❯›»>\s]+", "", chunk[0]).strip()
    rest = chunk[1:]
    text = first + "".join(rest)
    text = re.sub(r"(?i)add a follow-up", "", text)
    text = re.sub(r"(?i)ctrl\+c to stop", "", text)
    text = re.sub(r"(?i)enter to send\s*·\s*ctrl\+j newline", "", text)
    return text.strip()


def _tmux_send_hex(session_name: str, hex_bytes: List[str], timeout: int = 10) -> bool:
    if not hex_bytes:
        return True
    for i in range(0, len(hex_bytes), 120):
        batch = hex_bytes[i : i + 120]
        res = subprocess.run(
            ["tmux", "send-keys", "-t", session_name, "-H", *batch],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
        if res.returncode != 0:
            return False
    return True


def clear_live_composer(session_name: str) -> bool:
    """Erase leftover follow-up text. Cursor Agent ignores Ctrl-U; backspace the draft."""
    if not session_name or not shutil.which("tmux"):
        return False
    try:
        draft = composer_draft_from_pane(capture_pane(session_name))
        n = min(2500, max(96, len(draft) + 64))
        if not _tmux_send_hex(session_name, ["7f"] * n):
            return False
        time.sleep(0.05)
        leftover = composer_draft_from_pane(capture_pane(session_name))
        if leftover and leftover.lower() not in ("add a follow-up",):
            extra = min(2500, len(leftover) + 128)
            if not _tmux_send_hex(session_name, ["7f"] * extra):
                return False
        return True
    except Exception:
        return False


def _unstall_approval_prompt(session_name: str, sess_state: Optional[Dict[str, Any]] = None) -> bool:
    """Send 'y' only after re-capturing pane and confirming live overlay (never if composer visible)."""
    try:
        fresh = capture_pane(session_name)
    except Exception:
        return False
    if _followup_composer_visible(fresh) or not _approval_overlay_live(fresh):
        return False
    ok = _tmux_send_hex(session_name, ["79", "0d"])
    if ok and isinstance(sess_state, dict):
        sess_state["approval_unstalled_at"] = time.time()
    return ok


def _clear_stale_composer_draft(session_name: str, pane_text: Optional[str] = None) -> None:
    """Clear leftover composer draft when safe; NEVER dismiss an active follow-ups steer panel."""
    try:
        pane = pane_text if pane_text is not None else capture_pane(session_name)
    except Exception:
        return
    if not pane or _followups_panel_open(pane) or _approval_overlay_live(pane):
        return
    draft = composer_draft_from_pane(pane).strip()
    if draft and draft.lower() not in ("add a follow-up", "add a follow up"):
        clear_live_composer(session_name)


def _dismiss_followups_panel(session_name: str) -> None:
    """Esc out of Cursor's multi-follow-ups steer UI if it is open."""
    try:
        pane = capture_pane(session_name)
    except Exception:
        return
    if not _FOLLOWUPS_PANEL_RE.search(pane or ""):
        return
    # Esc cancels the panel ("esc cancel"); repeat once if still visible.
    for _ in range(2):
        _tmux_send_hex(session_name, ["1b"])
        time.sleep(0.08)
        try:
            if not _FOLLOWUPS_PANEL_RE.search(capture_pane(session_name) or ""):
                return
        except Exception:
            return


def inject_live_reply(session_name: str, text: str) -> bool:
    """Type exactly `text` into an empty follow-up box, then submit."""
    if not session_name or not shutil.which("tmux"):
        return False
    payload = (text or "").strip()
    if not payload:
        return False
    try:
        pane_before = capture_pane(session_name)
        if _is_goose_session(session_name, pane_before):
            if not pane_looks_idle_at_followup(pane_before):
                return False
            flat_payload = " ".join(ln.strip() for ln in payload.splitlines() if ln.strip())
            if not flat_payload:
                return False
            r1 = subprocess.run(
                ["tmux", "send-keys", "-t", session_name, "-l", flat_payload],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            if r1.returncode != 0:
                return False
            time.sleep(0.08)
            r2 = subprocess.run(
                ["tmux", "send-keys", "-t", session_name, "C-m"],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            return r2.returncode == 0
        # Mid-turn / soft tool-gap inject becomes Cursor "follow-ups" chaining.
        if not composer_ready_for_inject(pane_before):
            _dismiss_followups_panel(session_name)
            return False
        _dismiss_followups_panel(session_name)
        if not clear_live_composer(session_name):
            return False
        pane_clear = capture_pane(session_name)
        if not composer_ready_for_inject(pane_clear):
            return False
        leftover = composer_draft_from_pane(pane_clear).strip()
        if leftover.lower() in ("add a follow-up", "add a follow up"):
            leftover = ""
        if leftover:
            # Stale draft — do not append/chain. Caller keeps the TG text queued.
            return False
        r1 = subprocess.run(
            ["tmux", "send-keys", "-t", session_name, "-l", payload],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if r1.returncode != 0:
            return False
        # After typing, refuse Enter if a steer panel or activity HUD appeared.
        pane_mid = capture_pane(session_name)
        mid_nonempty = [ln for ln in (pane_mid or "").splitlines() if ln.strip()]
        if _FOLLOWUPS_PANEL_RE.search(pane_mid or "") or _hud_looks_busy(
            "\n".join(mid_nonempty[-14:])
        ):
            _dismiss_followups_panel(session_name)
            clear_live_composer(session_name)
            return False
        r2 = subprocess.run(
            ["tmux", "send-keys", "-t", session_name, "-H", "0d"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        return r2.returncode == 0
    except Exception:
        return False


def spawn_resume_reply(sha: str, text: str, full_id: str | None = None) -> bool:
    if not text:
        return False
    resolved = full_id
    if not resolved:
        tel = _get_telemetry(sha)
        resolved = tel.get("full_id") or sha
    if not resolved or resolved == "-":
        return False

    work_dir = "/root/atools"
    try:
        seen_keys = []
        for cand in (full_id, resolved, sha):
            c = str(cand or "").strip()
            if c and c != "-" and c not in seen_keys:
                seen_keys.append(c)
        found_cwd = ""
        for cand in seen_keys:
            tel = _get_telemetry(cand)
            cwd = str(tel.get("cwd") or tel.get("workspace") or "").strip()
            if cwd and os.path.isdir(cwd):
                found_cwd = cwd
                break
        if not found_cwd:
            from sessions.storage import find_canonical_session
            for cand in seen_keys:
                meta = find_canonical_session(cand, allow_latest_for_label=True) or {}
                cwd = str(meta.get("cwd") or meta.get("workspace") or "").strip()
                if cwd and os.path.isdir(cwd):
                    found_cwd = cwd
                    break
        if found_cwd:
            work_dir = found_cwd
    except Exception:
        pass

    try:
        from router.process import RESUME_WATCHDOG_DEFAULT, resume_tracked_session

        rc = resume_tracked_session(
            str(resolved),
            followup=text,
            watchdog=RESUME_WATCHDOG_DEFAULT,
            detach=True,
            cwd=work_dir,
        )
        return rc == 0
    except Exception:
        return False


def _arm_live_followup(sess_state: Dict[str, Any], text: str) -> None:
    sess_state["await_assistant"] = True
    sess_state["armed_at"] = time.time()
    # Keep plan/approval fingerprints so leftover pane/JSONL is not replayed.
    sess_state["await_change_from"] = sess_state.get("fp") or sess_state.get("notified_fp") or "pending"
    sess_state["armed_user_turns"] = int(sess_state.get("last_seen_user_turns") or 0)
    sess_state.pop("idle_since", None)
    sess_state["last_tg_user_prompt"] = text.strip()


def _pending_path(session: str) -> Path:
    from router.notify import _session_meta_dir
    return _session_meta_dir() / f"{session}.pending_followups"


def _save_pending(session: str, sess_state: Dict[str, Any]) -> None:
    path = _pending_path(session)
    q = sess_state.get("pending_followups")
    items = [str(x).strip() for x in q] if isinstance(q, list) else []
    items = [x for x in items if x]
    try:
        if not items:
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(items), encoding="utf-8")
    except Exception:
        pass


def _hydrate_pending(session: str, sess_state: Dict[str, Any]) -> None:
    if sess_state.get("pending_loaded"):
        return
    sess_state["pending_loaded"] = True
    if sess_state.get("pending_followups"):
        return
    try:
        raw = json.loads(_pending_path(session).read_text(encoding="utf-8"))
    except Exception:
        return
    if isinstance(raw, list):
        sess_state["pending_followups"] = [str(x).strip() for x in raw if str(x).strip()]


def _queue_followup(sess_state: Dict[str, Any], text: str, session: str = "") -> None:
    """Queue one Telegram follow-up. Never concatenate with earlier drafts."""
    payload = (text or "").strip()
    if not payload:
        return
    q = sess_state.setdefault("pending_followups", [])
    if not isinstance(q, list):
        q = []
        sess_state["pending_followups"] = q
    if not q or q[-1] != payload:
        q.append(payload)
    sess_state.pop("pending_followup", None)
    if session:
        _save_pending(session, sess_state)


def _flush_pending_followup(session: str, sess_state: Dict[str, Any], sha: str = "") -> bool:
    q = sess_state.get("pending_followups")
    if not isinstance(q, list) or not q:
        legacy = str(sess_state.get("pending_followup") or "").strip()
        sess_state.pop("pending_followup", None)
        if not legacy:
            return False
        q = [legacy]
        sess_state["pending_followups"] = q
    pending = str(q[0] or "").strip()
    if not pending:
        q.pop(0)
        _save_pending(session, sess_state)
        return False
    # Never type into a busy / soft tool-gap pane — that chains Telegram text
    # into Cursor's steer queue instead of a real user turn.
    try:
        pane_txt = capture_pane(session)
    except Exception:
        pane_txt = ""
    if not (composer_ready_for_inject(pane_txt) or (_is_goose_session(session, pane_txt) and pane_looks_idle_at_followup(pane_txt))):
        return False
    if not inject_live_reply(session, pending):
        return False
    q.pop(0)
    if not q:
        sess_state.pop("pending_followups", None)
    _save_pending(session, sess_state)
    _arm_live_followup(sess_state, pending)
    return True


def _proc_cmdline(pid: int) -> str:
    try:
        raw = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
    except Exception:
        return ""
    return raw.replace(b"\0", b" ").decode("utf-8", "replace").lower()


def _descendant_cmds(pid: int, depth: int = 0, seen: Optional[set] = None) -> str:
    """Concatenate cmdline text for pid and its descendants (cap depth/breadth)."""
    if seen is None:
        seen = set()
    try:
        ipid = int(pid)
    except (TypeError, ValueError):
        return ""
    if ipid <= 1 or ipid in seen or depth > 6:
        return ""
    seen.add(ipid)
    blob = _proc_cmdline(ipid)
    try:
        children = list(Path("/proc").iterdir())
    except Exception:
        return blob
    for proc in children:
        if not proc.name.isdigit():
            continue
        try:
            ppid = int((proc / "stat").read_text().split()[3])
        except Exception:
            continue
        if ppid != ipid:
            continue
        try:
            cpid = int(proc.name)
        except ValueError:
            continue
        blob += " " + _descendant_cmds(cpid, depth + 1, seen)
    return blob


def _session_alive_for_inject(session_name: str) -> bool:
    """True only when tmux is up, runner has not exited, and an agent still runs.

    A Forum Topic can outlive the VPS session. If we treated a lingering tmux
    bash wrapper / .exit'd runner as live, Telegram replies would queue forever
    and appear to go nowhere. pane_current_command is often just `bash` (the
    run.sh wrapper) while `timeout`/`agent` are children — walk /proc.
    """
    if not session_name:
        return False
    try:
        active = list_active_tmux_sessions()
    except Exception:
        active = {}
    if session_name not in active:
        return False
    try:
        code = read_exit_code(session_name)
    except Exception:
        code = None
    if code is not None:
        return False
    if not shutil.which("tmux"):
        return False
    try:
        res = subprocess.run(
            ["tmux", "list-panes", "-t", session_name, "-F", "#{pane_pid}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=3,
        )
    except Exception:
        return False
    blob = (res.stdout or "").strip()
    if not blob:
        return False
    cmds = ""
    for line in blob.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            cmds += " " + _descendant_cmds(int(line))
        except ValueError:
            continue
    # timeout wraps agent; node is the Cursor agent runtime.
    return any(tok in cmds for tok in ("agent", "node", "goose", "timeout"))



def composer_ready_for_steer(pane_text: str) -> bool:
    """True when a turn is running and the follow-up box can accept a mid-turn steer."""
    if not pane_text:
        return False
    if _approval_overlay_live(pane_text):
        return False
    if not _followup_composer_visible(pane_text):
        return False
    draft = composer_draft_from_pane(pane_text).strip()
    if draft and draft.lower() not in ("add a follow-up", "add a follow up"):
        return False
    return True


def inject_steer_reply(session_name: str, text: str) -> bool:
    """Inject text into an active turn's follow-up box and promote to live steer."""
    if not session_name or not shutil.which("tmux"):
        return False
    payload = (text or "").strip()
    if not payload:
        return False
    try:
        pane_before = capture_pane(session_name)
        if not composer_ready_for_steer(pane_before):
            return False
        leftover = composer_draft_from_pane(pane_before).strip()
        if leftover and leftover.lower() not in ("add a follow-up", "add a follow up"):
            return False
        r1 = subprocess.run(
            ["tmux", "send-keys", "-t", session_name, "-l", payload],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if r1.returncode != 0:
            return False
        pane_mid = capture_pane(session_name)
        if _approval_overlay_live(pane_mid):
            clear_live_composer(session_name)
            return False
        if not _tmux_send_hex(session_name, ["0d"]):
            return False
        time.sleep(0.15)
        pane_queued = capture_pane(session_name) or ""
        if (
            not _approval_overlay_live(pane_queued)
            and "enter steer" in pane_queued.lower()
            and composer_draft_from_pane(pane_queued).strip().lower() in ("", "add a follow-up", "add a follow up")
        ):
            _tmux_send_hex(session_name, ["0d"])
            time.sleep(0.10)
        return True
    except Exception:
        return False

def handle_swipe_reply(session_name: str, sha: str, text: str, message_id: Optional[int] = None) -> str:
    """Swipe-to-Reply or Forum Thread Reply: live inject or resume spawn."""
    if _session_alive_for_inject(session_name):
        sess_state = _WATCH_STATE.setdefault(session_name, {})
        _hydrate_pending(session_name, sess_state)
        sess_state["last_tg_user_prompt"] = text.strip()
        try:
            from router.notify import remember_user_prompt

            remember_user_prompt(session_name, text)
        except Exception:
            pass
        _set_topic_phase(session_name, sess_state, "⏳", "Processing")
        pane_txt = capture_pane(session_name)
        if _is_goose_session(session_name, pane_txt):
            busy = not pane_looks_idle_at_followup(pane_txt)
        else:
            busy = not composer_ready_for_inject(pane_txt)
        if busy:
            if composer_ready_for_steer(pane_txt) and inject_steer_reply(session_name, text):
                _arm_live_followup(sess_state, text)
                try:
                    from router.notify import react_to_message, send_chat_action

                    if message_id:
                        react_to_message(message_id, emoji="⚡")
                    send_chat_action(session_name, action="typing")
                except Exception:
                    pass
                return "steered"
            _queue_followup(sess_state, text, session=session_name)
            try:
                from router.notify import react_to_message, send_chat_action

                if message_id:
                    react_to_message(message_id, emoji="⚡")
                send_chat_action(session_name, action="typing")
            except Exception:
                pass
            return "queued"
        _arm_live_followup(sess_state, text)
        if inject_live_reply(session_name, text):
            try:
                from router.notify import react_to_message, send_chat_action

                if message_id:
                    react_to_message(message_id, emoji="⚡")
                else:
                    _send_telegram(session_name, sha, f"⚡ Sent follow-up to `{session_name}`.", extra={"mode": "spawn"})
                send_chat_action(session_name, action="typing")
            except Exception:
                pass
            return "live"
        _queue_followup(sess_state, text, session=session_name)
        return "queued"

    # Topic open but session dead/inactive → resume Cursor thread and inject.
    if session_name in list_active_tmux_sessions():
        try:
            kill_session(session_name)
        except Exception:
            pass
    target = sha if (sha and sha != "-") else session_name
    full_id = ""
    try:
        from router.notify import get_topic_record

        rec = get_topic_record(session_name) or {}
        full_id = str(rec.get("full_id") or "").strip()
    except Exception:
        full_id = ""
    resume_key = full_id or target
    if spawn_resume_reply(target, text, full_id=full_id or None):
        try:
            from router.notify import bind_resumed_topic, react_to_message, reopen_forum_topic

            if message_id:
                react_to_message(message_id, emoji="🔥")
            bound = bind_resumed_topic(session_name, resume_key)
            if not bound:
                reopen_forum_topic(session_name)
        except Exception:
            pass
        _send_telegram(
            session_name,
            sha,
            f"▶️ Resumed `{str(resume_key)[:8]}` with your follow-up.",
            extra={"mode": "spawn"},
        )
        return "resume"
    _send_telegram(
        session_name,
        sha,
        f"⚠️ Could not resume `{session_name}` — agent missing or spawn failed. Try again.",
        extra={"mode": "spawn"},
    )
    return "resume-failed"


def _send_telegram(
    session_name: str,
    sha: str,
    text: str,
    extra: Optional[Dict[str, Any]] = None,
) -> bool:
    try:
        from router.notify import send_telegram

        return bool(send_telegram(session_name, sha, text, extra=extra))
    except Exception:
        return False


def _git_diff_excerpt(session: str, sha: str, cap: int = 3500) -> str:
    cwd = "/root/atools"
    tel = _get_telemetry(session) or _get_telemetry(sha)
    cand = (tel.get("cwd") or "").strip()
    if cand and os.path.isdir(cand):
        cwd = cand
    try:
        st = subprocess.run(
            ["git", "status", "-sb"],
            capture_output=True,
            text=True,
            check=False,
            cwd=cwd,
            timeout=10,
        )
        df = subprocess.run(
            ["git", "diff", "--stat"],
            capture_output=True,
            text=True,
            check=False,
            cwd=cwd,
            timeout=15,
        )
        out = ((st.stdout or "").strip() + "\n\n" + (df.stdout or "").strip()).strip()
        if not out:
            out = "(working tree clean — no uncommitted changes)"
    except Exception as exc:
        out = f"(git diff failed: {exc})"
    if len(out) > cap:
        out = out[: cap - 1].rstrip() + "…"
    return out


def _session_log_excerpt(session: str, sha: str, limit: int = 3200) -> str:
    parts: List[str] = []
    try:
        from sessions.reader import get_session_completion_and_sha, get_session_turn_telemetry

        tel = get_session_turn_telemetry(session) or {}
        last = str(tel.get("last_msg") or "").strip()
        if last:
            parts.append(last)
        else:
            target = sha if sha and sha not in ("-", "") else session
            _, msg = get_session_completion_and_sha(target)
            if msg:
                parts.append(str(msg).strip())
    except Exception:
        pass
    try:
        from core.terminal import _ANSI_ALL_RE
        from router.process import get_log_path

        log_p = get_log_path(session)
        if log_p.is_file():
            raw = _ANSI_ALL_RE.sub("", log_p.read_text(encoding="utf-8", errors="replace"))
            tail = raw[-limit:] if len(raw) > limit else raw
            if tail.strip():
                parts.append(tail.strip())
    except Exception:
        pass
    body = "\n\n".join(p for p in parts if p).strip()
    if not body:
        return f"(no log available for `{session}`)"
    if len(body) > limit:
        return body[-limit:].lstrip()
    return body


def _format_session_age(seconds: float) -> str:
    dt = max(0.0, float(seconds))
    if dt < 3600:
        return f"{int(dt // 60)}m"
    if dt < 86400:
        return f"{dt / 3600:.1f}h"
    return f"{dt / 86400:.1f}d"


def _sessions_all_text() -> str:
    from router.notify import load_topics_registry, session_last_activity_ts
    from router.process import load_session_metadata

    now_ts = time.time()
    rows: List[Tuple[float, str]] = []
    seen: set[str] = set()

    try:
        running = get_running_sessions()
    except Exception:
        running = []
    running_names: set[str] = set()
    for entry in running:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("session") or entry.get("name") or "")
        if not name or name == FLEET_SESSION_NAME:
            continue
        running_names.add(name)
        sha = str(entry.get("sha") or "-")[:8]
        model = str(entry.get("model") or "-")
        elapsed = str(entry.get("elapsed") or "")
        age = elapsed or _format_session_age(now_ts - session_last_activity_ts(name))
        rows.append((now_ts, f"🟢 `{name}` · {sha} · {model} · {age}"))
        seen.add(name)

    topics = (load_topics_registry().get("topics") or {})
    for name, rec in topics.items():
        if not isinstance(rec, dict):
            continue
        session = str(rec.get("session") or name)
        if not session or session == FLEET_SESSION_NAME or session in seen:
            continue
        st = str(rec.get("state") or "")
        icon = "🟢" if st in ("working", "ready") else ("🧹" if st == "purged" else "🏁")
        sha = str(rec.get("sha") or "-")[:8]
        model = "-"
        try:
            meta = load_session_metadata(session) or {}
            model = str(meta.get("model") or "-")
        except Exception:
            model = "-"
        try:
            ref = float(rec.get("last_active_at") or rec.get("closed_at") or rec.get("created_at") or 0.0)
        except (TypeError, ValueError):
            ref = 0.0
        activity = session_last_activity_ts(session)
        sort_ts = max(ref, activity)
        age = _format_session_age(now_ts - sort_ts if sort_ts else 0.0)
        rows.append((sort_ts, f"{icon} `{session}` · {sha} · {model} · {age}"))
        seen.add(session)

    meta_dir = None
    try:
        from router.notify import _session_meta_dir

        meta_dir = _session_meta_dir()
    except Exception:
        meta_dir = None
    if meta_dir is not None and meta_dir.is_dir():
        for p in meta_dir.glob("*.json"):
            session = p.name[: -len(".json")]
            if not session or session == FLEET_SESSION_NAME or session in seen or session.endswith(".topics"):
                continue
            if session == "arouter-fleet.topics":
                continue
            try:
                meta = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            sha = str(meta.get("chat_id") or meta.get("sha") or "-")[:8]
            model = str(meta.get("model") or "-")
            try:
                sort_ts = float(p.stat().st_mtime)
            except Exception:
                sort_ts = 0.0
            icon = "🏁"
            age = _format_session_age(now_ts - sort_ts if sort_ts else 0.0)
            rows.append((sort_ts, f"{icon} `{session}` · {sha} · {model} · {age}"))
            seen.add(session)

    rows.sort(key=lambda item: item[0], reverse=True)
    lines = [item[1] for item in rows[:15]]
    if not lines:
        return "😴 No sessions recorded."
    return "📋 All Sessions\n" + "\n".join(lines)



def handle_approval_callback(session_name: str, action: str, message_id: Optional[int] = None) -> str:
    """Executes y, tab, or n on a live Cursor DecisionSurface from Telegram callback."""
    pane = capture_pane(session_name)
    from router.notify import edit_telegram_reply_markup
    if _followup_composer_visible(pane) or not _approval_overlay_live(pane):
        if message_id:
            edit_telegram_reply_markup(message_id, keyboard=[])
        return "approval:already_resolved"

    act = (action or "").strip().lower()
    if act == "y":
        _tmux_send_hex(session_name, ["79"])
    elif act == "tab":
        _tmux_send_hex(session_name, ["09"])
    elif act == "n":
        _tmux_send_hex(session_name, ["6e"])
        time.sleep(0.12)
        after_pane = capture_pane(session_name)
        if "tell the agent what to do instead" in (after_pane or "").lower():
            _tmux_send_hex(session_name, ["0d"])

    if message_id:
        edit_telegram_reply_markup(message_id, keyboard=[])
    _WATCH_STATE.get(session_name, {}).pop("approval_notice_open", None)
    return f"approval:{act}"

def handle_callback(data: str, message_id: Optional[int] = None) -> str:
    raw = (data or "").strip()
    if not raw:
        return "unknown"

    if raw == "sessions:all" or raw.startswith("sessions:"):
        _send_telegram(FLEET_SESSION_NAME, "-", _sessions_all_text(), extra={"mode": "ps"})
        return "sessions"

    if raw.startswith("maxturns:"):
        parts = raw.split(":", 2)
        if len(parts) == 3:
            _, act, sess = parts
            if act == "yes" and sess:
                from router.notify import edit_telegram_reply_markup
                tel = _get_telemetry(sess)
                sha = str(tel.get("sha") or "-")
                res = handle_swipe_reply(sess, sha, "Yes", message_id=message_id)
                if message_id:
                    edit_telegram_reply_markup(message_id, keyboard=[])
                return f"maxturns:{res}"

    if raw.startswith("appr:"):
        parts = raw.split(":", 2)
        if len(parts) == 3:
            _, act, sess = parts
            return handle_approval_callback(sess, act, message_id=message_id)

    if raw.startswith("reopen:"):
        rest = raw[7:]
        parts = rest.split(":", 1)
        session = (parts[0] or "").strip()
        sha = (parts[1] if len(parts) > 1 else "-") or "-"
        if session:
            try:
                from router.notify import get_or_create_forum_topic, upsert_topic_record

                upsert_topic_record(
                    session,
                    state="working",
                    closed_at=None,
                    last_active_at=time.time(),
                    thread_id=0,
                )
                get_or_create_forum_topic(session)
                body = _session_log_excerpt(session, sha)
                _send_telegram(
                    session,
                    sha,
                    body,
                    extra={"mode": "turn", "footer": f"🔄 Reopened · {session}"},
                )
                running = {
                    str(e.get("session") or e.get("name") or "")
                    for e in (get_running_sessions() or [])
                    if isinstance(e, dict)
                }
                if session not in running:
                    spawn_resume_reply(sha if sha != "-" else session, "Continue session — reopened from Telegram.")
            except Exception:
                pass
        return "reopen"

    if raw.startswith("log:"):
        rest = raw[4:]
        parts = rest.split(":", 1)
        session = (parts[0] or "").strip()
        sha = (parts[1] if len(parts) > 1 else "-") or "-"
        if session:
            try:
                from router.notify import build_purged_topic_keyboard

                excerpt = _session_log_excerpt(session, sha)
                _send_telegram(
                    FLEET_SESSION_NAME,
                    sha,
                    f"📜 Log for `{session}`:\n\n{excerpt}",
                    extra={"mode": "system", "keyboard": build_purged_topic_keyboard(session, sha)},
                )
            except Exception:
                pass
        return "log"

    if raw == "ps:refresh":
        handle_slash("ps", "")
        return "ps"

    if raw.startswith("screen:"):
        rest = raw[7:]
        parts = rest.split(":", 1)
        session = parts[0] if parts else ""
        sha = parts[1] if len(parts) > 1 else "-"
        pane = capture_pane(session)
        ans = extract_pane_answer(pane) or (pane.strip()[-1800:] if pane else "(session pane no longer active)")
        _send_telegram(
            session or "fleet",
            sha,
            ans,
            extra={"mode": "turn", "footer": f"📺 Live Screen Snapshot · {session}"},
        )
        return "screen"

    if raw.startswith("diff:"):
        rest = raw[5:]
        parts = rest.split(":", 1)
        session = parts[0] if parts else ""
        sha = parts[1] if len(parts) > 1 else ""
        body = _git_diff_excerpt(session, sha)
        _send_telegram(
            session or "fleet",
            sha or "-",
            body,
            extra={"mode": "turn", "footer": f"📊 Git Status & Diff · {session}"},
        )
        return "diff"

    if raw.startswith("tools:"):
        rest = raw[6:]
        parts = rest.split(":", 1)
        session = parts[0] if parts else ""
        sha = parts[1] if len(parts) > 1 else ""
        tel = _get_telemetry(session) or _get_telemetry(sha)
        tools = tel.get("recent_tools") or []
        tools_s = ", ".join(str(t) for t in tools) if isinstance(tools, list) and tools else "(no tool calls recorded)"
        _send_telegram(
            session or "fleet",
            sha or "-",
            f"🛠 Tools executed in this session:\n{tools_s}",
            extra={"mode": "turn", "telemetry": tel},
        )
        return "tools"

    if raw.startswith("kill:"):
        session = raw[5:].strip()
        if session:
            try:
                kill_session(session)
                from router.notify import close_forum_topic
                # close_forum_topic permanently disabled
                _send_telegram(FLEET_SESSION_NAME, "-", f"🛑 Terminated session `{session}`.", extra={"mode": "system"})
            except Exception:
                pass
        return "kill"

    if raw.startswith("keep:"):
        session = raw[5:].strip()
        if session:
            try:
                from router.notify import set_topic_keep

                set_topic_keep(session)
                rec_keep = False
                try:
                    from router.notify import get_topic_record

                    rec_keep = bool((get_topic_record(session) or {}).get("keep"))
                except Exception:
                    rec_keep = False
                flag = "📌 saved" if rec_keep else "unpinned"
                _send_telegram(
                    FLEET_SESSION_NAME,
                    "-",
                    f"{flag}: `{session}`",
                    extra={"mode": "system"},
                )
            except Exception:
                pass
        return "keep"

    if raw.startswith("deltopic:"):
        session = raw[9:].strip()
        if session:
            try:
                from router.notify import delete_forum_topic

                delete_forum_topic(session)
                _send_telegram(
                    FLEET_SESSION_NAME,
                    "-",
                    f"🗑 Deleted topic `{session}`.",
                    extra={"mode": "system"},
                )
            except Exception:
                pass
        return "deltopic"

    return "unknown"


def _resolve_tier_cmd(tier: str, name: str, prompt: str) -> List[str]:
    wrapper = {"cheap": "acheap", "balanced": "abalanced", "smart": "asmart"}.get(tier, "")
    if wrapper:
        path = shutil.which(wrapper) or f"/root/atools/bin/{wrapper}"
        if os.path.exists(path):
            return [path, "--detach", "--name", name, prompt]
    arouter = shutil.which("arouter") or "/root/atools/bin/arouter"
    return [arouter, "--detach", "--name", name, tier, prompt]


def handle_slash(
    command: str,
    args: str,
    message_id: Optional[int] = None,
    thread_id: Optional[int] = None,
) -> str:
    cmd = (command or "").strip().lstrip("/").split("@", 1)[0].lower()
    arg = (args or "").strip()

    if cmd in ("clear", "cls"):
        from router.notify import (
            clear_forum_topic_messages,
            delete_telegram_message,
            resolve_session_by_topic,
            schedule_telegram_message_delete,
        )
        target_sess = FLEET_SESSION_NAME
        if isinstance(thread_id, int) and thread_id > 1:
            resolved = resolve_session_by_topic(thread_id)
            if resolved:
                target_sess = resolved
        extra_ids = [int(message_id)] if isinstance(message_id, int) and message_id > 0 else []
        deleted = clear_forum_topic_messages(target_sess, extra_ids=extra_ids)
        if isinstance(message_id, int) and message_id > 0:
            try:
                delete_telegram_message(int(message_id))
            except Exception:
                pass
        return f"clear: {deleted}"

    if cmd in ("delete-all-topics", "delete_all_topics", "deletealltopics", "nuke_topics", "cleartopics"):
        from router.notify import delete_all_forum_topics, delete_telegram_message
        if isinstance(message_id, int) and message_id > 0:
            try:
                delete_telegram_message(int(message_id))
            except Exception:
                pass
        deleted_tids = delete_all_forum_topics(include_kept=True)
        _send_telegram(
            FLEET_SESSION_NAME,
            "-",
            f"🧹 Deleted {len(deleted_tids)} forum topic(s).",
            extra={"mode": "system"},
        )
        return f"delete_all_topics: {len(deleted_tids)}"

    if cmd in ("ps", "sessions"):
        try:
            sessions = get_running_sessions()
        except Exception:
            sessions = []
        if not sessions:
            text = "😴 No active arouter sessions running."
        else:
            lines = [f"🟢 Active Sessions ({len(sessions)}):"]
            for s in sessions:
                lines.append(
                    f"• {s.get('session', '-')} ({s.get('tier', '-')} · {s.get('model', '-')} · {s.get('elapsed', '-')})"
                )
            text = "\n".join(lines)
        _send_telegram(FLEET_SESSION_NAME, "-", text, extra={"mode": "ps"})
        return f"ps: {len(sessions)} sessions"

    if cmd in ("cheap", "balanced", "smart"):
        if not arg:
            _send_telegram(FLEET_SESSION_NAME, "-", f"Usage: /{cmd} <prompt>", extra={"mode": "system"})
            return f"usage: /{cmd} <prompt>"
        name = f"tg-{cmd}-{int(time.time())}"
        argv = _resolve_tier_cmd(cmd, name, arg)
        try:
            res = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            if res.returncode == 0:
                # Record user prompt in state & user_stamp so the initial prompt shows once at the top of the new topic
                sess_state = _WATCH_STATE.setdefault(name, {})
                sess_state["last_tg_user_prompt"] = arg
                from router.notify import remember_user_prompt, send_chat_action

                remember_user_prompt(name, arg)
                _send_telegram(
                    name,
                    "-",
                    f"👤 {arg}",
                    extra={
                        "mode": "spawn",
                        "footer": f"⏳ Working · {cmd} · {name}",
                    },
                )
                send_chat_action(name, action="typing")
                return f"spawned {cmd}:{name}"
            err = (res.stderr or res.stdout or "").strip().splitlines()
            hint = err[-1] if err else f"exit {res.returncode}"
            _send_telegram(FLEET_SESSION_NAME, "-", f"⚠️ Failed to spawn {name}: {hint}", extra={"mode": "system"})
            return f"spawn failed {cmd}:{name}: {hint}"
        except Exception as exc:
            return f"spawn failed {cmd}:{name}: {exc}"

    if cmd == "topics":
        try:
            from router.notify import load_topics_registry

            topics = (load_topics_registry().get("topics") or {})
        except Exception:
            topics = {}
        now_ts = time.time()
        open_lines: List[str] = []
        closed_lines: List[str] = []
        for name in sorted(topics, key=lambda n: str(n)):
            rec = topics.get(name)
            if not isinstance(rec, dict):
                continue
            st = str(rec.get("state") or "?")
            if st == "purged":
                continue
            keep = " 📌" if rec.get("keep") else ""
            ref = rec.get("last_active_at") or rec.get("closed_at") or rec.get("created_at") or 0
            try:
                dt = max(0.0, now_ts - float(ref))
            except (TypeError, ValueError):
                dt = 0.0
            if dt < 3600:
                age = f"{int(dt // 60)}m"
            elif dt < 86400:
                age = f"{dt / 3600:.1f}h"
            else:
                age = f"{dt / 86400:.1f}d"
            line = f"• {name} [{st}]{keep} · {age}"
            if st in ("working", "ready"):
                open_lines.append(line)
            else:
                closed_lines.append(line)
        parts = ["📂 Forum Topics", "Open:"]
        parts.extend(open_lines or ["(none)"])
        parts.append("Closed:")
        parts.extend(closed_lines or ["(none)"])
        _send_telegram(FLEET_SESSION_NAME, "-", "\n".join(parts), extra={"mode": "system"})
        return "topics"

    if cmd in ("garbage-collector", "garbage_collector", "gc", "gctopics"):
        try:
            summary = reconcile_forum_topics()
        except Exception as exc:
            _send_telegram(FLEET_SESSION_NAME, "-", f"⚠️ Garbage Collector failed: {exc}", extra={"mode": "system"})
            return "garbage-collector failed"
        text = (
            f"♻️ Garbage Collector: closed {len(summary.get('closed') or [])}, "
            f"purged {len(summary.get('purged') or [])}, "
            f"reopened {len(summary.get('reopened') or [])}"
        )
        _send_telegram(FLEET_SESSION_NAME, "-", text, extra={"mode": "system"})
        return "garbage-collector"

    if cmd == "kill":
        session = arg.split()[0] if arg else ""
        if not session:
            _send_telegram(FLEET_SESSION_NAME, "-", "Usage: /kill <session>", extra={"mode": "system"})
            return "usage: /kill <session>"
        try:
            code = kill_session(session)
            from router.notify import close_forum_topic
            # close_forum_topic permanently disabled
        except Exception as exc:
            return f"kill failed: {exc}"
        msg = f"🛑 Killed `{session}`" if code == 0 else f"⚠️ Kill status {code}: `{session}`"
        _send_telegram(FLEET_SESSION_NAME, "-", msg, extra={"mode": "system"})
        return f"killed {session}" if code == 0 else f"kill status {code}: {session}"

    return f"unknown command: /{cmd}"


def _configured_chat_id() -> Optional[str]:
    try:
        from router.notify import _load_notify_cfg

        cfg = _load_notify_cfg() or {}
        tg = cfg.get("telegram") or {}
        if not isinstance(tg, dict):
            return None
        cid = tg.get("chat_id")
        if cid is None or cid == "":
            return None
        return str(cid).strip()
    except Exception:
        return None


def _tg_token() -> str:
    try:
        from router.notify import _load_notify_cfg

        cfg = _load_notify_cfg() or {}
        tg = cfg.get("telegram") or {}
        if not isinstance(tg, dict):
            return ""
        return str(tg.get("bot_token") or tg.get("token") or "").strip()
    except Exception:
        return ""


def _answer_callback_query(callback_query_id: str) -> None:
    token = _tg_token()
    if not token or not callback_query_id:
        return
    url = f"https://api.telegram.org/bot{token}/answerCallbackQuery"
    body = json.dumps({"callback_query_id": callback_query_id}).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=8) as resp:
            resp.read()
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError):
        pass


def route_telegram_update(update: dict) -> str:
    if not isinstance(update, dict):
        return "ignored"

    expected = _configured_chat_id()

    cb = update.get("callback_query")
    if isinstance(cb, dict):
        msg = cb.get("message") or {}
        chat = (msg.get("chat") or {}) if isinstance(msg, dict) else {}
        chat_id = chat.get("id")
        if expected is not None and str(chat_id) != expected:
            return "ignored"
        data = cb.get("data") or ""
        cb_msg_id = msg.get("message_id") if isinstance(msg, dict) else None
        label = handle_callback(str(data), message_id=cb_msg_id if isinstance(cb_msg_id, int) else None)
        _answer_callback_query(str(cb.get("id") or ""))
        return label

    message = update.get("message") or update.get("edited_message")
    if not isinstance(message, dict):
        return "ignored"

    chat = message.get("chat") or {}
    chat_id = chat.get("id") if isinstance(chat, dict) else None
    if expected is not None and str(chat_id) != expected:
        return "ignored"

    msg_id = message.get("message_id")
    thread_id = message.get("message_thread_id")
    if isinstance(msg_id, int) and msg_id > 0 and (thread_id is None or int(thread_id or 0) <= 1):
        try:
            from router.notify import remember_topic_message
            remember_topic_message(FLEET_SESSION_NAME, msg_id, thread_id=0)
        except Exception:
            pass
    text = message.get("text") or message.get("caption") or ""
    if isinstance(text, str) and text.startswith("/"):
        parts = text.split(maxsplit=1)
        command = parts[0]
        args = parts[1] if len(parts) > 1 else ""
        return handle_slash(
            command,
            args,
            message_id=msg_id if isinstance(msg_id, int) else None,
            thread_id=thread_id if isinstance(thread_id, int) else None,
        )

    # 1. Forum Topic Thread Routing (if inside a dedicated session topic, route directly!)
    thread_id = message.get("message_thread_id")
    if isinstance(thread_id, int) and thread_id > 0 and isinstance(text, str) and text.strip():
        from router.notify import resolve_session_by_topic
        topic_sess = resolve_session_by_topic(thread_id)
        if topic_sess:
            tel = _get_telemetry(topic_sess)
            sha = str(tel.get("sha") or "-")
            return handle_swipe_reply(topic_sess, sha, text, message_id=msg_id)

    # 2. Explicit Swipe-to-Reply
    reply_to = message.get("reply_to_message")
    if isinstance(reply_to, dict):
        header_src = reply_to.get("text") or reply_to.get("caption") or ""
        session, sha = parse_session_sha_header(str(header_src))
        if session and isinstance(text, str) and text.strip():
            return handle_swipe_reply(session, sha or "-", text, message_id=msg_id)

    return "unhandled"


def _tg_offset_path():
    from router.notify import _session_meta_dir
    return _session_meta_dir() / "arouter-fleet.tg_offset"


def _load_tg_offset() -> int:
    try:
        return int(_tg_offset_path().read_text(encoding="utf-8").strip())
    except Exception:
        return 0


def _save_tg_offset(offset: int) -> None:
    try:
        path = _tg_offset_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(int(offset)), encoding="utf-8")
    except Exception:
        pass


def poll_telegram_once(offset: int, timeout: int = 2, apply: bool = True) -> int:
    token = _tg_token()
    if not token:
        return offset

    url = f"https://api.telegram.org/bot{token}/getUpdates"
    payload = {
        "offset": int(offset),
        "timeout": int(timeout),
        "allowed_updates": ["message", "callback_query", "edited_message"],
    }
    body = json.dumps(payload).encode("utf-8")
    try:
        req = urllib.request.Request(url, data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=max(8, int(timeout) + 6)) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
        return offset

    if not isinstance(data, dict) or not data.get("ok"):
        return offset

    new_offset = int(offset)
    for item in data.get("result") or []:
        if not isinstance(item, dict):
            continue
        uid = item.get("update_id")
        if apply:
            try:
                label = route_telegram_update(item)
                msg = item.get("message") or item.get("edited_message") or {}
                thread = msg.get("message_thread_id") if isinstance(msg, dict) else None
                snippet = ""
                if isinstance(msg, dict):
                    snippet = str(msg.get("text") or msg.get("caption") or "")[:80]
                _fleet_log(f"tg update={uid} thread={thread} result={label} text={snippet!r}")
            except Exception as exc:
                _fleet_log(f"tg update={uid} error {type(exc).__name__}: {exc}")
                _fleet_log(traceback.format_exc())
        if isinstance(uid, int):
            new_offset = max(new_offset, uid + 1)
    return new_offset


def run_fleet(loop_sleep: float = 2.0) -> None:
    _fleet_log(f"daemon pid={os.getpid()} unbuffered=1")
    offset = _load_tg_offset()
    # Restart must not replay the last 100 topic messages as follow-ups.
    if offset <= 0:
        try:
            offset = poll_telegram_once(0, timeout=0, apply=False)
            _save_tg_offset(offset)
        except Exception:
            pass
    sleep_for = float(loop_sleep)
    while True:
        started = time.time()
        try:
            watch_turns_once()
        except Exception:
            pass
        tg_timeout = max(1, min(3, int(sleep_for)))
        try:
            offset = poll_telegram_once(offset, timeout=tg_timeout)
            if offset:
                _save_tg_offset(offset)
        except Exception:
            pass
        elapsed = time.time() - started
        remain = sleep_for - elapsed
        if remain > 0:
            time.sleep(remain)



def _register_bot_commands(token: str) -> bool:
    if not token:
        return False
    commands = [
        {"command": "status", "description": "Show session or fleet status"},
        {"command": "clear", "description": "Delete tracked messages in this topic or General"},
        {"command": "delete_all_topics", "description": "Delete all forum topics and purge ghosts"},
        {"command": "kill", "description": "Terminate the session bound to this topic"},
        {"command": "help", "description": "Show available bot commands"},
    ]
    url = f"https://api.telegram.org/bot{token}/setMyCommands"
    try:
        data = json.dumps({"commands": commands}).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def main() -> None:
    run_fleet()


def _fleet_log_path() -> Path:
    env_dir = os.environ.get("ATOOLS_LOG_DIR")
    base = Path(env_dir) if env_dir else (Path.home() / ".atools" / "logs")
    return base / "arouter-fleet.log"


def _fleet_log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {msg}\n"
    try:
        path = _fleet_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
    except Exception:
        pass


def _atools_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _fleet_unit_path() -> Path:
    return Path.home() / ".config" / "systemd" / "user" / FLEET_UNIT


def _systemctl_user(*args: str, timeout: int = 20) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return subprocess.run(
        ["systemctl", "--user", *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
        env=env,
    )


def _daemon_running() -> bool:
    try:
        for proc in Path("/proc").iterdir():
            if not proc.name.isdigit():
                continue
            try:
                parts = (proc / "cmdline").read_bytes().split(b"\0")
            except Exception:
                continue
            decoded = [p.decode("utf-8", "replace") for p in parts if p]
            if (
                len(decoded) >= 3
                and decoded[0].endswith(("python", "python3"))
                and "router.tg_daemon" in decoded
            ):
                return True
    except Exception:
        pass
    return False


def fleet_status() -> bool:
    try:
        if _systemctl_user("is-active", "--quiet", FLEET_UNIT).returncode == 0:
            return True
    except Exception:
        pass
    if _daemon_running():
        return True
    try:
        return FLEET_SESSION_NAME in list_active_tmux_sessions()
    except Exception:
        return False


def _fleet_path_env() -> str:
    """Ensure ~/.local/bin (Cursor `agent`) is on PATH for resume spawns."""
    home_bin = str(Path.home() / ".local" / "bin")
    seen = set()
    parts: list[str] = []
    for p in [home_bin, *((os.environ.get("PATH") or "/usr/bin:/bin").split(":"))]:
        if not p or p in seen:
            continue
        seen.add(p)
        parts.append(p)
    return ":".join(parts)


def _write_fleet_unit() -> Path:
    log = _fleet_log_path()
    log.parent.mkdir(parents=True, exist_ok=True)
    unit = _fleet_unit_path()
    unit.parent.mkdir(parents=True, exist_ok=True)
    root = _atools_root()
    python = sys.executable or "/usr/bin/python3"
    path_env = _fleet_path_env()
    unit.write_text(
        "[Unit]\n"
        "Description=arouter Telegram fleet daemon\n"
        "After=default.target\n"
        "\n"
        "[Service]\n"
        "Type=simple\n"
        f"WorkingDirectory={root}\n"
        "Environment=PYTHONUNBUFFERED=1\n"
        "Environment=PYTHONPATH=src\n"
        f"Environment=PATH={path_env}\n"
        f"ExecStart={python} -m router.tg_daemon\n"
        "Restart=always\n"
        "RestartSec=2\n"
        f"StandardOutput=append:{log}\n"
        f"StandardError=append:{log}\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n",
        encoding="utf-8",
    )
    return unit


def _start_fleet_tmux() -> bool:
    if not shutil.which("tmux"):
        return False
    log = _fleet_log_path()
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    log_q = shlex.quote(str(log))
    path_q = shlex.quote(_fleet_path_env())
    cmd = (
        f"while true; do "
        f"echo \"$(date -u +%Y-%m-%dT%H:%M:%SZ) fleet start\" >> {log_q}; "
        f"PATH={path_q} PYTHONUNBUFFERED=1 PYTHONPATH=src python3 -m router.tg_daemon >> {log_q} 2>&1; "
        f"ec=$?; "
        f"echo \"$(date -u +%Y-%m-%dT%H:%M:%SZ) fleet exit $ec\" >> {log_q}; "
        f"sleep 2; "
        f"done"
    )
    try:
        res = subprocess.run(
            [
                "tmux",
                "new-session",
                "-d",
                "-s",
                FLEET_SESSION_NAME,
                "-c",
                str(_atools_root()),
                cmd,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        return res.returncode == 0
    except Exception:
        return False


def start_fleet() -> bool:
    if fleet_status():
        return True
    try:
        from router.process import enable_linger

        enable_linger()
    except Exception:
        pass
    try:
        subprocess.run(
            ["tmux", "kill-session", "-t", FLEET_SESSION_NAME],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except Exception:
        pass
    try:
        _write_fleet_unit()
        _systemctl_user("daemon-reload")
        res = _systemctl_user("enable", "--now", FLEET_UNIT)
        if res.returncode == 0 and fleet_status():
            _fleet_log("supervisor=systemd unit=arouter-fleet.service")
            return True
        _fleet_log(f"systemd start failed rc={res.returncode} {res.stderr.strip()}")
    except Exception as exc:
        _fleet_log(f"systemd start error {type(exc).__name__}: {exc}")
    if _start_fleet_tmux():
        _fleet_log("supervisor=tmux-loop (systemd unavailable)")
        return True
    return fleet_status()


def stop_fleet() -> bool:
    try:
        from router.notify import delete_forum_topic, load_topics_registry, _session_meta_dir
        topics = (load_topics_registry().get("topics") or {})
        candidates = set(topics.keys())
        meta = _session_meta_dir()
        if meta.is_dir():
            for p in meta.glob("*.tg_topic"):
                candidates.add(p.name[: -len(".tg_topic")])
        keep_sess = set()
        for sess in sorted(candidates):
            rec = topics.get(sess) if isinstance(topics.get(sess), dict) else {}
            if rec.get("keep"):
                keep_sess.add(sess)
                continue
            if rec.get("state") == "purged":
                continue
            try:
                delete_forum_topic(sess)
            except Exception:
                pass
        from router.notify import purge_unclosed_ledger_topics
        purge_unclosed_ledger_topics(keep_sessions=keep_sess, pace_seconds=0.4)
    except Exception:
        pass
    try:
        _systemctl_user("disable", "--now", FLEET_UNIT)
    except Exception:
        pass
    try:
        subprocess.run(
            ["tmux", "kill-session", "-t", FLEET_SESSION_NAME],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except Exception:
        pass
    return not fleet_status()


if __name__ == "__main__":
    main()
