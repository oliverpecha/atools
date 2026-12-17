"""Daemon-safe notification silence, manual_attach zoom-in, and stigmergic batch lints."""

from __future__ import annotations

import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _isolate_notify_env(monkeypatch, tmp_path):
    """Guarantee zero live Telegram HTTP calls or production ledger writes (canonical mode)."""
    monkeypatch.delenv("ATOOLS_TELEGRAM_AUDIT_LOG", raising=False)
    monkeypatch.delenv("ATOOLS_NOTIFY_DISABLE", raising=False)
    monkeypatch.delenv("ATOOLS_NOTIFY_POLICY", raising=False)
    monkeypatch.delenv("ATOOLS_GROUP_ID", raising=False)
    monkeypatch.delenv("ATOOLS_ROLE", raising=False)
    monkeypatch.delenv("ATOOLS_SESSION_DIR", raising=False)
    monkeypatch.delenv("ATOOLS_CANONICAL_ID", raising=False)
    canon_dir = tmp_path / "sessions_canon"
    log_dir = tmp_path / "logs"
    canon_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ATOOLS_SESSIONS_ROOT", str(canon_dir))
    monkeypatch.setenv("ATOOLS_LOG_DIR", str(log_dir))


def test_save_session_metadata_persists_daemon_safe_notify_policy(monkeypatch):
    """CLI ATOOLS_NOTIFY_DISABLE=1 and ATOOLS_NOTIFY_POLICY=rollup must persist into meta.json for afleet daemon."""
    from router.process import load_session_metadata, save_session_metadata

    monkeypatch.setenv("ATOOLS_NOTIFY_DISABLE", "1")
    monkeypatch.setenv("ATOOLS_NOTIFY_POLICY", "rollup")
    monkeypatch.setenv("ATOOLS_GROUP_ID", "s3-20261215-w7")
    monkeypatch.setenv("ATOOLS_ROLE", "worker")

    save_session_metadata("s3-w7-item-forge-v1", "balanced", "grok-4.7", engine="grok", extra={"cwd": "/var/tmp/work"})

    # Simulate long-lived arouter-fleet.service daemon where CLI env vars are absent
    monkeypatch.delenv("ATOOLS_NOTIFY_DISABLE", raising=False)
    monkeypatch.delenv("ATOOLS_NOTIFY_POLICY", raising=False)

    meta = load_session_metadata("s3-w7-item-forge-v1")
    assert meta is not None
    assert meta.get("notify_disabled") is True
    assert meta.get("notify_policy") == "rollup"
    assert meta.get("group_id") == "s3-20261215-w7"
    assert meta.get("role") == "worker"
    # Engine-agnostic: NOT forced into Goose L2 pod execution_class
    assert meta.get("execution_class") == "L1"


def test_telegram_transmit_allowed_blocks_silent_and_rollup_until_manual_attach(monkeypatch):
    """Silent/rollup batch workers stay muted in daemon, yet unlock immediately on /sessions manual_attach."""
    import fleet.notify as fn
    from router.process import save_session_metadata

    # Verify non-silent baseline with clean cwd IS allowed first
    save_session_metadata("s3-normal-grok", "balanced", "grok-4.7", engine="grok", extra={"cwd": "/var/tmp/work"})
    assert fn.telegram_transmit_allowed("s3-normal-grok") is True

    monkeypatch.setenv("ATOOLS_NOTIFY_POLICY", "rollup")
    save_session_metadata("s3-worker-grok-v1", "balanced", "grok-4.7", engine="grok", extra={"cwd": "/var/tmp/work"})
    monkeypatch.delenv("ATOOLS_NOTIFY_POLICY", raising=False)

    assert fn.telegram_transmit_allowed("s3-worker-grok-v1") is False

    # Operator taps session in /sessions -> sets manual_attach=True
    fn.upsert_topic_record("s3-worker-grok-v1", thread_id=4242, state="working", manual_attach=True)
    assert fn.telegram_transmit_allowed("s3-worker-grok-v1") is True


