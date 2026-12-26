"""Regression tests for bugs surfaced during live UAT attestation (e94fcdd)."""

from __future__ import annotations

import io
import json
import urllib.error
from pathlib import Path

from fleet import formatting
from fleet.core import commands, reconciler
from fleet.core.watcher import loop as watcher_loop
from fleet.transports.telegram import api, topic_store, topics


def test_markdown_to_telegram_html_escapes_angle_brackets_in_blockquotes_and_spans() -> None:
    md = (
        "`demo` •\nremoved after letting it go 💨\n\n"
        "> Use `OnceLock<Regex>` or OnceLock<Regex> and as_chunks::<4>()\n"
        "> WAVE3B FAILED | <reason>\n"
        "**bold <tag>** *ital <tag>* ~~strike <tag>~~"
    )
    html = formatting.markdown_to_telegram_html(md)
    assert "<reason>" not in html
    assert "&lt;reason&gt;" in html
    assert "&lt;Regex&gt;" in html
    assert "&lt;4&gt;" in html
    assert "<b>bold &lt;tag&gt;</b>" in html
    assert "<i>ital &lt;tag&gt;</i>" in html
    assert "<s>strike &lt;tag&gt;</s>" in html
    assert "<blockquote>" in html and "</blockquote>" in html


def test_send_telegram_preserves_reply_markup_on_html_parse_fallback(monkeypatch) -> None:
    from fleet import notify as notify_mod

    calls = []

    def fake_post(url, body, headers, timeout=10.0):
        payload = json.loads(body.decode("utf-8"))
        calls.append(payload)
        if len(calls) == 1:
            raise urllib.error.HTTPError(
                url,
                400,
                "Bad Request",
                {},
                io.BytesIO(b'{"ok":false,"error_code":400,"description":"Bad Request: can\'t parse entities"}'),
            )
        return b'{"ok":true,"result":{"message_id":77}}'

    monkeypatch.setattr(notify_mod, "_load_notify_cfg", lambda: {"telegram": {"bot_token": "T", "chat_id": "-1001"}})
    monkeypatch.setattr(notify_mod, "_post", fake_post)
    monkeypatch.setattr(notify_mod, "remember_topic_message", lambda *a, **k: None)
    monkeypatch.setattr(notify_mod, "_notify_fail", lambda *a, **k: None, raising=False)

    kb = [[{"text": "▶️ resume", "callback_data": "reopen:s1:-"}]]
    mid = notify_mod.send_telegram(
        "arouter-fleet",
        "-",
        "bad <tag>",
        extra={"mode": "system", "keyboard": kb},
    )
    assert mid == 77
    assert len(calls) == 2
    assert "parse_mode" not in calls[1]
    assert calls[1]["reply_markup"] == {"inline_keyboard": kb}


def test_delete_telegram_message_prunes_48h_undeletable_and_other_general_files(tmp_path: Path) -> None:
    meta_fn = lambda: tmp_path
    topic_store.remember_topic_message("arouter-fleet", 101, thread_id=0, meta_dir_fn=meta_fn)
    topic_store.remember_topic_message("other-sess", 202, thread_id=0, meta_dir_fn=meta_fn)

    def fake_post(url, body, headers, timeout=8.0):
        raise urllib.error.HTTPError(
            url,
            400,
            "Bad Request",
            {},
            io.BytesIO(b'{"ok":false,"error_code":400,"description":"Bad Request: message can\'t be deleted"}'),
        )

    deleted = topic_store.clear_forum_topic_messages(
        "arouter-fleet",
        cfg={"telegram": {"bot_token": "T", "chat_id": "1"}},
        meta_dir_fn=meta_fn,
        cfg_loader=lambda: {},
        dedicated_topic_id_fn=lambda _s: None,
        delete_messages_fn=lambda ids, cfg=None: api.delete_telegram_messages_ids(
            ids,
            cfg=cfg,
            cfg_loader=lambda: {},
            creds_fn=lambda _c: ("T", "1"),
            post_fn=fake_post,
            delete_single_fn=lambda mid, cfg=None: api.delete_telegram_message(
                mid,
                cfg=cfg,
                cfg_loader=lambda: {},
                creds_fn=lambda _c: ("T", "1"),
                post_fn=fake_post,
            ),
        ),
        load_ephemeral_fn=lambda: [],
        save_ephemeral_fn=lambda _r: None,
    )
    assert deleted == 2
    assert topic_store.load_topic_message_ids("arouter-fleet", meta_dir_fn=meta_fn) == []
    assert topic_store.load_topic_message_ids("other-sess", meta_dir_fn=meta_fn) == []


def test_reopen_purged_topic_creates_fresh_topic_and_respects_reopened_at(tmp_path: Path, monkeypatch) -> None:
    now = 2_000_000_000.0
    old_ts = now - 80_000.0  # >22h ago
    rec = {
        "session": "old-sess",
        "thread_id": 999,
        "state": "working",
        "last_active_at": now,
        "reopened_at": now,
    }
    topic_store.upsert_topic_record("old-sess", meta_dir_fn=lambda: tmp_path, **rec)
    clamped = topic_store.clamp_stale_topic_timestamps(
        "old-sess",
        rec=rec,
        meta_dir_fn=lambda: tmp_path,
        last_activity_fn=lambda _s: old_ts,
    )
    assert clamped["last_active_at"] == now

    # Dead topic on Telegram -> reopen_forum_topic marks purged and skips editForumTopic
    edited = []

    def fake_post(url, body, headers, timeout=10.0):
        raise urllib.error.HTTPError(
            url,
            400,
            "Bad Request",
            {},
            io.BytesIO(b'{"ok":false,"error_code":400,"description":"Bad Request: MESSAGE_THREAD_NOT_FOUND"}'),
        )

    upserted = []
    ok = topics.reopen_forum_topic(
        "old-sess",
        cfg={"telegram": {"bot_token": "T", "chat_id": "1"}},
        transmit_allowed_fn=lambda _s: True,
        dedicated_topic_id_fn=lambda _s: 999,
        get_record_fn=lambda _s: {"thread_id": 999, "state": "closed", "tg_closed": True},
        cfg_loader=lambda: {},
        creds_fn=lambda _c: ("T", "1"),
        post_fn=fake_post,
        sync_topic_file_fn=lambda *a: None,
        upsert_record_fn=lambda s, **kw: upserted.append((s, kw)) or kw,
        update_status_fn=lambda *a, **k: edited.append((a, k)) or True,
    )
    assert ok is False
    assert edited == []
    assert upserted[-1][1]["state"] == "purged"


