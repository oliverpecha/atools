import io
import json
import sys
from pathlib import Path
from unittest import mock

import pytest

from fleet.transports.telegram import api as tg_api

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "uat_attestations"))
import reconcile_rehearsal as rr


class _FakeResp:
    def __init__(self, body: bytes, status: int = 200):
        self._body = body
        self.status = status

    def read(self) -> bytes:
        return self._body

    def getcode(self) -> int:
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_telegram_wiretap_logs_and_redacts_token(tmp_path, monkeypatch):
    audit = tmp_path / "tg_wire.jsonl"
    monkeypatch.setenv("ATOOLS_TELEGRAM_AUDIT_LOG", str(audit))
    monkeypatch.setenv("ATOOLS_ALLOW_LIVE_TG_IN_PYTEST", "1")

    fake_resp = _FakeResp(json.dumps({"ok": True, "result": {"message_id": 42}}).encode())
    with mock.patch("urllib.request.urlopen", return_value=fake_resp):
        tg_api.post(
            "https://api.telegram.org/bot123456:SECRET_TOKEN/sendMessage",
            json.dumps({"chat_id": "-1001", "message_thread_id": 7, "text": "hello"}).encode(),
            {"Content-Type": "application/json; charset=utf-8"},
            is_pytest_fn=lambda: False,
        )

    lines = audit.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert rec["method"] == "sendMessage"
    assert "SECRET_TOKEN" not in rec["url"]
    assert "/bot<REDACTED>/sendMessage" in rec["url"]
    assert rec["status"] == 200
    assert rec["response"]["result"]["message_id"] == 42


def test_reconciler_passes_valid_4_stream_bundle(tmp_path, monkeypatch):
    monkeypatch.setattr(rr, '_render_topics_status_md', lambda: '')

    (tmp_path / "sessions_meta.json").write_text(
        json.dumps([
            {"canonical_id": "l0", "role": "L0", "parent_id": ""},
            {"canonical_id": "l1", "role": "L1", "parent_id": "l0"},
            {"canonical_id": "l2", "role": "L2", "parent_id": "l1"},
        ]),
        encoding="utf-8",
    )
    (tmp_path / "router_events.jsonl").write_text(
        json.dumps({"event": "session_started", "session": "s1"}) + "\n",
        encoding="utf-8",
    )
    (tmp_path / "tg_wire.jsonl").write_text(
        json.dumps({
            "ts": 1.0,
            "method": "sendMessage",
            "status": 200,
            "request": {"chat_id": "-1", "message_thread_id": 99, "text": "hi"},
            "response": {"ok": True, "result": {"message_id": 101, "message_thread_id": 99}},
        }) + "\n",
        encoding="utf-8",
    )
    (tmp_path / "topics.json").write_text(
        json.dumps({"topics": {"s1": {"thread_id": 99}}}),
        encoding="utf-8",
    )
    (tmp_path / "tg_msgs.json").write_text(json.dumps({"s1": [101]}), encoding="utf-8")

    rep = rr.reconcile(tmp_path, canaries=["CANARY_SECRET_XYZ"])
    assert rep["pass"] is True
    assert (tmp_path / "telegram_transcript.md").is_file()
    assert (tmp_path / "SHA256SUMS.txt").is_file()
    assert "s1 (thread 99)" in (tmp_path / "telegram_transcript.md").read_text(encoding="utf-8")


def test_reconciler_catches_canary_leak_and_unconfirmed_delete_drop(tmp_path, monkeypatch):
    monkeypatch.setattr(rr, '_render_topics_status_md', lambda: '')

    (tmp_path / "tg_wire.jsonl").write_text(
        json.dumps({
            "ts": 1.0,
            "method": "deleteMessage",
            "status": 400,
            "request": {"chat_id": "-1", "message_id": 55},
            "response": {"ok": False, "description": "bad request"},
        }) + "\n",
        encoding="utf-8",
    )
    (tmp_path / "tg_msgs.json").write_text(json.dumps({"s1": []}), encoding="utf-8")
    (tmp_path / "arouter-fleet.log").write_text("oops CANARY_SECRET_XYZ leaked\n", encoding="utf-8")

    rep = rr.reconcile(tmp_path, canaries=["CANARY_SECRET_XYZ"])
    assert rep["pass"] is False
    assert rep["invariants"]["topic_and_message_parity"]["pass"] is False
    assert rep["invariants"]["zero_secret_leakage"]["pass"] is False


