"""Public package facade for fleet Telegram command handlers, sessions picker, launch wizard, and callbacks."""
from __future__ import annotations
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from fleet.engines.pane import (
    _approval_overlay_live,
    _followup_composer_visible,
    _question_overlay_live,
    composer_ready_for_inject,
    composer_ready_for_steer,
    extract_pane_answer,
    grok_composer_accepts_followup,
    pane_looks_idle_at_followup,
    parse_cursor_question,
)
from fleet.core.reconciler import reconcile_forum_topics
from fleet.supervisor import FLEET_SESSION_NAME, _fleet_log
from fleet.transports import broadcast_message
from fleet.engines.tmux_io import (
    _session_alive_for_inject,
    _tmux_send_hex,
    capture_pane,
    clear_live_composer,
    inject_live_reply,
    inject_question_overlay,
    inject_steer_reply,
)
from fleet.core.watcher import (
    _WATCH_STATE,
    _get_telemetry,
    _is_goose_session,
    _session_engine,
    _set_topic_phase,
    fingerprint_turn,
)
from router.process import (
    get_running_sessions,
    kill_session,
    list_active_tmux_sessions,
    load_session_metadata,
)
from fleet.timeouts import DEFAULT_TIMEOUTS as _FLEET_TIMEOUTS, load_fleet_timeouts

from fleet.core.commands.followups import (
    _tg_hook,
    _IDLE_HINTS,
    _HEADER_RE,
    _FOOTER_ID_RE,
    parse_session_sha_header,
    spawn_resume_reply,
    _arm_live_followup,
    _pending_path,
    _save_pending,
    _hydrate_pending,
    _queue_followup,
    _flush_pending_followup,
    handle_swipe_reply,
    _send_telegram,
    _git_diff_excerpt,
    _session_log_excerpt,
    _format_session_age,
    _display_session,
)

from fleet.core.commands.sessions_ui import (
    _SESSIONS_PICKS,
    _SESSIONS_PICK_CAP,
    _SESSIONS_BTN_ROW,
    _SESSIONS_QUERY_W,
    _SESSIONS_LABEL_W,
    _SESSIONS_HISTORY_PAGE,
    _SESSIONS_PAGE,
    _SESSIONS_NEEDLE,
    _SESSIONS_CATALOG_TTL_S,
    invalidate_sessions_cache,
    _KEYCAP,
    _clip_tg,
    _topic_deeplink,
    _sessions_topic_meta,
    _sessions_query_of,
    _sessions_catalog,
    _sessions_item_blob,
    _filter_sessions_catalog,
    _sessions_pick_rows,
    format_sessions_card,
    format_sessions_panels,
    send_sessions_card,
    handle_sessions_query,
    _OPEN_TOPIC_BANNER_TTL_S,
    _LIVE_SCREEN_TTL_S,
    _send_open_topic_banner,
    handle_sessions_pick,
    _sessions_all_text,
    _session_params_text,
    _sessions_recent_entries,
)

from fleet.core.commands.launch_wizard import (
    _PENDING_LAUNCH,
    _ACTIVE_README_MSG_ID,
    _PENDING_LAUNCH_TTL_S,
    _REMOVED_BATCHES,
    _FLEET_OPTIONS_TTL_S,
    _EMPTY_SWEEP_TTL_S,
    _README_CARD_TTL_S,
    _SPAWN_ERROR_TTL_S,
    _live_timer,
    _store_removed_batch,
    _format_removed_resume_picker,
    _load_router_engines_cfg,
    _guide_msg_id_path,
    _load_guide_msg_id,
    _save_guide_msg_id,
    post_general_readme_card,
    bump_general_guide,
    _load_router_modes_cfg,
    _build_mode_picker,
    _build_modes_readme_card,
    _build_engine_picker,
    _build_tier_picker,
    _build_label_wait_card,
    _resolve_engine_tier_cmd,
    _sanitize_session_label,
    has_pending_general_launch,
    _spawn_pending_general_session,
    handle_pending_general_prompt,
    format_live_screen_body,
)

from fleet.core.commands.callbacks import (
    handle_approval_callback,
    handle_question_callback,
    handle_callback,
)

from fleet.core.commands.slash import (
    _normalize_telegram_cli_text,
    _tokenize_telegram_launch_args,
    _resolve_tier_cmd,
    _delete_slash_command_msg,
    handle_slash,
    _BOT_COMMANDS,
    sync_bot_commands,
    parse_slash_spawn_args,
)