def test_notify_session_finished_blocks_bark_and_push_for_silent_metadata(monkeypatch):
    """Daemon notify_session_finished must not leak Bark or Push alerts when meta.json has notify_disabled/rollup."""
    import fleet.notify as fn
    from router.process import save_session_metadata

    monkeypatch.setenv("ATOOLS_NOTIFY_DISABLE", "1")
    save_session_metadata(
        "s3-silent-anchor-v1", "balanced", "google:gemini-4-hydrogen", engine="goose", extra={"cwd": "/var/tmp/work"}
    )
    monkeypatch.delenv("ATOOLS_NOTIFY_DISABLE", raising=False)

    calls = {"tg": 0, "bark": 0, "push": 0}
    monkeypatch.setattr(
        fn,
        "_load_notify_cfg",
        lambda: {"telegram_bot_token": "x", "telegram_chat_id": "1", "url": "http://127.0.0.1:9"},
    )
    monkeypatch.setattr(fn, "_configured", lambda cfg: True)
    monkeypatch.setattr(fn, "send_telegram", lambda *a, **k: calls.__setitem__("tg", calls["tg"] + 1) or True)
    monkeypatch.setattr(fn, "send_bark", lambda *a, **k: calls.__setitem__("bark", calls["bark"] + 1) or True)
    monkeypatch.setattr(fn, "send_push", lambda *a, **k: calls.__setitem__("push", calls["push"] + 1) or True)

    ok = fn.notify_session_finished("s3-silent-anchor-v1", exit_code=0)
    assert ok is False
    assert calls == {"tg": 0, "bark": 0, "push": 0}


def test_watcher_skips_capture_pane_for_unattached_silent_workers(monkeypatch):
    """watch_turns_once must not waste capture_pane / telemetry cycles on unattached silent batch workers."""
    import fleet
    import fleet.core.watcher as fw
    import fleet.notify as fn
    from router.process import save_session_metadata

    monkeypatch.setenv("ATOOLS_NOTIFY_POLICY", "silent")
    save_session_metadata("s3-batch-forge-v1", "balanced", "grok-4.7", engine="grok", extra={"cwd": "/var/tmp/work"})
    monkeypatch.delenv("ATOOLS_NOTIFY_POLICY", raising=False)

    captured = []
    fake_running = lambda: [{"session": "s3-batch-forge-v1", "engine": "grok", "prompt": "work"}]
    fake_capture = lambda s: captured.append(s) or ""
    monkeypatch.setattr(fw, "get_running_sessions", fake_running)
    monkeypatch.setattr(fw, "capture_pane", fake_capture)
    if hasattr(fleet, "get_running_sessions"):
        monkeypatch.setattr(fleet, "get_running_sessions", fake_running)
    if hasattr(fleet, "capture_pane"):
        monkeypatch.setattr(fleet, "capture_pane", fake_capture)

    state = {}
    fw.watch_turns_once(now=1000.0, state=state, reconcile=False)
    assert captured == [], "Unattached silent worker should be skipped before capture_pane"

    # Once manually attached via /sessions, watcher immediately starts polling it
    fn.upsert_topic_record("s3-batch-forge-v1", thread_id=777, state="working", manual_attach=True)
    fw.watch_turns_once(now=1005.0, state=state, reconcile=False)
    assert captured == ["s3-batch-forge-v1"]


def test_stigmergy_repo_shell_detached_arouter_declares_notify_intent():
    """Stigmergic tripwire: any repo shell script spawning detached arouter sessions must declare notification intent."""
    scan_dirs = [ROOT / "proof", ROOT / "audit", ROOT / "engines", ROOT / "bin"]
    detach_re = re.compile(r"\barouter\b[^\n]*(?:--detach|\s-d\s)")
    intent_markers = (
        "ATOOLS_NOTIFY_DISABLE",
        "ATOOLS_NOTIFY_POLICY",
        "ATOOLS_EXECUTION_CLASS",
        "-L0",
        "-L1",
        "-L2",
        "notify-intent:",
    )
    offenders = []
    for d in scan_dirs:
        if not d.is_dir():
            continue
        pinned_stage1 = {"proof/stage1/P-S1-21.sh", "proof/stage1/P-S1-22.sh", "proof/stage1/P-S1-25.sh"}
        for sh in sorted(d.rglob("*.sh")):
            if str(sh.relative_to(ROOT)) in pinned_stage1:
                continue
            txt = sh.read_text(encoding="utf-8", errors="replace")
            active_lines = [
                ln for ln in txt.splitlines()
                if not ln.lstrip().startswith("#") and "--help" not in ln
            ]
            if detach_re.search("\n".join(active_lines)):
                if not any(m in txt for m in intent_markers):
                    offenders.append(str(sh.relative_to(ROOT)))
    assert not offenders, (
        "Detached arouter spawn(s) missing explicit notification policy! "
        f"Offending script(s): {offenders}. "
        "FIX: Export ATOOLS_NOTIFY_DISABLE=1 (or ATOOLS_NOTIFY_POLICY=silent|rollup|topic), "
        "or annotate '# notify-intent: interactive' if dedicated Telegram Forum Topics are intended."
    )