def test_send_telegram_429_respects_retry_after_and_keeps_markup(monkeypatch):
    import io
    import urllib.error

    sleeps = []
    calls = []
    monkeypatch.setattr(tg_api.time, "sleep", lambda s: sleeps.append(s))

    def fake_post(url, body, headers, timeout=8.0):
        payload = json.loads(body.decode("utf-8"))
        calls.append(payload)
        if len(calls) == 1:
            err_body = json.dumps({"ok": False, "parameters": {"retry_after": 2}}).encode("utf-8")
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, io.BytesIO(err_body))
        return json.dumps({"ok": True, "result": {"message_id": 88}}).encode("utf-8")

    res = tg_api.send_telegram(
        "s1",
        "abcd1234",
        "hello",
        extra={"mode": "turn", "message_thread_id": 12},
        cfg_loader=lambda: {"telegram": {"bot_token": "tok", "chat_id": "-1001"}},
        creds_fn=tg_api.telegram_creds,
        transmit_allowed_fn=lambda s: True,
        get_or_create_topic_fn=lambda s, cfg=None: 12,
        notify_fail_fn=lambda m: None,
        strip_legacy_fn=lambda t: t,
        chunk_text_fn=lambda t, max_chars=3600: [t],
        build_keyboard_fn=lambda s, sha, mode="turn", telemetry=None: [[{"text": "options", "callback_data": "opts:s1:abcd1234"}]],
        format_turn_fn=lambda c, f, header="": c,
        md_to_html_fn=lambda t: t,
        utf16_len_fn=len,
        post_fn=fake_post,
        message_id_fn=tg_api.telegram_message_id,
        remember_topic_message_fn=lambda s, mid, thread_id=None: None,
        acknowledge_fn=lambda mid, emoji="⚡", cfg=None: None,
    )
    assert res == 88
    assert sleeps == [2.0]
    assert len(calls) == 2
    assert calls[1].get("reply_markup") == calls[0].get("reply_markup")
    assert calls[1].get("parse_mode") == "HTML"


def test_finalize_ephemeral_drops_stale_reacts_and_caps_retries(tmp_path):
    from fleet.transports.telegram import ephemeral

    ephemeral.save_ephemeral_messages(
        [
            {"id": 10, "delete_at": 100.0, "kind": "react", "emoji": "⚡"},
            {"id": 20, "delete_at": 995.0, "kind": "panel"},
        ],
        meta_dir_fn=lambda: tmp_path,
    )
    calls = []
    # Stale react (900s past due) should be dropped without even calling react_fn
    # Failing panel should retry up to 3 attempts then be dropped
    for t in (1000.0, 1002.0, 1004.0):
        ephemeral.finalize_ephemeral_messages(
            now=t,
            meta_dir_fn=lambda: tmp_path,
            react_fn=lambda mid, emoji="⚡": calls.append(("react", mid)) or False,
            delete_fn=lambda mid: calls.append(("del", mid)) or False,
        )
    assert ("react", 10) not in calls
    assert calls.count(("del", 20)) == 3
    assert ephemeral.load_ephemeral_messages(meta_dir_fn=lambda: tmp_path) == []


def test_topic_owned_excludes_general_thread_zero(tmp_path):
    from fleet.transports.telegram import topic_store

    topic_store.remember_topic_message("sess-a", 501, thread_id=700, meta_dir_fn=lambda: tmp_path)
    topic_store.remember_topic_message("sess-a", 502, thread_id=0, meta_dir_fn=lambda: tmp_path)
    owned = topic_store.topic_owned_message_ids(
        meta_dir_fn=lambda: tmp_path,
        dedicated_topic_id_fn=lambda s: 700 if s == "sess-a" else None,
    )
    assert 501 in owned
    assert 502 not in owned


