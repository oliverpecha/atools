"""Guardrail tests preventing idle-topic sweep stalls, O(N*DB) scans, and env poisoning."""

from __future__ import annotations

import os
import time
from unittest import mock

from fleet import daemon, notify, state as fleet_state, supervisor
from fleet.core import reconciler, watcher


def test_reconcile_250_topics_is_fast_and_skips_transcript_db_scans(tmp_path, monkeypatch):
    monkeypatch.setattr(notify, "_session_meta_dir", lambda: tmp_path)
    monkeypatch.setenv("ATOOLS_TOPIC_TTL_HOURS", "3")

    now = 1_800_000_000.0
    topics = {}
    for i in range(200):
        topics[f"purged-{i}"] = {"thread_id": 1000 + i, "state": "purged", "keep": False, "closed_at": now - 86400}
    for i in range(45):
        topics[f"starred-{i}"] = {"thread_id": 2000 + i, "state": "closed", "keep": True, "closed_at": now - 86400}
    for i in range(5):
        topics[f"stale-{i}"] = {"thread_id": 3000 + i, "state": "closed", "keep": False, "closed_at": now - 20000}

    notify.save_topics_registry({"version": 1, "topics": topics})

    transcript_calls = []
    canonical_scans = []
    monkeypatch.setattr(
        "sessions.reader.get_session_turn_telemetry",
        lambda *a, **k: transcript_calls.append(a) or {},
    )
    monkeypatch.setattr(
        "sessions.storage.list_canonical_sessions",
        lambda *a, **k: canonical_scans.append(1) or [],
    )
    monkeypatch.setattr(reconciler, "_tg_hook", lambda _n, d: d)
    monkeypatch.setattr(reconciler, "get_running_sessions", lambda: [])
    monkeypatch.setattr(reconciler, "list_active_tmux_sessions", lambda: [])
    monkeypatch.setattr(notify, "purge_deep_level_topics", lambda: [])
    deleted = []
    monkeypatch.setattr(notify, "delete_forum_topic", lambda s, cfg=None: deleted.append(s) or True)
    monkeypatch.setattr(notify, "notify_topic_purged", lambda *a, **k: None)

    t0 = time.monotonic()
    res = reconciler.reconcile_forum_topics(now=now, state={})
    dt = time.monotonic() - t0

    assert dt < 0.5, f"reconcile_forum_topics took too long: {dt:.3f}s"
    assert transcript_calls == [], f"Closed-topic sweep must not scan Goose/JSONL DB: {transcript_calls}"
    assert canonical_scans == [], f"Closed-topic sweep must not scan canonical sessions dir: {canonical_scans}"
    assert len(deleted) == 5
    assert len(res["purged"]) == 5


def test_reconcile_marks_ghost_tid_zero_closed_topic_purged(tmp_path, monkeypatch):
    monkeypatch.setattr(notify, "_session_meta_dir", lambda: tmp_path)
    monkeypatch.setenv("ATOOLS_TOPIC_TTL_HOURS", "3")

    now = 1_800_000_000.0
    notify.save_topics_registry({
        "version": 1,
        "topics": {
            "ghost-l2": {"thread_id": 0, "state": "closed", "keep": False, "closed_at": now - 20000},
        },
    })
    monkeypatch.setattr(reconciler, "_tg_hook", lambda _n, d: d)
    monkeypatch.setattr(reconciler, "get_running_sessions", lambda: [])
    monkeypatch.setattr(reconciler, "list_active_tmux_sessions", lambda: [])
    monkeypatch.setattr(notify, "purge_deep_level_topics", lambda: [])
    api_deletes = []
    monkeypatch.setattr(notify, "delete_forum_topic", lambda s, cfg=None: api_deletes.append(s) or True)

    res = reconciler.reconcile_forum_topics(now=now, state={})

    assert "ghost-l2" in res["purged"]
    assert api_deletes == []
    assert notify.get_topic_record("ghost-l2")["state"] == "purged"


