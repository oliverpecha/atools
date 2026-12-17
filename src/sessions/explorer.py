"""Interactive explorer UI for the asessions CLI (split out of sessions/cli.py)."""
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

def next_explorer_tick_wait(now: Optional[float] = None, seconds_visible: bool = True) -> float:
    """Wait until the next visible tick. 1s when seconds are on screen, else next minute."""
    import time
    current = time.time() if now is None else float(now)
    step = 1.0 if seconds_visible else 60.0
    wait = step - (current % step)
    if wait < 0.05:
        wait += step
    return wait


def active_seconds_visible(sessions: Optional[List[Dict[str, Any]]], now: Optional[float] = None) -> bool:
    """True if any live ELAPSED/LEFT shows seconds as a unit."""
    import time
    current = time.time() if now is None else float(now)
    for rec in sessions or []:
        start = rec.get("started")
        if start is None:
            for raw in (rec.get("elapsed"), rec.get("until")):
                text = str(raw or "").strip()
                if text.endswith("s"):
                    return True
            continue
        try:
            start_ts = float(start)
        except (TypeError, ValueError):
            continue
        if duration_shows_seconds(current - start_ts):
            return True
        cap = duration_to_seconds(str(rec.get("watchdog") or ""))
        if cap:
            left = start_ts + cap - current
            if left > 0 and duration_shows_seconds(left):
                return True
    return False


def read_explorer_key(fd: int, timeout: Optional[float] = None) -> str:
    """Read one key. Empty string if `timeout` elapsed with no input."""
    import select
    import time
    try:
        if timeout is not None:
            ready, _, _ = select.select([fd], [], [], max(0.0, float(timeout)))
            if not ready:
                return ""
        first = os.read(fd, 1)
        if not first:
            return ""
        if first != b"\x1b":
            return first.decode("utf-8", errors="replace")
        seq = bytearray(first)
        deadline = time.monotonic() + 0.08
        while time.monotonic() < deadline:
            remain = deadline - time.monotonic()
            if not select.select([fd], [], [], max(0.0, remain))[0]:
                break
            seq.extend(os.read(fd, 32))
            if len(seq) >= 3 and seq[-1] in b"ABCDabcdefghABCDEFGH~":
                break
        return seq.decode("utf-8", errors="replace")
    except KeyboardInterrupt:
        return "\x03"


def _row_gutter(selected: bool) -> str:
    return f" {C.CYAN}❯{C.RESET} " if selected else "   "


def _glyph_cell(emoji: str) -> str:
    return pad_visible(emoji, 2)


def _table_indent(selected: bool, emoji: str) -> str:
    return f"{_cli._row_gutter(selected)}{_cli._glyph_cell(emoji)} "


def _header_indent() -> str:
    return f"{_cli._row_gutter(False)}{_cli._glyph_cell('')} "


_EXPLORER_GAP = "  "


_ELAPSED_W = DURATION_CELL_W


_FOURTH_W = 12


def _explorer_header(fourth: str) -> str:
    return (
        f"{_cli._header_indent()}{C.GRAY}"
        f"{pad_visible('NAME', 16)}{_EXPLORER_GAP}{pad_visible('LABEL', 14)}{_EXPLORER_GAP}"
        f"{pad_visible('ELAPSED', _ELAPSED_W)}{_EXPLORER_GAP}{pad_visible(fourth, _FOURTH_W)}{_EXPLORER_GAP}"
        f"{pad_visible('ENGINE', 7)}{_EXPLORER_GAP}"
        f"{pad_visible('TIER', 8)}{_EXPLORER_GAP}{pad_visible('MODEL', 14)}{C.RESET}"
    )


def _query_follow_lines(text: str, width: int) -> List[str]:
    indent = _cli._header_indent()
    prefix = f"{indent}{C.GRAY}QUERY: {C.RESET}\""
    q = (text or "").replace("\n", " ").strip()
    close = '"'
    avail = max(4, int(width) - visible_width(prefix) - visible_width(close))
    if visible_width(q) > avail:
        q = clip_visible(q, max(1, avail - 3)) + "..."
    line = f"{prefix}{q}{close}"
    rule_cols = max(1, int(width) - visible_width(indent))
    sep = f"{indent}{C.GRAY}{'─' * rule_cols}{C.RESET}"
    return [line, sep]


