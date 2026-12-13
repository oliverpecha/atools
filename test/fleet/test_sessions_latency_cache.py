"""TTL catalog cache and stat-fingerprinted /sessions excerpt cache."""

from __future__ import annotations

import os
from pathlib import Path

from fleet.core import commands
from fleet.core.commands import sessions_ui


def test_sessions_catalog_ttl_cache_hit_and_expiry(monkeypatch) -> None:
    calls = {"n": 0}
    clock = {"t": 1000.0}

    def hist(limit=None, strict=False):
        calls["n"] += 1
        return [
            {
                "uuid": "abc12345ffff",
                "label": "old-one",
                "tier": "cheap",
                "query": "hello",
                "engine": "goose",
                "finished": "1m",
            }
        ]

    running = lambda: []
    monkeypatch.setattr("sessions.cli.get_all_history_records", hist)
    monkeypatch.setattr(commands, "_tg_hook", lambda name, default: running if name == "get_running_sessions" else default)
    monkeypatch.setattr(commands, "_sessions_topic_meta", lambda s, sha="": {"thread_id": 0, "open": False, "sha": sha or "-"})
    monkeypatch.setattr(commands.time, "monotonic", lambda: clock["t"])
    sessions_ui.invalidate_sessions_cache()

    first = commands._sessions_catalog()
    second = commands._sessions_catalog()
    assert calls["n"] == 1
    assert first["history"][0]["engine"] == "goose"
    assert second["history"][0]["session"] == "old-one"
    second["history"].append({"session": "mutated"})
    third = commands._sessions_catalog()
    assert [row["session"] for row in third["history"]] == ["old-one"]
    assert calls["n"] == 1

    clock["t"] += float(commands._SESSIONS_CATALOG_TTL_S) + 0.1
    commands._sessions_catalog()
    assert calls["n"] == 2


def test_sessions_catalog_explicit_refresh_and_invalidation(monkeypatch) -> None:
    calls = {"n": 0}
    seen = []

    def hist(limit=None, strict=False):
        calls["n"] += 1
        return []

    running = lambda: []
    monkeypatch.setattr("sessions.cli.get_all_history_records", hist)
    monkeypatch.setattr(commands, "_tg_hook", lambda name, default: running if name == "get_running_sessions" else default)
    monkeypatch.setattr(commands, "_sessions_topic_meta", lambda s, sha="": {"thread_id": 0, "open": False, "sha": sha or "-"})
    monkeypatch.setattr(commands, "send_sessions_card", lambda **kw: seen.append(dict(kw)) or "ok")
    sessions_ui.invalidate_sessions_cache()

    commands._sessions_catalog()
    commands._sessions_catalog()
    assert calls["n"] == 1
    commands._sessions_catalog(refresh=True)
    assert calls["n"] == 2

    commands._SESSIONS_PAGE = 3
    assert commands.handle_callback("sessions:inactive") == "sessions"
    assert commands.handle_callback("sessions:next") == "sessions"
    assert commands.handle_callback("sessions:prev") == "sessions"
    assert all(item.get("refresh") is False for item in seen)
    assert calls["n"] == 2

    assert commands.handle_callback("sessions:all") == "sessions"
    assert seen[-1]["refresh"] is True
    assert seen[-1]["page"] == 0
    assert commands.handle_callback("sessions:refresh:inactive") == "sessions"
    assert seen[-1]["refresh"] is True
    assert seen[-1]["view"] == "inactive"
    assert seen[-1]["page"] == 3
    assert commands.handle_callback("ps:refresh") == "sessions"
    assert seen[-1]["refresh"] is True

    commands._sessions_catalog()
    assert calls["n"] == 2
    commands.invalidate_sessions_cache()
    commands._sessions_catalog()
    assert calls["n"] == 3


def test_session_excerpts_cache_hit_and_mtime_invalidation(tmp_path, monkeypatch) -> None:
    from fleet import debrief

    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("first ask\n", encoding="utf-8")
    wal = tmp_path / "sessions.db-wal"
    wal.write_text("wal", encoding="utf-8")
    db = tmp_path / "sessions.db"
    db.write_text("db", encoding="utf-8")
    calls = {"n": 0}

    def tel(session_name, engine=""):
        calls["n"] += 1
        return {
            "last_user_msg": transcript.read_text(encoding="utf-8").strip(),
            "last_role": "user",
            "last_msg": "",
            "target_file": str(transcript),
            "full_id": "deadbeef",
        }

    monkeypatch.setattr("sessions.reader.get_session_turn_telemetry", tel)
    monkeypatch.setenv("GOOSE_SESSIONS_DB", str(db))
    monkeypatch.setattr("fleet.state.session_meta_dir", lambda: tmp_path)
    monkeypatch.setattr("fleet.notify.is_session_killed", lambda s: False)
    debrief.invalidate_excerpt_cache()

    user, ready = debrief.session_user_and_ready_excerpts("cache-sess", full_id="deadbeef", engine="goose")
    again, ready2 = debrief.session_user_and_ready_excerpts("cache-sess", full_id="deadbeef", engine="goose")
    assert (user, ready) == ("first ask", "")
    assert (again, ready2) == (user, ready)
    assert calls["n"] == 1

    transcript.write_text("second ask\n", encoding="utf-8")
    os.utime(transcript, None)
    updated, _ = debrief.session_user_and_ready_excerpts("cache-sess", full_id="deadbeef", engine="goose")
    assert updated == "second ask"
    assert calls["n"] == 2

    debrief.session_user_and_ready_excerpts("cache-sess", full_id="deadbeef", engine="goose")
    assert calls["n"] == 2
    wal.write_text("wal-grown", encoding="utf-8")
    os.utime(wal, None)
    debrief.session_user_and_ready_excerpts("cache-sess", full_id="deadbeef", engine="goose")
    assert calls["n"] == 3
    assert Path(transcript).is_file()