def test_reconcile_paces_and_drains_bulk_purges_across_ticks(tmp_path, monkeypatch):
    monkeypatch.setattr(notify, "_session_meta_dir", lambda: tmp_path)
    monkeypatch.setenv("ATOOLS_TOPIC_TTL_HOURS", "3")

    now = 1_800_000_000.0
    topics = {
        f"stale-{i:02d}": {"thread_id": 4000 + i, "state": "closed", "keep": False, "closed_at": now - 20000}
        for i in range(12)
    }
    notify.save_topics_registry({"version": 1, "topics": topics})
    monkeypatch.setattr(reconciler, "_tg_hook", lambda _n, d: d)
    monkeypatch.setattr(reconciler, "get_running_sessions", lambda: [])
    monkeypatch.setattr(reconciler, "list_active_tmux_sessions", lambda: [])
    monkeypatch.setattr(notify, "purge_deep_level_topics", lambda: [])

    deleted = []

    def fake_delete(sess, cfg=None):
        deleted.append(sess)
        notify.upsert_topic_record(sess, state="purged")
        return True

    monkeypatch.setattr(notify, "delete_forum_topic", fake_delete)
    monkeypatch.setattr(notify, "notify_topic_purged", lambda *a, **k: None)

    r1 = reconciler.reconcile_forum_topics(now=now, state={}, max_purges=5)
    r2 = reconciler.reconcile_forum_topics(now=now, state={}, max_purges=5)
    r3 = reconciler.reconcile_forum_topics(now=now, state={}, max_purges=5)
    r4 = reconciler.reconcile_forum_topics(now=now, state={}, max_purges=5)

    assert [len(r1["purged"]), len(r2["purged"]), len(r3["purged"]), len(r4["purged"])] == [5, 5, 2, 0]
    assert len(set(deleted)) == 12


def test_reconcile_preserves_starred_fresh_closed_and_running_topics(tmp_path, monkeypatch):
    monkeypatch.setattr(notify, "_session_meta_dir", lambda: tmp_path)
    monkeypatch.setenv("ATOOLS_TOPIC_TTL_HOURS", "3")

    now = 1_800_000_000.0
    notify.save_topics_registry({
        "version": 1,
        "topics": {
            "keep-old": {"thread_id": 5001, "state": "closed", "keep": True, "closed_at": now - 86400},
            "fresh-closed": {"thread_id": 5002, "state": "closed", "keep": False, "closed_at": now - 3600},
            "live-sess": {"thread_id": 5003, "state": "working", "keep": False, "closed_at": now - 86400},
            "expired-unstarred": {"thread_id": 5004, "state": "closed", "keep": False, "closed_at": now - 20000},
        },
    })
    monkeypatch.setattr(reconciler, "_tg_hook", lambda _n, d: d)
    monkeypatch.setattr(
        reconciler,
        "get_running_sessions",
        lambda: [{"session": "live-sess", "engine": "goose"}],
    )
    monkeypatch.setattr(reconciler, "list_active_tmux_sessions", lambda: ["live-sess"])
    monkeypatch.setattr(notify, "purge_deep_level_topics", lambda: [])
    monkeypatch.setattr(notify, "telegram_transmit_allowed", lambda _s: True)
    deleted = []
    monkeypatch.setattr(notify, "delete_forum_topic", lambda s, cfg=None: deleted.append(s) or True)
    monkeypatch.setattr(notify, "notify_topic_purged", lambda *a, **k: None)

    res = reconciler.reconcile_forum_topics(now=now, state={})

    assert res["purged"] == ["expired-unstarred"]
    assert deleted == ["expired-unstarred"]
    assert notify.get_topic_record("keep-old")["state"] == "closed"
    assert notify.get_topic_record("fresh-closed")["state"] == "closed"
    assert notify.get_topic_record("live-sess")["state"] == "working"


def test_closed_topic_activity_uses_local_stamps_without_db_scan(tmp_path, monkeypatch):
    now = 1_800_000_000.0
    stamp = tmp_path / "sess-stamp.turn_stamp"
    stamp.write_text("1", encoding="utf-8")
    os.utime(stamp, (now - 1200.0, now - 1200.0))

    exit_f = tmp_path / "sess-exit.exit"
    exit_f.write_text("0\n", encoding="utf-8")
    os.utime(exit_f, (now - 18000.0, now - 18000.0))

    db_calls = []
    canon_calls = []
    monkeypatch.setattr(
        "sessions.reader.get_session_turn_telemetry",
        lambda *a, **k: db_calls.append(a) or {},
    )
    monkeypatch.setattr(
        "sessions.storage.list_canonical_sessions",
        lambda *a, **k: canon_calls.append(1) or [],
    )

    ts_stamp = fleet_state.session_last_activity_ts(
        "sess-stamp", meta_dir_fn=lambda: tmp_path, include_transcript=False
    )
    ts_exit = fleet_state.session_last_activity_ts(
        "sess-exit", meta_dir_fn=lambda: tmp_path, include_transcript=False
    )

    assert abs(ts_stamp - (now - 1200.0)) < 2.0
    assert abs(ts_exit - (now - 18000.0)) < 2.0
    assert db_calls == []
    assert canon_calls == []


