"""Grok TUI follow-up box and on-screen thinking blocks.

Reasoning rows in session.sqlite store an empty ``text`` field. The words the
TUI shows under ``Thinking...`` exist only on the pane, so fleet has to read
them from the capture before they scroll off.
"""
from __future__ import annotations

import re
from typing import Dict, List

_BOX_COMPOSER_RE = re.compile(r"^\s*[│┃|]\s*❯\s*(.*?)\s*[│┃|]\s*$")
_THINKING_HEADER_RE = re.compile(
    r"^\s*(?:◆\s*)?(?:thinking(?:\.{3}|…)?|thought\s+for\s+\d+(?:\.\d+)?s)\s*$",
    re.I,
)
_COLLAPSED_THOUGHT_RE = re.compile(r"thought\s+for\s+\d", re.I)
_WORKED_FOR_RE = re.compile(r"^\s*worked for\b", re.I)
_BOX_ONLY_RE = re.compile(r"^[\s─━╌═│┃╭╮╰╯┌┐└┘├┤┬┴┼]+$")


def grok_composer_draft(pane_text: str) -> str | None:
    """Inner text of the last boxed ``❯`` composer, or None when that box is absent."""
    found: str | None = None
    for ln in (pane_text or "").splitlines():
        match = _BOX_COMPOSER_RE.match(ln)
        if match:
            found = match.group(1).strip()
    return found


def grok_composer_accepts_followup(pane_text: str) -> bool:
    """True when the boxed composer is on screen and empty, even if the HUD is busy.

    Local keystrokes land in that box during a turn. Idle detection does not:
    a spinner makes ``pane_looks_idle_at_followup`` false, and ``│ ❯ │`` is not
    the Cursor ``Add a follow-up`` line the steer path looks for.
    """
    if not pane_text:
        return False
    from router.engines.pane.overlays import _approval_overlay_live
    from router.engines.pane.questions import _question_overlay_live

    if _approval_overlay_live(pane_text) or _question_overlay_live(pane_text):
        return False
    draft = grok_composer_draft(pane_text)
    return draft is not None and draft == ""


def _tool_boundary(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    from router.engines.pane.patterns import _SPINNER_CHARS, _hud_looks_busy

    if stripped[0] in _SPINNER_CHARS:
        return True
    return _hud_looks_busy(stripped)


def grok_visible_thoughts(pane_text: str) -> List[Dict[str, object]]:
    """Thinking blocks still inside the visible pane.

    A ``Thinking...`` header plus the lines under it is the thought. A collapsed
    ``◆ Thought for Ns`` header has already dropped that body; the following
    answer is not part of the thought. ``closed`` is false while the block is
    still the tail above the composer.
    """
    lines = (pane_text or "").splitlines()
    cut = len(lines)
    for idx, ln in enumerate(lines):
        if _BOX_COMPOSER_RE.match(ln):
            cut = idx
    body = lines[:cut]
    out: List[Dict[str, object]] = []
    idx = 0
    while idx < len(body):
        header = body[idx].strip()
        if not _THINKING_HEADER_RE.match(header):
            idx += 1
            continue
        collapsed = bool(_COLLAPSED_THOUGHT_RE.search(header))
        idx += 1
        if collapsed:
            out.append({"text": "", "closed": True, "collapsed": True})
            continue
        chunk: List[str] = []
        closed = False
        while idx < len(body):
            stripped = body[idx].strip()
            if not stripped:
                if chunk:
                    chunk.append("")
                idx += 1
                continue
            if (
                _THINKING_HEADER_RE.match(stripped)
                or _WORKED_FOR_RE.match(stripped)
                or stripped.startswith("❯")
                or _BOX_ONLY_RE.match(stripped)
                or _tool_boundary(stripped)
            ):
                closed = True
                break
            chunk.append(stripped)
            idx += 1
        out.append({"text": "\n".join(chunk).strip(), "closed": closed, "collapsed": False})
    return out
