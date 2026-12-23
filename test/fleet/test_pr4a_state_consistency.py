"""Regression tests for GPT audit Blockers 3, 4, 5 and global registry locking."""

from __future__ import annotations

from fleet.transports.telegram import ephemeral, topic_store, topics


def test_clear_general_topic_preserves_records_on_partial_delete(tmp_path):
    meta_fn = lambda: tmp_path
    topic_store.save_topic_message_records(
        "arouter-fleet",
        [{"id": 10, "thread": 0}, {"id": 11, "thread": 0}],
        meta_dir_fn=meta_fn,
    )
    eph_rows = [{"id": 10, "delete_at": 1.0}]

    def fake_delete(ids, cfg=None):
        return 1  # partial failure: only 1 of 2 deleted

    deleted = topic_store.clear_forum_topic_messages(
        "arouter-fleet",
        cfg={},
        meta_dir_fn=meta_fn,
        cfg_loader=lambda: {},
        dedicated_topic_id_fn=lambda _s: None,
        delete_messages_fn=fake_delete,
        load_ephemeral_fn=lambda: list(eph_rows),
        save_ephemeral_fn=lambda rows: eph_rows.__setitem__(slice(None), rows),
    )
    assert deleted == 1
    rem = topic_store.load_topic_message_records("arouter-fleet", meta_dir_fn=meta_fn)
    assert [r["id"] for r in rem] == [10, 11]
    assert [r["id"] for r in eph_rows] == [10]


def test_finalize_ephemeral_keeps_failed_and_exception_entries(tmp_path):
    meta_fn = lambda: tmp_path
    ephemeral.save_ephemeral_messages(
        [
            {"id": 101, "delete_at": 10.0, "kind": "panel"},
            {"id": 102, "delete_at": 10.0, "kind": "panel"},
            {"id": 103, "delete_at": 10.0, "kind": "react", "emoji": "⚡"},
        ],
        meta_dir_fn=meta_fn,
    )

    def fake_delete(mid):
        if mid == 101:
            return False
        return True

    def fake_react(mid, emoji="⚡"):
        raise RuntimeError("transient telegram error")

    gone = ephemeral.finalize_ephemeral_messages(
        now=20.0,
        meta_dir_fn=meta_fn,
        react_fn=fake_react,
        delete_fn=fake_delete,
    )
    assert gone == [102]
    remaining = ephemeral.load_ephemeral_messages(meta_dir_fn=meta_fn)
    assert [r["id"] for r in remaining] == [101, 103]


def test_delete_forum_topic_preserves_state_on_transient_error(tmp_path):
    tpath = tmp_path / "demo.tg_topic"
    tpath.write_text("555\n", encoding="utf-8")
    upserts = []

    def failing_post(*_a, **_kw):
        raise RuntimeError("502 Bad Gateway")

    ok = topics.delete_forum_topic(
        "demo",
        cfg={"telegram": {"bot_token": "T", "chat_id": "-1001"}},
        dedicated_topic_id_fn=lambda _s: 555,
        get_record_fn=lambda _s: {"thread_id": 555, "state": "working"},
        load_unclosed_fn=lambda **_kw: {},
        cfg_loader=lambda: {},
        creds_fn=lambda _c: ("T", "-1001"),
        post_fn=failing_post,
        append_ledger_fn=lambda *_a, **_kw: None,
        aliases_for_thread_fn=lambda _tid: ["demo"],
        topic_path_fn=lambda _s: tpath,
        upsert_record_fn=lambda *a, **kw: upserts.append((a, kw)) or {},
    )
    assert ok is False
    assert tpath.is_file()
    assert upserts == []


def test_bulk_purge_preserves_state_on_transient_error(tmp_path):
    from fleet.transports.telegram import topic_ledger

    tpath = tmp_path / "sess-z.tg_topic"
    tpath.write_text("777\n", encoding="utf-8")
    upserts = []

    def failing_post(*_a, **_kw):
        raise RuntimeError("503 Service Unavailable")

    deleted = topic_ledger.delete_all_forum_topics(
        pace_seconds=0.0,
        cfg={"telegram": {"bot_token": "T", "chat_id": "-1001"}},
        cfg_loader=lambda: {},
        creds_fn=lambda _c: ("T", "-1001"),
        load_registry_fn=lambda: {"topics": {"sess-z": {"thread_id": 777, "state": "working"}}},
        meta_dir_fn=lambda: tmp_path,
        load_unclosed_fn=lambda **_kw: {},
        post_fn=failing_post,
        append_ledger_fn=lambda *_a, **_kw: None,
        aliases_for_thread_fn=lambda _tid: ["sess-z"],
        topic_path_fn=lambda _s: tpath,
        upsert_record_fn=lambda *a, **kw: upserts.append((a, kw)) or {},
        sleep_fn=lambda _s: None,
    )
    assert deleted == []
    assert tpath.is_file()
    assert upserts == []


