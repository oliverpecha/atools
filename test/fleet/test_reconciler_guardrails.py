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
