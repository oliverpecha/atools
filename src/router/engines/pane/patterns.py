from __future__ import annotations
import os
import re
from typing import Dict, List, Optional
import sys

def _pane_facade():
    mod = sys.modules.get("router.engines.pane")
    if mod is None:
        import router.engines.pane as mod
    return mod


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
    r"\\____\).*|L\s+L(?:\s+goose is ready.*)?|"
    r"●\s*(?:new|resumed)\s+session\b.*|\d{8}_\d+\s*·\s*/.*|"
    r"[✓⏳]\s*(?:loading\s+)?extensions.*|"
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
    r"sudo authentication required|"
    r"do you trust the contents of this directory\?|"
    r"tool approval request|"
    r"would like to call the above tool,\s*do you allow\?|"
    r"no,\s*reject\s*\(type to add feedback\)|"
    r"never allow:|"
    r"yes,\s*and don't ask again for anything|"
    r"tab:next option",
    re.I,
)

_APPROVAL_ACTION_RE = re.compile(
    r"run \(once\)|run outside sandbox \(once\)|allow once|"
    r"skip & tell the agent|run everything|"
    r"proceed\s+\(y\)|delete\s+\(y\)|fetch\s+\(y\)|"
    r"allow search\s+\(y\)|reject & propose changes|approve mode switch|"
    r"\(y\)\s*run|\(n\)\s*skip|allow\s*\(y\)|always\s*\(tab\)|reject\s*\(n\)|"
    r"yes,\s*proceed|no,\s*quit|no,\s*reject|allow \(allow the tool call once\)|always allow|always-approve mode",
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
    return any(_pane_facade().re.search(rf"\b{word}\b", lowered) for word in _pane_facade()._ACTIVE_STATUS_WORDS)

def _hud_looks_busy(text: str) -> bool:
    """True for TUI activity HUD (spinners / Running N / follow-ups panel)."""
    blob = text or ""
    if not blob.strip():
        return False
    if _pane_facade()._FOLLOWUPS_PANEL_RE.search(blob):
        return True
    if _pane_facade()._RUNNING_HUD_RE.search(blob):
        return True
    low_blob = blob.lower()
    if "ctrl+c to interrupt" in low_blob or "esc to interrupt" in low_blob:
        return True
    if any(ch in blob for ch in _pane_facade()._SPINNER_CHARS):
        return True
    if _pane_facade()._BRAILLE_RE.search(blob):
        return True
    return False

def _pane_nonempty_tail(pane_text: str, n: int = 20) -> List[str]:
    lines = [ln.rstrip() for ln in (pane_text or "").splitlines() if ln.strip()]
    return lines[-n:] if lines else []

def _followups_panel_open(pane_text: str) -> bool:
    return bool(_pane_facade()._FOLLOWUPS_PANEL_RE.search(pane_text or ""))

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
    if _pane_facade()._APPROVAL_ACTION_RE.search(stripped) or _pane_facade()._APPROVAL_WAIT_RE.search(stripped):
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
        or bool(_pane_facade().re.match(r"^>\s*$", stripped))
    )

def _followup_composer_visible(pane_text: str) -> bool:
    tail = _pane_facade()._pane_nonempty_tail(pane_text, 12)
    for ln in tail:
        low = ln.strip().lower()
        if "add a follow-up" in low or "add a follow up" in low:
            return True
        if _pane_facade()._is_followup_or_prompt_line(ln):
            if _pane_facade()._APPROVAL_ACTION_RE.search(ln) or _pane_facade()._APPROVAL_WAIT_RE.search(ln):
                continue
            return True
    return False

def _line_is_user_prompt(line: str, prompt_norm: str) -> bool:
    if _pane_facade()._APPROVAL_ACTION_RE.search(line or "") or _pane_facade()._APPROVAL_WAIT_RE.search(line or ""):
        return False
    sl = (line or "").strip().lower()
    sl = _pane_facade().re.sub(r"^[→❯›»>\s]+", "", sl).strip()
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
            _pane_facade()._APPROVAL_ACTION_RE.search(stripped) or _pane_facade()._APPROVAL_WAIT_RE.search(stripped)
        ):
            last = i
            continue
        if pn and _pane_facade()._line_is_user_prompt(ln, pn):
            last = i
    if last < 0:
        return pane_txt or ""
    return "\n".join(lines[last + 1 :])

def _pane_progress_line(pane_text: str) -> str:
    """Short Cursor HUD line (model · % · files)."""
    for ln in reversed((pane_text or "").splitlines()):
        s = ln.strip()
        if not s:
            continue
        if _pane_facade()._ACTIVITY_SUMMARY_RE.match(s):
            return s
        if _pane_facade().re.search(r"\d+\s+files?\s+edited", s, _pane_facade().re.I):
            return _pane_facade().re.sub(r"\s*Auto-review.*", "", s, flags=_pane_facade().re.I).strip()
        if _pane_facade().re.search(r"\d+(?:\.\d+)?%", s) and "·" in s:
            return _pane_facade().re.sub(r"\s*Auto-review.*", "", s, flags=_pane_facade().re.I).strip()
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
        if _pane_facade()._TOOL_TRACE_RE.match(s) or _pane_facade()._ACTIVITY_SUMMARY_RE.match(s):
            taken.append(raw)
            in_trace = True
            continue
        if in_trace and _pane_facade().re.match(r"^\s{6,}\S", ln):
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
    if _pane_facade()._HARD_SPEND_CAP_EXHAUSTED_RE.search(s):
        return False
    return bool(_pane_facade()._RATE_LIMIT_RETRYABLE_RE.search(s))
