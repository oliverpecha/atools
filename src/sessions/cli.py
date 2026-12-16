from sessions.storage import AmbiguousSessionError

import sys

import os

import re

import json

import datetime

import shutil

from pathlib import Path

from typing import Optional, List, Dict, Any

from core.duration import DURATION_CELL_W, duration_shows_seconds, duration_to_seconds, format_duration_cell

from core.terminal import C, clip_visible, get_wrap_width, pad_visible, physical_rows, visible_width, wrap_indent

from sessions.storage import get_unique_session_files, get_all_engine_session_files, resolve_session_path, delete_sessions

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

CONTEXT_PLATEAU_PEAK = 86000

CONTEXT_PLATEAU_FLOOR = 62000

COMPACTION_START_TURN = 32

ESTIMATED_TOOL_RETURN_TOKENS = 3200

ESTIMATED_REASONING_PER_TURN = 580

# ---------------------------------------------------------------------------
# Re-exports: the implementations live in focused submodules (delete/audit/
# history/resume/explorer) so this entrypoint stays small. Every public and
# private name below remains importable from sessions.cli exactly as before,
# and the submodules resolve patched names back through this module at call
# time (see _CliProxy in each submodule).
# ---------------------------------------------------------------------------
from sessions.delete import (
    _delete_goose_session_records,
    _delete_confirm_message,
    _delete_targets_for_item,
    kill_active_session_record,
)