def test_wiretap_rotation_keeps_single_backup(tmp_path, monkeypatch):
    from fleet.transports.telegram import wiretap

    audit = tmp_path / "wiretap.jsonl"
    backup = tmp_path / "wiretap.jsonl.1"
    audit.write_text("x" * 2048, encoding="utf-8")
    backup.write_text("old-backup", encoding="utf-8")

    monkeypatch.setenv("ATOOLS_TELEGRAM_AUDIT_LOG", str(audit))
    monkeypatch.setenv("ATOOLS_ALLOW_LIVE_TG_IN_PYTEST", "1")
    monkeypatch.setattr(wiretap, "MAX_WIRETAP_BYTES", 1024)

    fake_resp = _FakeResp(json.dumps({"ok": True, "result": {"message_id": 7}}).encode())
    with mock.patch("urllib.request.urlopen", return_value=fake_resp):
        tg_api.post(
            "https://api.telegram.org/bot999:TOK/sendMessage",
            json.dumps({"chat_id": "-1001", "message_thread_id": 5, "text": "rotated"}).encode(),
            {"Content-Type": "application/json"},
            is_pytest_fn=lambda: False,
        )

    assert backup.exists()
    assert backup.read_text(encoding="utf-8") == "x" * 2048
    lines = audit.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["request"]["text"] == "rotated"


def test_fleet_wiretap_cli_filtering_raw_and_missing(tmp_path, monkeypatch, capsys):
    from router.cli import _cmd_fleet_wiretap

    # Missing wiretap file exits 0 cleanly
    missing_log = tmp_path / "missing_wiretap.jsonl"
    monkeypatch.setenv("ATOOLS_TELEGRAM_AUDIT_LOG", str(missing_log))
    rc_missing = _cmd_fleet_wiretap(["sess-alpha"])
    assert rc_missing == 0
    assert "No wiretap log found" in capsys.readouterr().out

    # Create metadata, topics registry, and .tg_msgs
    meta_dir = tmp_path / "sessions"
    sess_dir = meta_dir / "sess-alpha"
    sess_dir.mkdir(parents=True)
    (sess_dir / "meta.json").write_text(
        json.dumps({"canonical_id": "abcdef1234567890", "label": "sess-alpha"}),
        encoding="utf-8",
    )
    (meta_dir / "arouter-fleet.topics.json").write_text(
        json.dumps({"topics": {"sess-alpha": {"thread_id": 77}}}),
        encoding="utf-8",
    )
    (meta_dir / "sess-alpha.tg_msgs").write_text(
        json.dumps({"messages": [{"id": 10, "thread": 77}]}),
        encoding="utf-8",
    )

    monkeypatch.setattr("fleet.notify._session_meta_dir", lambda: meta_dir)
    monkeypatch.setattr("sessions.storage.list_canonical_sessions", lambda: [])

    wiretap_file = tmp_path / "wiretap.jsonl"
    records = [
        {"ts": 1700000000.0, "method": "createForumTopic", "status": 200, "request": {"chat_id": "-1001", "name": "sess-alpha (abcdef12)"}},
        {"ts": 1700000005.0, "method": "sendMessage", "status": 200, "request": {"chat_id": "-1001", "message_thread_id": 77, "text": "hello topic"}},
        {"ts": 1700000010.0, "method": "sendMessage", "status": 200, "request": {"chat_id": "-1001", "message_thread_id": 999, "text": "other session"}},
    ]
    wiretap_file.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    monkeypatch.setenv("ATOOLS_TELEGRAM_AUDIT_LOG", str(wiretap_file))

    rc_by_label = _cmd_fleet_wiretap(["sess-alpha"])
    assert rc_by_label == 0
    out_label = capsys.readouterr().out
    assert "createForumTopic 200 | sess-alpha (abcdef12)" in out_label
    assert "sendMessage 200 | hello topic" in out_label
    assert "other session" not in out_label

    rc_by_prefix = _cmd_fleet_wiretap(["abcdef12", "--raw", "--limit", "1"])
    assert rc_by_prefix == 0
    out_raw = capsys.readouterr().out.strip()
    parsed = json.loads(out_raw)
    assert parsed["method"] == "sendMessage"
    assert parsed["request"]["message_thread_id"] == 77

    rc_zero = _cmd_fleet_wiretap(["nonexistent-session"])
    assert rc_zero == 0
    assert "No wiretap entries found" in capsys.readouterr().out

    # Verify `arouter logs <session> --wiretap` CLI routing without repeating session ref
    import router.cli as rcli
    monkeypatch.setattr(sys, "argv", ["arouter", "logs", "sess-alpha", "--wiretap", "--limit", "1"])
    with pytest.raises(SystemExit) as exc_info:
        rcli.main()
    assert exc_info.value.code == 0
    out_logs_wt = capsys.readouterr().out
    assert "sendMessage 200 | hello topic" in out_logs_wt


