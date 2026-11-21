"""Lightweight lifecycle hook dispatcher for router.process.

Keeps router/process.py free of direct router.notify or fleet imports while
preserving default notification behavior for standalone CLI invocations.
"""

from __future__ import annotations

import os
from typing import Any, Callable, Dict, List

HookFn = Callable[[Dict[str, Any]], None]

_HOOKS: Dict[str, List[HookFn]] = {
    "session_started": [],
    "session_finished": [],
    "user_turn": [],
}


def register_hook(event: str, fn: HookFn) -> None:
    lst = _HOOKS.setdefault(event, [])
    if fn not in lst:
        lst.append(fn)


def clear_hooks(event: str | None = None) -> None:
    if event is None:
        for lst in _HOOKS.values():
            lst.clear()
    elif event in _HOOKS:
        _HOOKS[event].clear()


def emit_session_finished(session_name: str) -> None:
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return
    payload = {"session": session_name}
    handlers = list(_HOOKS.get("session_finished") or ())
    if handlers:
        for fn in handlers:
            try:
                fn(payload)
            except Exception:
                pass
        return
    try:
        from router.notify import notify_session_finished
        notify_session_finished(session_name)
    except Exception:
        pass


def emit_session_started(
    session_name: str,
    prompt: str = "",
    *,
    origin: str = "",
    resumed_from: str = "",
) -> None:
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return
    payload = {
        "session": session_name,
        "prompt": prompt,
        "origin": origin,
        "resumed_from": resumed_from,
    }
    handlers = list(_HOOKS.get("session_started") or ())
    if handlers:
        for fn in handlers:
            try:
                fn(payload)
            except Exception:
                pass
        return
    try:
        from router.notify import announce_session_started
        announce_session_started(
            session_name,
            prompt,
            origin=origin,
            resumed_from=resumed_from,
        )
    except Exception:
        pass


def emit_user_turn(
    session_name: str,
    text: str,
    *,
    sha: str = "",
    launch: bool = False,
) -> None:
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return
    payload = {
        "session": session_name,
        "text": text,
        "sha": sha,
        "launch": launch,
    }
    handlers = list(_HOOKS.get("user_turn") or ())
    if handlers:
        for fn in handlers:
            try:
                fn(payload)
            except Exception:
                pass
        return
    try:
        from router.notify import mirror_user_turn_if_needed
        mirror_user_turn_if_needed(
            session_name,
            text,
            sha=sha,
            launch=launch,
        )
    except Exception:
        pass
