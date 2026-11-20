"""Messaging transport adapters for arouter fleet."""

from __future__ import annotations

from typing import List

from router.fleet.transports.base import Transport
from router.fleet.transports.telegram import TelegramTransport


def default_transports() -> List[Transport]:
    """Return the active messaging transports for the fleet daemon."""
    return [TelegramTransport()]


__all__ = ["Transport", "TelegramTransport", "default_transports"]
