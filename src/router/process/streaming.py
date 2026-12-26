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

def _process_facade():
    mod = sys.modules.get("router.process")
    if mod is None:
        import router.process as mod
    return mod


ANSI_SANITIZE_RE = re.compile(
    r'\x1b\[3J'
    r'|\x1b\](?:10|11|12);\?[^\x07\x1b]*(?:\x07|\x1b\\)'
    r'|\x1b\[\?1004[hl]'
)

_SNAPSHOT_ANSI_RE = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x1b\[[0-9:;<=>?]*[@-~]"
    r"|\x1b[@-Z\\-_]"
)

def reset_stream_colors() -> None:
    if _process_facade().sys.stdout.isatty():
        _process_facade().sys.stdout.write("\033[0m\033[39m\033[49m")
        _process_facade().sys.stdout.flush()

def _echo_pop_word(line_buf: List[str]) -> str:
    n = 0
    while line_buf and line_buf[-1] in " \t":
        line_buf.pop()
        n += 1
    while line_buf and line_buf[-1] not in " \t":
        line_buf.pop()
        n += 1
    return "\b \b" * n

def echo_forwarded_keys(key_bytes: bytes, line_buf: Optional[List[str]] = None) -> str:
    raw = key_bytes or b""
    out: List[str] = []
    i = 0
    while i < len(raw):
        if raw[i] == 0x17 or (
            raw[i] == 0x1B and i + 1 < len(raw) and raw[i + 1] in (0x7F, 0x08)
        ):
            if raw[i] == 0x1B:
                i += 2
            else:
                i += 1
            if line_buf is not None:
                out.append(_process_facade()._echo_pop_word(line_buf))
            continue
        if raw[i] == 0x1B:
            i += 1
            if i < len(raw) and raw[i] in (ord("["), ord("O")):
                i += 1
                while i < len(raw) and not (0x40 <= raw[i] <= 0x7E):
                    i += 1
                if i < len(raw):
                    i += 1
            continue
        ch = bytes([raw[i]]).decode("utf-8", errors="replace")
        if raw[i] >= 0xC0:
            seq = bytearray([raw[i]])
            i += 1
            while i < len(raw) and 0x80 <= raw[i] <= 0xBF:
                seq.append(raw[i])
                i += 1
            ch = seq.decode("utf-8", errors="replace")
        else:
            i += 1
        if ch in "\r\n":
            out.append("\n")
            if line_buf is not None:
                line_buf.clear()
        elif ch in "\x7f\x08":
            out.append("\b \b")
            if line_buf:
                line_buf.pop()
        elif ch == "\t" or ch.isprintable():
            out.append(ch)
            if line_buf is not None:
                line_buf.append(ch)
    return "".join(out)

def pane_snapshot_text(session_name: str) -> str:
    raw = ""
    try:
        from router.engines.tmux_io import capture_pane

        raw = capture_pane(session_name) or ""
    except Exception:
        raw = ""
    if not raw.strip() and _process_facade().shutil.which("tmux"):
        try:
            res = _process_facade().subprocess.run(
                ["tmux", "capture-pane", "-p", "-J", "-S", "-80", "-t", session_name],
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
            )
            raw = res.stdout or ""
        except Exception:
            raw = ""
    text = _process_facade()._SNAPSHOT_ANSI_RE.sub("", raw)
    lines = [ln.rstrip() for ln in text.splitlines()]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines).rstrip()

def print_pane_snapshot(session_name: str) -> None:
    text = _process_facade().pane_snapshot_text(session_name)
    if not text.strip():
        print("ℹ️  Live follow-up is ready. Type to continue; history replay is not streamed.")
        return
    print(text)
    if not text.endswith("\n"):
        print()

