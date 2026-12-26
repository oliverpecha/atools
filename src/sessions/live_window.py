"""Shared chrome-stripped live window for asessions TUI and afleet Telegram."""
from __future__ import annotations

import os, re, select, shutil, subprocess, sys, termios, time, tty
from pathlib import Path
from typing import Any, Dict, List, Optional

_ANSI_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-9:;<=>?]*[@-~]|\x1b[@-Z\\-_]")
_BOX_RE = re.compile(r"^[─━═╭╮╰╯│┌┐└┘├┤┬┴┼\s]+$")
_COMPOSER_RE = re.compile(r"(type a message|ask a follow-up|follow-up|send a message|add a follow-up)", re.I)
_FOOTER_RE = re.compile(r"(ctrl\+c|ctrl\+b|shift\+tab|alt\+|bypasspermissions|permission-mode|\? for shortcuts|\[enter/r\] resume|tokens?:|context\s*%|%\s*context)", re.I)
_FUP_HEAD_RE = re.compile(r"^follow-ups:\s*$", re.I)
_BARE_PROMPT_RE = re.compile(r"^[│|]?\s*[❯>]\s*$")
_INPUT_FRAME_RE = re.compile(r"^[╭╰│┌└].*[╮╯│┐┘]?$")


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text or "")


def resolve_cr_overwrites(text: str) -> str:
    return "\n".join((ln.split("\r")[-1] if "\r" in ln else ln) for ln in (text or "").splitlines())


def _overlay_live(pane_text: str) -> bool:
    try:
        from router.engines.pane.overlays import _approval_overlay_live
        from router.engines.pane.questions import _question_overlay_live
        return bool(_approval_overlay_live(pane_text) or _question_overlay_live(pane_text))
    except Exception:
        low = (pane_text or "").lower()
        return ("allow this" in low or "approve" in low) and ("yes" in low or "[y]" in low)


def _is_chrome_line(line: str) -> bool:
    s = (line or "").strip()
    if not s or _BOX_RE.match(s) or _BARE_PROMPT_RE.match(s) or _COMPOSER_RE.search(s) or _FOOTER_RE.search(s):
        return True
    if _FUP_HEAD_RE.match(s) or (s.startswith("•") and len(s) < 80):
        return True
    if _INPUT_FRAME_RE.match(s) and (">" in s or "│" in s or "╭" in s or "╰" in s):
        return True
    return bool(re.search(r"\b(grok|goose|cursor|claude|gpt)[- ].{0,40}\d+%", s, re.I))


def strip_tui_footer_chrome(text: str) -> str:
    """Strip static bottom TUI chrome while keeping live approval/question overlays."""
    raw = resolve_cr_overwrites(strip_ansi(text or ""))
    lines = [ln.rstrip() for ln in raw.splitlines()]
    if not _overlay_live(raw):
        while lines and _is_chrome_line(lines[-1]):
            lines.pop()
        idx = len(lines) - 1
        while idx >= 0 and (not lines[idx].strip() or lines[idx].strip().startswith("•") or _FUP_HEAD_RE.match(lines[idx].strip())):
            if _FUP_HEAD_RE.match(lines[idx].strip()):
                lines = lines[:idx]
                break
            idx -= 1
        while lines and _is_chrome_line(lines[-1]):
            lines.pop()
    collapsed: List[str] = []
    blank = 0
    for ln in lines:
        if not ln.strip():
            blank += 1
            if blank <= 1:
                collapsed.append("")
            continue
        blank = 0
        collapsed.append(ln)
    while collapsed and not collapsed[0].strip():
        collapsed.pop(0)
    while collapsed and not collapsed[-1].strip():
        collapsed.pop()
    return "\n".join(collapsed)


def tmux_socket_args(session_name: str, owner_uid: Optional[int] = None) -> List[str]:
    if not session_name or not shutil.which("tmux"):
        return []
    probes: List[List[str]] = [["tmux", "has-session", "-t", session_name]]
    uids: List[int] = [int(owner_uid)] if owner_uid is not None else []
    if os.geteuid() == 0:
        try:
            for child in Path("/tmp").iterdir():
                if child.name.startswith("tmux-"):
                    try:
                        uids.append(int(child.name.split("-", 1)[1]))
                    except ValueError:
                        continue
        except OSError:
            pass
    seen = set()
    for uid in uids:
        sock = Path(f"/tmp/tmux-{uid}/default")
        if str(sock) in seen or not sock.exists():
            continue
        seen.add(str(sock))
        probes.append(["tmux", "-S", str(sock), "has-session", "-t", session_name])
    for cmd in probes:
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=3)
        except Exception:
            continue
        if res.returncode == 0:
            return cmd[1:-3]
    return []


def capture_tmux_pane(session_name: str, owner_uid: Optional[int] = None, history: int = 90) -> str:
    extra = tmux_socket_args(session_name, owner_uid)
    cmd = ["tmux", *extra, "capture-pane", "-p", "-J", "-S", f"-{int(history)}", "-t", session_name]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=5)
    except Exception:
        return ""
    return (res.stdout or "") if res.returncode == 0 else ""


