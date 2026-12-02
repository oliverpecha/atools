"""Fleet daemon lifecycle, systemd unit management, and logging."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from router.process import kill_session, list_active_tmux_sessions

FLEET_SESSION_NAME = "arouter-fleet"
FLEET_UNIT = "arouter-fleet.service"

def _tg_hook(name: str, default):
    mod = sys.modules.get("fleet")
    if mod is not None:
        return getattr(mod, name, default)
    return default


def _tg_hook(name: str, default):
    mod = sys.modules.get("fleet")
    if mod is not None:
        return getattr(mod, name, default)
    return default



def _fleet_log_path() -> Path:
    env_dir = os.environ.get("ATOOLS_LOG_DIR")
    base = Path(env_dir) if env_dir else (Path.home() / ".atools" / "logs")
    return base / "arouter-fleet.log"


def _fleet_log(msg: str) -> None:
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("ATOOLS_LOG_DIR"):
        return
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {msg}\n"
    try:
        path = _fleet_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
    except Exception:
        pass


def _atools_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _fleet_unit_path() -> Path:
    return Path.home() / ".config" / "systemd" / "user" / FLEET_UNIT


def _systemctl_user(*args: str, timeout: int = 20) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return subprocess.run(
        ["systemctl", "--user", *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
        env=env,
    )


def _daemon_running() -> bool:
    try:
        for proc in Path("/proc").iterdir():
            if not proc.name.isdigit():
                continue
            try:
                parts = (proc / "cmdline").read_bytes().split(b"\0")
            except Exception:
                continue
            decoded = [p.decode("utf-8", "replace") for p in parts if p]
            if (
                len(decoded) >= 3
                and decoded[0].endswith(("python", "python3"))
                and ("fleet.daemon" in decoded or (len(decoded) >= 3 and decoded[1] == "-m" and decoded[2] == "fleet"))
            ):
                return True
    except Exception:
        pass
    return False


def fleet_status() -> bool:
    try:
        if _tg_hook("_systemctl_user", _systemctl_user)("is-active", "--quiet", FLEET_UNIT).returncode == 0:
            return True
    except Exception:
        pass
    if _tg_hook("_daemon_running", _daemon_running)():
        return True
    try:
        return FLEET_SESSION_NAME in list_active_tmux_sessions()
    except Exception:
        return False


def _fleet_path_env() -> str:
    """Ensure ~/.local/bin (Cursor `agent`) is on PATH for resume spawns."""
    home_bin = str(Path.home() / ".local" / "bin")
    seen = set()
    parts: list[str] = []
    for p in [home_bin, *((os.environ.get("PATH") or "/usr/bin:/bin").split(":"))]:
        if not p or p in seen:
            continue
        seen.add(p)
        parts.append(p)
    return ":".join(parts)


def _write_fleet_unit() -> Path:
    log = _fleet_log_path()
    log.parent.mkdir(parents=True, exist_ok=True)
    unit = _fleet_unit_path()
    unit.parent.mkdir(parents=True, exist_ok=True)
    root = _atools_root()
    python = sys.executable or "/usr/bin/python3"
    path_env = _fleet_path_env()
    unit.write_text(
        "[Unit]\n"
        "Description=arouter Telegram fleet daemon\n"
        "After=default.target\n"
        "\n"
        "[Service]\n"
        "Type=simple\n"
        f"WorkingDirectory={root}\n"
        "Environment=PYTHONUNBUFFERED=1\n"
        "Environment=PYTHONPATH=src\n"
        "Environment=ATOOLS_TELEGRAM_AUDIT_LOG=/var/log/atools/telegram_wiretap.jsonl\n"
        "UnsetEnvironment=ATOOLS_TOPIC_TTL_HOURS\n"
        f"Environment=PATH={path_env}\n"
        f"ExecStart={python} -m fleet\n"
        "Restart=always\n"
        "RestartSec=2\n"
        f"StandardOutput=append:{log}\n"
        f"StandardError=append:{log}\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n",
        encoding="utf-8",
    )
    return unit


def _start_fleet_tmux() -> bool:
    if not shutil.which("tmux"):
        return False
    log = _fleet_log_path()
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    log_q = shlex.quote(str(log))
    path_q = shlex.quote(_fleet_path_env())
    cmd = (
        f"while true; do "
        f"echo \"$(date -u +%Y-%m-%dT%H:%M:%SZ) fleet start\" >> {log_q}; "
        f"PATH={path_q} PYTHONUNBUFFERED=1 PYTHONPATH=src ATOOLS_TELEGRAM_AUDIT_LOG=/var/log/atools/telegram_wiretap.jsonl python3 -m fleet >> {log_q} 2>&1; "
        f"ec=$?; "
        f"echo \"$(date -u +%Y-%m-%dT%H:%M:%SZ) fleet exit $ec\" >> {log_q}; "
        f"sleep 2; "
        f"done"
    )
    try:
        res = subprocess.run(
            [
                "tmux",
                "new-session",
                "-d",
                "-s",
                FLEET_SESSION_NAME,
                "-c",
                str(_atools_root()),
                cmd,
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        return res.returncode == 0
    except Exception:
        return False


def start_fleet() -> bool:
    if _tg_hook("fleet_status", fleet_status)():
        return True
    try:
        from router.process import enable_linger

        enable_linger()
    except Exception:
        pass
    try:
        subprocess.run(
            ["tmux", "kill-session", "-t", FLEET_SESSION_NAME],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except Exception:
        pass
    try:
        _tg_hook("_write_fleet_unit", _write_fleet_unit)()
        _tg_hook("_systemctl_user", _systemctl_user)("daemon-reload")
        res = _tg_hook("_systemctl_user", _systemctl_user)("enable", "--now", FLEET_UNIT)
        if res.returncode == 0 and _tg_hook("fleet_status", fleet_status)():
            _fleet_log("supervisor=systemd unit=arouter-fleet.service")
            return True
        _fleet_log(f"systemd start failed rc={res.returncode} {res.stderr.strip()}")
    except Exception as exc:
        _fleet_log(f"systemd start error {type(exc).__name__}: {exc}")
    if _tg_hook("_start_fleet_tmux", _start_fleet_tmux)():
        _fleet_log("supervisor=tmux-loop (systemd unavailable)")
        return True
    return _tg_hook("fleet_status", fleet_status)()


def stop_fleet() -> bool:
    try:
        from fleet.notify import delete_forum_topic, load_topics_registry, _session_meta_dir
        topics = (load_topics_registry().get("topics") or {})
        candidates = set(topics.keys())
        meta = _session_meta_dir()
        if meta.is_dir():
            for p in meta.glob("*.tg_topic"):
                candidates.add(p.name[: -len(".tg_topic")])
        keep_sess = set()
        for sess in sorted(candidates):
            rec = topics.get(sess) if isinstance(topics.get(sess), dict) else {}
            if rec.get("keep"):
                keep_sess.add(sess)
                continue
            if rec.get("state") == "purged":
                continue
            try:
                delete_forum_topic(sess)
            except Exception:
                pass
        from fleet.notify import purge_unclosed_ledger_topics
        purge_unclosed_ledger_topics(keep_sessions=keep_sess, pace_seconds=0.4)
    except Exception:
        pass
    try:
        _tg_hook("_systemctl_user", _systemctl_user)("disable", "--now", FLEET_UNIT)
    except Exception:
        pass
    try:
        subprocess.run(
            ["tmux", "kill-session", "-t", FLEET_SESSION_NAME],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except Exception:
        pass
    return not _tg_hook("fleet_status", fleet_status)()
