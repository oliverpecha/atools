"""7-category Telegram message & lifecycle taxonomy for arouter fleet."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Dict, Optional

from fleet.timeouts import DEFAULT_TIMEOUTS as _FLEET_TIMEOUTS


class MessageCategory(str, Enum):
    TRANSCRIPT = "transcript"
    COGNITION = "cognition"
    ERROR_APPROVAL = "error_approval"
    LIFECYCLE_CONTROLS = "lifecycle_controls"
    SESSION_PANEL = "session_panel"
    MICRO_SIGNAL = "micro_signal"
    TOPIC_MUTATION = "topic_mutation"
    DESTRUCTIVE_CONFIRM = "destructive_confirm"


@dataclass(frozen=True)
class CategoryPolicy:
    category: MessageCategory
    origin: str
    scope: str
    persistence: str
    track_in_tg_msgs: bool
    ephemeral_kind: Optional[str] = None
    default_ttl_s: Optional[float] = None


CATEGORY_POLICIES: Dict[MessageCategory, CategoryPolicy] = {
    MessageCategory.TRANSCRIPT: CategoryPolicy(
        category=MessageCategory.TRANSCRIPT,
        origin="user_or_engine",
        scope="session_topic",
        persistence="persistent",
        track_in_tg_msgs=True,
    ),
    MessageCategory.COGNITION: CategoryPolicy(
        category=MessageCategory.COGNITION,
        origin="engine_watcher",
        scope="session_topic",
        persistence="persistent",
        track_in_tg_msgs=True,
    ),
    MessageCategory.ERROR_APPROVAL: CategoryPolicy(
        category=MessageCategory.ERROR_APPROVAL,
        origin="engine_watcher",
        scope="session_topic",
        persistence="persistent_editable",
        track_in_tg_msgs=True,
    ),
    MessageCategory.LIFECYCLE_CONTROLS: CategoryPolicy(
        category=MessageCategory.LIFECYCLE_CONTROLS,
        origin="fleet_or_router",
        scope="topic_and_general",
        persistence="persistent_or_countdown",
        track_in_tg_msgs=True,
        ephemeral_kind="countdown",
    ),
    MessageCategory.SESSION_PANEL: CategoryPolicy(
        category=MessageCategory.SESSION_PANEL,
        origin="fleet",
        scope="general",
        persistence="ephemeral",
        track_in_tg_msgs=True,
        ephemeral_kind="panel",
        default_ttl_s=_FLEET_TIMEOUTS.session_panel_ttl_s,
    ),
    MessageCategory.MICRO_SIGNAL: CategoryPolicy(
        category=MessageCategory.MICRO_SIGNAL,
        origin="fleet",
        scope="chat_or_topic",
        persistence="transient",
        track_in_tg_msgs=False,
        ephemeral_kind="react",
    ),
    MessageCategory.TOPIC_MUTATION: CategoryPolicy(
        category=MessageCategory.TOPIC_MUTATION,
        origin="fleet",
        scope="session_topic",
        persistence="stateful",
        track_in_tg_msgs=False,
    ),
    MessageCategory.DESTRUCTIVE_CONFIRM: CategoryPolicy(
        category=MessageCategory.DESTRUCTIVE_CONFIRM,
        origin="fleet",
        scope="topic_and_general",
        persistence="ephemeral",
        track_in_tg_msgs=True,
        ephemeral_kind="countdown",
        default_ttl_s=15.0,
    ),
}

_MODE_TO_CATEGORY: Dict[str, MessageCategory] = {
    # 1. Transcript Messages
    "turn": MessageCategory.TRANSCRIPT,
    "user_turn": MessageCategory.TRANSCRIPT,
    "attachment": MessageCategory.TRANSCRIPT,
    "document": MessageCategory.TRANSCRIPT,
    # 2. Cognition Bubbles
    "thought": MessageCategory.COGNITION,
    "plan": MessageCategory.COGNITION,
    "cognition": MessageCategory.COGNITION,
    # 3. Error & Approval Cards
    "error": MessageCategory.ERROR_APPROVAL,
    "approval": MessageCategory.ERROR_APPROVAL,
    "question": MessageCategory.ERROR_APPROVAL,
    "max_turns": MessageCategory.ERROR_APPROVAL,
    # 4. Lifecycle & Controls
    "spawn": MessageCategory.LIFECYCLE_CONTROLS,
    "finished": MessageCategory.LIFECYCLE_CONTROLS,
    "status": MessageCategory.LIFECYCLE_CONTROLS,
    "system": MessageCategory.LIFECYCLE_CONTROLS,
    "lifecycle": MessageCategory.LIFECYCLE_CONTROLS,
    "controls": MessageCategory.LIFECYCLE_CONTROLS,
    "countdown": MessageCategory.LIFECYCLE_CONTROLS,
    "readme": MessageCategory.LIFECYCLE_CONTROLS,
    "none": MessageCategory.LIFECYCLE_CONTROLS,
    # 5. Session Panel
    "ps": MessageCategory.SESSION_PANEL,
    "sessions_panel": MessageCategory.SESSION_PANEL,
    # Destructive confirmation (Pattern C: ⚠️ confirm / ✖️ cancel, 15s fail-closed)
    "destructive_confirm": MessageCategory.DESTRUCTIVE_CONFIRM,
}

_METHOD_TO_CATEGORY: Dict[str, MessageCategory] = {
    "setMessageReaction": MessageCategory.MICRO_SIGNAL,
    "pinChatMessage": MessageCategory.MICRO_SIGNAL,
    "sendChatAction": MessageCategory.MICRO_SIGNAL,
    "setMyCommands": MessageCategory.MICRO_SIGNAL,
    "createForumTopic": MessageCategory.TOPIC_MUTATION,
    "editForumTopic": MessageCategory.TOPIC_MUTATION,
    "closeForumTopic": MessageCategory.TOPIC_MUTATION,
    "reopenForumTopic": MessageCategory.TOPIC_MUTATION,
    "deleteForumTopic": MessageCategory.TOPIC_MUTATION,
    "getForumTopicIconStickers": MessageCategory.TOPIC_MUTATION,
}


def resolve_category(
    mode: str = "turn",
    *,
    explicit: Optional[str] = None,
    method: str = "",
) -> MessageCategory:
    """Resolve a Telegram dispatch into one of the 7 canonical categories."""
    if explicit is not None and str(explicit).strip():
        raw = str(explicit).strip().lower()
        for cat in MessageCategory:
            if raw == cat.value:
                return cat
        raise ValueError(f"Unknown Telegram MessageCategory: {explicit!r}")
    if method and method in _METHOD_TO_CATEGORY:
        return _METHOD_TO_CATEGORY[method]
    m = str(mode or "turn").strip().lower()
    return _MODE_TO_CATEGORY.get(m, MessageCategory.TRANSCRIPT)


def policy_for(category: MessageCategory) -> CategoryPolicy:
    return CATEGORY_POLICIES[category]
