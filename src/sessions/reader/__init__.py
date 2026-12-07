"""Public package facade for session transcript/metadata reading and Goose DB matching."""
import datetime
import glob
import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

from sessions.reader.text import (
    parse_embedded_timestamp,
    format_pretty_utc,
    format_table_clock,
    format_table_utc,
    display_model,
    _is_tool_block,
    _looks_like_tool_payload,
    clean_text,
)

from sessions.reader.meta import (
    _CHAT_DIR_LIST,
    _chat_dir_list,
    invalidate_chat_dir_cache,
    _find_chat_dir,
    get_session_meta,
    enrich_meta_from_transcript,
    load_all_session_names,
    cursor_chat_title,
    pick_display_name,
    _parse_record_start_time,
    _is_synthetic_label,
    find_session_name,
    _ORDERED_RECORDS_CACHE,
    _ordered_records,
)

from sessions.reader.blocks import (
    _normalize_turn_role,
    _extract_assistant_prose,
    _extract_assistant_thoughts,
    _collect_tool_names,
    _PERMISSION_REJECT_RE,
    _PERMISSION_WAIT_RE,
    _content_dicts,
    _block_text,
    _tool_call_id,
    _permission_kind,
    _is_tool_use_block,
    _is_tool_result_block,
)

from sessions.reader.telemetry import (
    _live_cursor_transcript,
    _resolve_session_transcript,
    get_session_completion_and_sha,
    get_session_turn_telemetry,
)

from sessions.reader.goose import (
    _goose_db_path,
    _parse_sqlite_utc_ms,
    _GOOSE_SESSIONS_CACHE,
    _goose_db_cache_key,
    _build_goose_session_dict,
    _fetch_single_goose_session_from_db,
    get_goose_sessions,
    get_goose_sessions_from_db,
    _DEFAULT_GET_GOOSE_SESSIONS,
    _DEFAULT_GET_GOOSE_SESSIONS_FROM_DB,
    _RECORDS_LOOKUP_CACHE,
    _GSESSIONS_LOOKUP_CACHE,
    _records_match,
    _gsessions_lookup,
    match_goose_session_for_arouter,
)