def test_canonical_per_session_tg_wire_and_markdown_dump(tmp_path, monkeypatch, capsys):
    from router.cli import _cmd_fleet_wiretap

    sessions_root = tmp_path / "sessions"
    cid = "1122334455667788"
    sess_dir = sessions_root / cid
    sess_dir.mkdir(parents=True)
    (sess_dir / "meta.json").write_text(
        json.dumps({"canonical_id": cid, "label": "canon-demo"}),
        encoding="utf-8",
    )
    (sessions_root / "arouter-fleet.topics.json").write_text(
        json.dumps({"topics": {"canon-demo": {"thread_id": 4242, "canonical_id": cid}}}),
        encoding="utf-8",
    )

    global_log = tmp_path / "global_wiretap.jsonl"
    monkeypatch.setenv("ATOOLS_SESSIONS_ROOT", str(sessions_root))
    monkeypatch.setenv("ATOOLS_TELEGRAM_AUDIT_LOG", str(global_log))
    monkeypatch.setenv("ATOOLS_ALLOW_LIVE_TG_IN_PYTEST", "1")
    monkeypatch.setattr("fleet.notify._session_meta_dir", lambda: sessions_root)
    monkeypatch.setattr("sessions.storage.list_canonical_sessions", lambda: [])

    fake_resp = _FakeResp(json.dumps({"ok": True, "result": {"message_id": 301}}).encode())
    with mock.patch("urllib.request.urlopen", return_value=fake_resp):
        tg_api.post(
            "https://api.telegram.org/bot999:TOK/sendMessage",
            json.dumps({
                "chat_id": "-1001",
                "message_thread_id": 4242,
                "text": "Canonical wiretap check",
                "reply_markup": {"inline_keyboard": [[{"text": "live", "callback_data": "screen:canon-demo:11223344"}]]},
            }).encode(),
            {"Content-Type": "application/json"},
            is_pytest_fn=lambda: False,
        )

    canonical_wire = sess_dir / "tg_wire.jsonl"
    assert canonical_wire.is_file()
    assert global_log.is_file()
    rec = json.loads(canonical_wire.read_text(encoding="utf-8").splitlines()[0])
    assert rec["request"]["text"] == "Canonical wiretap check"

    # Remove global log to prove `arouter logs <session> --wiretap` reads canonical <id>/tg_wire.jsonl directly
    global_log.unlink()
    rc_md = _cmd_fleet_wiretap(["11223344", "--md"])
    assert rc_md == 0
    md_out = capsys.readouterr().out
    assert "# Telegram Wiretap — canon-demo (`1122334455667788`)" in md_out
    assert "Canonical wiretap check" in md_out
    assert "[live -> screen:canon-demo:11223344]" in md_out