def test_star_callback_attaches_toggle_keyboard(monkeypatch) -> None:
    sent = []
    state = {"keep": False}

    def fake_set_keep(_s):
        state["keep"] = not state["keep"]
        return True

    monkeypatch.setattr("fleet.notify.set_topic_keep", fake_set_keep)
    monkeypatch.setattr("fleet.notify.get_topic_record", lambda _s: {"keep": state["keep"]})
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: sent.append((a, k)) or True)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: sent.append((a, k)) or True, raising=False)

    assert commands.handle_callback("star:uat2-l1") == "star"
    kb1 = (sent[0][1].get("extra") or {}).get("keyboard")
    assert kb1 == [[{"text": "unstar ☆", "callback_data": "star:uat2-l1"}]]

    assert commands.handle_callback("star:uat2-l1") == "star"
    kb2 = (sent[1][1].get("extra") or {}).get("keyboard")
    assert kb2 == [[{"text": "star ⭐️", "callback_data": "star:uat2-l1"}]]


def test_watcher_flushes_pending_first_prompt_on_idle_session_with_no_ready_body(monkeypatch) -> None:
    flushed = []
    state = {"cursor-wizard": {"pending_followups": ["What is the darkest color in earth"]}}

    monkeypatch.setattr(
        "fleet.core.watcher.get_running_sessions",
        lambda: [{"session": "cursor-wizard", "name": "cursor-wizard", "engine": "cursor"}],
    )
    monkeypatch.setattr("fleet.core.watcher.capture_pane", lambda _s: "→ Plan, search, build anything")
    monkeypatch.setattr(
        "fleet.core.watcher._get_telemetry",
        lambda _s, engine="": {"sha": "abc12345", "last_role": "", "last_msg": "", "turn": 0},
    )
    monkeypatch.setattr("fleet.core.watcher.pane_looks_idle_at_followup", lambda *a, **k: True)
    monkeypatch.setattr("fleet.core.watcher._busy_tick", lambda *a, **k: None)

    def fake_hook(name, default):
        if name == "_flush_pending_followup":
            return lambda s, st, sha="": flushed.append((s, list(st.get("pending_followups") or []))) or True
        if name == "_get_telemetry":
            return lambda _s, engine="": {"sha": "abc12345", "last_role": "", "last_msg": "", "turn": 0}
        return default

    monkeypatch.setattr("fleet.core.watcher._tg_hook", fake_hook)

    watcher_loop.watch_turns_once(now=1000.0, idle_grace=0.0, state=state, reconcile=False)
    assert flushed == [("cursor-wizard", ["What is the darkest color in earth"])]


def test_chunk_text_balances_code_fences_across_chunks() -> None:
    code_body = "\n".join(
        [
            "from __future__ import annotations",
            "class Demo:",
            "    def __init__(self) -> None:",
            "        self.x = 1",
        ]
        + [f"    # padding line {i:03d} " + ("x" * 60) for i in range(45)]
    )
    md = f"Intro text.\n\n```python\n{code_body}\n```\n\nOutro with `__init__`."
    chunks = formatting.chunk_text(md, max_chars=1200)
    assert len(chunks) >= 2
    for ch in chunks:
        fence_lines = [ln for ln in ch.splitlines() if ln.lstrip().startswith("```")]
        assert len(fence_lines) % 2 == 0, f"Unbalanced fences in chunk: {ch[:120]}"
        html = formatting.markdown_to_telegram_html(ch)
        assert "<b>future</b>" not in html
        assert "<b>init</b>" not in html


def test_collect_turn_attachments_honors_inline_tg_attach_directive_only(tmp_path: Path, monkeypatch) -> None:
    from fleet.transports.telegram import attachments

    monkeypatch.delenv("ATOOLS_TG_AUTO_ATTACH_PATHS", raising=False)
    report = tmp_path / "uat8_report.txt"
    report.write_text("line1\nline2\nline3\n", encoding="utf-8")
    prose_only = tmp_path / "hostname.txt"
    prose_only.write_text("MochiClaw\n", encoding="utf-8")

    text = (
        f"Summary written and mentioned {prose_only} in prose only.\n\n"
        f".tg_attach {report}\n"
    )
    files = attachments.collect_turn_attachments("uat8-sess", text, meta_dir_fn=lambda: tmp_path)
    assert files == [report.resolve()]


def test_kill_countdown_uses_abort_button_and_abort_cancels_kill(monkeypatch) -> None:
    from fleet import notify as notify_mod

    sent_kill = []
    monkeypatch.setattr(notify_mod, "mark_session_killed", lambda _s: None)
    monkeypatch.setattr(notify_mod, "upsert_topic_record", lambda *a, **k: None)
    monkeypatch.setattr(notify_mod, "update_forum_topic_status", lambda *a, **k: True)
    monkeypatch.setattr(notify_mod, "_ensure_autoclose_ticker", lambda: None)
    monkeypatch.setattr(
        notify_mod,
        "send_telegram",
        lambda *a, **k: sent_kill.append((a, k)) or 901,
    )

    ok = notify_mod.begin_telegram_kill("uat9-sess", sha="64e83bdd")
    assert ok is True
    kb = sent_kill[0][1]["extra"]["keyboard"]
    assert kb == [[{"text": "✋ abort", "callback_data": "abort:uat9-sess"}]]

    cancelled = []
    sent_abort = []
    monkeypatch.setattr(notify_mod, "get_topic_record", lambda _s: {"state": "killed", "close_kind": "kill"})
    monkeypatch.setattr(notify_mod, "cancel_kill_autoclose", lambda s: cancelled.append(s))
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: sent_abort.append((a, k)) or 902)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: sent_abort.append((a, k)) or 902, raising=False)

    res = commands.handle_callback("abort:uat9-sess")
    assert res == "abort"
    assert cancelled == ["uat9-sess"]
    assert "Aborted topic removal" in sent_abort[0][0][2]
    assert "Resumed" not in sent_abort[0][0][2]


