"""Mode 2 foreground logs, attach fallback, and role persistence via CLI."""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"
AROUTER = REPO / "bin" / "arouter"


def _fake_engine(tmp_path: Path, text: str = "FG_LOG_OK", code: int = 0, sleep_s: float = 0.0) -> Path:
    path = tmp_path / "engine"
    path.write_text(
        "#!/usr/bin/env bash\n"
        f"sleep {sleep_s}\n"
        f"echo {text}\n"
        f"exit {code}\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def _fg_env(tmp_path: Path, fake: Path, sess: Path) -> dict:
    env = dict(os.environ)
    env.update({
        "ATOOLS_SESSION_DIR": str(sess),
        "ATOOLS_LOG_DIR": str(sess),
        "ATOOLS_TRACK_FOREGROUND": "1",
        "ATOOLS_NOTIFY_DISABLE": "1",
        "ATOOLS_GROK_BIN": str(fake),
        "ATOOLS_SKIP_GROK_AUTH_PREFLIGHT": "1",
        "XAI_API_KEY": "dummy",
        "PYTHONPATH": str(SRC),
        "HOME": str(tmp_path / "home"),
        "ATOOLS_TEST_MODE": "0",
    })
    env.pop("ATOOLS_USE_PY", None)
    for leaked in (
        "ATOOLS_SINGLE_SHOT",
        "INSTRUCTIONS_FILE",
        "ATOOLS_INSTRUCTIONS_FILE",
        "ATOOLS_SESSION_LABEL",
        "ATOOLS_SESSION_NAME",
        "ATOOLS_WORKTREE_MODE",
    ):
        env.pop(leaked, None)
    (tmp_path / "home").mkdir(exist_ok=True)
    return env


def test_foreground_mode2_writes_log_query_exit_and_attach(tmp_path):
    fake = _fake_engine(tmp_path, sleep_s=1.4)
    sess = tmp_path / "sess"
    sess.mkdir()
    env = _fg_env(tmp_path, fake, sess)
    proc = subprocess.Popen(
        ["bash", str(AROUTER), "--engine", "grok", "--tier", "cheap", "--label", "fg-livewin", "--timeout", "off", "summarize live window"],
        cwd=str(REPO),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    meta_path = sess / "fg-livewin.json"
    log_path = sess / "fg-livewin.log"
    deadline = time.time() + 8
    meta = {}
    while time.time() < deadline:
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                meta = {}
            if meta.get("mode") == "foreground" and meta.get("log_file"):
                break
        time.sleep(0.05)
    assert meta.get("mode") == "foreground"
    assert meta.get("query")
    assert "summarize live window" in str(meta.get("query"))
    assert str(meta.get("log_file") or "").endswith("fg-livewin.log")
    assert not (sess / "fg-livewin.exit").exists()

    attach = subprocess.run(
        ["bash", str(AROUTER), "attach", "fg-livewin", "--stream"],
        cwd=str(REPO),
        env=env,
        capture_output=True,
        text=True,
        timeout=8,
    )
    combined = (attach.stdout or "") + (attach.stderr or "")
    assert "No active tmux session found" not in combined
    assert "Live Log Stream" in combined or log_path.is_file()
    stdout, stderr = proc.communicate(timeout=15)
    assert proc.returncode == 0, stderr + stdout
    assert (sess / "fg-livewin.exit").read_text(encoding="utf-8").strip() == "0"
    assert log_path.is_file()
    assert "FG_LOG_OK" in log_path.read_text(encoding="utf-8")

    logs = subprocess.run(
        ["bash", str(AROUTER), "logs", "fg-livewin"],
        cwd=str(REPO),
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert logs.returncode == 0, logs.stderr + logs.stdout
    assert "FG_LOG_OK" in (logs.stdout + logs.stderr)


def test_foreground_nonzero_exit_is_preserved(tmp_path):
    fake = _fake_engine(tmp_path, text="FG_FAIL", code=7)
    sess = tmp_path / "sess"
    sess.mkdir()
    env = _fg_env(tmp_path, fake, sess)
    proc = subprocess.run(
        ["bash", str(AROUTER), "--engine", "grok", "--tier", "cheap", "--label", "fg-exit7", "--timeout", "off", "fail please"],
        cwd=str(REPO),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 7, proc.stderr + proc.stdout
    assert (sess / "fg-exit7.exit").read_text(encoding="utf-8").strip() == "7"


def test_role_flag_and_lowercase_l2_not_hijacked_and_8char_dedup(tmp_path):
    """--role persists into foreground metadata, lowercase w5a-s5-l2 stays L1 main, and w5a-s5-l1/w5a-s5-l2 do not collide on 8-char prefix."""
    from core.labels import label_depth_level

    assert label_depth_level("w5a-s5-l1") is None
    assert label_depth_level("w5a-s5-l2") is None
    assert label_depth_level("pod-L2") == 2

    fake = _fake_engine(tmp_path, text="SIBLING_OK", sleep_s=1.5)
    sess = tmp_path / "sess_dedup"
    sess.mkdir()
    env = _fg_env(tmp_path, fake, sess)

    p1 = subprocess.Popen(
        ["bash", str(AROUTER), "--engine", "grok", "--tier", "cheap", "--role", "implementer", "--label", "w5a-s5-l1", "--timeout", "off", "leaf one"],
        cwd=str(REPO),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    p2 = subprocess.Popen(
        ["bash", str(AROUTER), "--engine", "grok", "--tier", "cheap", "--role", "curator", "--label", "w5a-s5-l2", "--timeout", "off", "leaf two"],
        cwd=str(REPO),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.time() + 8
        while time.time() < deadline:
            if (sess / "w5a-s5-l1.json").is_file() and (sess / "w5a-s5-l2.json").is_file():
                break
            time.sleep(0.05)
        m1 = json.loads((sess / "w5a-s5-l1.json").read_text(encoding="utf-8"))
        m2 = json.loads((sess / "w5a-s5-l2.json").read_text(encoding="utf-8"))
        assert m1.get("role") == "implementer"
        assert m2.get("role") == "curator"
        assert m2.get("execution_class") == "L1", m2

        assert (sess / "w5a-s5-l1.json").is_file()
        assert (sess / "w5a-s5-l2.json").is_file()
        assert m1.get("session") == "w5a-s5-l1"
        assert m2.get("session") == "w5a-s5-l2"
    finally:
        p1.communicate(timeout=15)
        p2.communicate(timeout=15)
    assert p1.returncode == 0 and p2.returncode == 0


def test_goose_mode2_foreground_worktree_writes_log_query_and_exit(tmp_path):
    """Mode 2 Goose (--engine goose --worktree-mode foreground) writes <session>.json, tees live log, and writes .exit without hanging."""
    fake_goose = tmp_path / "fake_goose"
    fake_goose.write_text(
        "\n".join(["#!/usr/bin/env bash", "echo GOOSE_MODE2_ARGS:$*", "exit 0", ""]),
        encoding="utf-8",
    )
    fake_goose.chmod(0o755)
    sess = tmp_path / "goose_sess"
    sess.mkdir()
    home = tmp_path / "goose_home"
    home.mkdir()
    env = dict(os.environ)
    env.update({
        "ATOOLS_SESSION_DIR": str(sess),
        "ATOOLS_LOG_DIR": str(sess),
        "ATOOLS_SESSIONS_ROOT": str(tmp_path / "canonical"),
        "ATOOLS_TRACK_FOREGROUND": "1",
        "ATOOLS_NOTIFY_DISABLE": "1",
        "ATOOLS_TEST_MODE": "1",
        "ATOOLS_TEST_GOOSE_BIN": str(fake_goose),
        "ATOOLS_IN_SANDBOX_UNIT": "1",
        "ATOOLS_WORKTREE_NO_SYSTEMD": "1",
        "PYTHONPATH": str(SRC),
        "HOME": str(home),
    })
    env.pop("ATOOLS_USE_PY", None)
    proc = subprocess.run(
        ["bash", str(AROUTER), "--engine", "goose", "--tier", "cheap", "--role", "implementer", "--label", "goose-s5-l2", "--worktree-mode", "--timeout", "15s", "implement stage 5"],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "GOOSE_MODE2_ARGS:run" in proc.stdout
    assert (sess / "goose-s5-l2.exit").read_text(encoding="utf-8").strip() == "0"
    meta = json.loads((sess / "goose-s5-l2.json").read_text(encoding="utf-8"))
    assert meta.get("resolved_engine") == "goose"
    assert meta.get("execution_class") == "L1"
    assert meta.get("role") == "implementer"
