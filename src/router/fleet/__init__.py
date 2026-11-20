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

__all__ = [
    "BasePaneAdapter",
    "CursorPaneAdapter",
    "GenericPaneAdapter",
    "GoosePaneAdapter",
    "build_approval_keyboard",
    "composer_draft_from_pane",
    "composer_ready_for_inject",
    "composer_ready_for_steer",
    "extract_pane_answer",
    "extract_pane_error",
    "get_pane_adapter",
    "pane_looks_idle_at_followup",
]
