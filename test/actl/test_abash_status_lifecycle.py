"""Lifecycle guards for interactive `abash status` (PTY hangup, idle exit, SIGTERM)."""

import fcntl
import glob
import os
import pty
import select
import signal
import struct
import subprocess
import tempfile
import termios
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ABASH = ROOT / "bin" / "abash"


def _layout(tmp_path: Path):
    rt = tmp_path / "rt"
    sy = tmp_path / "sync"
    run = tmp_path / "run"
    out = tmp_path / "output"
    flush = tmp_path / "flush"
    home = tmp_path / "home"
    for p in (rt, sy, run, out, flush, home):
        p.mkdir(parents=True)
    (rt / "state").write_text("LIVE\n", encoding="utf-8")
    env = os.environ.copy()
    env.pop("ABASH_NONINTERACTIVE", None)
    env.update(
        {
            "ABASH_RUNTIME_DIR": str(rt),
            "ABASH_SYNC_DIR": str(sy),
            "ABASH_RUN_DIR": str(run),
            "ABASH_SCRIPT_OUTPUT_DIR": str(out),
            "ABASH_FLUSH_DIR": str(flush),
            "ABASH_EXTRA_TMUX_SOCKETS": "",
            "ABASH_NO_DROP_PRIVS": "1",
            "HOME": str(home),
            "NO_COLOR": "1",
            "TERM": "xterm-256color",
            "TMPDIR": str(tmp_path / "tmp"),
        }
    )
    Path(env["TMPDIR"]).mkdir(parents=True, exist_ok=True)
    return env


def _meta_glob(env):
    return os.path.join(env["TMPDIR"], "abash_status_meta.*")


def _list_meta(env):
    return set(glob.glob(_meta_glob(env)))


def _attach_ctty():
    os.setsid()
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.signal(signal.SIGQUIT, signal.SIG_DFL)


def _drain(master_fd, timeout=0.05):
    end = time.monotonic() + timeout
    buf = b""
    while time.monotonic() < end:
        ready, _, _ = select.select([master_fd], [], [], 0.02)
        if not ready:
            continue
        try:
            chunk = os.read(master_fd, 16384)
        except OSError:
            break
        if not chunk:
            break
        buf += chunk
    return buf


def _wait_until_status_ready(proc, master_fd, env, timeout=2.5):
    deadline = time.monotonic() + timeout
    seen = b""
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise AssertionError(f"abash status exited early rc={proc.returncode} out={seen!r}")
        seen += _drain(master_fd, timeout=0.1)
        if _list_meta(env) and (b"ABASH STATUS" in seen or b"Keys:" in seen or seen):
            if _list_meta(env):
                return seen
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for status TUI; meta={_list_meta(env)} out={seen[-400:]!r}")


def _spawn_status(env, extra_env=None):
    master_fd, slave_fd = pty.openpty()
    fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
    child_env = dict(env)
    if extra_env:
        child_env.update(extra_env)
    proc = subprocess.Popen(
        [str(ABASH), "status"],
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        env=child_env,
        close_fds=True,
        preexec_fn=_attach_ctty,
    )
    os.close(slave_fd)
    os.set_blocking(master_fd, False)
    return proc, master_fd


def _python_descendants(root_pid):
    found = []
    try:
        children = subprocess.check_output(
            ["ps", "-o", "pid=", "--ppid", str(root_pid)],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except subprocess.CalledProcessError:
        return found
    for line in children.splitlines():
        line = line.strip()
        if not line:
            continue
        pid = int(line)
        comm = ""
        try:
            comm = Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if comm.startswith("python"):
            found.append(pid)
        found.extend(_python_descendants(pid))
    return found


def _cleanup(proc, master_fd):
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
    try:
        os.close(master_fd)
    except OSError:
        pass


def test_pty_master_close_exits_and_unlinks_meta(tmp_path):
    env = _layout(tmp_path)
    before = _list_meta(env)
    proc, master_fd = _spawn_status(env)
    try:
        _wait_until_status_ready(proc, master_fd, env)
        live_meta = _list_meta(env) - before
        assert live_meta, "expected abash_status_meta temp file while TUI is running"
        os.close(master_fd)
        master_fd = -1
        rc = proc.wait(timeout=3.0)
        leftover = _list_meta(env) - before
        assert leftover == set(), f"temp meta files leaked after PTY close: {leftover}"
        assert rc is not None
    finally:
        if master_fd >= 0:
            _cleanup(proc, master_fd)
        elif proc.poll() is None:
            _cleanup(proc, -1)


def test_idle_timeout_auto_exits_zero(tmp_path):
    env = _layout(tmp_path)
    before = _list_meta(env)
    proc, master_fd = _spawn_status(env, extra_env={"ABASH_STATUS_IDLE_SEC": "1"})
    try:
        _wait_until_status_ready(proc, master_fd, env)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and proc.poll() is None:
            _drain(master_fd, timeout=0.1)
        rc = proc.wait(timeout=0.2)
        leftover = _list_meta(env) - before
        assert rc == 0, f"idle auto-exit expected returncode 0, got {rc}"
        assert leftover == set(), f"temp meta files leaked after idle exit: {leftover}"
    finally:
        _cleanup(proc, master_fd)


def test_sigterm_exits_and_cleans_temp_files(tmp_path):
    env = _layout(tmp_path)
    before = _list_meta(env)
    proc, master_fd = _spawn_status(env)
    try:
        _wait_until_status_ready(proc, master_fd, env)
        live_meta = _list_meta(env) - before
        assert live_meta, "expected abash_status_meta temp file while TUI is running"
        py_pids = _python_descendants(proc.pid)
        assert py_pids, f"expected python TUI child of pid {proc.pid}"
        os.kill(py_pids[0], signal.SIGTERM)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and proc.poll() is None:
            _drain(master_fd, timeout=0.1)
        rc = proc.wait(timeout=0.2)
        leftover = _list_meta(env) - before
        assert leftover == set(), f"temp meta files leaked after SIGTERM: {leftover}"
        assert rc == 0, f"clean SIGTERM exit expected returncode 0, got {rc}"
    finally:
        _cleanup(proc, master_fd)