# --- Wave 1 (7c27e0c UAT v2.0) regression tests ---


def test_kill_autoclose_keyboard_emits_abort_on_ticks() -> None:
    from fleet.transports.telegram.keyboards import build_kill_autoclose_keyboard

    kb = build_kill_autoclose_keyboard("sess-kill-1", "deadbeef")
    assert kb == [[{"text": "✋ abort", "callback_data": "abort:sess-kill-1"}]]


def test_reopen_and_edit_topic_skip_redundant_http_400(tmp_path: Path) -> None:
    from fleet.transports.telegram import topic_store, topics

    posted = []

    def fake_post(url, body, headers, timeout=10.0):
        posted.append((url, body))
        return b'{"ok":true,"result":true}'

    tfile = tmp_path / "s-dedupe.tg_topic"
    tfile.write_text("555\n", encoding="utf-8")
    topic_store.upsert_topic_record(
        "s-dedupe",
        meta_dir_fn=lambda: tmp_path,
        thread_id=555,
        state="closed",
        last_topic_name="",
        last_topic_icon="",
    )

    ok1 = topics.update_forum_topic_status(
        "s-dedupe",
        icon="✅",
        suffix="ready",
        cfg={"telegram": {"bot_token": "T", "chat_id": "1"}},
        dedicated_topic_id_fn=lambda _s: 555,
        topic_path_fn=lambda _s: tfile,
        cfg_loader=lambda: {},
        creds_fn=lambda _c: ("T", "1"),
        topic_title_fn=lambda s, i, suf: f"{s} · {suf}",
        custom_emoji_id_fn=lambda _i, _c: "",
        get_record_fn=lambda s: topic_store.get_topic_record(s, meta_dir_fn=lambda: tmp_path),
        upsert_record_fn=lambda s, **kw: topic_store.upsert_topic_record(s, meta_dir_fn=lambda: tmp_path, **kw),
        post_fn=fake_post,
    )
    assert ok1 is True
    assert len(posted) == 1

    ok2 = topics.update_forum_topic_status(
        "s-dedupe",
        icon="✅",
        suffix="ready",
        cfg={"telegram": {"bot_token": "T", "chat_id": "1"}},
        dedicated_topic_id_fn=lambda _s: 555,
        topic_path_fn=lambda _s: tfile,
        cfg_loader=lambda: {},
        creds_fn=lambda _c: ("T", "1"),
        topic_title_fn=lambda s, i, suf: f"{s} · {suf}",
        custom_emoji_id_fn=lambda _i, _c: "",
        get_record_fn=lambda s: topic_store.get_topic_record(s, meta_dir_fn=lambda: tmp_path),
        upsert_record_fn=lambda s, **kw: topic_store.upsert_topic_record(s, meta_dir_fn=lambda: tmp_path, **kw),
        post_fn=fake_post,
    )
    assert ok2 is True
    assert len(posted) == 1

    reopen_posted = []
    ok3 = topics.reopen_forum_topic(
        "s-dedupe",
        cfg={"telegram": {"bot_token": "T", "chat_id": "1"}},
        transmit_allowed_fn=lambda _s: True,
        dedicated_topic_id_fn=lambda _s: 555,
        get_record_fn=lambda s: topic_store.get_topic_record(s, meta_dir_fn=lambda: tmp_path),
        cfg_loader=lambda: {},
        creds_fn=lambda _c: ("T", "1"),
        post_fn=lambda u, *a, **k: reopen_posted.append(u) or b'{"ok":true}',
        sync_topic_file_fn=lambda *a: None,
        upsert_record_fn=lambda s, **kw: topic_store.upsert_topic_record(s, meta_dir_fn=lambda: tmp_path, **kw),
        update_status_fn=lambda *a, **k: True,
    )
    assert ok3 is True
    assert reopen_posted == []


def test_abort_letgo_emits_finished_topic_controls(monkeypatch) -> None:
    from fleet.core import commands

    sent = []
    monkeypatch.setattr("fleet.notify.get_topic_record", lambda _s: {"state": "letting_go", "close_kind": "letgo", "keep": False})
    monkeypatch.setattr("fleet.notify.cancel_let_go_autoclose", lambda _s: None)
    monkeypatch.setattr(commands, "_tg_hook", lambda name, default: (lambda s, sha, body, extra=None: sent.append((s, body, extra))) if name == "_send_telegram" else default)

    assert commands.handle_callback("abort:fin-sess") == "abort"
    assert len(sent) == 1
    _s, body, extra = sent[0]
    assert "Aborted let-go" in body
    assert extra["mode"] == "status"
    assert extra["keyboard"] == [[
        {"text": "star ⭐️", "callback_data": "star:fin-sess"},
        {"text": "let go 💨", "callback_data": "letgo:fin-sess"},
    ]]


def test_sessions_ui_includes_l2_in_inactive_and_edits_in_place(tmp_path: Path, monkeypatch) -> None:
    from fleet.core import commands
    from fleet.transports.telegram import ephemeral

    hist = [
        {"uuid": "aaaa1111bbbb2222", "label": "uatL1-1726-L2", "tier": "cheap", "query": "subtask 1"},
        {"uuid": "cccc3333dddd4444", "label": "uatL1-1726-L2", "tier": "cheap", "query": "subtask 2"},
        {"uuid": "eeee5555ffff6666", "label": "uatA-1726", "tier": "cheap", "query": "main task"},
    ]
    monkeypatch.setattr("sessions.cli.get_all_history_records", lambda limit=None, strict=False: hist)
    monkeypatch.setattr(commands, "_tg_hook", lambda name, default: (lambda: []) if name == "get_running_sessions" else default)
    monkeypatch.setattr(commands, "_sessions_topic_meta", lambda s, sha="": {"thread_id": 0, "open": False, "sha": sha})

    cat = commands._sessions_catalog()
    labels = [(x["session"], x["full_id"], x["is_sub"]) for x in cat["history"]]
    assert ("uatL1-1726-L2", "aaaa1111bbbb2222", True) in labels
    assert ("uatL1-1726-L2", "cccc3333dddd4444", True) in labels
    assert ("uatA-1726", "eeee5555ffff6666", False) in labels

    monkeypatch.setattr("fleet.state.session_meta_dir", lambda: tmp_path)
    now0 = 1_700_000_000.0
    ephemeral.register_ephemeral_bar(
        888,
        base_text="old",
        total_s=60.0,
        kind="panel",
        now=now0,
        meta_dir_fn=lambda: tmp_path,
    )
    ephemeral.register_ephemeral_bar(
        888,
        base_text="new",
        total_s=60.0,
        kind="panel",
        now=now0 + 25.0,
        preserve_deadline=True,
        meta_dir_fn=lambda: tmp_path,
    )
    rows = ephemeral.load_ephemeral_messages(meta_dir_fn=lambda: tmp_path)
    assert rows[0]["delete_at"] == now0 + 60.0
    assert rows[0]["bar_text"] == "new"