def test_systemd_unit_unsets_ambient_topic_ttl_override(tmp_path, monkeypatch):
    monkeypatch.setattr(supervisor, "_fleet_unit_path", lambda: tmp_path / "arouter-fleet.service")
    monkeypatch.setattr(supervisor, "_fleet_log_path", lambda: tmp_path / "arouter-fleet.log")
    unit_path = supervisor._write_fleet_unit()
    content = unit_path.read_text(encoding="utf-8")
    assert "UnsetEnvironment=ATOOLS_TOPIC_TTL_HOURS" in content


def test_daemon_run_fleet_does_not_double_reconcile_via_watcher(monkeypatch):
    reconcile_calls = []

    class DummyTransport:
        name = "dummy"
        def start(self): pass
        def poll_tick(self, timeout=2): pass

    monkeypatch.setattr(daemon, "register_fleet_hooks", lambda: None)
    monkeypatch.setattr(daemon, "set_active_transports", lambda _t: None)
    monkeypatch.setattr(daemon, "_fleet_log", lambda _m: None)
    monkeypatch.setattr(notify, "has_pending_autoclose", lambda: False)
    monkeypatch.setattr(notify, "finalize_ephemeral_messages", lambda: None)
    monkeypatch.setattr(notify, "finalize_killed_topics", lambda: None)
    monkeypatch.setattr(watcher, "get_running_sessions", lambda: [])
    monkeypatch.setattr(
        daemon,
        "reconcile_forum_topics",
        lambda now=None, state=None: reconcile_calls.append("daemon") or {},
    )
    monkeypatch.setattr(
        watcher,
        "reconcile_forum_topics",
        lambda now=None, state=None: reconcile_calls.append("watcher") or {},
    )

    with mock.patch("fleet.daemon._tg_hook", side_effect=lambda _n, d: d):
        daemon.run_fleet(loop_sleep=0, transports=[DummyTransport()], max_ticks=1)

    assert reconcile_calls == ["daemon"]


def test_daemon_logs_disabled_ttl_warning_and_slow_tick_watchdog(monkeypatch):
    logs = []
    clock = {"t": 100.0}

    class DummyTransport:
        name = "dummy"
        def start(self): pass
        def poll_tick(self, timeout=2): pass

    def slow_watch(state=None, reconcile=False):
        clock["t"] += 6.2
        return []

    def slow_reconcile(now=None, state=None):
        clock["t"] += 5.4
        return {}

    monkeypatch.setenv("ATOOLS_TOPIC_TTL_HOURS", "0")
    monkeypatch.delenv("ATOOLS_FLEET_TOPIC_TTL_HOURS", raising=False)
    monkeypatch.setattr(daemon, "register_fleet_hooks", lambda: None)
    monkeypatch.setattr(daemon, "set_active_transports", lambda _t: None)
    monkeypatch.setattr(daemon, "_fleet_log", lambda m: logs.append(m))
    monkeypatch.setattr(notify, "has_pending_autoclose", lambda: False)
    monkeypatch.setattr(notify, "finalize_ephemeral_messages", lambda: None)
    monkeypatch.setattr(notify, "finalize_killed_topics", lambda: None)
    monkeypatch.setattr(daemon, "watch_turns_once", slow_watch)
    monkeypatch.setattr(daemon, "reconcile_forum_topics", slow_reconcile)
    monkeypatch.setattr(time, "monotonic", lambda: clock["t"])

    with mock.patch("fleet.daemon._tg_hook", side_effect=lambda _n, d: d):
        daemon.run_fleet(loop_sleep=0, transports=[DummyTransport()], max_ticks=1)

    assert any("topic_ttl_hours=0.0" in m for m in logs)
    assert any("WARNING: topic_ttl_hours <= 0" in m for m in logs)
    assert any("slow daemon phase=watch" in m for m in logs)
    assert any("slow daemon phase=reconcile" in m for m in logs)


