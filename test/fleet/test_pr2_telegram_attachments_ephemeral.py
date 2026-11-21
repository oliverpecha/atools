"""PR 2a unit and compatibility tests for Telegram attachments & ephemeral scheduling."""

from __future__ import annotations

from pathlib import Path

from router import notify
from router.fleet.transports.telegram import attachments, ephemeral


def test_extract_attachment_paths_and_multipart(tmp_path):
    f = tmp_path / "report.txt"
    f.write_text("hello", encoding="utf-8")
    found = attachments.extract_attachment_paths(f"See `{f}` for details.", cwd=str(tmp_path))
    assert found == [f.resolve()]

    body, ctype = attachments.encode_multipart({"chat_id": "123"}, "report.txt", b"hello", "text/plain")
    assert ctype.startswith("multipart/form-data; boundary=")
    assert b'name="chat_id"' in body
    assert b'filename="report.txt"' in body


def test_ephemeral_schedule_and_finalize_di(tmp_path):
    reacted = []
    deleted = []
    meta_fn = lambda: tmp_path

    ephemeral.schedule_telegram_message_delete(101, 10.0, now=1000.0, meta_dir_fn=meta_fn)
    ephemeral.schedule_telegram_reaction(202, "🔥", delay_s=5.0, now=1000.0, meta_dir_fn=meta_fn)

    assert ephemeral.finalize_ephemeral_messages(
        now=1004.0,
        meta_dir_fn=meta_fn,
        react_fn=lambda mid, emoji="⚡": reacted.append((mid, emoji)),
        delete_fn=lambda mid: deleted.append(mid),
    ) == []

    gone = ephemeral.finalize_ephemeral_messages(
        now=1012.0,
        meta_dir_fn=meta_fn,
        react_fn=lambda mid, emoji="⚡": reacted.append((mid, emoji)),
        delete_fn=lambda mid: deleted.append(mid),
    )
    assert set(gone) == {101, 202}
    assert reacted == [(202, "🔥")]
    assert deleted == [101]


def test_notify_facade_forwards_ephemeral_monkeypatches(tmp_path, monkeypatch):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path))
    deleted = []
    monkeypatch.setattr(notify, "delete_telegram_message", lambda mid: deleted.append(mid) or True)

    notify.schedule_telegram_message_delete(555, 1.0, now=100.0)
    gone = notify.finalize_ephemeral_messages(now=105.0)
    assert gone == [555]
    assert deleted == [555]