def test_watcher_outbox_prevents_restart_vibing_drift_and_goose_boot_scrape(tmp_path: Path, monkeypatch) -> None:
    from fleet.core import watcher
    from fleet import state as fleet_state

    monkeypatch.setattr("fleet.state.session_meta_dir", lambda: tmp_path)
    tel = {"sha": "abc12345", "last_role": "assistant", "last_msg": "Madrid", "user_turns": 1, "mtime": 100.0}
    rid = fleet_state.ready_outbox_id(tel)
    fleet_state.outbox_record("uatB-1726", rid)

    phase_calls = []
    monkeypatch.setattr(watcher, "_tg_hook", lambda name, default: {
        "reconcile_forum_topics": lambda **k: None,
        "get_running_sessions": lambda: [{"session": "uatB-1726", "engine": "goose", "prompt": "Capital of Spain?"}],
        "capture_pane": lambda _s: "Madrid\nCost: $0.001 USD (100 tokens: in 90, out 10)\n> Enter to send",
        "_get_telemetry": lambda _s, engine="": dict(tel),
        "_set_topic_phase": lambda s, st, i, suf: phase_calls.append((s, i, suf)) or True,
        "_notify_turn": lambda *a, **k: True,
        "_flush_pending_followup": lambda *a, **k: False,
        "_hydrate_pending": lambda *a, **k: None,
    }.get(name, default))

    fresh_state = {}
    notified = watcher.watch_turns_once(now=200.0, idle_grace=2.5, state=fresh_state, reconcile=False)
    assert notified == []
    assert phase_calls == []
    assert fresh_state["uatB-1726"]["topic_phase"] == "✅|ready"


def test_pattern_c_destructive_confirm_standardized(monkeypatch) -> None:
    from fleet.core import commands
    from fleet.transports.telegram.taxonomy import CATEGORY_POLICIES, MessageCategory

    pol = CATEGORY_POLICIES[MessageCategory.DESTRUCTIVE_CONFIRM]
    assert pol.default_ttl_s == 15.0
    assert pol.ephemeral_kind == "countdown"

    calls = []
    monkeypatch.setattr(
        "fleet.core.commands.callbacks_wizard.present_destructive_confirm",
        lambda **kw: calls.append(kw) or 901,
    )
    assert commands.handle_callback("kill:demo-sess") == "kill_confirm_prompt"
    assert commands.handle_callback("letgo:demo-sess") == "letgo_confirm_prompt"
    assert commands.handle_callback("fleetopt:clear_confirm", message_id=10) == "fleetopt:clear_confirm"
    assert commands.handle_callback("fleetopt:remove_inactive_confirm", message_id=11) == "fleetopt:remove_inactive_confirm"
    assert commands.handle_callback("fleetopt:remove_all_confirm", message_id=12) == "fleetopt:remove_all_confirm"
    assert [c["confirm_callback"] for c in calls] == [
        "kill_confirm:demo-sess",
        "letgo_confirm:demo-sess",
        "fleetopt:clear",
        "fleetopt:remove_inactive",
        "fleetopt:remove_all",
    ]


def test_reopen_l2_sets_manual_attach_before_create_and_state_reopened(monkeypatch) -> None:
    from fleet import notify as notify_mod
    from fleet.core.commands.sessions_ui import reopen_session_topic

    events = []
    monkeypatch.setattr(notify_mod, "cancel_kill_autoclose", lambda s: None)
    monkeypatch.setattr(notify_mod, "get_topic_record", lambda s: {})
    monkeypatch.setattr(
        notify_mod,
        "upsert_topic_record",
        lambda s, **kw: events.append(("upsert", s, kw.get("state"), kw.get("manual_attach"))) or {},
    )
    monkeypatch.setattr(
        notify_mod,
        "get_or_create_forum_topic",
        lambda s, icon="⏳", suffix="vibing": events.append(("create", s, icon, suffix)) or 777,
    )
    monkeypatch.setattr(notify_mod, "update_forum_topic_status", lambda *a, **k: True)
    monkeypatch.setattr(notify_mod, "session_user_and_ready_excerpts", lambda s: ("req", "ans"))
    monkeypatch.setattr("fleet.core.commands._send_telegram", lambda *a, **k: 1)
    monkeypatch.setattr("fleet.core.commands.bump_general_guide", lambda: None)

    tid = reopen_session_topic("uat-10-l2", sha="abcd1234", full_id="abcd12345678")
    assert tid == 777
    assert events[0] == ("upsert", "uat-10-l2", "reopened", True)
    assert events[1] == ("create", "uat-10-l2", "🔄", "Reopened")


def test_sessions_callbacks_reset_timer(monkeypatch) -> None:
    from fleet.core import commands

    recorded = []
    monkeypatch.setattr("fleet.notify.is_sessions_panel_message", lambda mid: True)
    monkeypatch.setattr(
        commands,
        "send_sessions_card",
        lambda **kw: recorded.append(kw) or "sessions: 1",
    )
    for cb in ("sessions:active", "sessions:inactive", "sessions:next", "sessions:prev"):
        commands.handle_callback(cb, message_id=55)
    assert len(recorded) == 4
    assert all(r.get("preserve_timer") is False for r in recorded)


