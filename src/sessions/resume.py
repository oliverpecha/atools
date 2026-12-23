"""Resume/preview command handling for the asessions CLI (split out of sessions/cli.py)."""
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

DEFAULT_RESUME_LAST_TURNS = 3


def parse_last_turns(raw: str) -> Optional[int]:
    """Parse --last. None means open every user turn. 'all'/'full'/'*' also mean every turn."""
    text = str(raw or "").strip().lower()
    if text in ("all", "full", "*", "everything"):
        return None
    if not re.fullmatch(r"[0-9]+", text):
        raise ValueError(f"invalid turn window '{raw}'")
    return int(text)


def user_turn_starts(dialogue: List[List[str]]) -> List[int]:
    return [i for i, item in enumerate(dialogue) if item and item[0] == "USER"]


def slice_last_user_turns(dialogue: List[List[str]], last_turns: Optional[int]) -> tuple:
    """Return (slice, shown_user_turns, total_user_turns). last_turns None = all."""
    starts = _cli.user_turn_starts(dialogue)
    total = len(starts)
    if last_turns is None:
        return dialogue, total, total
    n = max(0, int(last_turns))
    if n == 0:
        return [], 0, total
    if n >= total:
        return dialogue, total, total
    return dialogue[starts[-n]:], n, total


def opening_turns_banner(shown: int, total: int, resuming: bool = False) -> str:
    verb = "Opening" if resuming else "Showing"
    if total <= 0:
        return f"{verb} 0 of 0 user turns."
    if shown >= total:
        return f"{verb} all {total} user turns."
    return f"{verb} last {shown} of {total} user turns."


def _build_resume_preview_banner(full_uuid: str, name_only: bool = False, last_turns: Optional[int] = DEFAULT_RESUME_LAST_TURNS) -> str:
    import io, contextlib
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            _cli.show_session(
                full_uuid,
                name_only=name_only,
                last_turns=last_turns or DEFAULT_RESUME_LAST_TURNS,
                resuming=True,
                missing_ok=True,
            )
    except Exception:
        return ""
    return buf.getvalue()


def resume_agent_session(
    full_uuid: str,
    detach: bool = False,
    watchdog: str = "8h",
    name_only: bool = False,
    last_turns: Optional[int] = DEFAULT_RESUME_LAST_TURNS,
    show_preview: bool = True,
) -> int:
    """Resume a finished session as a tracked arouter tmux job (default 8h watchdog)."""
    from router.process import resume_tracked_session

    banner = ""
    if show_preview and last_turns != 0:
        banner = _cli._build_resume_preview_banner(full_uuid, name_only=name_only, last_turns=last_turns)

    return resume_tracked_session(
        full_uuid,
        watchdog=watchdog,
        detach=detach,
        name_only=name_only,
        skip_history_replay=True,
        preview_banner=banner,
    )


resume_cursor_session = resume_agent_session


def _preview_session_turns(sel: Dict[str, Any], last_turns: int = DEFAULT_RESUME_LAST_TURNS) -> None:
    """Print audit + last N user turns for an explorer row. Never aborts attach."""
    data = sel.get("data") or {}
    seen = set()
    for raw in (
        data.get("chat_id"),
        data.get("full_id"),
        data.get("resumed_from"),
        data.get("session"),
        sel.get("id"),
    ):
        target = str(raw or "").strip()
        if not target or target in seen:
            continue
        seen.add(target)
        if _cli.show_session(target, last_turns=last_turns, resuming=True, missing_ok=True):
            return


def _is_resume_invocation(args: List[str]) -> bool:
    if not args:
        return False
    if args[0].lower() in ("resume", "--resume"):
        return True
    return any(a == "--resume" or a.startswith("--resume=") for a in args)


def _take_last_turns_flag(args: List[str], i: int) -> tuple:
    a = args[i]
    if a in ("-L", "--last"):
        if i + 1 >= len(args):
            raise ValueError("Usage: asessions --last N")
        return _cli.parse_last_turns(args[i + 1]), i + 2
    if a.startswith("--last="):
        return _cli.parse_last_turns(a.split("=", 1)[1]), i + 1
    raise ValueError(f"Error: Unknown option '{a}'.")


def _run_resume_command(args: List[str]) -> int:
    from core.duration import parse_duration

    detach = False
    watchdog = "8h"
    name_only = False
    name_target = None
    last_turns: Optional[int] = DEFAULT_RESUME_LAST_TURNS
    positionals: List[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        al = a.lower()
        if al in ("resume", "--resume"):
            i += 1
            continue
        if a.startswith("--resume="):
            positionals.append(a.split("=", 1)[1])
            i += 1
            continue
        if al in ("-d", "--detach"):
            detach = True
            i += 1
            continue
        if al in ("-L", "--last") or a.startswith("--last="):
            try:
                last_turns, i = _cli._take_last_turns_flag(args, i)
            except ValueError as exc:
                print(str(exc), file=sys.stderr)
                return 1
            continue
        if al in ("-t", "--timeout"):
            if i + 1 >= len(args):
                print("Usage: asessions --resume <id|label> [--last N] [-d] [-t dur]", file=sys.stderr)
                return 1
            watchdog = parse_duration(args[i + 1])
            i += 2
            continue
        if a.startswith("--timeout="):
            watchdog = parse_duration(a.split("=", 1)[1])
            i += 1
            continue
        if al in ("--label", "-n", "--name"):
            if i + 1 >= len(args) or args[i + 1].startswith("-"):
                print("Usage: asessions --resume --label <label> [--last N] [-d] [-t dur]", file=sys.stderr)
                return 1
            name_only = True
            name_target = args[i + 1]
            i += 2
            continue
        if a.startswith("--label=") or a.startswith("--name="):
            name_only = True
            name_target = a.split("=", 1)[1]
            i += 1
            continue
        if a.startswith("-"):
            print(f"Error: Unknown option '{a}'.", file=sys.stderr)
            return 1
        positionals.append(a)
        i += 1

    if not name_only and len(positionals) >= 2:
        extra = positionals[-1]
        try:
            last_turns = _cli.parse_last_turns(extra)
            positionals = positionals[:-1]
        except ValueError:
            pass

    target = name_target if name_only else (positionals[0] if positionals else None)
    if not target:
        print("Usage: asessions --resume <id|label> [--last N] [-d] [-t dur]", file=sys.stderr)
        return 1
    return _cli.resume_cursor_session(
        target,
        detach=detach,
        watchdog=watchdog,
        name_only=name_only,
        last_turns=last_turns,
    )