def test_watcher_logs_reconcile_exception_instead_of_swallowing(monkeypatch):
    logs = []
    monkeypatch.setattr(watcher, "_fleet_log", lambda m: logs.append(m))
    monkeypatch.setattr(
        watcher,
        "reconcile_forum_topics",
        lambda **k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    monkeypatch.setattr(watcher, "get_running_sessions", lambda: [])

    with mock.patch("fleet.core.watcher._tg_hook", side_effect=lambda _n, d: d):
        out = watcher.watch_turns_once(now=100.0, state={}, reconcile=True)

    assert out == []
    assert any("watch_turns_once reconcile error: boom" in m for m in logs)


def test_fleet_log_isolated_under_pytest_unless_log_dir_explicit(tmp_path, monkeypatch):
    default_log = tmp_path / "default" / "arouter-fleet.log"
    monkeypatch.delenv("ATOOLS_LOG_DIR", raising=False)
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "test_fleet_log_isolation")
    monkeypatch.setattr(supervisor, "_fleet_log_path", lambda: default_log)

    supervisor._fleet_log("blocked-under-pytest")
    assert not default_log.exists()

    explicit_dir = tmp_path / "explicit"
    monkeypatch.setenv("ATOOLS_LOG_DIR", str(explicit_dir))
    monkeypatch.setattr(supervisor, "_fleet_log_path", lambda: explicit_dir / "arouter-fleet.log")
    supervisor._fleet_log("allowed-with-explicit-dir")
    assert "allowed-with-explicit-dir" in (explicit_dir / "arouter-fleet.log").read_text(encoding="utf-8")


def test_goose_single_session_lookup_avoids_full_db_scan_and_stays_fast(tmp_path, monkeypatch):
    import json
    import sqlite3
    from sessions import reader as sess_reader

    dbp = tmp_path / "sessions.db"
    conn = sqlite3.connect(dbp)
    conn.execute(
        """CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            name TEXT,
            working_dir TEXT,
            session_type TEXT,
            created_at TEXT,
            updated_at TEXT,
            model_config_json TEXT,
            provider_name TEXT,
            accumulated_input_tokens INTEGER,
            input_tokens INTEGER,
            accumulated_output_tokens INTEGER,
            output_tokens INTEGER,
            accumulated_cache_read_tokens INTEGER,
            cache_read_tokens INTEGER,
            accumulated_total_tokens INTEGER,
            total_tokens INTEGER,
            accumulated_cost REAL
        )"""
    )
    conn.execute(
        """CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            role TEXT,
            content_json TEXT,
            metadata_json TEXT,
            created_timestamp INTEGER
        )"""
    )
    # Seed 50 historical sessions x 50 messages = 2,500 unrelated JSON blobs
    old_blocks = json.dumps([{"type": "text", "text": "historical noise " * 20}])
    for i in range(50):
        sid = f"hist-{i:03d}"
        conn.execute(
            "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,0,0,0,0,0,0,0,0,0.0)",
            (sid, sid, "/tmp", "user", "2026-11-28 00:00:00", "2026-11-28 00:01:00", None, "google"),
        )
        conn.executemany(
            "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp) VALUES (?,?,?,?,?)",
            [(sid, "assistant", old_blocks, "{}", 1700000000 + m) for m in range(50)],
        )

    target_sid = "goose-target-999"
    conn.execute(
        "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,10,10,20,20,0,0,30,30,0.001)",
        (target_sid, "target-uuid", "/root/atools", "user", "2026-11-30 10:00:00", "2026-11-30 10:00:10", None, "google"),
    )
    conn.execute(
        "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp) VALUES (?,?,?,?,?)",
        (target_sid, "user", json.dumps([{"type": "text", "text": "Check kernel"}]), "{}", 1796000001),
    )
    conn.execute(
        "INSERT INTO messages (session_id, role, content_json, metadata_json, created_timestamp) VALUES (?,?,?,?,?)",
        (
            target_sid,
            "assistant",
            json.dumps([
                {"type": "thinking", "thinking": "Inspecting uname"},
                {"type": "text", "text": "Linux 6.8"},
            ]),
            "{}",
            1796000005,
        ),
    )
    conn.commit()
    conn.close()

    sess_reader._GOOSE_SESSIONS_CACHE.clear()
    records = [{"id": "target-uuid", "label": "live-fast", "engine_session_id": target_sid}]

    t0 = time.monotonic()
    got = sess_reader.match_goose_session_for_arouter(
        "live-fast", strict=True, db_path=dbp, records=records
    )
    dt = time.monotonic() - t0

    assert got is not None
    assert got["id"] == target_sid
    assert got["turn_thoughts"] == ["Inspecting uname"]
    assert got["last_msg"] == "Linux 6.8"
    assert dt < 0.1, f"Single-session lookup took too long: {dt:.3f}s"
    assert len(sess_reader._GOOSE_SESSIONS_CACHE) == 0, "Single lookup must not populate full-DB cache"