def handle_post_session_flow(session_name: str) -> None:
    import termios
    import tty

    from core.terminal import C

    sha = None
    final_msg = None
    try:
        from sessions.reader import get_session_completion_and_sha
        sha, final_msg = get_session_completion_and_sha(session_name)
    except Exception:
        pass

    target_cmd_id = sha if sha else session_name

    print("\n" + "=" * 77)
    if session_name and sha and session_name != sha:
        print(f"✅ [arouter] Session {session_name} / {sha} finished.")
    elif sha:
        print(f"✅ [arouter] Session {sha} finished.")
    else:
        print(f"✅ [arouter] Session {session_name} finished.")
    print("─" * 77)

    if final_msg:
        print(f"{C.BOLD}{C.CYAN}🤖 [FINAL RESULT]{C.RESET}")
        for line in final_msg.splitlines():
            print(f"  {line}")
        print("─" * 77)

    if not (_process_facade().sys.stdin.isatty() and _process_facade().sys.stdout.isatty()):
        print(f"If you change your mind, you may run asessions {target_cmd_id}\n")
        return

    _process_facade().sys.stdout.write(f"{C.BOLD}Do you want to see complete session log? Enter or escape{C.RESET} ")
    _process_facade().sys.stdout.flush()

    selected_action = "escape"
    fd = _process_facade().sys.stdin.fileno()
    old_attr = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        ch = _process_facade().sys.stdin.read(1)
        if ch in ("\r", "\n", "y", "Y"):
            selected_action = "enter"
        elif ch == "\x1b":
            if _process_facade().select.select([_process_facade().sys.stdin], [], [], 0.05)[0]:
                _process_facade().sys.stdin.read(2)
            selected_action = "escape"
    except (KeyboardInterrupt, Exception):
        selected_action = "escape"
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_attr)

    _process_facade().sys.stdout.write("\n")

    if selected_action == "enter":
        try:
            _process_facade().subprocess.run(["asessions", target_cmd_id])
        except Exception:
            _process_facade().subprocess.run([_process_facade().sys.executable, "-m", "sessions.cli", target_cmd_id])
    else:
        print(f"\nIf you change your mind, you may run asessions {target_cmd_id}\n")

    try:
        from router.hooks import emit_session_finished
        emit_session_finished(session_name)
    except Exception:
        pass

FOLLOWUP_WAIT_DEFAULT = 180.0

def wait_for_followup_prompt(
    session_name: str,
    timeout: float = FOLLOWUP_WAIT_DEFAULT,
    on_tick=None,
) -> bool:
    deadline = _process_facade().time.monotonic() + max(0.0, float(timeout))
    announced = False
    while _process_facade().time.monotonic() < deadline:
        if on_tick is not None:
            try:
                on_tick()
            except Exception:
                pass
        if session_name not in _process_facade().list_active_tmux_sessions():
            return False
        try:
            from router.engines.pane import pane_looks_idle_at_followup
            from router.engines.tmux_io import capture_pane

            pane = capture_pane(session_name)
            if pane_looks_idle_at_followup(pane):
                return True
        except Exception:
            pass
        if _process_facade().sys.stdout.isatty() and not announced:
            print("⏳ Waiting for follow-up prompt (skipping history replay)…")
            announced = True
        _process_facade().time.sleep(0.25)
    return False

