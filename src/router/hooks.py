"""Lightweight lifecycle hook dispatcher for router.process.

Keeps router/process.py completely free of fleet or notification imports.
When no listener is registered, emissions are pure no-ops. Composition roots
(such as router.cli or fleet.daemon) may optionally register fleet handlers.
"""

from __future__ import annotations

import os
import sys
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


def _dispatch(event: str, payload: Dict[str, Any]) -> None:
    if os.environ.get("ATOOLS_NOTIFY_DISABLE") == "1":
        return
    for fn in list(_HOOKS.get(event) or ()):
        try:
            fn(payload)
        except Exception as exc:
            print(f"warning: router hook '{event}' failed: {exc}", file=sys.stderr)


def emit_session_finished(session_name: str) -> None:
    _dispatch("session_finished", {"session": session_name})


def emit_session_started(
    session_name: str,
    prompt: str = "",
    *,
    origin: str = "",
    resumed_from: str = "",
) -> None:
    _dispatch(
        "session_started",
        {
            "session": session_name,
            "prompt": prompt,
            "origin": origin,
            "resumed_from": resumed_from,
        },
    )


def emit_user_turn(
    session_name: str,
    text: str,
    *,
    sha: str = "",
    launch: bool = False,
) -> None:
    _dispatch(
        "user_turn",
        {
            "session": session_name,
            "text": text,
            "sha": sha,
            "launch": launch,
        },
    )


def emit_empty_turn_exhausted(session_name: str, retries: int) -> None:
    _dispatch(
        "empty_turn_exhausted",
        {"session": session_name, "retries": int(retries)},
    )
