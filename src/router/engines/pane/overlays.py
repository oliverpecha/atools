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


def _approval_overlay_live(pane_text: str) -> bool:
    """True only when a live Cursor DecisionSurface modal is blocking input."""
    if not pane_text:
        return False
    if _pane_facade()._followup_composer_visible(pane_text):
        return False
    if "tell the agent what to do instead" in pane_text.lower():
        return False
    tail = [
        ln.strip()
        for ln in _pane_facade()._pane_nonempty_tail(pane_text, 24)
        if ln.strip() and not _pane_facade()._APPROVAL_CODEISH_RE.match(ln.strip())
    ]
    if not tail:
        return False
    joined = "\n".join(tail)
    if _pane_facade()._APPROVAL_REJECT_RE.search(joined):
        return False
    has_wait = any(_pane_facade()._APPROVAL_WAIT_RE.search(ln) for ln in tail)
    has_action = any(_pane_facade()._APPROVAL_ACTION_RE.search(ln) for ln in tail)
    return bool(has_wait and (has_action or any("auto-review" in ln.lower() or ln.startswith("$ ") for ln in tail))) or bool(has_wait)

def _approval_snippet(pane_text: str) -> str:
    """Extract the command/file preview, title, Auto-review reason, and options from the live overlay."""
    tail = [
        ln.strip()
        for ln in _pane_facade()._pane_nonempty_tail(pane_text, 24)
        if ln.strip() and not _pane_facade()._APPROVAL_CODEISH_RE.match(ln.strip())
    ]
    if not tail:
        return ""
    title_idx = None
    for idx, ln in enumerate(tail):
        if _pane_facade()._APPROVAL_WAIT_RE.search(ln):
            title_idx = idx
            break
    if title_idx is not None:
        start = max(0, title_idx - 4)
        window = [
            ln[:200]
            for ln in tail[start : title_idx + 6]
            if not _pane_facade()._RUNNING_HUD_RE.search(ln)
        ]
        return "\n".join(window[:7])
    bits: List[str] = []
    for ln in tail[-12:]:
        if (
            ln.startswith("$ ")
            or "auto-review:" in ln.lower()
            or _pane_facade()._APPROVAL_WAIT_RE.search(ln)
            or _pane_facade()._APPROVAL_ACTION_RE.search(ln)
        ):
            bits.append(ln[:200])
    return "\n".join(bits[:6])

def _auto_approve_overlays_enabled() -> bool:
    return _pane_facade().os.environ.get("ATOOLS_AUTO_APPROVE_OVERLAY", "").strip().lower() in ("1", "true", "yes")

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

def _pane_needs_approval(pane_text: str) -> bool:
    return _pane_facade()._approval_overlay_live(pane_text)

def _pane_approval_rejected(pane_text: str) -> bool:
    tail = [
        ln.strip()
        for ln in _pane_facade()._pane_nonempty_tail(pane_text, 20)
        if ln.strip() and not _pane_facade()._APPROVAL_CODEISH_RE.match(ln.strip())
    ]
    return bool(_pane_facade()._APPROVAL_REJECT_RE.search("\n".join(tail)))

def goose_tui_idle_composer(pane_text: str) -> bool:
    """True when Goose showed an empty idle composer (extensions may still be loading)."""
    if not pane_text:
        return False
    low = pane_text.lower()
    if "press ctrl+c again to exit" in low or "session closed" in low:
        return False
    if "goose is ready" not in low and "extensions ready" not in low:
        return False
    if "enter to send" not in low and not _pane_facade().re.search(r"(?m)^>\s*$", pane_text):
        return False
    return _pane_facade().composer_ready_for_inject(pane_text, engine="goose")

def goose_initial_prompt_ready(pane_text: str) -> bool:
    """True when Goose finished extension load and the empty composer can take keys."""
    if not _pane_facade().goose_tui_idle_composer(pane_text):
        return False
    low = pane_text.lower()
    if "extensions ready" not in low:
        return False
    ready_idx = low.rfind("extensions ready")
    load_idx = low.rfind("loading extensions")
    if load_idx > ready_idx:
        return False
    return True

def composer_draft_from_pane(pane_text: str) -> str:
    """Text currently in the Agent follow-up box (not prior transcript)."""
    lines = [ln.rstrip() for ln in (pane_text or "").splitlines()]
    start = None
    for idx, ln in enumerate(lines):
        if _pane_facade()._is_followup_or_prompt_line(ln):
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
            s = _pane_facade().re.sub(r"(?i)ctrl\+c to stop.*", "", s).strip()
            if not s:
                continue
        if (
            _pane_facade()._line_has_active_status_word(s)
            or "auto-review" in low
            or s.startswith("🟢")
            or s.startswith("~")
            or _pane_facade().re.match(r"^\d+\s+task", low)
        ):
            break
        chunk.append(s)
    if not chunk:
        return ""
    first = _pane_facade().re.sub(r"^[→❯›»>\s]+", "", chunk[0]).strip()
    rest = chunk[1:]
    text = first + "".join(rest)
    text = _pane_facade().re.sub(r"(?i)add a follow-up", "", text)
    text = _pane_facade().re.sub(r"(?i)ctrl\+c to stop", "", text)
    text = _pane_facade().re.sub(r"(?i)enter to send\s*·\s*ctrl\+j newline", "", text)
    return text.strip()

def composer_ready_for_inject(pane_text: str, engine: str = "") -> bool:
    """True only for a truly idle empty follow-up box (no steer / no draft / no HUD)."""
    if _pane_facade()._question_overlay_live(pane_text) or _pane_facade()._approval_overlay_live(pane_text):
        return False
    if not _pane_facade().pane_looks_idle_at_followup(pane_text, engine=engine):
        return False
    if _pane_facade()._FOLLOWUPS_PANEL_RE.search(pane_text or ""):
        return False
    draft = _pane_facade().composer_draft_from_pane(pane_text).strip()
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
    if _pane_facade()._approval_overlay_live(pane_text) or _pane_facade()._question_overlay_live(pane_text):
        return False
    if not _pane_facade()._followup_composer_visible(pane_text):
        return False
    draft = _pane_facade().composer_draft_from_pane(pane_text).strip()
    if draft and draft.lower() not in ("add a follow-up", "add a follow up"):
        return False
    return True