from sessions.audit import (
    is_harness_prompt,
    format_tool,
    _load_goose_session_audit,
    _load_raw_log_session_audit,
    _load_session_audit,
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

from sessions.history import (
    list_sessions,
    get_all_history_records,
    get_recent_history,
    _label_and_tier,
    explorer_record_label,
    explorer_depth_level,
    explorer_is_main_depth,
    explorer_is_sub_depth,
    filter_explorer_records,
    take_recent_main_history,
)

from sessions.resume import (
    DEFAULT_RESUME_LAST_TURNS,
    parse_last_turns,
    user_turn_starts,
    slice_last_user_turns,
    opening_turns_banner,
    _build_resume_preview_banner,
    resume_agent_session,
    resume_cursor_session,
    _preview_session_turns,
    _is_resume_invocation,
    _take_last_turns_flag,
    _run_resume_command,
)

from sessions.explorer import (
    next_explorer_tick_wait,
    active_seconds_visible,
    read_explorer_key,
    _row_gutter,
    _glyph_cell,
    _table_indent,
    _header_indent,
    _EXPLORER_GAP,
    _ELAPSED_W,
    _FOURTH_W,
    _explorer_header,
    _query_follow_lines,
    _fourth_cell,
    _explorer_row,
    _active_header,
    _active_query_text,
    _active_row,
    _history_header,
    _history_row,
    interactive_explorer,
)

def print_sessions_help() -> None:
    help_text = """
AGENT SESSIONS (asessions) - Help & Telemetry Reference
======================================================================
Usage: asessions [options]
       asessions <session_id | label | row_#> [--summary] [--last N] [--markdown]
       asessions --label <label> [--summary]
       asessions --resume <session_id | label> [--last N] [-d] [-t dur]
       asessions <session_id> --depth
       asessions rm [-f] [--dry-run] <session_id | row_#> [session_id...]

Commands & Modes:
  asessions                     Launch interactive workspace explorer
  asessions --list, -l          Display static session history table
  asessions <id | label | #>    View full formatted dialogue & tool calls
  asessions <id> --markdown     Phone-readable markdown transcript (Telegram log attach)
  asessions --label <label>     View transcript by arouter label (not Engine session title)
  asessions <id | #> --summary  View metadata, duration, and token economics
  asessions <id> --depth        Print user/agent/tool turn totals only (not --timeout)
  asessions --resume <id|label> Tracked resume (tmux + ACTIVE, default watchdog 8h)
  asessions rm <id | #...>      Delete session transcripts and sqlite records
  asessions --help, -h          Show this help overview
  asessions --guide             Operator / LLM usage guide
  asessions --readme            Maintainer extension contract

Identity:
  NAME    Engine session title (explorer NAME column)
  LABEL   arouter tmux/metadata tag (--label; aliases -n / --name)
  TIER    cheap|balanced|smart|auto, agent (live), or none (resumed agent)

Interactive Explorer Controls:
  [Enter] / [r]                 Resume (audit + last 3 turns, then live Agent) / attach active
  [o]                           Open full session transcript without resuming
  [h]                           Past main sessions table (unlabeled / L0 / L1)
  [→] / [←]                     Full table: sub-sessions (L2+) / all sessions together
  [d]                           Delete highlighted session (with confirmation)
  [k]                           Kill highlighted active session
  [q] / [Ctrl+C]                Quit explorer and return to shell prompt

Resume options:
  -t, --timeout <dur>           Watchdog (same as arouter: 30, 45m, 2h, 1d, off)
  -d, --detach                  Spawn in tmux without attaching
  -L, --last N                  User turns to open before resume (default 3; --last all for every turn)
  --depth                       Print turn totals only (use this, not -t / --turns)
  --label <tag>                 Resolve by arouter label (aliases -n / --name)

Options:
  --label <tag>                 Resolve by arouter label (skip UUID match)
  -L, --last N                  Limit printed user turns (view default: all)
  --depth                       Turn totals only
  --markdown, --md              Print markdown instead of the TTY dump
  -f, --force                   Bypass confirmation prompt on delete
  --dry-run                     Preview files to be deleted without removing (rm only)
                                (asessions rm -n is dry-run, not label)
======================================================================
"""
    print(help_text.strip())

def main() -> None:
    try:
        args = sys.argv[1:]
        if any(a.lower() in ("--help", "-h", "help") for a in args):
            print_sessions_help()
            sys.exit(0)
        if any(a.lower() == "--guide" for a in args) or (args and args[0].lower() == "guide"):
            from core.docs import print_tool_doc
            sys.exit(print_tool_doc("asessions", "guide"))
        if any(a.lower() == "--readme" for a in args) or (args and args[0].lower() == "readme"):
            from core.docs import print_tool_doc
            sys.exit(print_tool_doc("asessions", "readme"))

        if any(a.lower() in ("--list", "-l", "list") for a in args):
            list_sessions()
            sys.exit(0)

        if _is_resume_invocation(args):
            sys.exit(_run_resume_command(args))

        if not args:
            if sys.stdin.isatty() and sys.stdout.isatty():
                sys.exit(interactive_explorer())
            list_sessions()
            sys.exit(0)

        cmd = args[0].lower()
        if cmd in ("rm", "del", "delete"):
            targets = []
            force = False
            dry_run = False
            for a in args[1:]:
                if a in ("-f", "--force"):
                    force = True
                elif a in ("-n", "--dry-run"):
                    # Keep -n as dry-run under rm for backward compatibility.
                    dry_run = True
                else:
                    targets.append(a)
            if not targets:
                print("Usage: asessions rm [-f] [--dry-run|-n] <session_id|#_index> [session_id...]")
                sys.exit(1)
            delete_sessions(targets, dry_run=dry_run, force=force)
            sys.exit(0)

        summary_flag = False
        depth_only = False
        markdown = False
        last_turns = None
        name_only = False
        name_target = None
        positionals = []
        i = 0
        while i < len(args):
            a = args[i]
            if a in ("--summary", "-s", "summary"):
                summary_flag = True
                i += 1
                continue
            if a in ("--markdown", "--md", "markdown"):
                markdown = True
                i += 1
                continue
            if a in ("--depth", "depth"):
                depth_only = True
                i += 1
                continue
            if a in ("-L", "--last") or a.startswith("--last="):
                try:
                    last_turns, i = _take_last_turns_flag(args, i)
                except ValueError as exc:
                    print(str(exc), file=sys.stderr)
                    sys.exit(1)
                continue
            if a in ("--label", "-n", "--name"):
                if i + 1 >= len(args) or args[i + 1].startswith("-"):
                    print("Usage: asessions --label <label> [--summary]")
                    sys.exit(1)
                name_only = True
                name_target = args[i + 1]
                i += 2
                continue
            if a.startswith("--label=") or a.startswith("--name="):
                name_only = True
                name_target = a.split("=", 1)[1]
                if not name_target:
                    print("Usage: asessions --label=<label> [--summary]")
                    sys.exit(1)
                i += 1
                continue
            if a.startswith("-"):
                print(f"Error: Unknown option '{a}'.")
                sys.exit(1)
            positionals.append(a)
            i += 1

        filtered = [p for p in positionals if p.lower() != "depth"]
        if any(p.lower() == "depth" for p in positionals):
            depth_only = True
        target = name_target if name_only else (filtered[0] if filtered else None)
        if not target:
            if depth_only:
                print("Usage: asessions <session_id | label> --depth", file=sys.stderr)
                sys.exit(1)
            list_sessions()
            sys.exit(0)

        show_session(
            target,
            summary_only=summary_flag,
            name_only=name_only,
            last_turns=last_turns,
            depth_only=depth_only,
            markdown=markdown,
        )
    except (KeyboardInterrupt, BrokenPipeError):
        # Prevent Python stack trace when piping into head / less
        try:
            sys.stdout.flush()
        except Exception:
            pass
        sys.exit(0)

if __name__ == "__main__":
    main()