def test_pattern_c_auto_executes_on_timeout_and_cancel_stops_it(tmp_path: Path) -> None:
    from fleet.transports.telegram import ephemeral

    fired = []
    deleted = []
    now0 = 1_700_000_000.0
    ephemeral.register_ephemeral_bar(
        501,
        base_text="Kill demo?",
        total_s=15.0,
        kind="countdown",
        now=now0,
        on_timeout_callback="kill_confirm:demo",
        meta_dir_fn=lambda: tmp_path,
    )
    ephemeral.finalize_ephemeral_messages(
        now=now0 + 16.0,
        meta_dir_fn=lambda: tmp_path,
        react_fn=lambda *a, **k: True,
        delete_fn=lambda mid: deleted.append(mid) or True,
        on_timeout_fn=lambda cb, mid: fired.append((cb, mid)),
    )
    assert deleted == [501]
    assert fired == [("kill_confirm:demo", 501)]

    # Cancelling unregisters before timeout -> callback never fires
    fired.clear()
    ephemeral.register_ephemeral_bar(
        502,
        base_text="Kill demo2?",
        total_s=15.0,
        kind="countdown",
        now=now0,
        on_timeout_callback="kill_confirm:demo2",
        meta_dir_fn=lambda: tmp_path,
    )
    assert ephemeral.unregister_ephemeral_message(502, meta_dir_fn=lambda: tmp_path) is True
    ephemeral.finalize_ephemeral_messages(
        now=now0 + 16.0,
        meta_dir_fn=lambda: tmp_path,
        react_fn=lambda *a, **k: True,
        delete_fn=lambda mid: True,
        on_timeout_fn=lambda cb, mid: fired.append((cb, mid)),
    )
    assert fired == []


def test_execute_confirmed_kill_posts_general_recap(monkeypatch) -> None:
    from fleet import notify as notify_mod
    from fleet.notify import autoclose

    called = []
    monkeypatch.setattr(notify_mod, "mark_session_killed", lambda s: called.append(("mark", s)))
    monkeypatch.setattr(notify_mod, "get_topic_record", lambda s: {"sha": "abc12345"})
    monkeypatch.setattr(notify_mod, "delete_forum_topic", lambda s: called.append(("del", s)))
    monkeypatch.setattr(autoclose, "notify_topic_closed_from_kill", lambda s, sha="-": called.append(("recap", s, sha)) or True)
    monkeypatch.setattr(autoclose, "_bump_general_guide_safe", lambda: called.append(("bump",)))

    assert autoclose.execute_confirmed_kill("uat-06_dup-1106") is True
    assert ("recap", "uat-06_dup-1106", "abc12345") in called
    assert ("bump",) not in called


def test_sessions_catalog_does_not_hide_same_day_goose_history_and_buttons_ascending(monkeypatch) -> None:
    from fleet.core import commands

    running = [
        {"session": "uat-07_A", "id": "aaaa111122223333", "engine_session_id": "20261212_2", "tier": "cheap", "elapsed": "1m", "prompt": "p1"},
        {"session": "uat-07_B", "id": "bbbb111122223333", "engine_session_id": "20261212_3", "tier": "cheap", "elapsed": "1m", "prompt": "p2"},
    ]
    hist = [
        {"uuid": "398ed3eb2a37477a", "canonical_id": "398ed3eb2a37477a", "engine_session_id": "20261212_1", "label": "uat-06_dup-1106", "tier": "cheap", "query": "Count 1..15"},
        {"uuid": "aaaa111122223333", "canonical_id": "aaaa111122223333", "engine_session_id": "20261212_2", "label": "uat-07_A", "tier": "cheap", "query": "p1"},
    ]
    monkeypatch.setattr("sessions.cli.get_all_history_records", lambda limit=None, strict=False: hist)
    monkeypatch.setattr(commands, "_tg_hook", lambda name, default: (lambda: running) if name == "get_running_sessions" else default)
    monkeypatch.setattr(commands, "_sessions_topic_meta", lambda s, sha="": {"thread_id": 0, "open": False, "sha": sha})

    cat = commands._sessions_catalog()
    hist_labels = [x["session"] for x in cat["history"]]
    assert hist_labels == ["uat-06_dup-1106"]

    panels = commands.format_sessions_panels(catalog=cat, view="active")
    kb = panels[0][1]
    assert [b["text"] for b in kb[0]] == ["1", "2"]


def test_reopen_purged_topic_clears_stale_thread_id_before_create(monkeypatch) -> None:
    from fleet import notify as notify_mod
    from fleet.core import commands

    upserts = []
    monkeypatch.setattr(notify_mod, "cancel_kill_autoclose", lambda s: None)
    monkeypatch.setattr(
        notify_mod,
        "get_topic_record",
        lambda s: {"session": s, "thread_id": 11301, "state": "purged", "sha": "abc12345"},
    )
    monkeypatch.setattr(
        notify_mod,
        "upsert_topic_record",
        lambda s, **kw: upserts.append((s, dict(kw))) or kw,
    )
    monkeypatch.setattr(notify_mod, "get_or_create_forum_topic", lambda s, **kw: 22402)
    monkeypatch.setattr(notify_mod, "update_forum_topic_status", lambda *a, **k: True)
    monkeypatch.setattr(notify_mod, "session_user_and_ready_excerpts", lambda s: ("hi", "hello"))
    monkeypatch.setattr(commands, "_tg_hook", lambda name, default: (lambda *a, **k: True) if name == "_send_telegram" else default)
    monkeypatch.setattr(commands, "_sessions_topic_meta", lambda s, sha="": {"session": s, "thread_id": 22402, "open": True, "sha": sha})
    monkeypatch.setattr(commands, "_topic_deeplink", lambda tid: f"https://t.me/c/123/{tid}")

    from fleet.core.commands import sessions_ui

    tid = sessions_ui.reopen_session_topic("uat-06_dup-1423", sha="abc12345")
    assert tid == 22402
    assert upserts[0][1].get("thread_id") == 0
    assert upserts[-1][1].get("thread_id") == 22402