def _fourth_cell(rec: Dict[str, Any], left_hot: bool, selected: bool = False) -> str:
    finished = (rec.get("finished") or "").strip()
    until_raw = (rec.get("until") or rec.get("left") or "").strip()
    gray = C.BOLD_GRAY if selected else C.GRAY
    if finished and not left_hot:
        body = pad_visible(finished, _FOURTH_W)
        return f"{gray}{body}{C.RESET}"
    body = pad_visible(format_duration_cell(until_raw), _FOURTH_W)
    if left_hot and until_raw:
        return f"{C.BOLD_RED}{body}{C.RESET}"
    return f"{gray}{body}{C.RESET}"


def _explorer_row(
    rec: Dict[str, Any],
    selected: bool,
    *,
    glyph: str,
    name_color: str,
    left_hot: bool,
) -> str:
    name_tag = pad_visible(rec.get("name") or rec.get("session") or rec.get("uuid") or "-", 16)
    label_tag = pad_visible(rec.get("label") or rec.get("session") or "—", 14)
    elapsed_str = format_duration_cell(rec.get("elapsed") or rec.get("duration") or "")
    path_blob = " ".join(
        str(rec.get(k) or "") for k in ("path", "fpath", "file", "uuid", "canonical_dir")
    ).replace("\\", "/")
    if rec.get("engine"):
        engine_val = rec.get("engine")
    elif "goose" in str(rec.get("model", "")).lower() or "goose" in str(rec.get("uuid", "")).lower():
        engine_val = "goose"
    elif "/.cursor/" in path_blob:
        engine_val = "cursor"
    else:
        engine_val = "grok"
    engine_str = pad_visible(engine_val, 7)
    tier_str = pad_visible(rec.get("tier") or "-", 8)
    model_str = pad_visible(_cli.display_model(str(rec.get("model") or "-")), 14)
    yellow = C.BOLD_YELLOW if selected else C.YELLOW
    blue = C.BOLD_BLUE if selected else C.BLUE
    cyan = C.CYAN
    return (
        f"{_cli._table_indent(selected, glyph)}"
        f"{name_color}{name_tag}{_EXPLORER_GAP}{label_tag}{_EXPLORER_GAP}{elapsed_str}{C.RESET}{_EXPLORER_GAP}"
        f"{_cli._fourth_cell(rec, left_hot, selected)}{_EXPLORER_GAP}"
        f"{cyan}{engine_str}{C.RESET}{_EXPLORER_GAP}"
        f"{yellow}{tier_str}{C.RESET}{_EXPLORER_GAP}"
        f"{blue}{model_str}{C.RESET}"
    )


def _active_header() -> str:
    return _cli._explorer_header("LEFT")


def _active_query_text(a: Dict[str, Any]) -> str:
    p_text = (a.get("prompt") or "").strip()
    if a.get("source") == "agent" and not p_text:
        return (a.get("tty") or f"pid {a.get('pid')}") or "(running)"
    return p_text


def _active_row(a: Dict[str, Any], selected: bool) -> str:
    return _cli._explorer_row(
        a,
        selected,
        glyph="🟢",
        name_color=C.BOLD_GREEN if selected else C.RESET,
        left_hot=True,
    )


def _history_header() -> str:
    return _cli._explorer_header("FINISHED")


def _history_row(r: Dict[str, Any], selected: bool) -> str:
    return _cli._explorer_row(
        r,
        selected,
        glyph="⚪",
        name_color=C.BOLD if selected else C.RESET,
        left_hot=False,
    )


