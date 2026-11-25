import io
import json
import sys
from pathlib import Path
from unittest import mock

import pytest

from fleet.transports.telegram import api as tg_api

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rehearsals"))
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
