"""Abstract messaging transport protocol for arouter fleet."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class Transport(Protocol):
    """Minimal interface a messaging backend must implement to drive the fleet."""

    name: str

    def start(self) -> None:
        """One-time startup hook (e.g. register bot commands, load cursor/offset)."""
        ...

    def poll_tick(self, timeout: int = 2) -> None:
        """Poll for inbound events and dispatch them."""
        ...

    def route_update(self, update: dict[str, Any]) -> str:
        """Route a single inbound transport event and return a status label."""
        ...