def test_handle_approval_callback_goose_radio_menu(monkeypatch) -> None:
    from fleet.core import commands

    sent = []
    goose_pane = (
        "Tool approval request\n"
        "◆  Goose would like to call the above tool, do you allow?\n"
        "│  ● Allow (Allow the tool call once)\n"
        "│  ○ Always Allow\n"
        "│  ○ Deny\n"
    )
    monkeypatch.setattr(commands, "capture_pane", lambda s: goose_pane)
    monkeypatch.setattr(commands, "_followup_composer_visible", lambda p: False)
    monkeypatch.setattr(commands, "_approval_overlay_live", lambda p: True)
    monkeypatch.setattr(commands, "_tmux_send_hex", lambda s, h: sent.append(list(h)) or True)
    monkeypatch.setattr(commands, "_tg_hook", lambda name, default: (lambda *a, **k: True) if name == "_send_telegram" else default)

    assert commands.handle_approval_callback("sess-g", "y") == "approval:y"
    assert sent == [["0d"]]
    sent.clear()
    assert commands.handle_approval_callback("sess-g", "n") == "approval:n"
    assert sent == [["1b", "5b", "42"], ["1b", "5b", "42"], ["0d"]]


def test_build_max_turns_keyboard_two_row_layout() -> None:
    from fleet.transports.telegram.keyboards import build_max_turns_keyboard

    kb = build_max_turns_keyboard("sess-cap", "deadbeef")
    assert len(kb) == 2
    assert len(kb[0]) == 1 and "Continue" in kb[0][0]["text"]
    assert [b["callback_data"].split(":")[0] for b in kb[1]] == ["log", "kill"]


def test_update_forum_topic_status_preserves_reopened_state(tmp_path) -> None:
    from fleet.transports.telegram import topic_store, topics

    meta_dir = lambda: tmp_path
    topic_store.upsert_topic_record("sess-reopen", meta_dir_fn=meta_dir, thread_id=555, state="reopened")
    ok = topics.update_forum_topic_status(
        "sess-reopen",
        icon="🔄",
        suffix="Reopened",
        cfg={"telegram": {"bot_token": "T", "chat_id": "-1001"}},
        dedicated_topic_id_fn=lambda s: 555,
        topic_path_fn=lambda s: tmp_path / f"{s}.tg_topic",
        cfg_loader=lambda: {"telegram": {"bot_token": "T", "chat_id": "-1001"}},
        creds_fn=lambda c: ("T", "-1001"),
        topic_title_fn=lambda s, i, suf: f"{s} · {suf}",
        custom_emoji_id_fn=lambda i, c: "emoji-reopen",
        get_record_fn=lambda s: topic_store.get_topic_record(s, meta_dir_fn=meta_dir),
        upsert_record_fn=lambda s, **kw: topic_store.upsert_topic_record(s, meta_dir_fn=meta_dir, **kw),
        post_fn=lambda *a, **k: b'{"ok":true}',
    )
    assert ok is True
    rec = topic_store.get_topic_record("sess-reopen", meta_dir_fn=meta_dir) or {}
    assert rec.get("state") == "reopened"


def test_extract_explicit_attach_accepts_missing_leading_dot(tmp_path) -> None:
    from fleet.transports.telegram.attachments import extract_explicit_attach_directives

    f = tmp_path / "sample.txt"
    f.write_text("hello", encoding="utf-8")
    assert extract_explicit_attach_directives(f"tg_attach {f}") == [f]
    assert extract_explicit_attach_directives(f".tg_attach {f}") == [f]


def test_busy_tick_preserves_approval_status_while_overlay_live(monkeypatch) -> None:
    from fleet.core import watcher

    calls = []
    monkeypatch.setattr(watcher, "_pane_since_prompt", lambda p, u: p)
    monkeypatch.setattr(watcher, "_emit_approval_status", lambda *a, **k: False)
    monkeypatch.setattr(watcher, "_emit_question_status", lambda *a, **k: False)
    monkeypatch.setattr(watcher, "_emit_native_thoughts", lambda *a, **k: False)
    monkeypatch.setattr(watcher, "_emit_plan_status", lambda *a, **k: False)
    monkeypatch.setattr(watcher, "_approval_overlay_live", lambda p: True)
    monkeypatch.setattr(watcher, "_question_overlay_live", lambda p: False)
    monkeypatch.setattr(watcher, "_emit_kind_feedback", lambda s, st, ts, k: calls.append(("kind", k)))
    monkeypatch.setattr(watcher, "_emit_processing_feedback", lambda s, st, ts: calls.append(("proc", "vibing")))

    st = {"topic_ready": True, "last_status_kind": "approval"}
    watcher._busy_tick("sess-appr", st, {}, "Tool approval request", "hi", 100.0)
    assert calls == [("kind", "approval")]


def test_sessions_catalog_keeps_l2_pod_on_shared_engine_session_id(monkeypatch) -> None:
    from fleet.core import commands

    monkeypatch.setattr(
        commands,
        "get_running_sessions",
        lambda: [{"session": "uat-07_A", "chat_id": "20261213_1", "canonical_id": "aaaa1111aaaa1111"}],
    )
    monkeypatch.setattr(
        commands,
        "_sessions_topic_meta",
        lambda name, sha: {"sha": sha or "-", "thread_id": 0, "open": False},
    )
    import importlib
    _hist_mod = importlib.import_module("sessions.cli")

    monkeypatch.setattr(
        _hist_mod,
        "get_all_history_records",
        lambda **k: [
            {
                "label": "uat-10-L2",
                "uuid": "bbbb2222",
                "canonical_id": "bbbb2222bbbb2222",
                "engine_session_id": "20261213_1",
                "execution_class": "L2",
                "status": "completed",
            }
        ],
    )
    cat = commands._sessions_catalog()
    hist_labels = [x["session"] for x in cat["history"]]
    assert "uat-10-L2" in hist_labels