def test_goose_match_still_respects_monkeypatched_get_goose_sessions(monkeypatch):
    from sessions import reader as sess_reader

    called = []
    monkeypatch.setattr(sess_reader, "get_goose_sessions", lambda light=False: called.append(light) or [])
    res = sess_reader.match_goose_session_for_arouter("missing-sess", strict=True, records=[])
    assert res is None
    assert called == [False]


def test_emoji_prefixed_milestone_classified_as_milestone_and_silent(monkeypatch):
    sent = []
    monkeypatch.setattr("fleet.notify.send_telegram", lambda s, sha, txt, extra=None: sent.append((txt, extra)) or 42)
    monkeypatch.setattr(watcher, "_emit_kind_feedback", lambda *a, **k: None)
    monkeypatch.setattr("fleet.state.outbox_has", lambda *a, **k: False)
    monkeypatch.setattr("fleet.state.outbox_record", lambda *a, **k: None)
    monkeypatch.setattr("fleet.state.turn_already_notified", lambda *a, **k: False)

    sess_state = {}
    tel = {
        "sha": "abcd1234",
        "user_turns": 1,
        "last_role": "assistant",
        "turn_bubbles": ["📍 **Plan**: Inspect host kernel and OS release metadata."],
    }
    posted = watcher._emit_plan_status("live-p1", sess_state, tel, user_prompt="check os")

    assert posted is True
    assert sess_state["last_status_kind"] == "milestone"
    assert len(sent) == 1
    assert sent[0][1]["footer"] == "📍 Milestone"
    assert sent[0][1]["disable_notification"] is True


def test_cognition_status_cards_are_silent_while_pretool_keeps_live_button(monkeypatch):
    sent = []
    monkeypatch.setattr("fleet.notify.send_telegram", lambda s, sha, txt, extra=None: sent.append(extra) or 55)
    monkeypatch.setattr(watcher, "_emit_kind_feedback", lambda *a, **k: None)
    monkeypatch.setattr("fleet.state.outbox_has", lambda *a, **k: False)
    monkeypatch.setattr("fleet.state.outbox_record", lambda *a, **k: None)
    monkeypatch.setattr("fleet.state.turn_already_notified", lambda *a, **k: False)

    ok = watcher._emit_status_card("s1", "Checking files", {}, {"sha": "abc12345"}, "pretool", "ev-pre")
    assert ok is True
    assert sent[0]["disable_notification"] is True
    assert sent[0]["keyboard"] == [[{"text": "live", "callback_data": "screen:s1:abc12345"}]]


def test_options_keyboards_use_matching_mute_unmute_thought_labels():
    from fleet.transports.telegram import keyboards

    topic_on = [b["text"] for row in keyboards.build_options_keyboard("s1", "abcd1234", thoughts_enabled=True) for b in row]
    topic_off = [b["text"] for row in keyboards.build_options_keyboard("s1", "abcd1234", thoughts_enabled=False) for b in row]
    gen_on = [b["text"] for row in keyboards.build_general_options_keyboard(forward_thinking=True) for b in row]
    gen_off = [b["text"] for row in keyboards.build_general_options_keyboard(forward_thinking=False) for b in row]

    assert "🔕 mute thoughts" in topic_on
    assert "🔔 unmute thoughts" in topic_off
    assert "🔕 mute thoughts (global)" in gen_on
    assert "🔔 unmute thoughts (global)" in gen_off