def interactive_explorer() -> int:
    import contextlib
    import io
    import termios
    import tty
    import time
    import shutil
    try:
        from router.process import attach_session, get_running_sessions, kill_session, tick_session_clocks
    except ImportError:
        get_running_sessions = lambda: []
        kill_session = lambda s: 0
        attach_session = lambda s, **_k: 0
        tick_session_clocks = lambda sessions, now=None: sessions or []

    fd = sys.stdin.fileno()
    view_mode = "main"
    history_filter = "main"
    selected_idx = 0
    scroll_offset = 0
    prev_lines = 0
    history_cache: Optional[List[Dict[str, Any]]] = None
    history_cache_full = False
    explorer_tty = None

    def invalidate_history() -> None:
        nonlocal history_cache, history_cache_full
        history_cache = None
        history_cache_full = False

    def history(limit: Optional[int] = None) -> List[Dict[str, Any]]:
        nonlocal history_cache, history_cache_full
        if history_cache is not None:
            if limit is None:
                if not history_cache_full:
                    history_cache = _cli.get_all_history_records(strict=False)
                    history_cache_full = True
                return history_cache
            if history_cache_full or len(history_cache) >= limit:
                return history_cache[:limit]
        records = _cli.get_all_history_records(limit=limit, strict=False)
        history_cache = records
        history_cache_full = limit is None
        return records if limit is None else records[:limit]

    def confirm_delete_prompt(session_id: str, query: str = "", active: bool = False) -> bool:
        sys.stdout.write(_cli._delete_confirm_message(session_id, query, active=active))
        sys.stdout.flush()
        old_attr = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            ch = sys.stdin.read(1)
            confirmed = ch in ("y", "Y")
            if confirmed:
                sys.stdout.write(f"\r\033[2K\033[1;32m✅ Session '{session_id[:8]}' deleted.\033[0m")
                sys.stdout.flush()
                time.sleep(0.3)
            else:
                sys.stdout.write(f"\r\033[2K\033[1;30mDeletion canceled.\033[0m")
                sys.stdout.flush()
                time.sleep(0.2)
            sys.stdout.write("\r\033[2K")
            sys.stdout.flush()
            return confirmed
        except Exception:
            return False
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_attr)

    def wait_for_return(prompt_msg: str = "") -> str:
        sys.stdout.write(f"\n{C.GRAY}{'─' * 80}{C.RESET}\n")
        msg = prompt_msg or (
            f"{C.BOLD}[Enter/Space]{C.RESET} Return to explorer   "
            f"{C.BOLD}[d]{C.RESET} Delete   "
            f"{C.BOLD}[q/Ctrl+C]{C.RESET} Exit   "
            f"{C.BOLD}[r]{C.RESET}esume"
        )
        sys.stdout.write(f" {msg}: ")
        sys.stdout.flush()
        old_attr = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            while True:
                ch = sys.stdin.read(1)
                if ch in ("\r", "\n", " "):
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                    return "return"
                elif ch in ("q", "Q", "\x03", "\x04"):
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                    return "quit"
                elif ch in ("d", "D"):
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                    return "delete"
                elif ch in ("r", "R"):
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                    return "resume"
        except KeyboardInterrupt:
            sys.stdout.write("\n")
            sys.stdout.flush()
            return "quit"
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_attr)

    try:
        explorer_tty = termios.tcgetattr(fd)
        tty.setcbreak(fd)
        iflag = termios.tcgetattr(fd)
        iflag[0] &= ~(termios.ICRNL | termios.INLCR | termios.IGNCR)
        termios.tcsetattr(fd, termios.TCSADRAIN, iflag)

        while True:
            term_cols, term_rows = shutil.get_terminal_size((80, 24))
            term_cols = max(40, term_cols)
            term_rows = max(14, term_rows)
            rule_w = max(20, term_cols - 1)

            buf = []
            items = []
            active: List[Dict[str, Any]] = []

            if view_mode == "main":
                active = tick_session_clocks(get_running_sessions())
                active_main = [a for a in active if _cli.explorer_is_main_depth(a)]
                active_sub = [a for a in active if _cli.explorer_is_sub_depth(a)]
                active_keys = set()
                for a in active:
                    active_keys.add(str(a.get("session") or "")[:8].lower())
                    cid = str(a.get("chat_id") or "")
                    if cid:
                        active_keys.add(cid[:8].lower())
                recent = _cli.take_recent_main_history(history(limit=64), active_keys, limit=5)

                for a in active_main:
                    items.append({"type": "active", "id": a["session"], "data": a})
                for a in active_sub:
                    items.append({"type": "active", "id": a["session"], "data": a})
                for r in recent:
                    items.append({"type": "history", "id": r["uuid"], "data": r})
                items.append({"type": "switch_full", "id": "full", "label": "[h] View all past sessions (full table)"})

                if selected_idx >= len(items):
                    selected_idx = max(0, len(items) - 1)

                buf.append(f"{C.BOLD}{'=' * rule_w}{C.RESET}")
                buf.append(f" {C.BOLD}⚡ AROUTER & ASESSIONS WORKSPACE EXPLORER{C.RESET}")
                buf.append(f"{C.BOLD}{'=' * rule_w}{C.RESET}")

                if not active_main and not active_sub:
                    buf.append(f" {C.GRAY}(No active sessions running){C.RESET}")
                else:
                    if active_main:
                        buf.append(f" {C.BOLD}[● ACTIVE MAIN SESSIONS]{C.RESET}")
                        buf.append(_cli._active_header())
                        for idx, a in enumerate(active_main):
                            selected = idx == selected_idx
                            buf.append(_cli._active_row(a, selected))
                            if selected:
                                buf.extend(_cli._query_follow_lines(_cli._active_query_text(a), rule_w))
                        if active_sub:
                            buf.append("")
                    if active_sub:
                        buf.append(f" {C.BOLD}[● ACTIVE SUB-SESSIONS]{C.RESET}")
                        buf.append(_cli._active_header())
                        start_sub = len(active_main)
                        for idx, a in enumerate(active_sub):
                            selected = (start_sub + idx) == selected_idx
                            buf.append(_cli._active_row(a, selected))
                            if selected:
                                buf.extend(_cli._query_follow_lines(_cli._active_query_text(a), rule_w))

                buf.append("")
                buf.append(f" {C.BOLD}[○ RELEVANT HISTORY (Last Main 5)]{C.RESET}")
                buf.append(_cli._history_header())
                if not recent:
                    buf.append(f"   {C.GRAY}(No recent session history){C.RESET}")
                else:
                    hist_start = len(active_main) + len(active_sub)
                    for idx, r in enumerate(recent):
                        selected = (hist_start + idx) == selected_idx
                        buf.append(_cli._history_row(r, selected))
                        if selected:
                            buf.extend(_cli._query_follow_lines(r.get("query", ""), rule_w))

                buf.append("")
                buf.append(f" {C.BOLD}[OPTIONS & BUTTONS]{C.RESET}")
                btn_start = len(active_main) + len(active_sub) + len(recent)
                for idx in range(btn_start, len(items)):
                    is_sel = (idx == selected_idx)
                    prefix = f" {C.CYAN}❯{C.RESET} " if is_sel else "   "
                    color = C.BOLD_CYAN if is_sel else C.RESET
                    buf.append(f"{prefix}{color}{items[idx]['label']}{C.RESET}")

                buf.append(f"{C.GRAY}{'─' * rule_w}{C.RESET}")
                buf.append(f" {C.BOLD}Keys:{C.RESET} [↑/↓] Nav  [Enter/r] Resume  [o] Full log  [d] Del  [k] Kill  [q] Quit")
                buf.append(f"{C.BOLD}{'=' * rule_w}{C.RESET}")

            else:  # view_mode == "full"
                all_records = _cli.filter_explorer_records(history(), history_filter)
                for r in all_records:
                    items.append({"type": "full_history", "id": r["uuid"], "data": r})
                items.append({"type": "switch_main", "id": "main", "label": "[b] Back to main explorer"})

                if selected_idx >= len(items):
                    selected_idx = max(0, len(items) - 1)

                max_visible = 20
                rec_count = len(all_records)

                if selected_idx < rec_count:
                    if selected_idx < scroll_offset:
                        scroll_offset = selected_idx
                    elif selected_idx >= scroll_offset + max_visible:
                        scroll_offset = selected_idx - max_visible + 1
                else:
                    scroll_offset = max(0, rec_count - max_visible)

                if history_filter == "sub":
                    full_title = f"PAST SUB-SESSIONS ({rec_count})"
                elif history_filter == "all":
                    full_title = f"ALL PAST SESSIONS ({rec_count} total)"
                else:
                    full_title = f"PAST MAIN SESSIONS ({rec_count})"

                buf.append(f"{C.BOLD}{'=' * rule_w}{C.RESET}")
                buf.append(f" {C.BOLD}⚡ AROUTER & ASESSIONS — {full_title}{C.RESET}")
                buf.append(f"{C.BOLD}{'=' * rule_w}{C.RESET}")
                buf.append(_cli._history_header())

                if not all_records:
                    buf.append(f"   {C.GRAY}(No historical sessions found){C.RESET}")
                else:
                    visible_slice = all_records[scroll_offset : scroll_offset + max_visible]
                    for idx_rel, r in enumerate(visible_slice):
                        real_idx = scroll_offset + idx_rel
                        selected = real_idx == selected_idx
                        buf.append(_cli._history_row(r, selected))
                        if selected:
                            buf.extend(_cli._query_follow_lines(r.get("query", ""), rule_w))

                buf.append("")
                buf.append(f" {C.BOLD}[OPTIONS & BUTTONS]{C.RESET}")
                btn_start = rec_count
                for idx in range(btn_start, len(items)):
                    is_sel = (idx == selected_idx)
                    prefix = f" {C.CYAN}❯{C.RESET} " if is_sel else "   "
                    color = C.BOLD_CYAN if is_sel else C.RESET
                    buf.append(f"{prefix}{color}{items[idx]['label']}{C.RESET}")

                buf.append(f"{C.GRAY}{'─' * rule_w}{C.RESET}")
                buf.append(f" {C.BOLD}Keys:{C.RESET} [↑/↓] Nav  [←] All  [→] Sub  [Enter/r] Resume  [o] Full log  [d] Del  [b] Back  [q] Quit")
                buf.append(f"{C.BOLD}{'=' * rule_w}{C.RESET}")

            # Clip to terminal width so wrapped rows cannot desync the CUP rewind.
            buf = [clip_visible(line, rule_w) for line in buf]
            # Rewind and erase previous frame in place, then draw clean buffer
            content = "\n".join(f"\r\033[2K{line}" for line in buf)
            if prev_lines > 0:
                sys.stdout.write(f"\r\033[{prev_lines}A\033[J")
            sys.stdout.write(content + "\n")
            sys.stdout.flush()
            prev_lines = physical_rows(buf, term_cols)

            def _clear_frame() -> None:
                nonlocal prev_lines
                if prev_lines > 0:
                    sys.stdout.write(f"\r\033[{prev_lines}A\033[J")
                    sys.stdout.flush()
                    prev_lines = 0

            def _restore_explorer_tty() -> None:
                if explorer_tty is not None:
                    try:
                        termios.tcsetattr(fd, termios.TCSADRAIN, explorer_tty)
                    except Exception:
                        pass

            def _reenter_explorer_tty() -> None:
                tty.setcbreak(fd)
                iflag_inner = termios.tcgetattr(fd)
                iflag_inner[0] &= ~(termios.ICRNL | termios.INLCR | termios.IGNCR)
                termios.tcsetattr(fd, termios.TCSADRAIN, iflag_inner)
                try:
                    termios.tcflush(fd, termios.TCIFLUSH)
                except Exception:
                    pass

            def _tracked_resume_from_item(sel: Dict[str, Any]) -> None:
                from router.process import resume_tracked_session
                full_id = sel["data"].get("full_id") or sel["id"]
                _clear_frame()
                _restore_explorer_tty()
                try:
                    banner = _cli._build_resume_preview_banner(full_id, last_turns=_cli.DEFAULT_RESUME_LAST_TURNS)
                    resume_tracked_session(
                        full_id,
                        watchdog="8h",
                        detach=False,
                        skip_history_replay=True,
                        preview_banner=banner,
                    )
                finally:
                    invalidate_history()
                    _reenter_explorer_tty()

            def _attach_or_explain_active(sel: Dict[str, Any]) -> str:
                data = sel.get("data") or {}
                if data.get("source") == "agent":
                    _clear_frame()
                    tty_name = data.get("tty") or f"pid {data.get('pid')}"
                    print(
                        f"ℹ️  Session '{data.get('session')}' is already live on {tty_name}.\n"
                        f"   It is a foreground `agent` process (not arouter tmux).\n"
                        f"   Open it from asessions resume next time for tmux + 8h watchdog."
                    )
                    return wait_for_return(
                        f"{C.BOLD}[Enter/Space]{C.RESET} Return to explorer   "
                        f"{C.BOLD}[q]{C.RESET} Quit"
                    )
                _clear_frame()
                _restore_explorer_tty()
                try:
                    attach_session(sel["id"], wait_followup=False)
                finally:
                    invalidate_history()
                    _reenter_explorer_tty()
                return "return"

            def _open_transcript(sel: Dict[str, Any]) -> None:
                _clear_frame()
                data = sel.get("data") or {}
                is_active = sel.get("type") == "active"
                shown_ok = False
                for candidate in (sel.get("id"), data.get("chat_id"), data.get("full_id"), data.get("session")):
                    target = str(candidate or "").strip()
                    if target and _cli.show_session(target, missing_ok=True):
                        shown_ok = True
                        break
                if not shown_ok:
                    log_path = str(data.get("log_file") or "").strip()
                    if log_path and Path(log_path).is_file():
                        audit = _cli._load_raw_log_session_audit(log_path, str(sel.get("id") or data.get("session") or "session"))
                        _cli._print_audit_header(audit)
                        _cli._print_dialogue(audit["dialogue"])
                    else:
                        print(f"No log or transcript output recorded yet for '{sel.get('id')}'.")
                prompt = (
                    f"{C.BOLD}[Enter/Space]{C.RESET} Return to explorer   "
                    f"{C.BOLD}[d]{C.RESET} Delete session   "
                    f"{C.BOLD}[q/Ctrl+C]{C.RESET} Quit   "
                    f"{C.BOLD}[r]{C.RESET}esume"
                )
                action = wait_for_return(prompt)
                if action == "delete":
                    q_t = data.get("query") or data.get("prompt") or ""
                    if confirm_delete_prompt(sel["id"], q_t, active=is_active):
                        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                            if is_active:
                                _cli.kill_active_session_record(data, kill_tmux=kill_session)
                            targets = _cli._delete_targets_for_item(sel)
                            if targets:
                                delete_sessions(targets, force=True)
                        invalidate_history()
                elif action == "quit":
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                    sys.exit(0)
                elif action == "resume":
                    if is_active:
                        if _attach_or_explain_active(sel) == "quit":
                            sys.exit(0)
                    else:
                        _tracked_resume_from_item(sel)

            k = _cli.read_explorer_key(
                fd,
                timeout=_cli.next_explorer_tick_wait(seconds_visible=_cli.active_seconds_visible(active)),
            )
            if not k:
                continue
            if k in ("\x1b[A", "w"):
                selected_idx = max(0, selected_idx - 1)
            elif k in ("\x1b[B", "s"):
                selected_idx = min(len(items) - 1, selected_idx + 1)
            elif k in ("\r", "\n"):
                sel_item = items[selected_idx]
                if sel_item["type"] == "active":
                    if _attach_or_explain_active(sel_item) == "quit":
                        sys.exit(0)
                    continue
                elif sel_item["type"] in ("history", "full_history"):
                    _tracked_resume_from_item(sel_item)
                    continue
                elif sel_item["type"] == "switch_full":
                    view_mode = "full"
                    history_filter = "main"
                    selected_idx = 0
                    scroll_offset = 0
                    continue
                elif sel_item["type"] == "switch_main":
                    view_mode = "main"
                    history_filter = "main"
                    selected_idx = 0
                    scroll_offset = 0
                    continue
                elif sel_item["type"] == "quit":
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                    sys.exit(0)
            elif k in ("r", "R"):
                sel_item = items[selected_idx]
                if sel_item["type"] == "active":
                    if _attach_or_explain_active(sel_item) == "quit":
                        sys.exit(0)
                elif sel_item["type"] in ("history", "full_history"):
                    _tracked_resume_from_item(sel_item)
            elif k in ("o", "O"):
                sel_item = items[selected_idx]
                if sel_item["type"] in ("history", "full_history", "active"):
                    _open_transcript(sel_item)
            elif k in ("d", "D"):
                sel_item = items[selected_idx]
                if sel_item["type"] in ("history", "full_history", "active"):
                    data = sel_item.get("data") or {}
                    q_t = data.get("query") or data.get("prompt") or ""
                    active = sel_item["type"] == "active"
                    if confirm_delete_prompt(sel_item["id"], q_t, active=active):
                        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                            if active:
                                _cli.kill_active_session_record(data, kill_tmux=kill_session)
                            targets = _cli._delete_targets_for_item(sel_item)
                            if targets:
                                delete_sessions(targets, force=True)
                        invalidate_history()
                    continue
            elif k in ("k", "K"):
                sel_item = items[selected_idx]
                if sel_item["type"] == "active":
                    data = sel_item.get("data") or {}
                    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                        _cli.kill_active_session_record(data, kill_tmux=kill_session)
                    time.sleep(0.3)
                    continue
            elif k in ("h", "H"):
                view_mode = "full"
                history_filter = "main"
                selected_idx = 0
                scroll_offset = 0
                continue
            elif k == "\x1b[C":
                if view_mode == "full":
                    history_filter = "sub"
                    selected_idx = 0
                    scroll_offset = 0
                continue
            elif k == "\x1b[D":
                if view_mode == "full":
                    history_filter = "all"
                    selected_idx = 0
                    scroll_offset = 0
                continue
            elif k in ("b", "B", "\x1b"):
                if view_mode != "main":
                    view_mode = "main"
                    history_filter = "main"
                    selected_idx = 0
                    scroll_offset = 0
                continue
            elif k in ("q", "Q", "\x03"):
                sys.stdout.write("\n")
                sys.stdout.flush()
                sys.exit(0)
    except KeyboardInterrupt:
        sys.stdout.write("\n")
        sys.stdout.flush()
        return 0
    finally:
        if explorer_tty is not None:
            try:
                termios.tcsetattr(fd, termios.TCSADRAIN, explorer_tty)
            except Exception:
                pass

