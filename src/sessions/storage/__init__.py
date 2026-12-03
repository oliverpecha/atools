"""Public package facade for canonical session storage, transcript sync, path resolution, and cleanup."""
from __future__ import annotations

import argparse
import datetime
import glob
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import core.config as core_cfg

from sessions.storage.primitives import (
    _INITIAL_TRANSCRIPTS_GLOB,
    TRANSCRIPTS_GLOB,
    SCHEMA_VERSION,
    DEFAULT_SESSIONS_ROOT,
    VALID_STATUSES,
    _SAFE_ID_RE,
    _GOOSE_ID_RE,
    _UUID_RE,
    StorageContractError,
    AmbiguousSessionError,
    utc_now_iso,
    epoch_to_utc_iso,
    parse_utc_to_epoch,
    is_legacy_flat_test_mode,
    get_sessions_root,
    ensure_sessions_root,
    validate_identifier,
    validate_label,
    generate_canonical_id,
    resolve_canonical_dir,
    _scrub_sensitive_text,
    _write_all,
    atomic_write_text,
    atomic_write_json,
)

from sessions.storage.canonical import (
    execution_class_for_label,
    status_from_exit_code,
    build_canonical_metadata,
    validate_metadata_dict,
    read_canonical_metadata,
    write_canonical_metadata,
    record_canonical_exit,
    list_canonical_sessions,
    find_canonical_session,
    get_or_create_canonical_session_for_spawn,
)

from sessions.storage.transcripts import (
    export_goose_sqlite_to_transcript_jsonl,
    discover_proven_cursor_native_id_from_proc,
    sync_session_transcript_artifact,
)

from sessions.storage.paths import (
    resolve_for_resume,
    resolve_cursor_home,
    get_unique_session_files,
    _session_meta_dir,
    _first_user_query,
    _prompt_from_run_script,
    _match_transcript_for_record,
    resolve_session_by_name,
    _base_resolve_session_path,
    _legacy_candidate_dirs,
    resolve_session_path,
    get_all_engine_session_files,
)

from sessions.storage.deletion import (
    delete_sessions,
    _arouter_names_for_uuids,
    _delete_arouter_metadata_names,
)

from sessions.storage.cli import (
    _cli_main,
)
