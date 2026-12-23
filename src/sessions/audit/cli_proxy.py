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

def _audit_facade():
    mod = sys.modules.get("sessions.audit")
    if mod is None:
        import sessions.audit as mod
    return mod


class _CliProxy:
    """Resolve names through the sessions.cli module object at call time.

    The test-suite monkeypatches attributes on sessions.cli (e.g. show_session,
    load_all_session_names, resolve_session_path). Routing lookups through the
    cli module keeps those patches effective after cli.py was decomposed into
    focused submodules.
    """

    def __getattr__(self, name):
        import sessions.cli as _cli_mod

        return getattr(_cli_mod, name)

_cli = _CliProxy()

def is_harness_prompt(txt: str) -> bool:
    t = txt.strip().lower()
    return any(sig in t for sig in [
        "briefly inform the user about the task result",
        "task complete. please summarize",
        "perform any follow-up actions (if needed)",
        "the background task has finished",
    ])