def _tail_bytes(path: Path, nbytes: int = 8192) -> str:
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > nbytes:
                fh.seek(size - nbytes)
            return fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def resolve_log_file(session_name: str, rec: Optional[Dict[str, Any]] = None) -> Optional[Path]:
    rec = rec or {}
    hinted = str(rec.get("log_file") or "").strip()
    if hinted:
        try:
            if Path(hinted).is_file():
                return Path(hinted)
        except OSError:
            pass
    try:
        from router.process import get_log_path
        path = Path(get_log_path(session_name))
        if path.is_file():
            return path
    except Exception:
        path = None
    env_dir = os.environ.get("ATOOLS_SESSION_DIR")
    for cand in (
        Path(hinted) if hinted else None,
        Path(env_dir) / f"{session_name}.log" if env_dir else None,
        Path(os.environ.get("HOME") or Path.home()) / ".atools" / "arouter" / "sessions" / f"{session_name}.log",
    ):
        if cand is not None and cand.is_file():
            return cand
    return path if isinstance(path, Path) else None


def capture_session_live_text(session_name: str, rec: Optional[Dict[str, Any]] = None) -> str:
    rec = rec or {}
    try:
        owner_uid = int(rec.get("owner_uid")) if rec.get("owner_uid") not in (None, "") else None
    except (TypeError, ValueError):
        owner_uid = None
    pane = capture_tmux_pane(session_name, owner_uid=owner_uid, history=90)
    if pane.strip():
        return pane
    log_path = resolve_log_file(session_name, rec)
    return resolve_cr_overwrites(strip_ansi(_tail_bytes(log_path, 8192))) if log_path else ""


def live_preview_text(session_name: str, rec: Optional[Dict[str, Any]] = None, max_lines: int = 10, max_chars: int = 2400) -> str:
    lines = strip_tui_footer_chrome(capture_session_live_text(session_name, rec)).splitlines()
    text = "\n".join(lines[-max(1, int(max_lines)) :]).strip()
    return text[-max_chars:] if len(text) > max_chars else text


def format_running_output_lines(session_name: str, rec: Optional[Dict[str, Any]], rule_w: int, max_lines: int = 10) -> List[str]:
    from core.terminal import C, clip_visible
    preview = live_preview_text(session_name, rec, max_lines=max_lines, max_chars=4000)
    rows = [f"   {C.GRAY}Running Output (live):{C.RESET}"]
    width = max(8, int(rule_w) - 5)
    for ln in (preview.splitlines() or ["(waiting for output)"])[-max_lines:]:
        rows.append(clip_visible(f"   │ {clip_visible(ln, width)}", rule_w))
    return [clip_visible(r, rule_w) for r in rows]


def format_live_screen_preview(session_name: str, rec: Optional[Dict[str, Any]] = None, max_lines: int = 30, max_chars: int = 2400) -> str:
    text = live_preview_text(session_name, rec, max_lines=max_lines, max_chars=max_chars)
    return text if text.strip() else "(session pane no longer active)"


def stream_foreground_live_log(session_name: str, rec: Optional[Dict[str, Any]] = None) -> int:
    """Follow a Mode 2 foreground log. Ctrl+C or q returns without stopping the worker."""
    log_path = resolve_log_file(session_name, rec)
    sys.stdout.write(f"[Live Log Stream: {session_name} | Press Ctrl+C or q to detach back to asessions without stopping worker]\n")
    sys.stdout.flush()
    deadline = time.time() + 2.0
    while (log_path is None or not log_path.is_file()) and time.time() < deadline:
        time.sleep(0.1)
        log_path = resolve_log_file(session_name, rec)
    if log_path is None or not log_path.is_file():
        sys.stderr.write(f"🚨 [ERROR] Log file not found for '{session_name}'.\n")
        return 1
    fd = sys.stdin.fileno() if sys.stdin.isatty() else None
    old = None
    if fd is not None:
        try:
            old = termios.tcgetattr(fd)
            tty.setcbreak(fd)
        except Exception:
            old = None
    try:
        with log_path.open("r", encoding="utf-8", errors="replace") as fh:
            seed = fh.read()
            if seed:
                sys.stdout.write(seed if seed.endswith("\n") else seed + "\n")
                sys.stdout.flush()
            while True:
                if fd is not None:
                    ready, _, _ = select.select([fd], [], [], 0.15)
                    if ready and os.read(fd, 8) in (b"q", b"Q", b"\x03"):
                        sys.stdout.write("\n")
                        return 0
                else:
                    time.sleep(0.15)
                    return 0
                chunk = fh.read()
                if chunk:
                    sys.stdout.write(chunk)
                    sys.stdout.flush()
                pid = (rec or {}).get("pid")
                try:
                    alive = int(pid) > 0 and Path(f"/proc/{int(pid)}").exists()
                except Exception:
                    alive = True
                if not alive and not chunk:
                    return 0
    except KeyboardInterrupt:
        sys.stdout.write("\n")
        return 0
    finally:
        if old is not None and fd is not None:
            try:
                termios.tcsetattr(fd, termios.TCSADRAIN, old)
            except Exception:
                pass
    return 0
