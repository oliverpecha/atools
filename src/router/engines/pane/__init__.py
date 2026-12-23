"""Public package facade for engine pane adapters, overlays, and question parsers."""
from __future__ import annotations
import os
import re
from typing import Dict, List, Optional

from router.engines.pane.patterns import (
    _IDLE_HINTS,
    _ACTIVITY_SUMMARY_RE,
    _CHROME_DROP_RE,
    _CURSOR_BOTTOM_STATUS_RE,
    _GOOSE_CHROME_DROP_RE,
    _TOOL_BOUNDARY_RE,
    _TOOL_TRACE_RE,
    _APPROVAL_WAIT_RE,
    _APPROVAL_ACTION_RE,
    _APPROVAL_CODEISH_RE,
    _APPROVAL_REJECT_RE,
    _ASKQUESTION_HEADER_RE,
    _QUESTION_OPTION_RE,
    _ANSI_RE,
    _BOX_QUESTION_INDEX_RE,
    _BOX_NAV_HINT_RE,
    _BOX_OPTION_RE,
    _BOX_TOP_RE,
    _BOX_BOTTOM_RE,
    _SPINNER_CHARS,
    _ACTIVE_STATUS_WORDS,
    _BRAILLE_RE,
    _RUNNING_HUD_RE,
    _FOLLOWUPS_PANEL_RE,
    _PANE_ERROR_LINE_RE,
    _RATE_LIMIT_RETRYABLE_RE,
    _HARD_SPEND_CAP_EXHAUSTED_RE,
    _RATE_LIMIT_BACKOFF_SCHEDULE,
    _line_has_active_status_word,
    _hud_looks_busy,
    _pane_nonempty_tail,
    _followups_panel_open,
    _is_followup_or_prompt_line,
    _followup_composer_visible,
    _line_is_user_prompt,
    _pane_since_prompt,
    _pane_progress_line,
    _pane_chrome_excerpt,
    _is_retryable_rate_limit_error,
)

from router.engines.pane.overlays import (
    _approval_overlay_live,
    _approval_snippet,
    _auto_approve_overlays_enabled,
    build_approval_keyboard,
    _pane_needs_approval,
    _pane_approval_rejected,
    goose_tui_idle_composer,
    goose_initial_prompt_ready,
    composer_draft_from_pane,
    composer_ready_for_inject,
    composer_ready_for_steer,
)

from router.engines.pane.questions import (
    parse_askquestion_tool_input,
    askquestion_payload_from_tool_block,
    _plain_pane_line,
    _box_inner,
    _parse_one_boxed_question,
    _parse_boxed_cursor_question,
    _parse_askquestion_dump,
    parse_grok_question,
    parse_cursor_question,
    _question_overlay_live,
    _question_prompt_text,
    _question_choice_options,
    _question_stable_key,
    format_question_telegram,
    resolve_question_inject_target,
    _question_snippet,
    _is_other_question_option,
    build_question_keyboard,
)

from router.engines.pane.grok_live import (
    grok_composer_accepts_followup,
    grok_composer_draft,
    grok_visible_thoughts,
)

from router.engines.pane.adapters import (
    BasePaneAdapter,
    GrokPaneAdapter,
    CursorPaneAdapter,
    GoosePaneAdapter,
    GenericPaneAdapter,
    _GROK_ADAPTER,
    _CURSOR_ADAPTER,
    _GOOSE_ADAPTER,
    _GENERIC_ADAPTER,
    get_pane_adapter,
    pane_looks_idle_at_followup,
    extract_pane_error,
    extract_pane_answer,
)