def test_wire_layer_blocks_non_loopback_bark_and_push_under_test_modes(monkeypatch):
    import urllib.error
    from fleet.notify import _post
    from fleet.transports.telegram import api as tg_api

    monkeypatch.delenv("ATOOLS_ALLOW_LIVE_TG_IN_PYTEST", raising=False)
    for url in (
        "https://api.telegram.org/botFAKE/sendMessage",
        "https://api.day.app/fake-device-key",
        "https://ntfy.sh/fake-topic",
    ):
        with pytest.raises(urllib.error.URLError, match="blocked under pytest"):
            _post(url, b"{}", {"Content-Type": "application/json"})

    assert tg_api.is_live_outbound_blocked("http://127.0.0.1:9/push") is False
    assert tg_api.is_live_outbound_blocked("http://localhost:9/push") is False
    assert tg_api.is_live_outbound_blocked("http://[::1]:9/push") is False
    assert tg_api.is_live_outbound_blocked("https://127.0.0.1.evil.test/push") is True


def test_standalone_subprocess_test_mode_blocks_abench_and_telegram_endpoints(tmp_path):
    import os
    import pathlib
    import subprocess
    import sys

    cfg = tmp_path / "router-config.json"
    cfg.write_text(
        '{"notify":{"bark":"https://api.day.app/fake","url":"https://ntfy.sh/fake","telegram":{"bot_token":"123:FAKE","chat_id":"-1001"}}}',
        encoding="utf-8",
    )
    code = (
        "import sys, urllib.error\n"
        "assert 'pytest' not in sys.modules\n"
        "from bench.notify import notify_telegram_best_effort\n"
        "from fleet.notify import send_bark, send_push\n"
        "from fleet.transports import telegram as tg\n"
        "from fleet.transports.telegram import attachments\n"
        "assert notify_telegram_best_effort('HARD STOP test', 's1') is False\n"
        "assert send_bark('T', 'M') is False\n"
        "assert send_push('T', 'M') is False\n"
        "tg._answer_callback_query('cb1')\n"
        "assert tg.poll_telegram_once(0, timeout=0) == 0\n"
        "try:\n"
        "    attachments.get_bytes('https://api.telegram.org/file/bot123:FAKE/doc.txt')\n"
        "    raise AssertionError('get_bytes did not block')\n"
        "except urllib.error.URLError as exc:\n"
        "    assert 'blocked under pytest' in str(exc)\n"
        "print('SUBPROCESS_GUARD_OK')\n"
    )
    for flag in ("ATOOLS_TEST_MODE", "ATOOLS_RUST_TEST"):
        env = {k: v for k, v in os.environ.items() if k not in ("PYTEST_CURRENT_TEST", "ATOOLS_NOTIFY_DISABLE", "ATOOLS_ALLOW_LIVE_TG_IN_PYTEST")}
        env["PYTHONPATH"] = str(pathlib.Path(__file__).resolve().parents[2] / "src")
        env["ATOOLS_ROUTER_CONFIG"] = str(cfg)
        env["ATOOLS_CONFIG"] = str(cfg)
        env[flag] = "1"
        res = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=15)
        assert res.returncode == 0, f"{flag} failed: rc={res.returncode} stderr={res.stderr}"
        assert "SUBPROCESS_GUARD_OK" in res.stdout
