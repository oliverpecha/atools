"""Explorer table helpers and attach/transcript actions extracted from explorer.py."""
from __future__ import annotations

import contextlib
import io
import sys
import termios
import time
import tty
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.duration import DURATION_CELL_W, format_duration_cell
from core.terminal import C, pad_visible, visible_width, clip_visible
from sessions.storage import delete_sessions


class _CliProxy:
    def __getattr__(self, name):
        import sessions.cli as _cli_mod
        return getattr(_cli_mod, name)


_cli = _CliProxy()
_EXPLORER_GAP = "  "
_ELAPSED_W = DURATION_CELL_W
_FOURTH_W = 12


def _row_gutter(selected: bool) -> str:
    return f" {C.CYAN}❯{C.RESET} " if selected else "   "


def _glyph_cell(emoji: str) -> str:
    return pad_visible(emoji, 2)


def _table_indent(selected: bool, emoji: str) -> str:
    return f"{_cli._row_gutter(selected)}{_cli._glyph_cell(emoji)} "


def _header_indent() -> str:
    return f"{_cli._row_gutter(False)}{_cli._glyph_cell('')} "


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


def _explorer_row(rec: Dict[str, Any], selected: bool, *, glyph: str, name_color: str, left_hot: bool) -> str:
    name_tag = pad_visible(rec.get("name") or rec.get("session") or rec.get("uuid") or "-", 16)
    label_tag = pad_visible(rec.get("label") or rec.get("session") or "—", 14)
    elapsed_str = format_duration_cell(rec.get("elapsed") or rec.get("duration") or "")
    path_blob = " ".join(str(rec.get(k) or "") for k in ("path", "fpath", "file", "uuid", "canonical_dir")).replace("\\", "/")
    if rec.get("engine"):
        engine_val = rec.get("engine")
    elif "goose" in str(rec.get("model", "")).lower() or "goose" in str(rec.get("uuid", "")).lower():
        engine_val = "goose"
    elif "/.cursor/" in path_blob:
        engine_val = "cursor"
    else:
        engine_val = "grok"
    yellow = C.BOLD_YELLOW if selected else C.YELLOW
    blue = C.BOLD_BLUE if selected else C.BLUE
    return (
        f"{_cli._table_indent(selected, glyph)}"
        f"{name_color}{name_tag}{_EXPLORER_GAP}{label_tag}{_EXPLORER_GAP}{elapsed_str}{C.RESET}{_EXPLORER_GAP}"
        f"{_cli._fourth_cell(rec, left_hot, selected)}{_EXPLORER_GAP}"
        f"{C.CYAN}{pad_visible(engine_val, 7)}{C.RESET}{_EXPLORER_GAP}"
        f"{yellow}{pad_visible(rec.get('tier') or '-', 8)}{C.RESET}{_EXPLORER_GAP}"
        f"{blue}{pad_visible(_cli.display_model(str(rec.get('model') or '-')), 14)}{C.RESET}"
    )


def _active_header() -> str:
    return _cli._explorer_header("LEFT")


def _active_query_text(a: Dict[str, Any]) -> str:
    p_text = (a.get("prompt") or a.get("query") or "").strip()
    if a.get("source") == "agent" and not p_text:
        return (a.get("tty") or f"pid {a.get('pid')}") or "(running)"
    return p_text


def _active_row(a: Dict[str, Any], selected: bool) -> str:
    return _cli._explorer_row(a, selected, glyph="🟢", name_color=C.BOLD_GREEN if selected else C.RESET, left_hot=True)


def _history_header() -> str:
    return _cli._explorer_header("FINISHED")


def _history_row(r: Dict[str, Any], selected: bool) -> str:
    return _cli._explorer_row(r, selected, glyph="⚪", name_color=C.BOLD if selected else C.RESET, left_hot=False)


