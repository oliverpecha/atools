"""Pure TUI pane parsing & engine-specific adapters (zero I/O, zero globals).

Splits pane idle detection, reply extraction, and error classification into
explicit engine-specific adapters dispatched by session ``engine`` from
``meta.json``:
- ``CursorPaneAdapter`` (engine="cursor")
- ``GoosePaneAdapter`` (engine="goose")
- ``GenericPaneAdapter`` (fallback)
"""

from __future__ import annotations

import os
import re
from typing import Dict, List, Optional

_IDLE_HINTS = (
    "follow-up",
    "add a follow-up",
    "auto-review",
    "enter to send",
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

_CURSOR_BOTTOM_STATUS_RE = re.compile(
    r"^\s*(?:"
    r".*\bAuto-review\b.*"
    r"|.*·\s*\d+(?:\.\d+)?%.*"
    r"|Auto\s*·.*"
    r"|~/.*"
    r"|\d+\s+tasks?\b.*"
    r"|/commands\b.*"
    r"|ctrl\+\S+.*"
    r")$",
    re.I,
)

_GOOSE_CHROME_DROP_RE = re.compile(
    r"^\s*(?:"
    r"starting session\b.*|logging to\b.*|working directory:.*|"
    r"goose is ready.*|G O O S E.*|__\(\s*O\)>.*|"
    r"loading extension.*|extension\s+\S+\s+loaded.*|"
    r"Cost:.*|⏱.*|[━╌─]+\s+\d+%.*"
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
_ASKQUESTION_HEADER_RE = re.compile(
    r"^\s*AskQuestion\s+(.+?)(?:\s+\((\d+)\))?\s*$",
    re.I,
)
_QUESTION_OPTION_RE = re.compile(r"^\s*\[([ xX])\]\s+(\S.*)$")
_ANSI_RE = re.compile(r"\x1b(?:[@-Z\\-_]|\[[0-9?;]*[ -/]*[@-~]|].*?(?:\x07|\x1b\\))")
_BOX_QUESTION_INDEX_RE = re.compile(r"^Question\s+(\d+)\s+of\s+(\d+)\s*$", re.I)
_BOX_NAV_HINT_RE = re.compile(
    r"↑/↓\s*option|Space select|Esc to skip|Enter next/submit",
    re.I,
)
_BOX_OPTION_RE = re.compile(r"^[›>\s]*\[([ xX])\]\s*(\S.*)$")
_BOX_TOP_RE = re.compile(r"^┌")
_BOX_BOTTOM_RE = re.compile(r"^└")

_SPINNER_CHARS = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏", "◐", "◓", "◑", "◒")
_ACTIVE_STATUS_WORDS = ("thinking", "generating", "streaming", "working", "running")
_BRAILLE_RE = re.compile(r"[\u2800-\u28FF]")
_RUNNING_HUD_RE = re.compile(
    r"(?:^|\s)(?:Running|Reading|Thinking|Generating|Streaming|Editing|"
    r"Grepping|Searching|Planning|Compacting|Waiting)\s+\d",
    re.I | re.M,
)
_FOLLOWUPS_PANEL_RE = re.compile(
    r"┌─\s*follow-ups|enter steer|↑ select/edit",
    re.I,
)

_PANE_ERROR_LINE_RE = re.compile(
    r"(?i)^(?:"
    r"error:\s+ran into this error:.*"
    r"|error:\s+model unavailable.*"
    r"|error:\s+.*(?:rate limit|spending cap|quota|unauthorized|forbidden|api|timeout|overloaded|connection|failed|credit|billing|unavailable|plan limit).*"
    r"|request failed:.*"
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
    r"(?i)(?:has exceeded its monthly spending cap|go to ai studio|add more credits|insufficient credits|out of credits|credit balance|model unavailable on free)",
)
_RATE_LIMIT_BACKOFF_SCHEDULE = (15.0, 30.0, 60.0, 120.0, 180.0)


def _line_has_active_status_word(text: str) -> bool:
    lowered = text.lower()
    return any(re.search(rf"\b{word}\b", lowered) for word in _ACTIVE_STATUS_WORDS)


def _hud_looks_busy(text: str) -> bool:
    """True for TUI activity HUD (spinners / Running N / follow-ups panel)."""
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
    if _BRAILLE_RE.search(blob):
        return True
    return False


def _pane_nonempty_tail(pane_text: str, n: int = 20) -> List[str]:
    lines = [ln.rstrip() for ln in (pane_text or "").splitlines() if ln.strip()]
    return lines[-n:] if lines else []


def _followups_panel_open(pane_text: str) -> bool:
    return bool(_FOLLOWUPS_PANEL_RE.search(pane_text or ""))


def _is_followup_or_prompt_line(ln: str) -> bool:
    stripped = ln.strip()
    if not stripped:
        return False
    low = stripped.lower()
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


def _followup_composer_visible(pane_text: str) -> bool:
    tail = _pane_nonempty_tail(pane_text, 12)
    for ln in tail:
        low = ln.strip().lower()
        if "add a follow-up" in low or "add a follow up" in low:
            return True
        if _is_followup_or_prompt_line(ln):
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


def build_approval_keyboard(session_name: str, sha: str = "-") -> List[List[Dict[str, str]]]:
    sha_s = str(sha or "-")
    return [
        [
            {"text": "allow (y)", "callback_data": f"appr:y:{session_name}"[:64]},
            {"text": "always (tab)", "callback_data": f"appr:tab:{session_name}"[:64]},
            {"text": "reject (n)", "callback_data": f"appr:n:{session_name}"[:64]},
        ],
        [
            {"text": "📜 log", "callback_data": f"log:{session_name}:{sha_s}"[:64]},
            {"text": "📺 live", "callback_data": f"screen:{session_name}:{sha_s}"[:64]},
        ],
    ]


def _line_is_user_prompt(line: str, prompt_norm: str) -> bool:
    if _APPROVAL_ACTION_RE.search(line or "") or _APPROVAL_WAIT_RE.search(line or ""):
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
    if len(sl) >= 24 and (pn.startswith(sl) or (" " in sl and sl in pn)):
        return True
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


def parse_askquestion_tool_input(payload: Any) -> Optional[Dict[str, Any]]:
    """Normalize Cursor AskQuestion / CallDynamicTool input to pane-shaped dict."""
    if not isinstance(payload, dict):
        return None
    inner: Any = payload
    if str(payload.get("toolName") or payload.get("tool_name") or "").lower() == "askquestion":
        inner = payload.get("arguments") or payload.get("input") or payload
    if not isinstance(inner, dict):
        return None
    questions = inner.get("questions")
    title = str(inner.get("title") or "").strip()
    options: List[Dict[str, Any]] = []
    prompt_parts: List[str] = []
    if isinstance(questions, list) and questions:
        for q in questions:
            if not isinstance(q, dict):
                continue
            qp = str(q.get("prompt") or q.get("question") or "").strip()
            if qp:
                prompt_parts.append(qp)
            for opt in q.get("options") or []:
                if isinstance(opt, dict):
                    label = str(opt.get("label") or opt.get("id") or "").strip()
                else:
                    label = str(opt or "").strip()
                if label:
                    options.append({"selected": False, "label": label})
    else:
        for opt in inner.get("options") or []:
            if isinstance(opt, dict):
                label = str(opt.get("label") or opt.get("id") or "").strip()
            else:
                label = str(opt or "").strip()
            if label:
                options.append({"selected": False, "label": label})
        qp = str(inner.get("prompt") or inner.get("question") or "").strip()
        if qp:
            prompt_parts.append(qp)
    if not options:
        return None
    return {
        "title": title or "Question",
        "prompt": " ".join(prompt_parts).strip(),
        "options": options,
    }


def askquestion_payload_from_tool_block(block: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Extract AskQuestion args from a tool_use block (native or CallDynamicTool)."""
    if not isinstance(block, dict):
        return None
    name = str(block.get("name") or "").strip()
    inp = block.get("input") if isinstance(block.get("input"), dict) else {}
    if name == "AskQuestion":
        return parse_askquestion_tool_input(inp)
    if name == "CallDynamicTool" and str(inp.get("toolName") or inp.get("tool_name") or "").lower() == "askquestion":
        return parse_askquestion_tool_input(inp)
    return None


def _plain_pane_line(raw: str) -> str:
    return _ANSI_RE.sub("", raw or "")


def _box_inner(raw: str) -> str:
    s = _plain_pane_line(raw).rstrip()
    s = s.strip()
    if s.startswith("│") or s.startswith("|"):
        s = s[1:]
    if s.endswith("│") or s.endswith("|"):
        s = s[:-1]
    return s.strip()


def _parse_one_boxed_question(
    inners: List[str],
    q_idx: int,
    title: str,
    stop_at: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    header = _BOX_QUESTION_INDEX_RE.match(inners[q_idx] if 0 <= q_idx < len(inners) else "")
    if not header:
        return None
    prompt_lines: List[str] = []
    options: List[Dict[str, Any]] = []
    saw_nav = False
    focused = False
    end = stop_at if stop_at is not None else len(inners)
    for inner in inners[q_idx + 1 : end]:
        if not inner:
            continue
        if _BOX_QUESTION_INDEX_RE.match(inner):
            break
        if _BOX_BOTTOM_RE.match(inner) or _BOX_NAV_HINT_RE.search(inner):
            saw_nav = bool(_BOX_NAV_HINT_RE.search(inner)) or saw_nav
            break
        row_focus = bool(re.match(r"^[›>]", inner) or re.search(r"[›>]\s*\[", inner))
        if row_focus:
            focused = True
        opt = _BOX_OPTION_RE.match(inner) or _QUESTION_OPTION_RE.match(inner)
        if opt:
            options.append(
                {
                    "selected": opt.group(1).strip().lower() == "x",
                    "label": opt.group(2).strip(),
                    "focused": row_focus,
                }
            )
            continue
        if options:
            options[-1]["label"] = (options[-1]["label"] + " " + inner).strip()
            continue
        prompt_lines.append(inner)
    if not options:
        return None
    if not saw_nav and stop_at is None:
        return None
    return {
        "title": title or "Question",
        "prompt": " ".join(prompt_lines).strip(),
        "options": options,
        "live_form": True,
        "question_index": int(header.group(1)),
        "question_count": int(header.group(2)),
        "focused": focused,
    }


def _parse_boxed_cursor_question(pane_text: str) -> Optional[Dict[str, Any]]:
    """Parse the live TUI dialog (box + 'Question N of M' + [ ] rows)."""
    raw_lines = (pane_text or "").splitlines()
    # capture-pane history can still hold an earlier dialog; the live form is on-screen.
    if len(raw_lines) > 40:
        raw_lines = raw_lines[-40:]
    inners = [_box_inner(ln) for ln in raw_lines]
    q_indices = [i for i, inner in enumerate(inners) if _BOX_QUESTION_INDEX_RE.match(inner)]
    if not q_indices:
        return None
    title = ""
    for inner in reversed(inners[: q_indices[0]]):
        if not inner or _BOX_TOP_RE.match(inner):
            continue
        title = inner
        break
    parsed_list: List[Dict[str, Any]] = []
    for i, q_idx in enumerate(q_indices):
        stop_at = q_indices[i + 1] if i + 1 < len(q_indices) else None
        one = _parse_one_boxed_question(inners, q_idx, title, stop_at=stop_at)
        if one:
            parsed_list.append(one)
    if not parsed_list:
        return None
    for one in parsed_list:
        if one.get("focused"):
            one.pop("focused", None)
            return one
    chosen = parsed_list[-1]
    chosen.pop("focused", None)
    return chosen


def _parse_askquestion_dump(pane_text: str) -> Optional[Dict[str, Any]]:
    """Parse the post-answer 'AskQuestion title (n)' scrollback dump."""
    lines = [_plain_pane_line(ln) for ln in (pane_text or "").splitlines()]
    start = -1
    title = ""
    for idx, ln in enumerate(lines):
        m = _ASKQUESTION_HEADER_RE.match(ln.rstrip())
        if m:
            start = idx
            title = (m.group(1) or "").strip()
    if start < 0:
        return None
    prompt_lines: List[str] = []
    options: List[Dict[str, Any]] = []
    for ln in lines[start + 1 :]:
        s = ln.rstrip()
        if not s.strip():
            if options:
                break
            continue
        opt = _QUESTION_OPTION_RE.match(s) or _BOX_OPTION_RE.match(s.strip())
        if opt:
            options.append(
                {
                    "selected": opt.group(1).strip().lower() == "x",
                    "label": opt.group(2).strip(),
                }
            )
            continue
        if options:
            if s.startswith(" ") and options:
                options[-1]["label"] = (options[-1]["label"] + " " + s.strip()).strip()
            else:
                break
            continue
        low = s.strip().lower()
        if "add a follow-up" in low or "ctrl+c to stop" in low:
            break
        if _CURSOR_BOTTOM_STATUS_RE.match(s.strip()):
            break
        prompt_lines.append(s.strip())
    if not options:
        return None
    return {
        "title": title,
        "prompt": " ".join(prompt_lines).strip(),
        "options": options,
        "live_form": False,
    }


def parse_cursor_question(pane_text: str) -> Optional[Dict[str, Any]]:
    """Parse the last Cursor AskQuestion overlay from a tmux pane snapshot."""
    boxed = _parse_boxed_cursor_question(pane_text)
    if boxed:
        return boxed
    return _parse_askquestion_dump(pane_text)


def _question_overlay_live(pane_text: str) -> bool:
    """True when an unanswered Cursor AskQuestion form is still blocking the turn."""
    parsed = parse_cursor_question(pane_text)
    if not parsed:
        return False
    if parsed.get("live_form"):
        return True
    if any(bool(opt.get("selected")) for opt in parsed["options"]):
        return False
    return True


def _question_prompt_text(parsed: Dict[str, Any]) -> str:
    prompt = str((parsed or {}).get("prompt") or "").strip()
    return re.sub(r"^\d+\.\s+", "", prompt).strip()


def _question_choice_options(parsed: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for opt in (parsed or {}).get("options") or []:
        if not isinstance(opt, dict):
            continue
        if _is_other_question_option(str(opt.get("label") or "")):
            continue
        out.append(opt)
    return out


def _question_stable_key(parsed: Dict[str, Any]) -> str:
    title = str((parsed or {}).get("title") or "").strip()
    prompt = _question_prompt_text(parsed)
    labels = [str(o.get("label") or "").strip() for o in _question_choice_options(parsed)]
    idx = str((parsed or {}).get("question_index") or "")
    return "\n".join([title, idx, prompt, *labels])


def format_question_telegram(parsed: Dict[str, Any]) -> Dict[str, str]:
    """Header + body for a ❓ card. No status footer; Other is reply-text, not a button."""
    title = str((parsed or {}).get("title") or "Question").strip() or "Question"
    prompt = _question_prompt_text(parsed)
    count = int((parsed or {}).get("question_count") or 1)
    index = int((parsed or {}).get("question_index") or 1)
    header = f"❓ {title}" if count <= 1 else f"❓ {title} ({index}/{count})"
    lines: List[str] = []
    if prompt:
        lines.append(prompt)
    for idx, opt in enumerate(_question_choice_options(parsed), start=1):
        lines.append(f"{idx}. {str(opt.get('label') or '').strip()}")
    return {
        "header": header,
        "body": "\n".join(lines).strip(),
    }


def resolve_question_inject_target(parsed: Dict[str, Any], payload: str) -> Dict[str, Any]:
    """Map a Telegram tap or reply onto a Down-count and optional Other text."""
    raw = " ".join(ln.strip() for ln in (payload or "").splitlines() if ln.strip())
    options = [o for o in (parsed or {}).get("options") or [] if isinstance(o, dict)]
    labels = [str(o.get("label") or "").strip() for o in options]
    other_idx = next((i for i, lab in enumerate(labels) if _is_other_question_option(lab)), None)
    choices = [(i, lab) for i, lab in enumerate(labels) if not _is_other_question_option(lab)]
    want = raw.casefold()
    for i, lab in choices:
        if lab.casefold() == want:
            return {"idx": i, "free": ""}
    if raw.isdigit():
        n = int(raw)
        if 1 <= n <= len(choices):
            return {"idx": choices[n - 1][0], "free": ""}
    if other_idx is None:
        return {"idx": 0, "free": raw}
    return {"idx": other_idx, "free": raw}


def _question_snippet(pane_text: str) -> str:
    parsed = parse_cursor_question(pane_text)
    if not parsed:
        return ""
    formatted = format_question_telegram(parsed)
    body = formatted["body"]
    return f"{formatted['header']}\n{body}".strip() if body else formatted["header"]


def _is_other_question_option(label: str) -> bool:
    return bool(re.match(r"^other\b", (label or "").strip(), re.I))


def build_question_keyboard(session_name: str, options: Optional[List[Dict[str, Any]]] = None) -> List[List[Dict[str, str]]]:
    rows: List[List[Dict[str, str]]] = []
    choices = [
        opt
        for opt in (options or [])
        if isinstance(opt, dict) and not _is_other_question_option(str(opt.get("label") or ""))
    ]
    for idx, opt in enumerate(choices):
        if idx >= 8:
            break
        label = str(opt.get("label") or f"Option {idx + 1}").strip()
        if len(label) > 48:
            label = label[:45] + "..."
        rows.append(
            [
                {
                    "text": f"{idx + 1}. {label}",
                    "callback_data": f"qst:{idx}:{session_name}"[:64],
                }
            ]
        )
    return rows


def goose_tui_idle_composer(pane_text: str) -> bool:
    """True when Goose showed an empty idle composer (extensions may still be loading)."""
    if not pane_text:
        return False
    low = pane_text.lower()
    if "press ctrl+c again to exit" in low or "session closed" in low:
        return False
    if "goose is ready" not in low and "extensions ready" not in low:
        return False
    if "enter to send" not in low and not re.search(r"(?m)^>\s*$", pane_text):
        return False
    return composer_ready_for_inject(pane_text, engine="goose")


def goose_initial_prompt_ready(pane_text: str) -> bool:
    """True when Goose finished extension load and the empty composer can take keys."""
    if not goose_tui_idle_composer(pane_text):
        return False
    low = pane_text.lower()
    if "extensions ready" not in low:
        return False
    ready_idx = low.rfind("extensions ready")
    load_idx = low.rfind("loading extensions")
    if load_idx > ready_idx:
        return False
    return True


def _pane_approval_rejected(pane_text: str) -> bool:
    tail = [
        ln.strip()
        for ln in _pane_nonempty_tail(pane_text, 20)
        if ln.strip() and not _APPROVAL_CODEISH_RE.match(ln.strip())
    ]
    return bool(_APPROVAL_REJECT_RE.search("\n".join(tail)))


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
    while taken and taken[-1] == "":
        taken.pop()
    out = "\n".join(taken).strip()
    if not out:
        return ""
    if len(out) > limit:
        out = out[-limit:].lstrip()
    return out


def _is_retryable_rate_limit_error(text: str) -> bool:
    s = str(text or "")
    if _HARD_SPEND_CAP_EXHAUSTED_RE.search(s):
        return False
    return bool(_RATE_LIMIT_RETRYABLE_RE.search(s))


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


def composer_ready_for_inject(pane_text: str, engine: str = "") -> bool:
    """True only for a truly idle empty follow-up box (no steer / no draft / no HUD)."""
    if _question_overlay_live(pane_text) or _approval_overlay_live(pane_text):
        return False
    if not pane_looks_idle_at_followup(pane_text, engine=engine):
        return False
    if _FOLLOWUPS_PANEL_RE.search(pane_text or ""):
        return False
    draft = composer_draft_from_pane(pane_text).strip()
    if not draft:
        return True
    return draft.lower() in (
        "add a follow-up",
        "add a follow up",
        "plan, search, build anything",
        "enter to send · ctrl+j newline",
        "enter to send",
    )


def composer_ready_for_steer(pane_text: str) -> bool:
    """True when a turn is running and the follow-up box can accept a mid-turn steer."""
    if not pane_text:
        return False
    if _approval_overlay_live(pane_text) or _question_overlay_live(pane_text):
        return False
    if not _followup_composer_visible(pane_text):
        return False
    draft = composer_draft_from_pane(pane_text).strip()
    if draft and draft.lower() not in ("add a follow-up", "add a follow up"):
        return False
    return True


class BasePaneAdapter:
    """Base interface for engine-specific TUI pane parsing."""

    engine_name: str = "generic"

    def is_idle(self, pane_text: str) -> bool:
        if not pane_text:
            return False
        if _approval_overlay_live(pane_text) or _question_overlay_live(pane_text):
            return False
        lines = [ln.rstrip() for ln in pane_text.splitlines()]
        nonempty = [ln for ln in lines if ln.strip()]
        if not nonempty:
            return False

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

    def _is_bottom_footer_line(self, stripped: str) -> bool:
        low = stripped.lower()
        return (
            "add a follow-up" in low
            or "ctrl+c to stop" in low
            or "enter to send" in low
            or stripped.startswith("→")
            or stripped.startswith("❯")
            or stripped.startswith(">")
            or stripped.startswith("( O)>")
            or stripped.startswith("⏱")
            or low.startswith("cost:")
            or bool(re.match(r"^[━╌─]+\s+\d+%", stripped))
        )

    def _drop_chrome_line(self, stripped: str) -> bool:
        return bool(
            _CHROME_DROP_RE.match(stripped)
            or _ACTIVITY_SUMMARY_RE.match(stripped)
            or _TOOL_TRACE_RE.match(stripped)
        )

    def extract_answer(
        self,
        pane_text: str,
        prompt: str = "",
        extra_stops: Optional[List[str]] = None,
    ) -> str:
        if not pane_text:
            return ""
        raw_lines = [ln.rstrip() for ln in pane_text.splitlines()]

        cut_idx = len(raw_lines)
        for idx in range(len(raw_lines) - 1, -1, -1):
            stripped = raw_lines[idx].strip()
            if not stripped:
                continue
            if self._is_bottom_footer_line(stripped):
                cut_idx = idx
                continue
            break
        body_lines = raw_lines[:cut_idx]

        stops: List[str] = []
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

            if self._drop_chrome_line(s):
                continue

            seen_prose = True
            collected_rev.append(ln)

        cleaned = list(reversed(collected_rev))
        while cleaned and cleaned[0] == "":
            cleaned.pop(0)
        while cleaned and cleaned[-1] == "":
            cleaned.pop()
        return "\n".join(cleaned).strip()

    def extract_error(self, pane_text: str, prompt: str = "") -> str:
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
                or bool(_CURSOR_BOTTOM_STATUS_RE.match(s))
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


class CursorPaneAdapter(BasePaneAdapter):
    """Cursor Agent TUI adapter (handles v2026.11.19 status bar below follow-up box)."""

    engine_name = "cursor"

    def _is_bottom_footer_line(self, stripped: str) -> bool:
        if super()._is_bottom_footer_line(stripped):
            return True
        if _CURSOR_BOTTOM_STATUS_RE.match(stripped):
            return True
        if set(stripped) <= {"─", "━", "╌", "═", "-", "┌", "┐", "└", "┘", "│"}:
            return True
        return False

    def _drop_chrome_line(self, stripped: str) -> bool:
        if super()._drop_chrome_line(stripped):
            return True
        return bool(_CURSOR_BOTTOM_STATUS_RE.match(stripped))


class GoosePaneAdapter(BasePaneAdapter):
    """Goose CLI TUI adapter (handles Cost:/⏱/progress footer & extension banners)."""

    engine_name = "goose"

    @staticmethod
    def _is_goose_footer(ln: str) -> bool:
        low_l = ln.lower()
        return (
            low_l.startswith("cost:")
            or ln.startswith("⏱")
            or bool(re.match(r"^[━╌─]+\s+\d+%", ln))
        )

    def is_idle(self, pane_text: str) -> bool:
        if not pane_text:
            return False
        if _approval_overlay_live(pane_text) or _question_overlay_live(pane_text):
            return False
        lines = [ln.rstrip() for ln in pane_text.splitlines()]
        nonempty = [ln for ln in lines if ln.strip()]
        if not nonempty:
            return False

        # In Goose, once a turn finishes it prints Cost: $... / ⏱ / progress bar followed by > prompt.
        # Old spinner lines (Ctrl+C to interrupt) remain in scrollback above the answer.
        tail_goose = [ln.strip() for ln in nonempty[-6:]]
        last_ln = tail_goose[-1] if tail_goose else ""
        if _hud_looks_busy(last_ln):
            return False

        has_cost_footer = any(self._is_goose_footer(ln) for ln in tail_goose)
        last_low = last_ln.lower()
        at_goose_prompt = (
            last_ln in (">", "❯")
            or "enter to send" in last_low
            or "type your" in last_low
            or bool(re.match(r"^[>❯]\s*$", last_ln))
        )
        if at_goose_prompt and has_cost_footer:
            last_cost_idx = max(i for i, ln in enumerate(tail_goose) if self._is_goose_footer(ln))
            after_cost = "\n".join(tail_goose[last_cost_idx + 1 :])
            if not _hud_looks_busy(after_cost):
                return True
            return False

        # Never treat a submitted Goose prompt (`> Continue the task`) or post-footer
        # non-prompt line (`✓ extensions ready`) as an empty idle prompt.
        if re.match(r"^[>❯]\s+\S", last_ln) and not at_goose_prompt:
            return False
        if has_cost_footer and not at_goose_prompt:
            return False

        return super().is_idle(pane_text)

    def _drop_chrome_line(self, stripped: str) -> bool:
        if super()._drop_chrome_line(stripped):
            return True
        return bool(_GOOSE_CHROME_DROP_RE.match(stripped))


class GenericPaneAdapter(BasePaneAdapter):
    """Fallback adapter for unknown engines."""

    engine_name = "generic"


_CURSOR_ADAPTER = CursorPaneAdapter()
_GOOSE_ADAPTER = GoosePaneAdapter()
_GENERIC_ADAPTER = GenericPaneAdapter()


def get_pane_adapter(engine: str = "", pane_text: str = "") -> BasePaneAdapter:
    """Dispatch strictly by explicit engine name; only inspect pane_text if engine is empty."""
    eng = str(engine or "").strip().lower()
    if eng in ("cursor", "cursor-agent"):
        return _CURSOR_ADAPTER
    if eng == "goose":
        return _GOOSE_ADAPTER
    if eng:
        return _GENERIC_ADAPTER
    # Fallback heuristic only when caller did not supply engine
    pt = pane_text or ""
    if (
        "goose is ready" in pt
        or "__( O)>" in pt
        or "G O O S E" in pt
        or "Enter to send · Ctrl+J newline" in pt
        or bool(re.search(r"^[━╌─]{4,}\s+\d+%\s+\S+/\S+", pt, flags=re.M))
    ):
        return _GOOSE_ADAPTER
    if "Cursor Agent" in pt or "Auto-review" in pt or "Add a follow-up" in pt:
        return _CURSOR_ADAPTER
    return _GENERIC_ADAPTER


def pane_looks_idle_at_followup(pane_text: str, engine: str = "") -> bool:
    return get_pane_adapter(engine=engine, pane_text=pane_text).is_idle(pane_text)


def extract_pane_error(pane_text: str, prompt: str = "", engine: str = "") -> str:
    return get_pane_adapter(engine=engine, pane_text=pane_text).extract_error(pane_text, prompt=prompt)


def extract_pane_answer(
    pane_text: str,
    prompt: str = "",
    extra_stops: Optional[List[str]] = None,
    engine: str = "",
) -> str:
    return get_pane_adapter(engine=engine, pane_text=pane_text).extract_answer(
        pane_text,
        prompt=prompt,
        extra_stops=extra_stops,
    )
