"""Post Grok TUI thinking blocks as Goose-style milestone cards."""
from __future__ import annotations

import sys
from typing import Any, Dict


def _watcher_facade():
    mod = sys.modules.get("fleet.core.watcher")
    if mod is None:
        import fleet.core.watcher as mod
    return mod


def _emit_grok_pane_milestones(
    session: str,
    pane_txt: str,
    sess_state: Dict[str, Any],
    telemetry: Dict[str, Any],
) -> bool:
    """Emit thinking text that has left the open pane block.

    Cards use the milestone kind, so the topic leaves vibing for 📍 Milestone
    the same way a Goose Plan/Finding bubble does. Streaming text stays in
    ``grok_open_thought`` until the block closes, collapses, or scrolls off.
    """
    from fleet.state import bubble_fingerprint
    from router.engines.pane.grok_live import grok_visible_thoughts

    user_turns = telemetry.get("user_turns") or 0
    if sess_state.get("grok_milestone_turn") != user_turns:
        sess_state["grok_milestone_turn"] = user_turns
        sess_state["grok_milestone_fps"] = []
        sess_state.pop("grok_open_thought", None)

    visible = grok_visible_thoughts(pane_txt)
    open_text = ""
    closed: list[str] = []
    for item in visible:
        if item.get("collapsed"):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        if item.get("closed"):
            closed.append(text)
        else:
            open_text = text

    prev = str(sess_state.get("grok_open_thought") or "").strip()
    posted = False
    seen = sess_state.setdefault("grok_milestone_fps", [])

    def emit(text: str) -> None:
        nonlocal posted
        body = text.strip()
        if len(body) < 12:
            return
        fp = bubble_fingerprint(body)
        if fp in seen:
            return
        sha = str(telemetry.get("sha") or "")
        excerpt = body if len(body) <= 900 else body[:899].rstrip() + "…"
        event_id = f"milestone:{sha}:{user_turns}:grok:{fp}"
        if _watcher_facade()._emit_status_card(
            session, excerpt, sess_state, telemetry, "milestone", event_id
        ):
            seen.append(fp)
            posted = True

    if prev and not open_text and prev not in closed:
        emit(prev)
    for text in closed:
        emit(text)
    if open_text:
        sess_state["grok_open_thought"] = open_text
    else:
        sess_state.pop("grok_open_thought", None)
    return posted