def test_delete_all_forum_topics_skips_purged_entries(tmp_path: Path) -> None:
    """Already-purged topics in topics.json must not trigger redundant deleteForumTopic calls."""
    from fleet.transports.telegram import topic_ledger

    posted_tids = []

    def fake_post(url, payload, headers, timeout=8.0):
        import json as _json
        posted_tids.append(_json.loads(payload.decode("utf-8"))["message_thread_id"])
        return b'{"ok": true, "result": true}'

    reg = {
        "topics": {
            "old-purged": {"session": "old-purged", "thread_id": 111, "state": "purged"},
            "live-finished": {"session": "live-finished", "thread_id": 222, "state": "finished"},
        }
    }
    deleted = topic_ledger.delete_all_forum_topics(
        include_kept=True,
        pace_seconds=0.0,
        cfg={},
        cfg_loader=lambda: {},
        creds_fn=lambda _c: ("tok", "-1001"),
        load_registry_fn=lambda: reg,
        meta_dir_fn=lambda: tmp_path,
        load_unclosed_fn=lambda chat_id=None: {111: {"session": "old-purged"}},
        post_fn=fake_post,
        append_ledger_fn=lambda *a, **k: None,
        aliases_for_thread_fn=lambda _tid: [],
        topic_path_fn=lambda name: tmp_path / f"{name}.tg_topic",
        upsert_record_fn=lambda *a, **k: {},
        sleep_fn=lambda _s: None,
    )
    assert deleted == [222]
    assert posted_tids == [222]


def test_post_rewinds_http_error_body_for_callers(monkeypatch) -> None:
    """api.post() must rewind HTTPError.fp after wiretapping so callers still read TOPIC_ID_INVALID."""
    import io
    import urllib.error
    import urllib.request
    from fleet.transports.telegram import api

    body = b'{"ok": false, "error_code": 400, "description": "Bad Request: TOPIC_ID_INVALID"}'

    def fake_urlopen(req, timeout=8.0):
        raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(body))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(api, "_audit_telegram_wire", lambda *a, **k: None)

    try:
        api.post("https://example.invalid/deleteForumTopic", b"{}", {}, is_pytest_fn=lambda: False)
        assert False, "expected HTTPError"
    except urllib.error.HTTPError as exc:
        assert b"TOPIC_ID_INVALID" in exc.read()


def test_edit_telegram_message_no_plain_fallback_when_message_gone() -> None:
    """edit_telegram_message must not fire a second plain-text request on 'message to edit not found'."""
    import io
    import urllib.error
    from fleet.transports.telegram import api

    calls = []

    def fake_post(url, payload, headers, timeout=5.0):
        calls.append(payload)
        raise urllib.error.HTTPError(
            url, 400, "Bad Request", {},
            io.BytesIO(b'{"ok": false, "description": "Bad Request: message to edit not found"}'),
        )

    ok = api.edit_telegram_message(
        10298,
        "**Options**",
        cfg={},
        cfg_loader=lambda: {},
        creds_fn=lambda _c: ("tok", "-1001"),
        md_to_html_fn=lambda s: "<b>Options</b>",
        post_fn=fake_post,
    )
    assert ok is False
    assert len(calls) == 1


def test_delete_telegram_message_unregisters_ephemeral_bar(tmp_path: Path, monkeypatch) -> None:
    """Deleting an ephemeral countdown card must unregister it so it stops ticking."""
    from fleet import notify

    monkeypatch.setattr(notify, "_session_meta_dir", lambda: tmp_path)
    monkeypatch.setattr(notify, "_load_notify_cfg", lambda: {"telegram": {"bot_token": "tok", "chat_id": "-1001"}})
    monkeypatch.setattr(notify, "_post", lambda *a, **k: b'{"ok": true, "result": true}')

    notify.register_ephemeral_bar(10298, base_text="Options", total_s=30.0, kind="countdown")
    assert any(r["id"] == 10298 for r in notify._load_ephemeral_messages())

    assert notify.delete_telegram_message(10298) is True
    assert not any(r["id"] == 10298 for r in notify._load_ephemeral_messages())


def test_delete_forum_topic_does_not_mark_purged_on_generic_400(tmp_path: Path) -> None:
    """A generic HTTP 400 (not TOPIC_ID_INVALID/TOPIC_DELETED) must NOT falsely mark an open topic purged."""
    import io
    import urllib.error
    from fleet.transports.telegram import topics

    upserts = []

    def fake_post(url, body, headers, timeout=8.0):
        raise urllib.error.HTTPError(
            url, 400, "Bad Request", {},
            io.BytesIO(b'{"ok": false, "error_code": 400, "description": "Bad Request: CHAT_ADMIN_REQUIRED"}'),
        )

    gone = topics.delete_forum_topic(
        "open-sess",
        cfg={},
        dedicated_topic_id_fn=lambda _s, cfg=None: 555,
        cfg_loader=lambda: {},
        creds_fn=lambda _c: ("tok", "-1001"),
        topic_path_fn=lambda s: tmp_path / f"{s}.tg_topic",
        get_record_fn=lambda _s: {"thread_id": 555, "state": "closed"},
        load_unclosed_fn=lambda: {},
        post_fn=fake_post,
        append_ledger_fn=lambda *a, **k: upserts.append(("ledger", a)),
        aliases_for_thread_fn=lambda _t: ["open-sess"],
        upsert_record_fn=lambda *a, **k: upserts.append(("upsert", a, k)),
    )
    assert gone is False
    assert upserts == []
