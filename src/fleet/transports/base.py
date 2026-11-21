"""Abstract messaging transport protocol for arouter fleet."""

from __future__ import annotations

from typing import Any, Dict, Optional, Protocol, runtime_checkable


@runtime_checkable
class Transport(Protocol):
    """Minimal interface a messaging backend must implement to drive the fleet."""

    name: str

    # --- Inbound ---
    def start(self) -> None:
        """One-time startup hook (e.g. register bot commands, load cursor/offset)."""
        ...

    def poll_tick(self, timeout: int = 2) -> None:
        """Poll for inbound events and dispatch them."""
        ...

    def route_update(self, update: dict[str, Any]) -> str:
        """Route a single inbound transport event and return a status label."""
        ...

    # --- Outbound ---
    def send_message(
        self,
        session: str,
        sha: str,
        text: str,
        extra: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Send a status/command/reply message for a session."""
        ...

    def notify_turn_ready(self, session: str, telemetry: Dict[str, Any]) -> bool:
        """Deliver a completed assistant turn notification."""
        ...

    def mirror_user_turn(
        self,
        session: str,
        user_text: str,
        sha: str = "",
        skip_text: Optional[str] = None,
    ) -> bool:
        """Mirror a user prompt typed directly in tmux/VPS."""
        ...

    def update_status(self, session: str, icon: str = "", suffix: str = "") -> bool:
        """Update the session's channel/topic status indicator."""
        ...

    def send_typing(self, session: str) -> None:
        """Emit a typing/working indicator for a session."""
        ...
