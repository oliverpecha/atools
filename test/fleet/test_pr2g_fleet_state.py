"""PR 2g unit and compatibility tests for fleet operational state."""

from __future__ import annotations

from router import notify
from router.fleet import state


def test_outbox_and_claims_di(tmp_path):
    meta_fn = lambda: tmp_path
    ev = state.ready_outbox_id({"sha": "abc", "user_turns": 1, "last_msg": "hi"})
    assert not state.outbox_has("s1", ev, meta_dir_fn=meta_fn)
    state.outbox_record("s1", ev, meta_dir_fn=meta_fn)
    assert state.outbox_has("s1", ev, meta_dir_fn=meta_fn)

    assert state.claim_user_prompt("s1", "hello world", meta_dir_fn=meta_fn) is True
    assert state.claim_user_prompt("s1", "hello world", meta_dir_fn=meta_fn) is False
    state.release_user_prompt("s1", "hello world", meta_dir_fn=meta_fn)
    assert state.claim_user_prompt("s1", "hello world", meta_dir_fn=meta_fn) is True


def test_notify_shares_outbox_cache_and_flags(tmp_path, monkeypatch):
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(tmp_path))
    assert notify._OUTBOX_CACHE is state._OUTBOX_CACHE

    notify.set_session_origin("s2", "telegram")
    assert notify.get_session_origin("s2") == "telegram"
    notify.mark_session_killed("s2")
    assert notify.is_session_killed("s2") is True
    notify.clear_session_killed("s2")
    assert notify.is_session_killed("s2") is False
