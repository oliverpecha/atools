"""arouter fleet daemon: 2s turn watcher + Telegram control plane (WI-TOOLS-18).

Pane scrape still uses bottom-up extraction (WI-TOOLS-17): scan upward from
'-> Add a follow-up', stop at the last tool/diff block, and drop TUI chrome.

WI-TOOLS-18:
1. Mirror CLI/SSH user prompts ('👤 <prompt>') into the session topic.
2. Deduplicate Telegram-typed prompts (react ⚡ / 🔥 instead of echoing).
3. Dedicated Forum Topic icons (⏳ working -> 🟢 ready -> 🏁 finished) and
   typing indicators only inside per-session topics, not the shared chat.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from router.process import (
    get_running_sessions,
    kill_session,
    list_active_tmux_sessions,
    read_exit_code,
)
from fleet.engines.pane import (
    BasePaneAdapter,
    CursorPaneAdapter,
    GenericPaneAdapter,
    GoosePaneAdapter,
    _ACTIVE_STATUS_WORDS,
    _ACTIVITY_SUMMARY_RE,
    _APPROVAL_ACTION_RE,
    _APPROVAL_CODEISH_RE,
    _APPROVAL_REJECT_RE,
    _APPROVAL_WAIT_RE,
    _BRAILLE_RE,
    _CHROME_DROP_RE,
    _FOLLOWUPS_PANEL_RE,
    _HARD_SPEND_CAP_EXHAUSTED_RE,
    _IDLE_HINTS,
    _PANE_ERROR_LINE_RE,
    _RATE_LIMIT_BACKOFF_SCHEDULE,
    _RATE_LIMIT_RETRYABLE_RE,
    _RUNNING_HUD_RE,
    _SPINNER_CHARS,
    _TOOL_BOUNDARY_RE,
    _TOOL_TRACE_RE,
    _approval_overlay_live,
    _question_overlay_live,
    _question_snippet,
    build_question_keyboard,
    goose_initial_prompt_ready,
    parse_grok_question,
    parse_cursor_question,
    _approval_snippet,
    _auto_approve_overlays_enabled,
    _followup_composer_visible,
    _followups_panel_open,
    _hud_looks_busy,
    _is_followup_or_prompt_line,
    _is_retryable_rate_limit_error,
    _line_has_active_status_word,
    _line_is_user_prompt,
    _pane_approval_rejected,
    _pane_chrome_excerpt,
    _pane_needs_approval,
    _pane_nonempty_tail,
    _pane_progress_line,
    _pane_since_prompt,
    build_approval_keyboard,
    composer_draft_from_pane,
    composer_ready_for_inject,
    composer_ready_for_steer,
    extract_pane_answer,
    extract_pane_error,
    get_pane_adapter,
    pane_looks_idle_at_followup,
)
from fleet.core.reconciler import (
    reconcile_forum_topics,
    reconcile_inbound_topic,
)
from fleet.supervisor import (
    FLEET_SESSION_NAME,
    FLEET_UNIT,
    _atools_root,
    _daemon_running,
    _fleet_log,
    _fleet_log_path,
    _fleet_path_env,
    _fleet_unit_path,
    _start_fleet_tmux,
    _systemctl_user,
    _write_fleet_unit,
    fleet_status,
    start_fleet,
    stop_fleet,
)
from fleet.core.watcher import (
    _RATE_LIMIT_BACKOFF_SCHEDULE,
    _WATCH_STATE,
    _approval_events_for_tick,
    _approval_notice_from_event,
    _auto_approve_overlays_enabled,
    _busy_tick,
    _emit_approval_status,
    _emit_question_status,
    _emit_kind_feedback,
    _emit_pane_chrome,
    _emit_plan_status,
    _emit_processing_feedback,
    _emit_status_card,
    _emit_typing,
    _get_telemetry,
    _is_goose_session,
    _is_prompt_echo,
    _mirror_user_prompt,
    _notify_turn,
    _plan_excerpt,
    _same_turn_answer,
    _session_engine,
    _set_topic_phase,
    _status_footer,
    _transcript_still_writing,
    _turn_bubbles_from_telemetry,
    fingerprint_turn,
    is_usable_turn_text,
    watch_turns_once,
)
from fleet.engines.tmux_io import (
    _clear_stale_composer_draft,
    _descendant_cmds,
    _dismiss_followups_panel,
    _proc_cmdline,
    _session_alive_for_inject,
    _tmux_send_hex,
    _unstall_approval_prompt,
    capture_pane,
    clear_live_composer,
    inject_live_reply,
    inject_question_overlay,
    inject_steer_reply,
    tmux_session_attached,
)




# Footer identity: "🟢 Ready · turn 1 · grok-4.6 · tg-message_edit · 5c8ba4c3"
from fleet.core.commands import (
    _FOOTER_ID_RE,
    _HEADER_RE,
    _IDLE_HINTS,
    _arm_live_followup,
    _flush_pending_followup,
    _format_session_age,
    _git_diff_excerpt,
    _hydrate_pending,
    _pending_path,
    _queue_followup,
    _resolve_tier_cmd,
    _save_pending,
    _send_telegram,
    _session_log_excerpt,
    _sessions_all_text,
    handle_approval_callback,
    handle_question_callback,
    handle_callback,
    handle_slash,
    handle_swipe_reply,
    parse_session_sha_header,
    spawn_resume_reply,
)
def __getattr__(name: str):
    if name in ("main", "register_fleet_hooks", "run_fleet"):
        from fleet import daemon as _daemon
        return getattr(_daemon, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
from fleet.transports.telegram import (
    _answer_callback_query,
    _configured_chat_id,
    _load_tg_offset,
    _register_bot_commands,
    _save_tg_offset,
    _tg_offset_path,
    _tg_token,
    poll_telegram_once,
    route_telegram_update,
)
