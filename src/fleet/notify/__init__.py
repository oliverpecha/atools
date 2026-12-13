"""Public package facade for fleet notifications (Telegram, Bark, Push, topic lifecycle)."""
from __future__ import annotations
import hashlib
import json
import math
import threading
import mimetypes
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from core.config import ROUTER_CONFIG_PATH
from fleet.transports.telegram import topics as _tg_topics
from fleet import cards as _fleet_cards
from fleet.debrief import (
    _git_dirty_count,
    format_max_turns_pause_card,
    format_session_debrief,
    session_user_and_ready_excerpts,
)
from core.labels import label_depth_level
from fleet.notifiers.bark import bark_url as _bark_url
from fleet.transports.telegram import api as _tg_api
from fleet import state as _fleet_state
from fleet.timeouts import DEFAULT_TIMEOUTS as _FLEET_TIMEOUTS, load_fleet_timeouts
from fleet.transports.telegram import topic_store as _tg_topic_store
from fleet.formatting import (
    chunk_text as _chunk_text,
    excerpt as _excerpt,
    split_utf16 as _split_utf16,
    utf16_len as _utf16_len,
)
from fleet.transports.telegram import topic_ledger as _tg_topic_ledger
from fleet.transports.telegram import attachments as _tg_attach
from fleet.transports.telegram import ephemeral as _tg_ephem
from fleet.transports.telegram.keyboards import (
    build_context_keyboard,
    build_kill_autoclose_keyboard,
    build_let_go_autoclose_keyboard,
    build_max_turns_keyboard,
    build_purged_topic_keyboard,
    build_ready_options_menu,
)
from fleet.formatting import (
    html_esc as _html_esc,
    markdown_to_telegram_html,
)
from fleet.notifiers.bark import send_bark as _fleet_send_bark
from fleet.notifiers.push import send_push as _fleet_send_push

from fleet.notify.config import (
    _LABEL_DEPTH_RE,
    _LEVEL_DISPLAY_RE,
    _FORUM_ICON_STICKER_EMOJI,
    _FORUM_ICON_COLOR_GREEN,
    _forum_icon_id_cache,
    _forum_topic_icon_ids,
    _forum_icon_custom_emoji_id,
    launch_forum_icon_and_suffix,
    format_launch_header,
    format_launch_prompt_body,
    format_launch_card,
    format_vps_followup_card,
    session_run_seconds,
    format_hijacked_card,
    telegram_transmit_allowed,
    display_session_label,
    forum_topic_title,
    initial_vps_prompt_to_mirror,
    _load_notify_cfg,
    _telegram_creds,
    _configured,
)

from fleet.notify.state_proxies import (
    _stamp_path,
    _session_meta_dir,
    _turn_stamp_path,
    _origin_path,
    _killed_path,
    KILL_AUTOCLOSE_S,
    SESSION_PANEL_TTL_S,
    SESSION_PANEL_SAFETY_S,
    REACTION_DELAY_S,
    _AUTOCLOSE_PENDING_STATES,
    set_session_origin,
    get_session_origin,
    is_session_killed,
    mark_session_killed,
    clear_session_killed,
    _user_stamp_path,
    _topic_path,
    _topics_registry_path,
    _topic_ttl_seconds,
    _file_mtime,
    session_last_activity_ts,
    clamp_stale_topic_timestamps,
    load_topics_registry,
    save_topics_registry,
    get_topic_record,
    upsert_topic_record,
    _parse_bool_env,
    global_forward_thinking_enabled,
    set_global_forward_thinking,
    topic_forward_thinking_override,
    set_topic_forward_thinking,
    forward_thinking_enabled,
    _sync_tg_topic_file,
    _ensure_topic_registry,
    _aliases_for_thread,
    _user_prompt_hash,
    _outbox_path,
    _OUTBOX_CACHE,
    bubble_fingerprint,
    outbox_has,
    outbox_record,
    ready_outbox_id,
    dedicated_topic_id,
    _is_dedicated_topic,
    _prompts_match,
    remember_user_prompt,
    launch_prompt_already_mirrored,
    _user_turn_claim_path,
    claim_user_prompt,
    release_user_prompt,
    _user_prompt_recorded,
    _turn_fingerprint,
    turn_already_notified,
)

