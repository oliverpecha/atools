"""Messaging transport adapters and active broadcast hub for arouter fleet."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from router.fleet.transports.base import Transport

_ACTIVE_TRANSPORTS: Optional[List[Transport]] = None


def default_transports() -> List[Transport]:
    """Return the default messaging transports for the fleet daemon."""
    from router.fleet.transports.telegram import TelegramTransport
    return [TelegramTransport()]


def get_active_transports() -> List[Transport]:
    """Return the currently registered transports (defaults to [TelegramTransport()])."""
    if _ACTIVE_TRANSPORTS is None:
        return default_transports()
    return list(_ACTIVE_TRANSPORTS)


def set_active_transports(transports: Optional[List[Transport]]) -> None:
    """Register the active transports for outbound broadcast (None resets to default)."""
    global _ACTIVE_TRANSPORTS
    _ACTIVE_TRANSPORTS = list(transports) if transports is not None else None


def broadcast_message(
    session: str,
    sha: str,
    text: str,
    extra: Optional[Dict[str, Any]] = None,
) -> bool:
    ok = False
    for t in get_active_transports():
        try:
            if t.send_message(session, sha, text, extra=extra):
                ok = True
        except Exception:
            pass
    return ok


def broadcast_turn_ready(session: str, telemetry: Dict[str, Any]) -> bool:
    ok = False
    for t in get_active_transports():
        try:
            if t.notify_turn_ready(session, telemetry):
                ok = True
        except Exception:
            pass
    return ok


def broadcast_mirror_user_turn(
    session: str,
    user_text: str,
    sha: str = "",
    skip_text: Optional[str] = None,
) -> bool:
    ok = False
    for t in get_active_transports():
        try:
            if t.mirror_user_turn(session, user_text, sha=sha, skip_text=skip_text):
                ok = True
        except Exception:
            pass
    return ok


def broadcast_status(session: str, icon: str = "", suffix: str = "") -> bool:
    ok = False
    for t in get_active_transports():
        try:
            if t.update_status(session, icon=icon, suffix=suffix):
                ok = True
        except Exception:
            pass
    return ok


def broadcast_typing(session: str) -> None:
    for t in get_active_transports():
        try:
            t.send_typing(session)
        except Exception:
            pass


def __getattr__(name: str) -> Any:
    if name == "TelegramTransport":
        from router.fleet.transports.telegram import TelegramTransport
        return TelegramTransport
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "Transport",
    "TelegramTransport",
    "default_transports",
    "get_active_transports",
    "set_active_transports",
    "broadcast_message",
    "broadcast_turn_ready",
    "broadcast_mirror_user_turn",
    "broadcast_status",
    "broadcast_typing",
]
