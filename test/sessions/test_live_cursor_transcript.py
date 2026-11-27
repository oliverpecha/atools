"""Live Cursor jsonl must win over a frozen arouter transcript.jsonl export."""
from __future__ import annotations

import json

from sessions.reader import _live_cursor_transcript, get_session_turn_telemetry


def test_live_cursor_source_preferred_over_export(tmp_path, monkeypatch):
    native_dir = tmp_path / "94dbd480-0fa8-444b-b8cd-34e002ee016e"
    native_dir.mkdir()
    native = native_dir / "94dbd480-0fa8-444b-b8cd-34e002ee016e.jsonl"
    native.write_text(
        json.dumps({"role": "user", "message": {"content": [{"type": "text", "text": "new prompt"}]}})
        + "\n"
        + json.dumps({"role": "assistant", "message": {"content": [{"type": "text", "text": "new answer"}]}})
        + "\n",
        encoding="utf-8",
    )
    sess = tmp_path / "canon"
    sess.mkdir()
    (sess / "transcript.jsonl").write_text(
        json.dumps({"role": "user", "message": {"content": [{"type": "text", "text": "old prompt"}]}})
        + "\n"
        + json.dumps({"role": "assistant", "message": {"content": [{"type": "text", "text": "old answer"}]}})
        + "\n",
        encoding="utf-8",
    )
    (sess / "meta.json").write_text(
        json.dumps(
            {
                "engine": "cursor",
                "engine_session_id": native_dir.name,
                "artifacts": {"transcript_source": str(native)},
            }
        ),
        encoding="utf-8",
    )
    live = _live_cursor_transcript(sess / "meta.json")
    assert live is not None
    assert live[0] == str(native)

    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path))
    # resolve_session_path needs canonical layout; call telemetry via patched resolve.
    import sessions.reader as reader

    monkeypatch.setattr(
        reader,
        "_resolve_session_transcript",
        lambda _n: reader._live_cursor_transcript(sess / "meta.json")
        or (str(sess / "transcript.jsonl"), "canon"),
    )
    tel = get_session_turn_telemetry("feat-verifs-L1")
    assert tel["last_user_msg"] == "new prompt"
    assert tel["last_msg"] == "new answer"
    assert tel["user_turns"] == 1