from fleet.notify.telegram_ops import (
    _notify_fail,
    TOPIC_LEDGER_PATH,
    _is_pytest_running,
    _append_topic_ledger,
    cross_check_ledger_sessions,
    load_unclosed_ledger_topics,
    delete_all_forum_topics,
    purge_unclosed_ledger_topics,
    _post,
    _telegram_message_id,
    edit_telegram_reply_markup,
    edit_telegram_message,
    delete_telegram_message,
    _MAX_TOPIC_MSG_IDS,
    _MAX_TG_ATTACH_BYTES,
    _MAX_TG_ATTACH_COUNT,
    _MD_LINK_RE,
    _BACKTICK_RE,
    _ABS_PATH_RE,
    _topic_msgs_path,
    load_topic_message_records,
    load_topic_message_ids,
    save_topic_message_records,
    save_topic_message_ids,
    remember_topic_message,
    delete_telegram_messages,
    _topic_owned_message_ids,
    clear_forum_topic_messages,
    consolidate_expiring_general_messages,
    _safe_attach_file,
    extract_attachment_paths,
    _encode_multipart,
    _get_bytes,
    telegram_inbound_dir,
    _tg_attach_path,
    _session_cwd,
    _consume_attach_sidecar,
    collect_turn_attachments,
    send_telegram_document,
    send_telegram_documents,
    save_inbound_telegram_file,
    ingest_telegram_media,
    _ephemeral_messages_path,
    _load_ephemeral_messages,
    _save_ephemeral_messages,
    schedule_telegram_message_delete,
    schedule_telegram_reaction,
    note_sessions_panel,
    retire_sessions_panels,
    is_sessions_panel_message,
    register_ephemeral_bar,
    finalize_ephemeral_messages,
    get_or_create_forum_topic,
    _load_params_meta_for_card,
    _awaiting_prompt_marker_path,
    is_awaiting_initial_prompt,
    _record_awaiting_prompt_card,
    clear_awaiting_prompt_card,
    announce_session_started,
    update_forum_topic_status,
    send_chat_action,
    _REACTION_EMOJI,
    react_to_message,
    pin_telegram_message,
    acknowledge_incoming_message,
    close_forum_topic,
    reopen_forum_topic,
    delete_forum_topic,
    purge_deep_level_topics,
    _exit_code_int,
    topic_tab_icon_suffix,
    set_topic_keep,
    bind_resumed_topic,
    resolve_session_by_topic,
)

from fleet.notify.autoclose import (
    _WRAP_QUOTES_RE,
    _strip_wrapping_quotes,
    _md_quote_block,
    format_kill_autoclose_card,
    format_let_go_autoclose_card,
    format_killed_topic_closed_card,
    format_let_go_topic_closed_card,
    _AUTOCLOSE_LOCK,
    _AUTOCLOSE_TICKER_LOCK,
    _AUTOCLOSE_TICKER_THREAD,
    _has_any_autoclose_record,
    _autoclose_ticker_loop,
    _ensure_autoclose_ticker,
    _effective_kill_autoclose_s,
    begin_telegram_kill,
    cancel_kill_autoclose,
    cancel_let_go_autoclose,
    execute_confirmed_kill,
    execute_confirmed_let_go,
    begin_telegram_let_go,
    _bump_general_guide_safe,
    notify_topic_closed_from_kill,
    notify_topic_closed_from_let_go,
    has_pending_autoclose,
    finalize_killed_topics,
    _finalize_killed_topics_unlocked,
    notify_topic_purged,
)

from fleet.notify.dispatch import (
    _MAX_TURNS_PROMPT_RE,
    is_max_turns_prompt_text,
    format_telegram_header,
    format_turn_message_first,
    _LEGACY_TURN_PREFIX_RE,
    _LEGACY_BRACKET_HEADER_RE,
    _NOISE_ONLY_RE,
    _TOOL_HEADER_RE,
    _TOOL_TRACE_RE,
    _ACTIVITY_SUMMARY_RE,
    _HUD_LINE_RE,
    _TOOL_PAYLOAD_RE,
    _READY_FOOTER_LINE_RE,
    strip_tui_chrome_lines,
    is_usable_turn_text,
    _strip_legacy_turn_chrome,
    send_push,
    send_bark,
    send_telegram,
    mirror_user_turn_if_needed,
    notify_turn_ready,
    notify_session_finished,
    main,
)