def test_remove_all_topics_kills_active_sessions(monkeypatch) -> None:
    from fleet.core import commands
    import fleet.notify as notify_mod

    killed = []
    monkeypatch.setattr(
        notify_mod,
        "load_topics_registry",
        lambda: {"topics": {"sess-live": {"thread_id": 42, "session": "sess-live", "sha": "abcd1234"}}},
    )
    monkeypatch.setattr(notify_mod, "delete_all_forum_topics", lambda include_kept=True: [42])
    monkeypatch.setattr(notify_mod, "session_user_and_ready_excerpts", lambda s: ("u", "r"))
    import fleet as fleet_mod
    monkeypatch.setattr(commands, "list_active_tmux_sessions", lambda: ["sess-live"])
    monkeypatch.setattr(commands, "kill_session", lambda s: killed.append(s) or True)
    monkeypatch.setattr(fleet_mod, "list_active_tmux_sessions", lambda: ["sess-live"], raising=False)
    monkeypatch.setattr(fleet_mod, "kill_session", lambda s: killed.append(s) or True, raising=False)
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: 1)
    monkeypatch.setattr(commands, "bump_general_guide", lambda: 1)

    res = commands.handle_slash("remove_all_topics", "")
    assert res == "remove_all_topics: 1"
    assert killed == ["sess-live"]


def test_e2e_reopen_followup_never_flips_back_to_reopened(tmp_path, monkeypatch) -> None:
    """End-to-end sequence invariant: manual reopen -> follow-up -> resume -> announce -> bind -> reconcile -> idle restart."""
    from fleet.core import commands as cmd_mod
    from fleet.core import reconciler
    from fleet.core.commands import followups, sessions_ui
    from fleet.notify import telegram_ops
    from fleet.transports.telegram import topic_store
    import fleet.notify as notify_mod

    meta_dir = tmp_path / "meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ATOOLS_SESSIONS_ROOT", str(tmp_path / "sessions"))
    monkeypatch.setenv("ATOOLS_SESSION_DIR", str(meta_dir))
    monkeypatch.setattr(notify_mod, "_session_meta_dir", lambda: meta_dir)
    monkeypatch.setattr("fleet.state.session_meta_dir", lambda: meta_dir)

    phase_edits: list[tuple[str, str, str]] = []
    sent_cards: list[tuple[str, str, dict]] = []

    def fake_get_or_create(sess, icon="", suffix=""):
        topic_store.upsert_topic_record(sess, meta_dir_fn=lambda: meta_dir, thread_id=9001)
        (meta_dir / f"{sess}.tg_topic").write_text("9001\n", encoding="utf-8")
        phase_edits.append(("create", icon, suffix))
        return 9001

    def fake_update_status(sess, icon="", suffix="", cfg=None):
        phase_edits.append(("edit", icon, suffix))
        return True

    monkeypatch.setattr(notify_mod, "telegram_transmit_allowed", lambda _s: True)
    monkeypatch.setattr(notify_mod, "get_or_create_forum_topic", fake_get_or_create)
    monkeypatch.setattr(notify_mod, "update_forum_topic_status", fake_update_status)
    monkeypatch.setattr(notify_mod, "dedicated_topic_id", lambda s: 9001 if (meta_dir / f"{s}.tg_topic").is_file() else None)
    monkeypatch.setattr(notify_mod, "session_user_and_ready_excerpts", lambda s: ("Name the 3 colors", "Red, yellow, red."))
    monkeypatch.setattr(notify_mod, "cancel_kill_autoclose", lambda _s: None)
    monkeypatch.setattr(notify_mod, "react_to_message", lambda *a, **k: True)
    monkeypatch.setattr(notify_mod, "send_chat_action", lambda *a, **k: True)
    monkeypatch.setattr(notify_mod, "_load_params_meta_for_card", lambda _s: {"id": "bed4b46d503342ae9865d9de2b032a27"})
    monkeypatch.setattr(notify_mod, "send_telegram", lambda s, sha, txt, extra=None: sent_cards.append((s, txt, dict(extra or {}))) or 101)
    monkeypatch.setattr(cmd_mod, "_send_telegram", lambda s, sha, txt, extra=None: sent_cards.append((s, txt, dict(extra or {}))) or 101)
    monkeypatch.setattr(cmd_mod, "_send_open_topic_banner", lambda *a, **k: True)
    monkeypatch.setattr(cmd_mod, "bump_general_guide", lambda *a, **k: True)
    monkeypatch.setattr(cmd_mod, "_session_alive_for_inject", lambda _s: False)
    monkeypatch.setattr(cmd_mod, "list_active_tmux_sessions", lambda: [])

    sess = "tg-pennies-e2e-synthetic"
    full_id = "bed4b46d503342ae9865d9de2b032a27"

    # 1. Manual reopen from /sessions Inactive -> should show Reopened
    tid = sessions_ui.reopen_session_topic(sess, sha=full_id[:8], full_id=full_id)
    assert tid == 9001
    assert any(suf == "Reopened" for _, _, suf in phase_edits)
    rec_reopened = notify_mod.get_topic_record(sess) or {}
    assert rec_reopened.get("state") == "reopened"

    phase_edits.clear()
    sent_cards.clear()

    # 2. User sends follow-up -> spawn_resume_reply triggers announce_session_started inside child
    def fake_spawn(target, text, full_id=None, resume_label=""):
        assert resume_label == sess
        telegram_ops.announce_session_started(sess, text, resumed_from=full_id or "")
        return True

    monkeypatch.setattr(cmd_mod, "spawn_resume_reply", fake_spawn)
    import router.fleet as rf_mod
    monkeypatch.setattr(rf_mod, "spawn_resume_reply", fake_spawn)
    monkeypatch.setattr(rf_mod, "_get_telemetry", lambda _s: {})
    res = followups.handle_swipe_reply(sess, full_id[:8], "What was my last prompt?", message_id=555)
    assert res == "resume"

    # 3. Reconciler tick while live -> must not emit Reopened
    monkeypatch.setattr(reconciler, "get_running_sessions", lambda: [{"session": sess, "sha": full_id[:8], "full_id": full_id, "resumed_from": full_id}])
    reconciler.reconcile_forum_topics(now=1000.0, state={})

    # Invariant: ZERO Reopened edits after follow-up; vibing transition present; no bogus VPS card
    assert all(suf != "Reopened" for _, _, suf in phase_edits), f"Unexpected Reopened flip: {phase_edits}"
    assert any(suf == "vibing" for _, _, suf in phase_edits), f"Missing vibing transition: {phase_edits}"
    assert not any("VPS" in txt for _, txt, _ in sent_cards), f"Unexpected VPS card: {sent_cards}"

    # Verify non-hex session label does not corrupt sha/full_id on bind_resumed_topic
    rec_after = notify_mod.get_topic_record(sess) or {}
    assert rec_after.get("sha") == full_id[:8]
    assert rec_after.get("full_id") == full_id
    assert rec_after.get("last_user_prompt") == "What was my last prompt?"
    notify_mod.bind_resumed_topic(sess, sess)
    rec_after2 = notify_mod.get_topic_record(sess) or {}
    assert rec_after2.get("sha") == full_id[:8], f"sha corrupted by session label: {rec_after2}"
    assert rec_after2.get("full_id") == full_id, f"full_id corrupted by session label: {rec_after2}"