def stream_session(
    session_name: str,
    watchdog_timeout: str = "",
    kill_grace: str = "3s",
    start_at_end: bool = False,
    wait_followup: bool = False,
) -> int:
    meta = _process_facade().load_session_metadata(session_name)
    tier = meta.get("tier", "-") if meta else "-"
    model = meta.get("model", "-") if meta else "-"
    watchdog = meta.get("watchdog", watchdog_timeout or "30m") if meta else (watchdog_timeout or "30m")
    log_path = _process_facade().get_log_path(session_name)

    from core.terminal import SimpleStreamFilter, is_simple_tty

    simple_tty = is_simple_tty()
    stream_filter = SimpleStreamFilter() if simple_tty else None
    echo_line: List[str] = []

    def set_title(title: str) -> None:
        if _process_facade().sys.stdout.isatty() and not simple_tty:
            _process_facade().sys.stdout.write(f"\033]0;{title}\007")
            _process_facade().sys.stdout.flush()

    def emit_stream(chunk: str) -> None:
        if not chunk:
            return
        if stream_filter is None:
            cleaned = _process_facade().ANSI_SANITIZE_RE.sub("", chunk)
        else:
            cleaned = stream_filter.feed(chunk)
        if cleaned:
            _process_facade().sys.stdout.write(cleaned)
            _process_facade().sys.stdout.flush()

    import termios
    import tty

    fd = _process_facade().sys.stdin.fileno() if _process_facade().sys.stdin.isatty() else None
    old_stdin_attr = None
    if fd is not None:
        try:
            old_stdin_attr = termios.tcgetattr(fd)
            tty.setcbreak(fd)
            iflag_raw = termios.tcgetattr(fd)
            iflag_raw[0] &= ~(termios.ICRNL | termios.INLCR | termios.IGNCR)
            termios.tcsetattr(fd, termios.TCSADRAIN, iflag_raw)
        except Exception:
            old_stdin_attr = None

    def forward_keys() -> None:
        if fd is None:
            return
        try:
            r_in, _, _ = _process_facade().select.select([fd], [], [], 0)
            if r_in:
                key_bytes = _process_facade().os.read(fd, 1024)
                if key_bytes:
                    key_bytes = key_bytes.replace(b"\n", b"\r")
                    hex_args = [f"{b:02x}" for b in key_bytes]
                    res = _process_facade().subprocess.run(
                        ["tmux", "send-keys", "-t", session_name, "-H", *hex_args],
                        check=False,
                        stdout=_process_facade().subprocess.DEVNULL,
                        stderr=_process_facade().subprocess.DEVNULL,
                    )
                    if res.returncode != 0:
                        _process_facade().subprocess.run(
                            ["tmux", "send-keys", "-t", session_name, "-l", key_bytes.decode("utf-8", errors="replace")],
                            check=False,
                            stdout=_process_facade().subprocess.DEVNULL,
                            stderr=_process_facade().subprocess.DEVNULL,
                        )
                    if stream_filter is not None:
                        shown = _process_facade().echo_forwarded_keys(key_bytes, echo_line)
                        if shown:
                            _process_facade().sys.stdout.write(shown)
                            _process_facade().sys.stdout.flush()
        except Exception:
            pass

    set_title(f"🤖 [{session_name}] Live | Ctrl+C to manage")

    print(f"\n🚀 [{session_name}] tier: {tier} | model: {model} | watchdog: {watchdog} (Ctrl+C to manage)")
    rule_w = 77
    if simple_tty:
        try:
            rule_w = max(10, min(77, _process_facade().shutil.get_terminal_size((40, 24)).columns - 1))
        except Exception:
            rule_w = 40
    print("─" * rule_w)
    _process_facade().reset_stream_colors()
    if start_at_end:
        if wait_followup:
            _process_facade().wait_for_followup_prompt(session_name, on_tick=forward_keys)
        _process_facade().reset_stream_colors()
        try:
            cap = _process_facade().subprocess.run(
                ["tmux", "capture-pane", "-e", "-p", "-J", "-t", session_name],
                capture_output=True,
                text=True,
                check=False,
            )
            seed = (cap.stdout or "") if cap.returncode == 0 else ""
            if seed:
                _process_facade().sys.stdout.write(seed if seed.endswith("\n") else seed + "\n")
                _process_facade().sys.stdout.flush()
        except Exception:
            pass

    for _ in range(25):
        forward_keys()
        if log_path.exists():
            break
        _process_facade().time.sleep(0.1)

    if not log_path.exists():
        set_title("")
        _process_facade().sys.stderr.write(f"🚨 [ERROR] Log file not found: {log_path}\n")
        if old_stdin_attr is not None and fd is not None:
            try:
                termios.tcsetattr(fd, termios.TCSADRAIN, old_stdin_attr)
            except Exception:
                pass
        return 1

    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            if start_at_end:
                f.seek(0, _process_facade().os.SEEK_END)
            while True:
                try:
                    while True:
                        forward_keys()
                        chunk = f.read(4096)
                        if chunk:
                            emit_stream(chunk)
                        else:
                            if stream_filter is not None:
                                tail = stream_filter.flush_partial()
                                if tail:
                                    _process_facade().sys.stdout.write(tail)
                                    _process_facade().sys.stdout.flush()
                            active = _process_facade().list_active_tmux_sessions()
                            if session_name not in active:
                                rest = f.read()
                                if rest:
                                    emit_stream(rest)
                                if stream_filter is not None:
                                    tail = stream_filter.flush_partial()
                                    if tail:
                                        _process_facade().sys.stdout.write(tail)
                                        _process_facade().sys.stdout.flush()
                                set_title("")
                                if old_stdin_attr is not None and fd is not None:
                                    try:
                                        termios.tcsetattr(fd, termios.TCSADRAIN, old_stdin_attr)
                                        old_stdin_attr = None
                                    except Exception:
                                        pass
                                try:
                                    content = log_path.read_text(errors="replace")
                                    if "[TIMEOUT]" in content:
                                        print(f"\n🚨 [TIMEOUT] Execution exceeded watchdog limit of {watchdog} and was terminated.")
                                except Exception:
                                    pass
                                _process_facade().handle_post_session_flow(session_name)
                                exit_code = _process_facade().read_exit_code(session_name)
                                return exit_code if exit_code is not None else 0
                            if fd is not None:
                                try:
                                    r_wait, _, _ = _process_facade().select.select([fd], [], [], 0.03)
                                    if r_wait:
                                        forward_keys()
                                except Exception:
                                    _process_facade().time.sleep(0.03)
                            else:
                                _process_facade().time.sleep(0.03)
                except KeyboardInterrupt:
                    set_title(f"⏸️ [{session_name}] Paused")
                    choice = "leave"
                    _process_facade().sys.stdout.write(
                        f"\n\033[1;32m🟢 Work continues streaming in the background for\033[0m "
                        f"\033[1;36m🤖 Session \"{session_name}\"\033[0m\n"
                    )
                    _process_facade().sys.stdout.write(
                        "\033[1m[enter/b]\033[0m Back to shell   "
                        "\033[1m[r]\033[0m Resume stream   "
                        "\033[1m[k]\033[0m Kill session   "
                        "\033[1m[s]\033[0m All sessions\n"
                        "Selection: "
                    )
                    _process_facade().sys.stdout.flush()

                    if _process_facade().sys.stdin.isatty():
                        import termios
                        fd = _process_facade().sys.stdin.fileno()
                        try:
                            termios.tcflush(fd, termios.TCIFLUSH)
                        except Exception:
                            pass
                        old_attr = termios.tcgetattr(fd)
                        try:
                            raw_attr = termios.tcgetattr(fd)
                            raw_attr[3] &= ~(termios.ISIG | termios.ICANON | termios.ECHO)
                            termios.tcsetattr(fd, termios.TCSADRAIN, raw_attr)
                            while True:
                                ch = _process_facade().sys.stdin.read(1)
                                if ch == "\x03":
                                    choice = "double_ctrl_c"
                                    break
                                elif ch in ("\r", "\n", " ", "b", "B", "d", "D", "l", "L", "\x04"):
                                    choice = "leave"
                                    break
                                elif ch in ("k", "K"):
                                    choice = "k"
                                    break
                                elif ch in ("r", "R"):
                                    choice = "r"
                                    break
                                elif ch in ("s", "S"):
                                    choice = "s"
                                    break
                        finally:
                            termios.tcsetattr(fd, termios.TCSADRAIN, old_attr)
                            try:
                                termios.tcflush(fd, termios.TCIFLUSH)
                            except Exception:
                                pass
                    else:
                        try:
                            ch_in = input().strip().lower()
                            choice = "k" if ch_in == "k" else ("r" if ch_in == "r" else ("s" if ch_in == "s" else "leave"))
                        except Exception:
                            choice = "leave"

                    if choice == "r":
                        set_title(f"🤖 [{session_name}] Live | Ctrl+C to manage")
                        _process_facade().sys.stdout.write("\r\033[2K\033[1A\033[2K\033[1A\033[2K\033[1A\033[2K\r")
                        _process_facade().sys.stdout.flush()
                        continue
                    elif choice in ("k", "double_ctrl_c"):
                        set_title("")
                        _process_facade().sys.stdout.write("\n")
                        _process_facade().kill_session(session_name, manual=(choice == "double_ctrl_c"))
                        _process_facade().sys.exit(0)
                    elif choice == "s":
                        set_title("")
                        _process_facade().sys.stdout.write("\n")
                        try:
                            from sessions.cli import interactive_explorer
                            _process_facade().sys.exit(interactive_explorer())
                        except Exception as e:
                            print(f"ℹ️  Detached. View sessions with 'asessions'. ({e})")
                            _process_facade().sys.exit(0)
                    else:
                        set_title("")
                        _process_facade().sys.stdout.write("\n")
                        print(
                            f"ℹ️  [arouter] Detached from session '{session_name}'. "
                            f"Reattach with: arouter attach {session_name}"
                        )
                        return 0
    finally:
        set_title("")
        if old_stdin_attr is not None and fd is not None:
            try:
                import termios
                termios.tcsetattr(fd, termios.TCSADRAIN, old_stdin_attr)
            except Exception:
                pass
        if _process_facade().sys.stdout.isatty():
            _process_facade().sys.stdout.write("\033[?1004l")
            _process_facade().sys.stdout.flush()

