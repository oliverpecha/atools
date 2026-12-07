"""Public package facade for session audit parsing, milestone extraction, and rendering."""
import datetime
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional
from core.duration import (
    DURATION_CELL_W,
    duration_shows_seconds,
    duration_to_seconds,
    format_duration_cell,
)
from core.terminal import (
    C,
    clip_visible,
    get_wrap_width,
    pad_visible,
    physical_rows,
    visible_width,
    wrap_indent,
)
from sessions.storage import (
    AmbiguousSessionError,
    get_unique_session_files,
    get_all_engine_session_files,
    resolve_session_path,
    delete_sessions,
)
from sessions.reader import (
    get_session_meta,
    enrich_meta_from_transcript,
    format_pretty_utc,
    format_table_utc,
    format_table_clock,
    display_model,
    parse_embedded_timestamp,
    clean_text,
    load_all_session_names,
    find_session_name,
    pick_display_name,
)
from sessions.renderers import format_inline_md, render_markdown

from sessions.audit.cli_proxy import (
    _CliProxy,
    _cli,
    is_harness_prompt,
)

from sessions.audit.loaders import (
    _MILESTONE_KEYWORDS,
    _MILESTONE_TEXT_RE,
    _is_milestone_text,
    _parse_milestone_heading_and_body,
    _MILESTONE_EMOJIS,
    _milestone_emoji,
    format_tool,
    _load_goose_session_audit,
    _load_raw_log_session_audit,
    _load_session_audit,
)

from sessions.audit.renderers import (
    _print_audit_header,
    _md_fence,
    _md_blockquote,
    format_tool_markdown,
    _UUIDISH_RE,
    _markdown_session_label,
    format_session_markdown,
    session_markdown_dump,
    _print_dialogue,
    show_session,
)