def confirm_delete_prompt(fd: int, session_id: str, query: str = "", active: bool = False) -> bool:
    sys.stdout.write(_cli._delete_confirm_message(session_id, query, active=active))
    sys.stdout.flush()
    old_attr = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        ch = sys.stdin.read(1)
        confirmed = ch in ("y", "Y")
        msg = f"\r\033[2K\033[1;32m✅ Session '{session_id[:8]}' deleted.\033[0m" if confirmed else "\r\033[2K\033[1;30mDeletion canceled.\033[0m"
        sys.stdout.write(msg)
        sys.stdout.flush()
        time.sleep(0.3 if confirmed else 0.2)
        sys.stdout.write("\r\033[2K")
        sys.stdout.flush()
        return confirmed
    except Exception:
        return False
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_attr)


def wait_for_return(fd: int, prompt_msg: str = "") -> str:
    sys.stdout.write(f"\n{C.GRAY}{'─' * 80}{C.RESET}\n")
    msg = prompt_msg or (
        f"{C.BOLD}[Enter/Space]{C.RESET} Return to explorer   {C.BOLD}[d]{C.RESET} Delete   "
        f"{C.BOLD}[q/Ctrl+C]{C.RESET} Exit   {C.BOLD}[r]{C.RESET}esume"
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
            if ch in ("q", "Q", "\x03", "\x04"):
                sys.stdout.write("\n")
                sys.stdout.flush()
                return "quit"
            if ch in ("d", "D"):
                sys.stdout.write("\n")
                sys.stdout.flush()
                return "delete"
            if ch in ("r", "R"):
                sys.stdout.write("\n")
                sys.stdout.flush()
                return "resume"
    except KeyboardInterrupt:
        sys.stdout.write("\n")
        sys.stdout.flush()
        return "quit"
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_attr)


def attach_or_explain_active(sel: Dict[str, Any], attach_session, wait_return) -> str:
    data = sel.get("data") or {}
    if data.get("source") == "agent":
        tty_name = data.get("tty") or f"pid {data.get('pid')}"
        print(
            f"ℹ️  Session '{data.get('session')}' is already live on {tty_name}.\n"
            f"   It is a foreground `agent` process (not arouter tmux).\n"
            f"   Open it from asessions resume next time for tmux + 8h watchdog."
        )
        return wait_return(f"{C.BOLD}[Enter/Space]{C.RESET} Return to explorer   {C.BOLD}[q]{C.RESET} Quit")
    attach_session(sel["id"], wait_followup=False)
    return "return"


def open_transcript(sel: Dict[str, Any], wait_return, confirm_delete, kill_session, invalidate_history) -> Optional[str]:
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
        if not log_path:
            try:
                from sessions.live_window import resolve_log_file
                found = resolve_log_file(str(sel.get("id") or data.get("session") or ""), data)
                log_path = str(found) if found else ""
            except Exception:
                log_path = ""
        if log_path and Path(log_path).is_file():
            audit = _cli._load_raw_log_session_audit(log_path, str(sel.get("id") or data.get("session") or "session"))
            _cli._print_audit_header(audit)
            _cli._print_dialogue(audit["dialogue"])
        else:
            print(f"No log or transcript output recorded yet for '{sel.get('id')}'.")
    prompt = (
        f"{C.BOLD}[Enter/Space]{C.RESET} Return to explorer   {C.BOLD}[d]{C.RESET} Delete session   "
        f"{C.BOLD}[q/Ctrl+C]{C.RESET} Quit   {C.BOLD}[r]{C.RESET}esume"
    )
    action = wait_return(prompt)
    if action == "delete":
        q_t = data.get("query") or data.get("prompt") or ""
        if confirm_delete(sel["id"], q_t, active=is_active):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                if is_active:
                    _cli.kill_active_session_record(data, kill_tmux=kill_session)
                targets = _cli._delete_targets_for_item(sel)
                if targets:
                    delete_sessions(targets, force=True)
            invalidate_history()
    return action
