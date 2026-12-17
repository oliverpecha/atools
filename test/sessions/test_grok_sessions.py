"""Unit tests for canonical Grok session storage and stream-json init model capture."""
from __future__ import annotations

import json
from pathlib import Path
import pytest

from sessions.reader import enrich_meta_from_transcript, get_session_meta
from sessions.storage import (
    StorageContractError,
    sync_session_transcript_artifact,
    get_or_create_canonical_session_for_spawn,
    resolve_for_resume,
)
from sessions.storage.grok import (
    find_grok_transcript_file,
    grok_session_id_from_fd_path,
    load_grok_summary_meta,
)


def test_get_session_meta_default_model_empty_and_init_capture(tmp_path, monkeypatch):
    monkeypatch.setenv("ATOOLS_GROK_HOME", str(tmp_path / ".grok"))
    meta = get_session_meta("nonexistent-uuid-1234")
    assert meta["model"] == ""

    transcript = tmp_path / "headless.jsonl"
    transcript.write_text(
        "\n".join([
            json.dumps({
                "type": "system",
                "subtype": "init",
                "model": "Grok 4.7 256K Medium",
                "session_id": "0195a000-1111-7000-8000-abcdef123456",
            }),
            json.dumps({
                "role": "user",
                "message": "<timestamp>2026-12-09T12:00:00Z</timestamp> hello",
            }),
            json.dumps({
                "role": "assistant",
                "message": "<timestamp>2026-12-09T12:00:15Z</timestamp> world",
            }),
        ]) + "\n",
        encoding="utf-8",
    )

    enriched = enrich_meta_from_transcript(meta, str(transcript))
    assert enriched["model"] == "Grok 4.7 256K Medium"
    assert enriched["resolved_model_label"] == "Grok 4.7 256K Medium"
    assert enriched["session_id"] == "0195a000-1111-7000-8000-abcdef123456"
    assert enriched["duration"] == "15s"

    # Explicit CLI slug must not be overwritten by human display label
    explicit_meta = {"model": "grok-4.7-medium", "created_utc": "N/A", "updated_utc": "N/A", "duration": "N/A"}
    enriched_explicit = enrich_meta_from_transcript(explicit_meta, str(transcript))
    assert enriched_explicit["model"] == "grok-4.7-medium"
    assert enriched_explicit["resolved_model_label"] == "Grok 4.7 256K Medium"


def test_grok_native_storage_canonical_export_and_resume_contract(tmp_path, monkeypatch):
    grok_home = tmp_path / ".grok"
    sess_root = tmp_path / "canonical_sessions"
    monkeypatch.setenv("ATOOLS_GROK_HOME", str(grok_home))
    monkeypatch.setenv("ATOOLS_SESSIONS_ROOT", str(sess_root))
    monkeypatch.delenv("ATOOLS_SESSION_DIR", raising=False)

    native_id = "0195b111-2222-7000-8000-111122223333"
    native_dir = grok_home / "sessions" / "%2Froot%2Fatools" / native_id
    native_dir.mkdir(parents=True)
    (native_dir / "summary.json").write_text(
        json.dumps({
            "title": "Fix Grok auth preflight",
            "model": "grok-4.7-medium",
            "cwd": "/root/atools",
            "created_at": "2026-12-09T12:00:00Z",
            "updated_at": "2026-12-09T12:01:00Z",
        }),
        encoding="utf-8",
    )
    (native_dir / "updates.jsonl").write_text(
        json.dumps({"type": "system", "subtype": "init", "model": "Grok 4.7 256K Medium", "session_id": native_id}) + "\n",
        encoding="utf-8",
    )

    assert find_grok_transcript_file(native_id) == native_dir / "updates.jsonl"
    assert grok_session_id_from_fd_path(str(native_dir / "updates.jsonl")) == native_id
    gsum = load_grok_summary_meta(native_id)
    assert gsum and gsum["model"] == "grok-4.7-medium" and gsum["title"] == "Fix Grok auth preflight"

    # Unbound canonical Grok session refuses to pass canonical UUID to Grok CLI
    cid_unbound, _, _ = get_or_create_canonical_session_for_spawn(
        session_name="grok-unbound",
        tier="balanced",
        model="grok-4.7-medium",
        engine="grok",
        cwd="/root/atools",
    )
    with pytest.raises(StorageContractError, match="no bound native engine_session_id"):
        resolve_for_resume(cid_unbound)

    # Bound canonical Grok session exports transcript and resolves cleanly
    cid_bound, sdir, _ = get_or_create_canonical_session_for_spawn(
        session_name="grok-bound",
        tier="balanced",
        model="grok-4.7-medium",
        engine="grok",
        cwd="/root/atools",
        extra={"engine_session_id": native_id},
    )
    exported = sync_session_transcript_artifact(cid_bound)
    assert exported is not None and exported.is_file()
    assert exported == sdir / "transcript.jsonl"

    target = resolve_for_resume(cid_bound)
    assert target["engine"] == "grok"
    assert target["engine_session_id"] == native_id
    assert target["canonical_id"] == cid_bound


