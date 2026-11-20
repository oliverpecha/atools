"""arouter fleet package: decomposed pane adapters, tmux I/O, reconciler, supervisor."""

from router.fleet.pane import (
    BasePaneAdapter,
    CursorPaneAdapter,
    GenericPaneAdapter,
    GoosePaneAdapter,
    build_approval_keyboard,
    composer_draft_from_pane,
    composer_ready_for_inject,
    composer_ready_for_steer,
    extract_pane_answer,
    extract_pane_error,
    get_pane_adapter,
    pane_looks_idle_at_followup,
)
from router.fleet.reconciler import (
    reconcile_forum_topics,
    reconcile_inbound_topic,
)
from router.fleet.supervisor import (
    FLEET_SESSION_NAME,
    FLEET_UNIT,
    fleet_status,
    start_fleet,
    stop_fleet,
)
from router.fleet.tmux_io import (
    capture_pane,
    clear_live_composer,
    inject_live_reply,
    inject_steer_reply,
    tmux_session_attached,
)

from router.fleet.watcher import (
    fingerprint_turn,
    is_usable_turn_text,
    watch_turns_once,
)

__all__ = [
    "BasePaneAdapter",
    "CursorPaneAdapter",
    "FLEET_SESSION_NAME",
    "FLEET_UNIT",
    "GenericPaneAdapter",
    "GoosePaneAdapter",
    "build_approval_keyboard",
    "capture_pane",
    "clear_live_composer",
    "composer_draft_from_pane",
    "composer_ready_for_inject",
    "composer_ready_for_steer",
    "extract_pane_answer",
    "extract_pane_error",
    "fleet_status",
    "get_pane_adapter",
    "inject_live_reply",
    "inject_steer_reply",
    "pane_looks_idle_at_followup",
    "reconcile_forum_topics",
    "reconcile_inbound_topic",
    "start_fleet",
    "stop_fleet",
    "fingerprint_turn",
    "is_usable_turn_text",
    "tmux_session_attached",
    "watch_turns_once",
]