def test_sessions_catalog_batches_topics_registry_load(monkeypatch) -> None:
    loads = {'n': 0}

    def fake_load_registry():
        loads['n'] += 1
        return {
            'topics': {
                'sess-2': {'session': 'sess-2', 'thread_id': 4242, 'state': 'ready', 'sha': '00000002'},
            }
        }

    def hist(limit=None, strict=False):
        return [
            {
                'uuid': f'{i:08x}ffff',
                'full_id': f'{i:08x}ffffffffffffffffffffffff',
                'label': f'sess-{i}',
                'tier': 'cheap',
                'query': f'q-{i}',
                'engine': 'goose',
                'finished': '1m',
            }
            for i in range(50)
        ]

    monkeypatch.setattr('fleet.notify.load_topics_registry', fake_load_registry)
    monkeypatch.setattr('sessions.cli.get_all_history_records', hist)
    monkeypatch.setattr(commands, '_tg_hook', lambda name, default: (lambda: []) if name == 'get_running_sessions' else default)
    sessions_ui.invalidate_sessions_cache()

    cat = commands._sessions_catalog(refresh=True)
    assert len(cat['history']) == 50
    assert loads['n'] == 1
    row2 = next(r for r in cat['history'] if r['session'] == 'sess-2')
    assert row2['thread_id'] == 4242
    assert row2['open'] is True


def test_session_excerpts_disambiguates_duplicate_labels_via_full_id(tmp_path, monkeypatch) -> None:
    from fleet import debrief
    from sessions.storage import AmbiguousSessionError

    by_id = {
        'cid-alpha-1111': ('alpha ask', 'alpha ready'),
        'cid-alpha-2222': ('beta ask', 'beta ready'),
    }

    def tel(selector, engine=''):
        if selector == 'dup-sub-L2':
            raise AmbiguousSessionError('duplicate label dup-sub-L2')
        u, r = by_id[selector]
        return {
            'last_user_msg': u,
            'last_role': 'assistant',
            'last_msg': r,
            'target_file': '',
            'full_id': selector,
        }

    (tmp_path / 'dup-sub-L2.turn').write_text('ok', encoding='utf-8')
    monkeypatch.setattr('sessions.reader.get_session_turn_telemetry', tel)
    monkeypatch.setattr('fleet.state.session_meta_dir', lambda: tmp_path)
    monkeypatch.setattr('fleet.state.turn_stamp_path', lambda s, meta_dir_fn=None: tmp_path / f'{s}.turn')
    monkeypatch.setattr('fleet.notify.is_session_killed', lambda s: False)
    debrief.invalidate_excerpt_cache()

    u1, r1 = debrief.session_user_and_ready_excerpts('dup-sub-L2', full_id='cid-alpha-1111', engine='goose')
    u2, r2 = debrief.session_user_and_ready_excerpts('dup-sub-L2', full_id='cid-alpha-2222', engine='goose')
    assert (u1, r1) == ('alpha ask', 'alpha ready')
    assert (u2, r2) == ('beta ask', 'beta ready')


def test_excerpt_falls_back_to_topic_last_user_prompt_and_followup(monkeypatch) -> None:
    from fleet import debrief
    import fleet.notify as notify_mod

    debrief.invalidate_excerpt_cache()
    monkeypatch.setattr("sessions.reader.get_session_turn_telemetry", lambda *a, **k: {})
    monkeypatch.setattr("router.process.load_session_metadata", lambda *a, **k: {"prompt": "", "engine": "grok"})
    monkeypatch.setattr(notify_mod, "get_topic_record", lambda _s: {"last_user_prompt": "Name the 3 colors of the Spanish flag."})
    u, r = debrief.session_user_and_ready_excerpts("tg-pennies-test", use_cache=False)
    assert u == "Name the 3 colors of the Spanish flag."
    assert r == ""

    monkeypatch.setattr("router.process.load_session_metadata", lambda *a, **k: {"prompt": "old turn 1", "followup": "latest resumed prompt"})
    u2, _ = debrief.session_user_and_ready_excerpts("tg-pennies-test", use_cache=False)
    assert u2 == "latest resumed prompt"


def test_excerpt_falls_back_to_topic_last_ready_msg(monkeypatch) -> None:
    from fleet import debrief
    import fleet.notify as notify_mod

    debrief.invalidate_excerpt_cache()
    monkeypatch.setattr("sessions.reader.get_session_turn_telemetry", lambda *a, **k: {})
    monkeypatch.setattr("router.process.load_session_metadata", lambda *a, **k: {"prompt": "hi", "engine": "grok"})
    monkeypatch.setattr(
        notify_mod,
        "get_topic_record",
        lambda _s: {"last_user_prompt": "hi", "last_ready_msg": "grok_perm_ok — wrote probe.txt"},
    )
    u, r = debrief.session_user_and_ready_excerpts("tg-grok-ready-fallback", use_cache=False)
    assert u == "hi"
    assert r == "grok_perm_ok — wrote probe.txt"