def test_milestone_regex_matches_categories_with_and_without_emojis():
    positives = [
        "**Plan**: Inspect disk usage.",
        "📍 **Plan**: Checking disk usage.",
        "🔍 **Finding**: Root partition at 86%.",
        "🔄 **Pivot**\nSwitching to single-session SQLite query.",
        "🚧 **Blocked**: Waiting on approval.",
        "📌 **Milestone**: Phase 2 verified.",
    ]
    negatives = [
        "The host system is running Ubuntu 24.04.",
        "Plan to check disk usage later.",
    ]
    for sample in positives:
        assert watcher._MILESTONE_BUBBLE_RE.match(sample), f"Expected milestone match: {sample!r}"
    for sample in negatives:
        assert not watcher._MILESTONE_BUBBLE_RE.match(sample), f"Unexpected milestone match: {sample!r}"


def test_fast_idle_turn_flushes_unposted_milestone_before_ready_even_when_thoughts_muted(monkeypatch):
    events = []
    outbox = set()

    monkeypatch.setattr(watcher, "_tg_hook", lambda _n, d: d)
    monkeypatch.setattr(watcher, "get_running_sessions", lambda: [{"session": "fast-sess", "engine": "goose", "prompt": "check df"}])
    monkeypatch.setattr(watcher, "capture_pane", lambda _s: "( O)> ")
    monkeypatch.setattr(watcher, "pane_looks_idle_at_followup", lambda _p, engine="": True)
    monkeypatch.setattr(watcher, "_emit_kind_feedback", lambda *a, **k: None)
    monkeypatch.setattr(watcher, "_emit_processing_feedback", lambda *a, **k: None)
    monkeypatch.setattr(watcher, "_transcript_still_writing", lambda _t, _ts: False)
    monkeypatch.setattr(watcher, "_get_telemetry", lambda _s, engine="": {
        "sha": "45be67fc",
        "engine": "goose",
        "user_turns": 1,
        "assistant_turns": 2,
        "last_role": "assistant",
        "last_msg": "Root has 5.3 GB free.",
        "turn_bubbles": [
            "📍 **Plan**: Checking disk usage.",
            "Root has 5.3 GB free.",
        ],
        "mtime": 90.0,
    })
    monkeypatch.setattr("fleet.notify.forward_thinking_enabled", lambda _s: False)
    monkeypatch.setattr("fleet.notify.is_awaiting_initial_prompt", lambda _s: False)
    monkeypatch.setattr("fleet.notify.send_telegram", lambda s, sha, txt, extra=None: events.append(("status", extra.get("footer"), extra.get("disable_notification"), txt)) or 77)
    monkeypatch.setattr(watcher, "_notify_turn", lambda s, tel: events.append(("ready", tel.get("last_msg"))) or True)
    monkeypatch.setattr("fleet.state.outbox_has", lambda _s, eid: eid in outbox)
    monkeypatch.setattr("fleet.state.outbox_record", lambda _s, eid: outbox.add(eid))
    monkeypatch.setattr("fleet.state.turn_already_notified", lambda _s, _t: False)

    state = {}
    # First tick arms idle_since; second tick passes idle_grace and emits Milestone -> Ready
    watcher.watch_turns_once(now=100.0, idle_grace=2.5, state=state, reconcile=False)
    notified = watcher.watch_turns_once(now=103.5, idle_grace=2.5, state=state, reconcile=False)
    # Third tick must not duplicate either card
    watcher.watch_turns_once(now=106.0, idle_grace=2.5, state=state, reconcile=False)

    assert notified == ["fast-sess"]
    assert len(events) == 2
    assert events[0][0] == "status"
    assert events[0][1] == "📍 Milestone"
    assert events[0][2] is True
    assert "Plan" in events[0][3]
    assert events[1] == ("ready", "Root has 5.3 GB free.")


def test_goose_strict_miss_avoids_full_db_fallback_and_cache_fill(tmp_path):
    import sqlite3
    from sessions import reader as sess_reader

    dbp = tmp_path / "sessions.db"
    conn = sqlite3.connect(dbp)
    conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, name TEXT, working_dir TEXT, session_type TEXT, created_at TEXT, updated_at TEXT, model_config_json TEXT, provider_name TEXT, accumulated_input_tokens INTEGER, input_tokens INTEGER, accumulated_output_tokens INTEGER, output_tokens INTEGER, accumulated_cache_read_tokens INTEGER, cache_read_tokens INTEGER, accumulated_total_tokens INTEGER, total_tokens INTEGER, accumulated_cost REAL)")
    conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, content_json TEXT, metadata_json TEXT, created_timestamp INTEGER)")
    conn.commit()
    conn.close()

    sess_reader._GOOSE_SESSIONS_CACHE.clear()
    t0 = time.monotonic()
    got = sess_reader.match_goose_session_for_arouter("brand-new-missing-sess", strict=True, db_path=dbp, records=[])
    dt = time.monotonic() - t0

    assert got is None
    assert dt < 0.1
    assert len(sess_reader._GOOSE_SESSIONS_CACHE) == 0


