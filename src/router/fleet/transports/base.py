"""Abstract messaging transport protocol for arouter fleet."""

from __future__ import annotations

from typing import Any, Protocol


class Transport(Protocol):
    """Minimal interface a messaging backend must implement to drive the fleet."""

    name: str

    def poll_once(self, offset: int, timeout: int = 2, apply: bool = True) -> int:
        """Poll for inbound events and dispatch them, returning the next offset."""
        ...

    def route_update(self, update: dict[str, Any]) -> str:
        """Route a single inbound transport event and return a status label."""
        ...
