"""Typed domain contracts for fleet core orchestration (events & commands)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Literal, Optional

EventKind = Literal[
    "session_started",
    "user_turn",
    "turn_ready",
    "turn_pretool",
    "turn_draft",
    "max_turns_pause",
    "session_finished",
    "topic_purged",
]

CommandKind = Literal[
    "send_prompt",
    "kill_session",
    "let_go_session",
    "reopen_topic",
    "toggle_star",
    "show_options",
    "show_log",
    "show_tools",
    "maxturns_continue",
    "abort_autoclose",
    "list_sessions",
]


@dataclass(frozen=True)
class FleetEvent:
    """Outbound domain event emitted by fleet core (watcher / reconciler)."""

    kind: EventKind
    session: str
    sha: str = ""
    text: str = ""
    exit_code: Optional[int] = None
    origin: str = ""
    telemetry: Dict[str, Any] = field(default_factory=dict)
    extra: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class FleetCommand:
    """Inbound control command parsed from a transport (e.g. Telegram callback/message)."""

    kind: CommandKind
    session: str = ""
    sha: str = ""
    text: str = ""
    source: str = "telegram"
    message_id: Optional[int] = None
    thread_id: Optional[int] = None
    extra: Dict[str, Any] = field(default_factory=dict)
