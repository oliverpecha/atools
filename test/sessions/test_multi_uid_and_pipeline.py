"""Pipeline self-heal, foreground tracking, PermissionError, and multi-UID discovery."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"
GROK_SH = REPO / "engines" / "grok.sh"
POD_CARGO = REPO / "rust" / "bin" / "pod-cargo"
AROUTER = REPO / "bin" / "arouter"

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def _fake_grok(tmp_path: Path) -> Path:
    path = tmp_path / "fake-grok"
    path.write_text(
        "#!/usr/bin/env bash\n"
        "if [[ \"${1:-}\" == whoami ]]; then echo user@example.com; exit 0; fi\n"
        "printf 'GROK_INVOKED:%s\\n' \"$*\"\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def _grok_env(fake: Path, extra: dict | None = None) -> dict:
    env = dict(os.environ)
    env["ATOOLS_GROK_BIN"] = str(fake)
    env["ATOOLS_SKIP_GROK_AUTH_PREFLIGHT"] = "1"
    for key in (
        "ATOOLS_GROK_ALWAYS_APPROVE",
        "ATOOLS_GROK_PERMISSION_MODE",
        "ATOOLS_WORKTREE_MODE",
        "ATOOLS_HEADLESS",
        "ATOOLS_DETACHED",
        "ATOOLS_GROK_OUTPUT_FORMAT",
        "ATOOLS_SINGLE_SHOT",
    ):
        env.pop(key, None)
    if extra:
        env.update(extra)
    return env


def test_grok_sh_permission_mode_auto_and_worktree_bypass(tmp_path):
    fake = _fake_grok(tmp_path)
    normal = subprocess.run(
        [str(GROK_SH), "auto", "fix bug"],
        env=_grok_env(fake),
        capture_output=True,
        text=True,
        check=False,
    )
    assert normal.returncode == 0, normal.stderr
    assert "--permission-mode auto" in normal.stdout
    assert "bypassPermissions" not in normal.stdout
    assert "--deny" not in normal.stdout

    worktree = subprocess.run(
        [str(GROK_SH), "auto", "fix bug"],
        env=_grok_env(fake, {"ATOOLS_WORKTREE_MODE": "1"}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert worktree.returncode == 0, worktree.stderr
    assert "--permission-mode bypassPermissions" in worktree.stdout
    assert '--deny Bash(rm -rf /)' in worktree.stdout
    assert "--deny Bash(git commit *--no-verify*)" in worktree.stdout
    assert "--deny Bash(git commit *-n *)" in worktree.stdout
    assert "--deny Bash(git commit *-n)" in worktree.stdout

    honored = subprocess.run(
        [str(GROK_SH), "auto", "fix bug"],
        env=_grok_env(fake, {"ATOOLS_WORKTREE_MODE": "1", "ATOOLS_GROK_PERMISSION_MODE": "auto"}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert honored.returncode == 0, honored.stderr
    assert "--permission-mode auto" in honored.stdout


def test_pod_cargo_without_dbus_and_resolves_rustup(tmp_path):
    env = dict(os.environ)
    env.pop("TMPDIR", None)
    missing = subprocess.run([str(POD_CARGO), "--version"], env=env, capture_output=True, text=True)
    assert missing.returncode == 2
    assert "TMPDIR" in (missing.stderr + missing.stdout)

    tmp = tmp_path / "cargo-tmp"
    tmp.mkdir()
    env["TMPDIR"] = str(tmp)
    env["POD_CARGO_SYSTEMD"] = "1"
    env["POD_CARGO_LOCK"] = "0"
    env.pop("XDG_RUNTIME_DIR", None)
    proc = subprocess.run(
        [str(POD_CARGO), "--version"],
        env=env,
        capture_output=True,
        text=True,
        cwd=str(REPO),
    )
    combined = proc.stdout + proc.stderr
    assert "Failed to connect to bus" not in combined
    assert "D-Bus" not in combined
    if proc.returncode == 0:
        assert "cargo" in proc.stdout.lower() or proc.stdout.strip()
    rustup = Path("/usr/local/rustup")
    assert rustup.is_dir()
    text = POD_CARGO.read_text(encoding="utf-8")
    assert "/usr/local/rustup" in text


def test_foreground_arouter_writes_json_and_exit(tmp_path):
    fake = tmp_path / "engine"
    fake.write_text("#!/usr/bin/env bash\nsleep 1.2\necho FG_OK\n", encoding="utf-8")
    fake.chmod(0o755)
    sess = tmp_path / "sess"
    sess.mkdir()
    env = dict(os.environ)
    env.update({
        "ATOOLS_SESSION_DIR": str(sess),
        "ATOOLS_LOG_DIR": str(sess),
        "ATOOLS_TRACK_FOREGROUND": "1",
        "ATOOLS_NOTIFY_DISABLE": "1",
        "ATOOLS_TEST_MODE": "1",
        "ATOOLS_GROK_BIN": str(fake),
        "ATOOLS_SKIP_GROK_AUTH_PREFLIGHT": "1",
        "XAI_API_KEY": "dummy",
        "ATOOLS_USE_PY": "1",
        "PYTHONPATH": str(SRC),
        "HOME": str(tmp_path / "home"),
    })
    (tmp_path / "home").mkdir()
    proc = subprocess.Popen(
        ["bash", str(AROUTER), "--engine", "grok", "--tier", "cheap", "--label", "fg-live", "--timeout", "off", "ping"],
        cwd=str(REPO),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    meta_path = sess / "fg-live.json"
    deadline = time.time() + 8
    meta = {}
    while time.time() < deadline:
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                meta = {}
            if meta.get("mode") == "foreground":
                break
        time.sleep(0.05)
    assert meta_path.is_file(), "foreground session json was not written"
    assert meta.get("mode") == "foreground"
    assert int(meta.get("pid") or 0) > 0
    assert meta.get("owner_user")
    assert not (sess / "fg-live.exit").exists()
    from sessions.multi_uid import list_live_foreground_sessions
    old_sess = os.environ.get("ATOOLS_SESSION_DIR")
    os.environ["ATOOLS_SESSION_DIR"] = str(sess)
    live = list_live_foreground_sessions()
    assert any(str(r.get("session") or r.get("label")) == "fg-live" for r in live)
    stdout, stderr = proc.communicate(timeout=15)
    assert proc.returncode == 0, stderr + stdout
    exit_path = sess / "fg-live.exit"
    assert exit_path.is_file()
    assert exit_path.read_text(encoding="utf-8").strip() == "0"
    live_after = list_live_foreground_sessions()
    assert not any(str(r.get("session") or r.get("label")) == "fg-live" for r in live_after)
    if old_sess is None:
        os.environ.pop("ATOOLS_SESSION_DIR", None)
    else:
        os.environ["ATOOLS_SESSION_DIR"] = old_sess


def test_permission_error_on_pod_dir_does_not_crash(tmp_path, monkeypatch):
    pods = tmp_path / "pods"
    home = pods / "job-L2" / "home"
    db = home / ".local" / "share" / "goose" / "sessions" / "sessions.db"
    db.parent.mkdir(parents=True)
    db.write_bytes(b"not-a-db")
    home.chmod(0)
    monkeypatch.setenv("ATOOLS_PODS_ROOT", str(pods))
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path / "sess"))
    (tmp_path / "sess").mkdir()
    rec = {
        "label": "job-L2",
        "session": "job-L2",
        "engine": "goose",
        "artifacts": {"pod_db": str(db)},
    }
    (tmp_path / "sess" / "job-L2.json").write_text(json.dumps(rec), encoding="utf-8")
    try:
        from sessions.reader.goose import match_goose_session_for_arouter
        match_goose_session_for_arouter("job-L2", strict=False)
        from sessions.history import get_all_history_records
        get_all_history_records(strict=False)
        from sessions.reader.goose import get_goose_sessions
        get_goose_sessions(light=True)
    finally:
        home.chmod(stat.S_IRWXU)


def _write_home_session(home: Path, label: str, owner: str) -> None:
    sess = home / ".atools" / "arouter" / "sessions"
    sess.mkdir(parents=True)
    payload = {
        "id": label,
        "session": label,
        "label": label,
        "name": label,
        "engine": "grok",
        "owner_user": owner,
        "prompt": f"task-{owner}",
    }
    (sess / f"{label}.json").write_text(json.dumps(payload), encoding="utf-8")
    goose = home / ".local" / "share" / "goose" / "sessions"
    goose.mkdir(parents=True)
    grok = home / ".grok" / "sessions"
    grok.mkdir(parents=True)


def test_multi_uid_extra_homes_aggregates_owners(tmp_path, monkeypatch):
    homes = {}
    for name in ("root", "bot", "qrunner"):
        home = tmp_path / "homes" / name
        home.mkdir(parents=True)
        _write_home_session(home, f"{name}-job", name)
        homes[name] = home
    actl = tmp_path / "actl"
    run = actl / "sprints" / "s1" / "stage" / "runs-sessions" / "optc-1"
    run.mkdir(parents=True)
    (run / "optc-1.json").write_text(
        json.dumps({"id": "optc-1", "session": "optc-1", "label": "optc-1", "engine": "grok", "owner_user": "root"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ATOOLS_EXTRA_HOMES", os.pathsep.join(str(homes[n]) for n in ("root", "bot", "qrunner")))
    monkeypatch.setenv("ACTL_ROOT", str(actl))
    monkeypatch.delenv("ATOOLS_SESSION_DIR", raising=False)
    from sessions.multi_uid import discover_user_homes, load_json_records, session_meta_dirs
    discovered = {user for user, _home, _uid in discover_user_homes()}
    assert {"root", "bot", "qrunner"} <= discovered or all(
        any(str(h).endswith(n) for _u, h, _i in discover_user_homes()) for n in ("root", "bot", "qrunner")
    )
    labels = set()
    owners = set()
    for directory, owner in session_meta_dirs():
        for rec in load_json_records(directory, owner):
            labels.add(str(rec.get("label") or rec.get("session") or rec.get("id")))
            owners.add(str(rec.get("owner_user") or owner))
    assert "root-job" in labels
    assert "bot-job" in labels
    assert "qrunner-job" in labels
    assert "optc-1" in labels
    assert {"root", "bot", "qrunner"} <= owners
    from sessions.reader.meta import load_all_session_names
    names = load_all_session_names()
    tagged = {str(r.get("label") or r.get("session")): r.get("owner_user") for r in names}
    assert tagged.get("bot-job")
    from sessions.history import get_all_history_records
    records = get_all_history_records(strict=False)
    assert any(r.get("owner_user") for r in records)