def test_edit_message_text_retries_once_on_timeout() -> None:
    from fleet.transports.telegram import api

    calls: list[float] = []

    def flaky_post(url, body, headers, timeout=5.0):
        calls.append(timeout)
        if len(calls) == 1:
            raise TimeoutError("The read operation timed out")
        return b"{\"ok\":true}"

    ok = api.edit_telegram_message(
        12345,
        "hello",
        cfg={"telegram": {"bot_token": "T", "chat_id": "-1001"}},
        cfg_loader=lambda: {"telegram": {"bot_token": "T", "chat_id": "-1001"}},
        creds_fn=lambda _c: ("T", "-1001"),
        md_to_html_fn=lambda s: s,
        post_fn=flaky_post,
    )
    assert ok is True
    assert calls == [10.0, 10.0]


def test_mirror_user_turn_skips_system_reminder(monkeypatch) -> None:
    from fleet.notify import dispatch
    import fleet.notify as notify_mod

    sent = []
    monkeypatch.setattr(notify_mod, "send_telegram", lambda *a, **k: sent.append(a) or True)
    ok = dispatch.mirror_user_turn_if_needed(
        "uat-16-gperm",
        "<system_reminder>\nThis session was reopened, so its shell working directory was reset.\n</system_reminder>",
    )
    assert ok is False
    assert sent == []


def test_reopen_l2_subsession_posts_general_recap_without_opening_topic(tmp_path, monkeypatch) -> None:
    from fleet.core import commands as cmd_mod
    from fleet.core.commands import sessions_ui
    import fleet.notify as notify_mod

    sent = []
    created = []
    monkeypatch.setattr("router.process.load_session_metadata", lambda _s: {"execution_class": "L2"})
    monkeypatch.setattr(notify_mod, "cancel_kill_autoclose", lambda _s: None)
    monkeypatch.setattr(notify_mod, "session_user_and_ready_excerpts", lambda _s, **_k: ("FILES: calc.py", "STATUS: COMPLETED"))
    monkeypatch.setattr(notify_mod, "get_or_create_forum_topic", lambda *a, **k: created.append(a) or 999)
    import router.fleet as rf_mod
    _fake_send = lambda s, sha, txt, extra=None: sent.append((s, txt, dict(extra or {}))) or 1
    monkeypatch.setattr(cmd_mod, "_send_telegram", _fake_send)
    monkeypatch.setattr(rf_mod, "_send_telegram", _fake_send)
    monkeypatch.setattr(cmd_mod, "bump_general_guide", lambda *a, **k: True)

    tid = sessions_ui.reopen_session_topic("uat1234-calc-pod-L2", sha="105d6bb9", full_id="105d6bb9c60748549860e6f00961acb7")
    assert tid == 0
    assert created == []
    assert len(sent) == 1
    assert sent[0][0] == cmd_mod.FLEET_SESSION_NAME
    assert "FILES:" in sent[0][1] and "*-L1" in sent[0][1]


def test_handle_approval_callback_grok_2021_unified_radio(monkeypatch) -> None:
    from fleet.core import commands as cmd_mod
    from fleet.core.commands import callbacks
    import fleet.notify as notify_mod
    import router.fleet as rf_mod

    grok_pane = (
        "  ┃  ›  Write probe.txt and print contents\n"
        "  ┃  │ echo grok_perm_ok > probe.txt && cat probe.txt\n"
        "  ┃  2 (●) Yes, proceed\n"
        "  ┃  3 (○) No, reject (type to add feedback)\n"
        "  ┃  4 (○) Never allow: echo\n"
        "  ┃    (○) Yes, and don't ask again for anything (always-approve mode)\n"
        "  2/4:select  │  Tab:next option  │  →:scope  │  Ctrl+c:cancel  │  Esc:scrollback        [unified]\n"
    )
    hex_calls: list[list[str]] = []
    sent: list[str] = []
    monkeypatch.setattr(cmd_mod, "capture_pane", lambda _s: grok_pane)
    monkeypatch.setattr(rf_mod, "capture_pane", lambda _s: grok_pane)
    monkeypatch.setattr(cmd_mod, "_followup_composer_visible", lambda _p: False)
    monkeypatch.setattr(cmd_mod, "_approval_overlay_live", lambda _p: True)
    monkeypatch.setattr(cmd_mod, "_tmux_send_hex", lambda _s, hx: hex_calls.append(list(hx)) or True)
    monkeypatch.setattr(rf_mod, "_tmux_send_hex", lambda _s, hx: hex_calls.append(list(hx)) or True)
    monkeypatch.setattr(cmd_mod, "_send_telegram", lambda _s, _sha, txt, extra=None: sent.append(txt) or True)
    monkeypatch.setattr(rf_mod, "_send_telegram", lambda _s, _sha, txt, extra=None: sent.append(txt) or True)
    monkeypatch.setattr(notify_mod, "edit_telegram_reply_markup", lambda *a, **k: True)
    monkeypatch.setattr(cmd_mod.time, "sleep", lambda _s: None)

    assert callbacks.handle_approval_callback("uat-17-gperm", "y", message_id=10) == "approval:y"
    assert hex_calls == [["0d"]]

    hex_calls.clear()
    assert callbacks.handle_approval_callback("uat-17-gperm", "n", message_id=11) == "approval:n"
    assert hex_calls == [["1b", "5b", "42"], ["0d"]]

    hex_calls.clear()
    assert callbacks.handle_approval_callback("uat-17-gperm", "tab", message_id=12) == "approval:tab"
    assert hex_calls == [["09"], ["09"], ["09"], ["0d"]]