def run_argv_filtered(argv: List[str]) -> int:
    import fcntl
    import pty
    import signal
    import struct
    import termios
    import tty

    from core.terminal import SimpleStreamFilter

    pid, master = pty.fork()
    if pid == 0:
        try:
            _process_facade().os.execvp(argv[0], argv)
        except Exception:
            _process_facade().os._exit(127)
        _process_facade().os._exit(127)

    filt = SimpleStreamFilter()
    try:
        cols, rows = _process_facade().shutil.get_terminal_size((40, 24))
        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    except Exception:
        pass

    stdin_fd = _process_facade().sys.stdin.fileno() if _process_facade().sys.stdin.isatty() else None
    old = None
    if stdin_fd is not None:
        try:
            old = termios.tcgetattr(stdin_fd)
            tty.setcbreak(stdin_fd)
            raw = termios.tcgetattr(stdin_fd)
            raw[0] &= ~(termios.ICRNL | termios.INLCR | termios.IGNCR)
            termios.tcsetattr(stdin_fd, termios.TCSADRAIN, raw)
        except Exception:
            old = None

    def _emit(text: str) -> None:
        if text:
            _process_facade().sys.stdout.write(text)
            _process_facade().sys.stdout.flush()

    try:
        while True:
            rlist = [master]
            if stdin_fd is not None:
                rlist.append(stdin_fd)
            try:
                ready, _, _ = _process_facade().select.select(rlist, [], [], 0.1)
            except (InterruptedError, KeyboardInterrupt):
                try:
                    _process_facade().os.kill(pid, signal.SIGINT)
                except OSError:
                    pass
                continue
            if stdin_fd is not None and stdin_fd in ready:
                try:
                    data = _process_facade().os.read(stdin_fd, 1024)
                except OSError:
                    data = b""
                if data:
                    try:
                        _process_facade().os.write(master, data.replace(b"\n", b"\r"))
                    except OSError:
                        break
            if master in ready:
                try:
                    data = _process_facade().os.read(master, 4096)
                except OSError:
                    data = b""
                if not data:
                    break
                _emit(filt.feed(data.decode("utf-8", errors="replace")))
            else:
                _emit(filt.flush_partial())
            try:
                wpid, status = _process_facade().os.waitpid(pid, _process_facade().os.WNOHANG)
            except ChildProcessError:
                return 0
            if wpid == pid:
                try:
                    while True:
                        rdy, _, _ = _process_facade().select.select([master], [], [], 0)
                        if not rdy:
                            break
                        data = _process_facade().os.read(master, 4096)
                        if not data:
                            break
                        _emit(filt.feed(data.decode("utf-8", errors="replace")))
                except OSError:
                    pass
                _emit(filt.flush_partial())
                if hasattr(_process_facade().os, "waitstatus_to_exitcode"):
                    return _process_facade().os.waitstatus_to_exitcode(status)
                return status >> 8
        _emit(filt.flush_partial())
        try:
            _, status = _process_facade().os.waitpid(pid, 0)
            if hasattr(_process_facade().os, "waitstatus_to_exitcode"):
                return _process_facade().os.waitstatus_to_exitcode(status)
            return status >> 8
        except ChildProcessError:
            return 0
    finally:
        if old is not None and stdin_fd is not None:
            try:
                termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old)
            except Exception:
                pass
        try:
            _process_facade().os.close(master)
        except Exception:
            pass

