"""Public package facade for fleet turn-watching, milestone/thought/overlay emission, and busy ticks."""
from __future__ import annotations
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from fleet.engines.pane import (
    _APPROVAL_ACTION_RE,
    _approval_overlay_live,
    _approval_snippet,
    _is_retryable_rate_limit_error,
    _pane_approval_rejected,
    _pane_chrome_excerpt,
    _pane_nonempty_tail,
    _pane_since_prompt,
    _question_overlay_live,
    _question_snippet,
    build_approval_keyboard,
    build_question_keyboard,
    composer_draft_from_pane,
    extract_pane_answer,
    extract_pane_error,
    pane_looks_idle_at_followup,
    parse_cursor_question,
)
from fleet.core.reconciler import reconcile_forum_topics
from fleet.supervisor import FLEET_SESSION_NAME, _fleet_log
from fleet.transports import (
    broadcast_message,
    broadcast_mirror_user_turn,
    broadcast_status,
    broadcast_turn_ready,
    broadcast_typing,
)
from fleet.engines.tmux_io import (
    _clear_stale_composer_draft,
    _dismiss_followups_panel,
    _unstall_approval_prompt,
    capture_pane,
    inject_live_reply,
)
from router.process import get_running_sessions, load_session_metadata

from fleet.core.watcher.helpers import (
    _tg_hook,
    _WATCH_STATE,
    _RATE_LIMIT_BACKOFF_SCHEDULE,
    _auto_approve_overlays_enabled,
    _session_engine,
    _is_goose_session,
    _is_prompt_echo,
    is_usable_turn_text,
    fingerprint_turn,
    _get_telemetry,
    _notify_turn,
    _mirror_user_prompt,
    _transcript_still_writing,
    _set_topic_phase,
    _emit_typing,
    _same_turn_answer,
)

from fleet.core.watcher.grok_cards import (
    _emit_grok_pane_milestones,
)

from fleet.core.watcher.milestones import (
    _STATUS_PHASE,
    _STATUS_FOOTER,
    _MILESTONE_KEYWORDS,
    _MILESTONE_BUBBLE_RE,
    _format_milestone_excerpt,
    _status_footer,
    _emit_kind_feedback,
    _emit_processing_feedback,
    _plan_excerpt,
    _turn_bubbles_from_telemetry,
    _emit_status_card,
    _emit_plan_status,
    _flush_unposted_milestones_before_ready,
    _emit_native_thoughts,
    _emit_pane_chrome,
)

from fleet.core.watcher.overlays import (
    _approval_notice_from_event,
    _approval_events_for_tick,
    _emit_approval_status,
    _emit_question_status,
)

from fleet.core.watcher.loop import (
    _busy_tick,
    watch_turns_once,
)