def test_direct_grok_resolve_live_telemetry_and_ambiguous_prefix(tmp_path, monkeypatch):
    from sessions.reader import get_session_turn_telemetry
    from sessions.storage import AmbiguousSessionError, resolve_session_path
    from sessions.storage.grok import find_grok_session_dir

    grok_home = tmp_path / ".grok"
    sess_root = tmp_path / "canonical_sessions"
    monkeypatch.setenv("ATOOLS_GROK_HOME", str(grok_home))
    monkeypatch.setenv("ATOOLS_SESSIONS_ROOT", str(sess_root))
    monkeypatch.delenv("ATOOLS_SESSION_DIR", raising=False)

    sid1 = "0195c111-aaaa-7000-8000-111111111111"
    sid2 = "0195c111-bbbb-7000-8000-222222222222"
    for sid in (sid1, sid2):
        d = grok_home / "sessions" / "%2Froot%2Fatools" / sid
        d.mkdir(parents=True)
        lines = [
            json.dumps({"type": "system", "subtype": "init", "model": "Grok 4.7 256K Medium", "session_id": sid}),
            json.dumps({"role": "user", "message": "ping"}),
            json.dumps({"role": "assistant", "message": "pong"}),
        ]
        (d / "updates.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Ambiguous shared UUIDv7 prefix raises AmbiguousSessionError
    with pytest.raises(AmbiguousSessionError):
        find_grok_session_dir("0195c111")

    # Unique prefix resolves direct headless Grok session without canonical metadata
    resolved_path, resolved_id = resolve_session_path("0195c111-aaaa")
    assert resolved_id == sid1
    assert resolved_path and resolved_path.endswith("updates.jsonl")

    # Live unexported canonical Grok session resolves telemetry via engine_session_id
    cid, sdir, _ = get_or_create_canonical_session_for_spawn(
        session_name="live-grok-unexported",
        tier="balanced",
        model="grok-4.7-medium",
        engine="grok",
        cwd="/root/atools",
        extra={"engine_session_id": sid1},
    )
    (sdir / "console.log").write_text("running...\n", encoding="utf-8")
    assert not (sdir / "transcript.jsonl").exists()
    tel = get_session_turn_telemetry(cid)
    assert tel["full_id"] == sid1
    assert tel["model"] == "Grok 4.7 256K Medium"
    assert tel["assistant_turns"] >= 1

def test_grok_2_0_15_agent_host_sqlite_and_fd_discovery(tmp_path, monkeypatch) -> None:
    import json, sqlite3
    from sessions.storage import grok as grok_store

    gh = tmp_path / ".grok"
    sid = "133d60c3-10b3-4dfb-9ad3-bf4223812648"
    sdir = gh / "agent-host" / "sessions" / sid
    sdir.mkdir(parents=True)
    (sdir / "meta.json").write_text(
        json.dumps({"sessionId": sid, "title": "Confirm Grok CLI Is Live", "workspacePaths": ["/root"]}),
        encoding="utf-8",
    )
    (sdir / "grok-session-model").write_text("grok-4.7\n", encoding="utf-8")
    db = sdir / "session.sqlite"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE cursorDiskKV (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
    conn.execute("INSERT INTO cursorDiskKV VALUES (?, ?)", ("k1", b"\x0a\x10binary-protobuf"))
    conn.execute(
        "INSERT INTO cursorDiskKV VALUES (?, ?)",
        ("k2", json.dumps({"role": "user", "content": "<user_info>env</user_info>"}).encode("utf-8")),
    )
    conn.execute(
        "INSERT INTO cursorDiskKV VALUES (?, ?)",
        ("k3", json.dumps({"role": "user", "content": [{"type": "text", "text": "<user_query>\nHi\n</user_query>"}]}).encode("utf-8")),
    )
    conn.execute(
        "INSERT INTO cursorDiskKV VALUES (?, ?)",
        ("k4", json.dumps({"role": "assistant", "content": [{"type": "reasoning", "text": ""}, {"type": "text", "text": "Grok CLI is live."}]}).encode("utf-8")),
    )
    conn.commit()
    conn.close()

    monkeypatch.setenv("ATOOLS_GROK_HOME", str(gh))
    assert grok_store.find_grok_session_dir(sid) == sdir
    assert grok_store.find_grok_transcript_file(sid) == db
    meta = grok_store.load_grok_summary_meta(sid)
    assert meta and meta["model"] == "grok-4.7" and meta["cwd"] == "/root"
    msgs = grok_store.read_grok_sqlite_messages(db)
    assert len(msgs) == 2
    assert msgs[0]["role"] == "user" and msgs[0]["message"]["content"][0]["text"] == "Hi"
    assert msgs[1]["role"] == "assistant" and msgs[1]["message"]["content"][1]["text"] == "Grok CLI is live."
    assert grok_store.grok_session_id_from_fd_path(f"{gh}/agent-host/session-writers/{sid}.lock") == sid
    assert grok_store.grok_session_id_from_fd_path(f"{gh}/agent-host/sessions/{sid}/session.sqlite") == sid
    conn = sqlite3.connect(str(db))
    conn.execute(
        "INSERT INTO cursorDiskKV VALUES (?, ?)",
        (
            "k5",
            json.dumps(
                {
                    "role": "system",
                    "content": "Fleet Telegram delivery: emit .tg_attach /absolute/path",
                }
            ).encode("utf-8"),
        ),
    )
    conn.commit()
    conn.close()
    msgs = grok_store.read_grok_sqlite_messages(db)
    assert len(msgs) == 2
    assert msgs[0]["message"]["content"][0]["text"] == "Hi"
    assert all(".tg_attach" not in json.dumps(m) for m in msgs)