def prepare_live_tmux(session_name: str) -> None:
    if not session_name or not _process_facade().shutil.which("tmux"):
        return
    cmds = (
        ["set-option", "-t", session_name, "mouse", "on"],
        ["set-option", "-t", session_name, "history-limit", "50000"],
        ["set-option", "-t", session_name, "mode-keys", "vi"],
        ["set-window-option", "-t", session_name, "alternate-screen", "off"],
    )
    for args in cmds:
        _process_facade().subprocess.run(
            ["tmux", *args],
            check=False,
            stdout=_process_facade().subprocess.DEVNULL,
            stderr=_process_facade().subprocess.DEVNULL,
        )

def attach_session(
    session_name: str,
    force_tmux: Optional[bool] = None,
    start_at_end: bool = False,
    wait_followup: bool = False,
) -> int:
    from core.terminal import is_simple_tty

    active = _process_facade().list_active_tmux_sessions()
    cmeta = _process_facade().load_session_metadata(session_name)
    if session_name not in active:
        if cmeta and cmeta.get("label") in active:
            session_name = str(cmeta["label"])
        else:
            for _ in range(15):
                _process_facade().time.sleep(0.1)
                active = _process_facade().list_active_tmux_sessions()
                if session_name in active:
                    break
            else:
                mode = str((cmeta or {}).get("mode") or "")
                log_path = _process_facade().get_log_path(session_name)
                if mode == "foreground" or (log_path and log_path.exists()):
                    from sessions.live_window import stream_foreground_live_log
                    return stream_foreground_live_log(session_name, cmeta)
                _process_facade().sys.stderr.write(f"🚨 [ERROR] No active tmux session found named '{session_name}'.\n")
                return 1
    if force_tmux is None:
        force_tmux = not is_simple_tty()
    from sessions.live_window import tmux_socket_args
    sock = tmux_socket_args(session_name, (cmeta or {}).get("owner_uid"))
    tmux_base = ["tmux", *sock]
    if force_tmux:
        _process_facade().prepare_live_tmux(session_name)
        if _process_facade().os.environ.get("TMUX"):
            _process_facade().sys.stdout.write(
                f"ℹ️  [arouter] Already in tmux — switching to '{session_name}'.\n"
                f"   Leave pane: Ctrl-B then d  (or: tmux switch-client -l)\n"
            )
            _process_facade().sys.stdout.flush()
            res = _process_facade().subprocess.run([*tmux_base, "switch-client", "-t", session_name])
            return int(res.returncode or 0)
        res = _process_facade().subprocess.run([*tmux_base, "attach-session", "-t", session_name])
        if session_name not in _process_facade().list_active_tmux_sessions():
            _process_facade().handle_post_session_flow(session_name)
        return res.returncode
    return _process_facade().stream_session(session_name, start_at_end=start_at_end, wait_followup=wait_followup)

