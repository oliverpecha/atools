"""Public package facade for detached tmux session lifecycle, discovery, streaming, spawning, and resume."""
import json
import os
import re
import select
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from sessions.storage import (
    AmbiguousSessionError,
    StorageContractError,
    atomic_write_json,
    atomic_write_text,
    ensure_sessions_root,
    find_canonical_session,
    get_or_create_canonical_session_for_spawn,
    get_sessions_root,
    is_legacy_flat_test_mode,
    parse_utc_to_epoch,
    read_canonical_metadata,
    record_canonical_exit,
    resolve_canonical_dir,
    resolve_for_resume,
    validate_identifier,
)

from router.process.metadata import (
    LOG_DIR,
    METADATA_DIR,
    _SESSION_CANONICAL_MAP,
    _resolve_metadata_dir,
    _resolve_log_dir,
    _canonical_dir_for,
    ensure_environment,
    enable_linger,
    get_metadata_path,
    get_log_path,
    get_exit_path,
    read_exit_code,
    _record_exit,
    _wait_pids_gone,
    save_session_metadata,
    load_session_metadata,
    cleanup_session_metadata,
    list_active_tmux_sessions,
    format_duration,
)

from router.process.discovery import (
    _UUID_RE,
    _proc_cmdline,
    is_grok_agent_argv,
    is_cursor_agent_argv,
    chat_id_from_agent_argv,
    chat_id_from_fd_path,
    _proc_ppid,
    _tmux_pane_pids,
    _pid_under_tmux,
    _agent_fd_chat_id,
    _agent_tty,
    _float_ts,
    tick_session_clocks,
    list_live_agent_sessions,
    get_running_sessions,
    print_sessions,
)

from router.process.streaming import (
    ANSI_SANITIZE_RE,
    _SNAPSHOT_ANSI_RE,
    reset_stream_colors,
    _echo_pop_word,
    echo_forwarded_keys,
    pane_snapshot_text,
    print_pane_snapshot,
    handle_post_session_flow,
    FOLLOWUP_WAIT_DEFAULT,
    wait_for_followup_prompt,
    stream_session,
    run_argv_filtered,
    prepare_live_tmux,
    attach_session,
    kill_session,
    tail_logs,
)

from router.process.spawn import (
    create_runner_script,
    RESUME_WATCHDOG_DEFAULT,
    _verify_and_attach_pipe_pane,
    _parse_max_turns_env,
    execution_class_for_session,
    resolve_goose_auto_compact_threshold,
    _goose_default_provider,
    spawn_detached_session,
)

from router.process.resume import (
    _ids_match,
    resolve_resume_session_name,
    format_active_tier,
    resume_tier_and_model,
    resume_tracked_session,
)