def test_unbolded_and_emoji_milestones_normalize_to_bold_keyword_and_milestone_footer(monkeypatch):
    sent = []
    monkeypatch.setattr("fleet.notify.send_telegram", lambda s, sha, txt, extra=None: sent.append((txt, extra)) or 88)
    monkeypatch.setattr(watcher, "_emit_kind_feedback", lambda *a, **k: None)
    monkeypatch.setattr("fleet.state.outbox_has", lambda *a, **k: False)
    monkeypatch.setattr("fleet.state.outbox_record", lambda *a, **k: None)
    monkeypatch.setattr("fleet.state.turn_already_notified", lambda *a, **k: False)

    cases = [
        ("📍 Plan: Checking memory.", "**Plan**: Checking memory."),
        ("📍 **Plan**: Checking memory.", "**Plan**: Checking memory."),
        ("**📍 Plan:** Checking memory.", "**Plan**: Checking memory."),
        ("🔍 Finding: Swap usage is 1.5 GiB.", "**Finding**: Swap usage is 1.5 GiB."),
        ("Pivot: Switching approach.", "**Pivot**: Switching approach."),
    ]
    for idx, (raw, expected) in enumerate(cases, 1):
        sent.clear()
        sess_state = {}
        tel = {"sha": "abc12345", "user_turns": idx, "last_role": "assistant", "turn_bubbles": [raw]}
        posted = watcher._emit_plan_status(f"sess-m-{idx}", sess_state, tel, user_prompt="check")
        assert posted is True, f"Failed to post milestone for {raw!r}"
        assert sess_state["last_status_kind"] == "milestone"
        assert sent[0][0] == expected
        assert sent[0][1]["footer"] == "📍 Milestone"
        assert sent[0][1]["disable_notification"] is True


def test_prose_starting_with_plan_without_colon_not_misclassified_as_milestone():
    assert not watcher._MILESTONE_BUBBLE_RE.match("Plan to check memory later.")
    assert not watcher._MILESTONE_BUBBLE_RE.match("**Plan**ing the next step.")


def test_emit_native_thoughts_skips_stale_turn_while_awaiting_resumed_followup(monkeypatch):
    sent = []
    monkeypatch.setattr("fleet.notify.forward_thinking_enabled", lambda _s: True)
    monkeypatch.setattr("fleet.notify.send_telegram", lambda *a, **k: sent.append(a) or 99)
    monkeypatch.setattr("fleet.state.outbox_has", lambda *a, **k: False)
    monkeypatch.setattr("fleet.state.outbox_record", lambda *a, **k: None)
    monkeypatch.setattr("fleet.state.turn_already_notified", lambda *a, **k: False)

    sess_state = {"await_assistant": True, "armed_user_turns": 2}
    stale_tel = {
        "sha": "97a0c300",
        "user_turns": 2,
        "last_msg": "Uptime is 236 days.",
        "turn_thoughts": ["**Assessing Uptime Data**\nOld turn 2 thought."],
    }
    assert watcher._emit_native_thoughts("live-p1", sess_state, stale_tel) is False
    assert sent == []

    # Once Turn 3 arrives in telemetry, new thoughts stream normally
    new_tel = {
        "sha": "97a0c300",
        "user_turns": 3,
        "last_msg": None,
        "turn_thoughts": ["**Reviewing Memory Status**\nFresh turn 3 thought."],
    }
    assert watcher._emit_native_thoughts("live-p1", sess_state, new_tel) is True
    assert len(sent) == 1