def kill_session(session_name: str, manual: bool = False) -> int:
    active = _process_facade().list_active_tmux_sessions()
    if session_name not in active:
        cmeta = _process_facade().load_session_metadata(session_name)
        if cmeta and cmeta.get("label") in active:
            session_name = str(cmeta["label"])

    msg_term = f"❌ Session '{session_name}' manually terminated." if manual else f"✅ Session '{session_name}' terminated."
    if session_name not in active:
        _process_facade().cleanup_session_metadata(session_name)
        log_path = _process_facade().get_log_path(session_name)
        if log_path.exists():
            print(f"✅ Session '{session_name}' has already finished.")
            return 0
        _process_facade().sys.stderr.write(f"⚠️  [WARN] No active session found named '{session_name}'.\n")
        return 1

    try:
        res = _process_facade().subprocess.run(
            ["tmux", "list-panes", "-t", session_name, "-F", "#{pane_pid}"],
            capture_output=True,
            text=True,
            check=False,
        )
        pids = [p.strip() for p in res.stdout.splitlines() if p.strip()]

        for pid in pids:
            try:
                _process_facade().subprocess.run(["kill", "-15", pid], check=False, stdout=_process_facade().subprocess.DEVNULL, stderr=_process_facade().subprocess.DEVNULL)
            except Exception:
                pass

        res_kill = _process_facade().subprocess.run(["tmux", "kill-session", "-t", session_name], capture_output=True, text=True)
        if res_kill.returncode != 0:
            err = res_kill.stderr.strip()
            err_lower = err.lower()
            if any(k in err_lower for k in ["no server running", "can't find session", "no current target", "server exited unexpectedly"]):
                if _process_facade()._wait_pids_gone(pids, timeout=2.0):
                    _process_facade()._record_exit(session_name, 143, overwrite=True)
                else:
                    for p in (_process_facade().get_exit_path(session_name), _process_facade().get_exit_path(session_name).with_suffix(".exit.tmp")):
                        try:
                            if p.exists():
                                p.unlink()
                        except Exception:
                            pass
                _process_facade().cleanup_session_metadata(session_name)
                print(msg_term)
                return 0
            _process_facade().sys.stderr.write(f"🚨 [ERROR] Failed to kill session '{session_name}': {err}\n")
            return 1

        for pid in pids:
            try:
                _process_facade().subprocess.run(["kill", "-9", pid], check=False, stdout=_process_facade().subprocess.DEVNULL, stderr=_process_facade().subprocess.DEVNULL)
            except Exception:
                pass

        if _process_facade()._wait_pids_gone(pids, timeout=2.0):
            _process_facade()._record_exit(session_name, 143, overwrite=True)
        else:
            for p in (_process_facade().get_exit_path(session_name), _process_facade().get_exit_path(session_name).with_suffix(".exit.tmp")):
                try:
                    if p.exists():
                        p.unlink()
                except Exception:
                    pass

        _process_facade().cleanup_session_metadata(session_name)
        print(msg_term)
        return 0
    except _process_facade().subprocess.CalledProcessError as e:
        err = e.stderr.decode() if isinstance(e.stderr, bytes) else str(e.stderr)
        err_lower = err.lower()
        if any(k in err_lower for k in ["no server running", "can't find session", "no current target", "server exited unexpectedly"]):
            if _process_facade()._wait_pids_gone([], timeout=2.0):
                _process_facade()._record_exit(session_name, 143, overwrite=True)
            _process_facade().cleanup_session_metadata(session_name)
            print(msg_term)
            return 0
        _process_facade().sys.stderr.write(f"🚨 [ERROR] Failed to kill session '{session_name}': {err.strip()}\n")
        return 1

