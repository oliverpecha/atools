"""Deprecated compatibility alias module forwarding `cursor_cli` to `grok_cli`."""
from __future__ import annotations

from .grok_cli import (
    GrokCliAdapter,
    _normalize_grok_usage as _normalize_cursor_usage,
    parse_grok_json as parse_cursor_json,
    parse_grok_stream_json as parse_cursor_stream_json,
)


class CursorCliAdapter(GrokCliAdapter):
    """Compatibility alias for legacy `adapter: cursor_cli` benchmark manifests."""

    name = "cursor_cli"


__all__ = [
    "CursorCliAdapter",
    "GrokCliAdapter",
    "_normalize_cursor_usage",
    "parse_cursor_json",
    "parse_cursor_stream_json",
]
