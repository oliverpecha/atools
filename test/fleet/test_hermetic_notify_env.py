"""Hermetic fleet notify env and parallel actl doctor probes."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from actl.layout import Layout
from fleet.transports.telegram import api

import actl.doctor as doctor

REPO = Path(__file__).resolve().parents[2]
_SEND_NODE = (
    "test/fleet/test_hermetic_notify_env.py::"
    "test_send_telegram_returns_message_id_when_notify_disable_exported"
)
_DISABLE_NODE = (
    "test/fleet/test_hermetic_notify_env.py::"
    "test_explicit_notify_disable_still_blocks_send"
)


def _send(post_fn):
    return api.send_telegram(
        "arouter-fleet",
        "-",
        "Sessions panel",
        extra={"mode": "system", "category": "session_panel"},
        cfg_loader=lambda: {"telegram": {"bot_token": "tok", "chat_id": "-1001"}},
        creds_fn=api.telegram_creds,
        transmit_allowed_fn=lambda s: True,
        get_or_create_topic_fn=lambda s, cfg=None: 10,
        notify_fail_fn=lambda m: None,
        strip_legacy_fn=lambda s: s,
        chunk_text_fn=lambda s, max_chars=3600: [s],
        build_keyboard_fn=lambda *a, **k: [],
        format_turn_fn=lambda c, f, header="": c,
        md_to_html_fn=lambda s: s,
        utf16_len_fn=len,
        post_fn=post_fn,
        message_id_fn=api.telegram_message_id,
        remember_topic_message_fn=lambda s, m, thread_id=None: None,
        acknowledge_fn=lambda *a, **k: None,
        schedule_delete_fn=lambda *a, **k: None,
    )


def test_send_telegram_returns_message_id_when_notify_disable_exported():
    assert os.environ.get("ATOOLS_NOTIFY_DISABLE") is None
    assert os.environ.get("ATOOLS_TG_BOT_TOKEN") is None
    assert os.environ.get("ATOOLS_TG_CHAT_ID") is None

    def fake_post(url, body, headers, timeout=8.0):
        return json.dumps({"ok": True, "result": {"message_id": 555}}).encode("utf-8")

    assert _send(fake_post) == 555


def test_explicit_notify_disable_still_blocks_send(monkeypatch):
    monkeypatch.setenv("ATOOLS_NOTIFY_DISABLE", "1")

    def fake_post(url, body, headers, timeout=8.0):
        raise AssertionError("post_fn must not run when ATOOLS_NOTIFY_DISABLE=1")

    assert _send(fake_post) is False


def test_subprocess_pytest_clears_inherited_notify_disable():
    env = os.environ.copy()
    env["ATOOLS_NOTIFY_DISABLE"] = "1"
    env["ATOOLS_TG_BOT_TOKEN"] = "leak-token"
    env["ATOOLS_TG_CHAT_ID"] = "leak-chat"
    env["ATOOLS_NO_LENGTH_AUDIT"] = "1"
    env.pop("PYTHONPATH", None)
    proc = subprocess.run(
        [
            "python3",
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-o",
            "addopts=",
            _SEND_NODE,
            _DISABLE_NODE,
        ],
        cwd=str(REPO),
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_run_doctor_uses_thread_pool_and_completes(monkeypatch, tmp_path):
    seen = {"submits": 0, "max_workers": None}

    class RecordingExecutor(ThreadPoolExecutor):
        def __init__(self, max_workers=None, **kwargs):
            seen["max_workers"] = max_workers
            super().__init__(max_workers=max_workers, **kwargs)

        def submit(self, fn, *args, **kwargs):
            seen["submits"] += 1
            return super().submit(fn, *args, **kwargs)

    monkeypatch.setattr(doctor, "ThreadPoolExecutor", RecordingExecutor)
    real_which = shutil.which

    def which(cmd, *args, **kwargs):
        # test/fleet blocks live `tmux` argv in Python subprocesses. The suite
        # scripts still reach tmux through bash; skip only the version probe.
        if cmd == "tmux":
            return None
        return real_which(cmd, *args, **kwargs)

    monkeypatch.setattr(doctor.shutil, "which", which)

    report = doctor.run_doctor(Layout(tmp_path / "actl-root"))
    assert seen["max_workers"] == 8
    assert seen["submits"] > 8
    assert set(report) >= {"suites", "audit", "ancestors", "tool_versions", "warnings"}
    assert list(report["suites"]) == ["engines", "session_persistence", "exit_code"]
    assert report["audit"]["present"] is True
    assert isinstance(report["warnings"], list)
