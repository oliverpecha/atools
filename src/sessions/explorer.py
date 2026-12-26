"""Interactive explorer UI for the asessions CLI (split out of sessions/cli.py)."""
import os
import sys
from typing import Any, Dict, List, Optional

from core.duration import duration_shows_seconds, duration_to_seconds
from core.terminal import C, clip_visible, physical_rows
from sessions.storage import delete_sessions
from sessions.explorer_actions import (
    _EXPLORER_GAP,
    _ELAPSED_W,
    _FOURTH_W,
    _active_header,
    _active_query_text,
    _active_row,
    _explorer_header,
    _explorer_row,
    _fourth_cell,
    _glyph_cell,
    _header_indent,
    _history_header,
    _history_row,
    _query_follow_lines,
    _row_gutter,
    _table_indent,
    attach_or_explain_active,
    confirm_delete_prompt,
    open_transcript,
    wait_for_return,
)
from sessions.live_window import format_running_output_lines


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


def _append_selected_active(buf: List[str], a: Dict[str, Any], selected: bool, rule_w: int) -> None:
    buf.append(_cli._active_row(a, selected))
    if selected:
        buf.extend(_cli._query_follow_lines(_cli._active_query_text(a), rule_w))
        try:
            buf.extend(format_running_output_lines(str(a.get("session") or a.get("label") or ""), a, rule_w, max_lines=10))
        except Exception:
            pass


def interactive_explorer() -> int:
    import shutil
    import termios
    import time
    import tty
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

            buf: List[str] = []
            items: List[Dict[str, Any]] = []
            active: List[Dict[str, Any]] = []

            if view_mode == "main":
                active = tick_session_clocks(get_running_sessions())
                active_main = [a for a in active if _cli.explorer_is_main_depth(a)]
                active_sub = [a for a in active if _cli.explorer_is_sub_depth(a)]
                active_keys = set()
                for a in active:
                    sess_raw = str(a.get("session") or "").strip().lower()
                    if sess_raw:
                        active_keys.add(sess_raw)
                        if len(sess_raw.replace("-", "")) >= 16 and all(c in "0123456789abcdef-" for c in sess_raw):
                            active_keys.add(sess_raw[:8])
                    cid = str(a.get("chat_id") or "").strip().lower()
                    if cid:
                        active_keys.add(cid)
                        if len(cid.replace("-", "")) >= 16 and all(c in "0123456789abcdef-" for c in cid):
                            active_keys.add(cid[:8])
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
                            _append_selected_active(buf, a, idx == selected_idx, rule_w)
                        if active_sub:
                            buf.append("")
                    if active_sub:
                        buf.append(f" {C.BOLD}[● ACTIVE SUB-SESSIONS]{C.RESET}")
                        buf.append(_cli._active_header())
                        start_sub = len(active_main)
                        for idx, a in enumerate(active_sub):
                            _append_selected_active(buf, a, (start_sub + idx) == selected_idx, rule_w)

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

            else:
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

            buf = [clip_visible(line, rule_w) for line in buf]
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
                    resume_tracked_session(full_id, watchdog="8h", detach=False, skip_history_replay=True, preview_banner=banner)
                finally:
                    invalidate_history()
                    _reenter_explorer_tty()

            def _wait(prompt_msg: str = "") -> str:
                return wait_for_return(fd, prompt_msg)

            def _confirm(session_id: str, query: str = "", active: bool = False) -> bool:
                return confirm_delete_prompt(fd, session_id, query, active=active)

            def _attach(sel: Dict[str, Any]) -> str:
                _clear_frame()
                _restore_explorer_tty()
                try:
                    return attach_or_explain_active(sel, attach_session, _wait)
                finally:
                    invalidate_history()
                    _reenter_explorer_tty()

            k = _cli.read_explorer_key(fd, timeout=_cli.next_explorer_tick_wait(seconds_visible=_cli.active_seconds_visible(active)))
            if not k:
                continue
            if k in ("\x1b[A", "w"):
                selected_idx = max(0, selected_idx - 1)
            elif k in ("\x1b[B", "s"):
                selected_idx = min(len(items) - 1, selected_idx + 1)
            elif k in ("\r", "\n"):
                sel_item = items[selected_idx]
                if sel_item["type"] == "active":
                    if _attach(sel_item) == "quit":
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
            elif k in ("r", "R"):
                sel_item = items[selected_idx]
                if sel_item["type"] == "active":
                    if _attach(sel_item) == "quit":
                        sys.exit(0)
                elif sel_item["type"] in ("history", "full_history"):
                    _tracked_resume_from_item(sel_item)
            elif k in ("o", "O"):
                sel_item = items[selected_idx]
                if sel_item["type"] in ("history", "full_history", "active"):
                    _clear_frame()
                    action = open_transcript(sel_item, _wait, _confirm, kill_session, invalidate_history)
                    if action == "quit":
                        sys.stdout.write("\n")
                        sys.stdout.flush()
                        sys.exit(0)
                    elif action == "resume":
                        if sel_item["type"] == "active":
                            if _attach(sel_item) == "quit":
                                sys.exit(0)
                        else:
                            _tracked_resume_from_item(sel_item)
            elif k in ("d", "D"):
                sel_item = items[selected_idx]
                if sel_item["type"] in ("history", "full_history", "active"):
                    data = sel_item.get("data") or {}
                    q_t = data.get("query") or data.get("prompt") or ""
                    active_flag = sel_item["type"] == "active"
                    if _confirm(sel_item["id"], q_t, active=active_flag):
                        import contextlib
                        import io
                        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                            if active_flag:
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
                    import contextlib
                    import io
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
    return 0
