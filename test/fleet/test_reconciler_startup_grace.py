import time
from unittest import mock

from fleet.core import reconciler


def test_reconciler_skips_premature_finish_during_startup_grace(tmp_path):
    now = time.time()
    topic_file = tmp_path / "fresh-sess.tg_topic"
    topic_file.write_text("1234\n", encoding="utf-8")
    finished_calls = []

    with (
        mock.patch("fleet.core.reconciler.get_running_sessions", return_value=[]),
        mock.patch("fleet.core.reconciler.list_active_tmux_sessions", return_value=[]),
        mock.patch("fleet.core.reconciler.read_exit_code", return_value=None),
        mock.patch("fleet.notify.purge_deep_level_topics", return_value=[]),
        mock.patch("fleet.notify._session_meta_dir", return_value=tmp_path),
        mock.patch("fleet.notify._topic_path", return_value=topic_file),
        mock.patch("fleet.notify.load_topics_registry", return_value={"topics": {"fresh-sess": {"session": "fresh-sess", "state": "working", "created_at": now - 5.0, "thread_id": 1234}}}),
        mock.patch("fleet.notify.get_topic_record", return_value={"session": "fresh-sess", "state": "working", "created_at": now - 5.0, "thread_id": 1234}),
        mock.patch("fleet.notify.clamp_stale_topic_timestamps", side_effect=lambda _s, r: r),
        mock.patch("fleet.notify.dedicated_topic_id", return_value=1234),
        mock.patch("fleet.notify.notify_session_finished", side_effect=lambda s, **kw: finished_calls.append(s)),
        mock.patch("fleet.notify._topic_ttl_seconds", return_value=0.0),
    ):
        res = reconciler.reconcile_forum_topics(now=now)

    assert finished_calls == []
    assert res["closed"] == []


def test_reconciler_skips_finish_when_tmux_session_is_alive(tmp_path):
    now = time.time()
    topic_file = tmp_path / "live-tmux.tg_topic"
    topic_file.write_text("5678\n", encoding="utf-8")
    finished_calls = []

    with (
        mock.patch("fleet.core.reconciler.get_running_sessions", return_value=[]),
        mock.patch("fleet.core.reconciler._tg_hook", side_effect=lambda _n, d: d),
        mock.patch("fleet.core.reconciler.list_active_tmux_sessions", return_value=["live-tmux"]),
        mock.patch("fleet.core.reconciler.read_exit_code", return_value=None),
        mock.patch("fleet.notify.purge_deep_level_topics", return_value=[]),
        mock.patch("fleet.notify._session_meta_dir", return_value=tmp_path),
        mock.patch("fleet.notify._topic_path", return_value=topic_file),
        mock.patch("fleet.notify.load_topics_registry", return_value={"topics": {"live-tmux": {"session": "live-tmux", "state": "working", "created_at": now - 120.0, "thread_id": 5678}}}),
        mock.patch("fleet.notify.get_topic_record", return_value={"session": "live-tmux", "state": "working", "created_at": now - 120.0, "thread_id": 5678}),
        mock.patch("fleet.notify.notify_session_finished", side_effect=lambda s, **kw: finished_calls.append(s)),
        mock.patch("fleet.notify._topic_ttl_seconds", return_value=0.0),
    ):
        res = reconciler.reconcile_forum_topics(now=now)

    assert finished_calls == []
    assert res["closed"] == []