def test_emit_native_thoughts_skips_already_notified_completed_turn(monkeypatch):
    sent = []
    monkeypatch.setattr("fleet.notify.forward_thinking_enabled", lambda _s: True)
    monkeypatch.setattr("fleet.notify.send_telegram", lambda *a, **k: sent.append(a) or 99)
    monkeypatch.setattr("fleet.state.outbox_has", lambda *a, **k: False)
    monkeypatch.setattr("fleet.state.turn_already_notified", lambda _s, _t: True)

    tel = {
        "sha": "97a0c300",
        "user_turns": 2,
        "last_msg": "Already delivered answer.",
        "turn_thoughts": ["**Old Thought**\nShould not replay."],
    }
    assert watcher._emit_native_thoughts("live-p1", {}, tel) is False
    assert sent == []


def test_pacer_recipe_includes_plan_finding_and_pivot_milestones():
    from pathlib import Path

    pacer = Path("/root/atools/engines/recipes/pacer.yaml").read_text(encoding="utf-8")
    assert "**Plan**" in pacer
    assert "**Finding**" in pacer
    assert "**Pivot**" in pacer


def test_milestone_quoted_in_user_prompt_is_not_dropped_as_prompt_echo():
    prompt = (
        "First output '📍 Plan: Inspecting host stats in 3 separate steps.' and run uname -r. "
        "Next output '🔍 Finding: Kernel checked, now checking disk.' and run df -h /."
    )
    b0 = "📍 Plan: Inspecting host stats in 3 separate steps."
    b1 = "🔍 Finding: Kernel checked, now checking disk."

    assert watcher._is_prompt_echo(b0, prompt) is False
    assert watcher._is_prompt_echo(b1, prompt) is False
    # Exact full-prompt echo is still filtered
    assert watcher._is_prompt_echo(b0, b0) is True


def test_max_turns_pause_flushes_all_unposted_milestones_including_last(monkeypatch):
    sent = []
    outbox = set()
    monkeypatch.setattr("fleet.notify.send_telegram", lambda s, sha, txt, extra=None: sent.append((txt, extra)) or 91)
    monkeypatch.setattr(watcher, "_emit_kind_feedback", lambda *a, **k: None)
    monkeypatch.setattr("fleet.state.outbox_has", lambda _s, eid: eid in outbox)
    monkeypatch.setattr("fleet.state.outbox_record", lambda _s, eid: outbox.add(eid))
    monkeypatch.setattr("fleet.state.turn_already_notified", lambda _s, _t: False)

    tel = {
        "sha": "6b315e9b",
        "user_turns": 1,
        "last_role": "assistant",
        "last_msg": "I've reached the maximum number of actions I can do without user input. Would you like me to continue?",
        "turn_bubbles": [
            "📍 Plan: Inspecting host stats in 3 separate steps.",
            "🔍 Finding: Kernel checked, now checking disk.",
            "I've reached the maximum number of actions I can do without user input. Would you like me to continue?",
        ],
    }
    sess_state = {}
    posted = watcher._flush_unposted_milestones_before_ready("live-p3", sess_state, tel, user_prompt="check stats")

    assert posted is True
    assert [t for t, _ in sent] == [
        "**Plan**: Inspecting host stats in 3 separate steps.",
        "**Finding**: Kernel checked, now checking disk.",
    ]
    assert all(ex["footer"] == "📍 Milestone" and ex["disable_notification"] is True for _, ex in sent)


def test_audit_markdown_recognizes_unbolded_emoji_milestones():
    from sessions import audit

    assert audit._is_milestone_text("📍 Plan: Inspecting host stats in 3 separate steps.") is True
    assert audit._is_milestone_text("🔍 Finding: Kernel checked, now checking disk.") is True
    assert audit._is_milestone_text("🔄 Pivot: Switching strategy.") is True
    assert audit._parse_milestone_heading_and_body("📍 Plan: Inspecting host stats.") == ("Plan", "Inspecting host stats.")
    assert audit._parse_milestone_heading_and_body("🔍 Finding: Disk at 86%.") == ("Finding", "Disk at 86%.")
    assert audit._parse_milestone_heading_and_body("🔄 Pivot: Using SQLite index.") == ("Pivot", "Using SQLite index.")


def test_audit_milestone_emoji_uses_memo_for_plan():
    from sessions import audit

    assert audit._milestone_emoji("Plan") == "📝"
    assert audit._milestone_emoji("plan") == "📝"
    assert audit._milestone_emoji("Finding") == "📍"
    assert audit._milestone_emoji("Pivot") == "📍"