def tail_logs(session_name: str, follow: bool = False) -> int:
    log_path = _process_facade().get_log_path(session_name)
    if not log_path.exists() and not _process_facade().is_legacy_flat_test_mode():
        clean = (session_name or "").strip()
        clean_lo = clean.lower()
        sroot = _process_facade().get_sessions_root()
        if clean and sroot.is_dir():
            active = _process_facade().list_active_tmux_sessions()
            exact_matches = []
            prefix_matches = []
            for mfile in sroot.glob("*/meta.json"):
                try:
                    mdata = _process_facade().json.loads(mfile.read_text(encoding="utf-8"))
                    lbl = str(mdata.get("label") or mdata.get("session") or "")
                    cid = str(mdata.get("id") or mfile.parent.name)
                    esid = str(mdata.get("engine_session_id") or mdata.get("chat_id") or "")
                    clog = mfile.parent / "console.log"
                    if not clog.is_file():
                        continue
                    rec = (lbl in active, mfile.stat().st_mtime, lbl, cid, clog)
                    if clean in (lbl, cid, esid) or clean_lo == cid.lower():
                        exact_matches.append(rec)
                    elif (
                        lbl.startswith(clean)
                        or cid.lower().startswith(clean_lo)
                        or (esid and esid.startswith(clean))
                    ):
                        prefix_matches.append(rec)
                except Exception:
                    continue
            pool = exact_matches or prefix_matches
            if pool:
                pool.sort(key=lambda x: (x[0], x[1]), reverse=True)
                distinct_cids = {m[3] for m in pool}
                distinct_labels = {m[2] for m in pool if m[2]}
                active_pool = [m for m in pool if m[0]]
                if len(distinct_cids) == 1 or len(distinct_labels) <= 1:
                    log_path = pool[0][4]
                elif len(active_pool) == 1:
                    log_path = active_pool[0][4]
                else:
                    cands = ", ".join(f"{m[2] or '-'} [{m[3][:8]}]" for m in pool[:6])
                    _process_facade().sys.stderr.write(f"🚨 [ERROR] Ambiguous session '{clean}'. Matches: {cands}\n")
                    return 1
    if not log_path.exists():
        _process_facade().sys.stderr.write(f"🚨 [ERROR] Log file not found: {log_path}\n")
        return 1

    if follow:
        try:
            _process_facade().subprocess.run(["tail", "-f", str(log_path)], check=True)
            return 0
        except KeyboardInterrupt:
            return 0
    else:
        try:
            _ansi_re = _process_facade().re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
            _braille_lead_re = _process_facade().re.compile(r"^\s*[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]")

            def _emit_filtered(fp: Path) -> None:
                prev_was_interrupt_spinner = False
                with open(fp, "r", errors="replace") as f:
                    for raw_line in f:
                        had_nl = raw_line.endswith("\n")
                        body = raw_line.rstrip("\r\n")
                        if "\r" in body:
                            parts = [p for p in body.split("\r") if p]
                            body = parts[-1] if parts else ""
                        plain = _ansi_re.sub("", body)
                        if _braille_lead_re.match(plain):
                            continue
                        is_spinner = "(Ctrl+C to interrupt)" in plain
                        if is_spinner and prev_was_interrupt_spinner:
                            continue
                        prev_was_interrupt_spinner = is_spinner
                        _process_facade().sys.stdout.write(body + ("\n" if had_nl else ""))

            _emit_filtered(log_path)
            auth_log = log_path.parent / "authoritative.log"
            if auth_log.is_file() and auth_log.stat().st_size > 0:
                meta_p = log_path.parent / "meta.json"
                if meta_p.is_file():
                    try:
                        _m = _process_facade().json.loads(meta_p.read_text(encoding="utf-8"))
                        if _m.get("prompt"):
                            _process_facade().sys.stdout.write("\n--- DISPATCH PROMPT ---\n" + str(_m["prompt"]).strip() + "\n")
                    except Exception:
                        pass
                _process_facade().sys.stdout.write("\n--- L2 AUTHORITATIVE POD LOG ---\n")
                _emit_filtered(auth_log)
            _process_facade().sys.stdout.flush()
            return 0
        except Exception as e:
            _process_facade().sys.stderr.write(f"🚨 [ERROR] Could not read log file: {e}\n")
            return 1
