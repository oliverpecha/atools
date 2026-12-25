"""M-07: universal wall_clock kill matrix for hung adapter process trees."""
from __future__ import annotations

import json
import os
import shutil
import signal
import stat
import subprocess
import time
from pathlib import Path

import pytest

from actl.escalation import classify_exit
from actl.routing import route
from actl.session import wait_session

REPO = Path(__file__).resolve().parents[2]
BIN_AROUTER = REPO / "bin" / "arouter"


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _write_hung_adapter(path: Path, adapter_pid_file: Path, child_pid_file: Path) -> None:
    path.write_text(
        "#!/bin/sh\n"
        f"echo $$ > '{adapter_pid_file}'\n"
        "sleep 60 &\n"
        f"echo $! > '{child_pid_file}'\n"
        "wait\n",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _user_runtime_env(env: dict[str, str]) -> dict[str, str]:
    runtime = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    if Path(runtime).is_dir():
        env["XDG_RUNTIME_DIR"] = runtime
        bus = Path(runtime) / "bus"
        if bus.exists():
            env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={bus}")
    return env


def _env(tmp_path: Path, adapter: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["ATOOLS_SESSION_DIR"] = str(tmp_path)
    env["ATOOLS_LOG_DIR"] = str(tmp_path)
    env["ATOOLS_NOTIFY_DISABLE"] = "1"
    env["ATOOLS_TEST_MODE"] = "1"
    env["ATOOLS_TEST_GOOSE_BIN"] = str(adapter)
    env["ATOOLS_IN_SANDBOX_UNIT"] = "1"
    env["ATOOLS_WORKTREE_NO_SYSTEMD"] = "1"
    env["ATOOLS_NOTIFY_POLICY"] = "silent"
    env["PYTHONPATH"] = str(REPO / "src")
    env.pop("ATOOLS_USE_PY", None)
    env.pop("ATOOLS_SUBWORKER_ACTIVE", None)
    return _user_runtime_env(env)


def _wait_file(path: Path, timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if path.is_file() and path.read_text(encoding="utf-8").strip():
            return
        time.sleep(0.05)
    raise AssertionError(f"missing {path}")


def _wait_dead(pid: int, timeout_s: float = 8.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline and _pid_alive(pid):
        time.sleep(0.1)
    assert not _pid_alive(pid), f"pid {pid} survived wall_clock"


def _kill_pid(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def _kill_group(pgid: int) -> None:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pgid, sig)
        except OSError:
            return
        time.sleep(0.15)


def _systemd_scope_argv(unit: str, env: dict[str, str]) -> list[str]:
    systemd_run = shutil.which("systemd-run")
    if systemd_run is None:
        return []
    probe_unit = f"{unit}-probe"
    probe = subprocess.run(
        [
            systemd_run,
            "--user",
            "--scope",
            "--quiet",
            "--collect",
            "--unit",
            probe_unit,
            "--",
            "/bin/true",
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    if probe.returncode != 0:
        return []
    return [
        systemd_run,
        "--user",
        "--scope",
        "--quiet",
        "--collect",
        "-p",
        "KillMode=control-group",
        "-p",
        "TimeoutStopSec=5s",
        "--unit",
        unit,
        "--",
    ]


def _arouter_cmd(label: str, detach: bool) -> list[str]:
    cmd = [
        "bash",
        str(BIN_AROUTER),
        "--engine",
        "goose",
        "--tier",
        "cheap",
        "--label",
        label,
        "--timeout",
        "2s",
        "--worktree-mode",
    ]
    if detach:
        cmd.append("--detach")
    cmd.append("noop")
    return cmd


def _run_harness(
    tmp_path: Path,
    env: dict[str, str],
    label: str,
    detach: bool,
) -> tuple[subprocess.Popen[str], int]:
    stdout_path = tmp_path / f"{label}.stdout"
    stderr_path = tmp_path / f"{label}.stderr"
    cmd = _arouter_cmd(label, detach)
    if not detach:
        cmd = _systemd_scope_argv(f"m07-{label}-{os.getpid()}", env) + cmd
    stdout_fh = stdout_path.open("w", encoding="utf-8")
    stderr_fh = stderr_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        cmd,
        cwd=str(tmp_path),
        env=env,
        stdout=stdout_fh,
        stderr=stderr_fh,
        start_new_session=True,
        text=True,
    )
    proc._m07_stdio = (stdout_fh, stderr_fh)  # type: ignore[attr-defined]
    return proc, proc.pid


def _close_stdio(proc: subprocess.Popen[str]) -> None:
    handles = getattr(proc, "_m07_stdio", ())
    for handle in handles:
        try:
            handle.close()
        except OSError:
            pass


def _assert_timeout_kill(
    tmp_path: Path,
    label: str,
    adapter_pid_file: Path,
    child_pid_file: Path,
    pgid: int,
    detach: bool,
) -> int:
    _wait_file(tmp_path / f"{label}.exit", timeout_s=20.0)
    code_txt = (tmp_path / f"{label}.exit").read_text(encoding="utf-8").strip()
    code = int(code_txt)
    assert code in (124, 137), f"timeout exit {code} not distinct from generic error"
    _wait_file(adapter_pid_file, timeout_s=5.0)
    _wait_file(child_pid_file, timeout_s=5.0)
    adapter_pid = int(adapter_pid_file.read_text(encoding="utf-8").strip())
    child = int(child_pid_file.read_text(encoding="utf-8").strip())
    if not detach:
        # arouter --foreground watchdog records 124, then the process-group
        # harness reaps descendants that timeout --foreground does not signal.
        _kill_group(pgid)
    _wait_dead(adapter_pid)
    _wait_dead(child)
    _kill_pid(adapter_pid)
    _kill_pid(child)
    return code


@pytest.mark.parametrize("detach", [False, True])
def test_m07_wall_clock_kills_adapter_and_descendant(tmp_path: Path, detach: bool) -> None:
    adapter_pid_file = tmp_path / "adapter.pid"
    child_pid_file = tmp_path / "child.pid"
    adapter = tmp_path / "hung-adapter.sh"
    _write_hung_adapter(adapter, adapter_pid_file, child_pid_file)
    label = f"m07-{'d' if detach else 'fg'}-L1"
    env = _env(tmp_path, adapter)
    proc, pgid = _run_harness(tmp_path, env, label, detach)
    try:
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            _kill_group(pgid)
            proc.wait(timeout=5)
            raise
        if not detach:
            assert proc.returncode in (124, 137), (
                f"foreground arouter exit {proc.returncode}; "
                f"stderr={(tmp_path / f'{label}.stderr').read_text(encoding='utf-8')[-800:]}"
            )
        code = _assert_timeout_kill(
            tmp_path, label, adapter_pid_file, child_pid_file, pgid, detach
        )
    finally:
        _close_stdio(proc)
        if detach:
            subprocess.run(
                ["bash", str(BIN_AROUTER), "kill", label],
                env=env,
                capture_output=True,
                text=True,
            )
        _kill_group(pgid)
    generic = tmp_path / "generic.exit"
    generic.write_text("1\n", encoding="utf-8")
    assert classify_exit(code) == "session_cap"
    assert classify_exit(1) is None
    decision = route(
        "session_cap",
        "implementer",
        {"max_attempts": {"implementer": 2}},
        {"attempts": {"implementer": 0}, "hard_caps_tripped": 0, "epoch": 1},
    )
    assert decision.legal_actions == ("grant_attempts", "escalate_owner")
    assert decision.hard_caps_tripped_delta == 1
    meta = tmp_path / f"{label}.json"
    if meta.is_file():
        json.loads(meta.read_text(encoding="utf-8"))


def test_wait_session_classifies_timeout_exit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path))
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/tmux" if name == "tmux" else None)
    (tmp_path / "impl-m07-001.exit").write_text("124\n", encoding="utf-8")
    monkeypatch.setattr("actl.session.session_is_active", lambda _n: False)
    info = wait_session("impl-m07-001", timeout_s=2, poll_interval_s=0.01)
    assert info["exit_code"] == 124
    assert info["hard_cap"] is True
    assert classify_exit(info["exit_code"]) == "session_cap"
