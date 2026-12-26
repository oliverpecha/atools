from unittest import mock

from core.labels import label_depth_level
from fleet import cards, notify
from fleet.core import commands, watcher
from sessions.storage import execution_class_for_label


def test_fix1_send_telegram_returns_int_mid_for_sessions_ttl():
    with mock.patch("fleet.notify.send_telegram", return_value=4242):
        res = commands._send_telegram("arouter-fleet", "-", "panel", extra={"mode": "system"})
    assert res == 4242
    assert isinstance(res, int) and not isinstance(res, bool)


def test_fix2_lowercase_l2_and_parent_id_suppressed():
    assert label_depth_level("w5a-s5-l2") is None
    assert label_depth_level("r13-cursor-L2") == 2
    assert label_depth_level("r13-cursor-L3") == 3
    assert execution_class_for_label("w5a-s5-l2") == "L1"
    assert execution_class_for_label("r13-cursor-L2") == "L2"
    assert execution_class_for_label("worker", parent_id="parent-123") == "L1"
    assert notify.telegram_transmit_allowed("r13-cursor-L2") is False

    with mock.patch("router.process.load_session_metadata", return_value={"parent_id": "p1"}):
        assert notify.telegram_transmit_allowed("r13-child") is False


def test_fix3_letgo_uses_8s_autoclose_and_abort_cancels():
    assert cards.KILL_AUTOCLOSE_S == 10.0
    assert "10s" in cards.format_let_go_autoclose_card()

    with mock.patch("fleet.core.commands.callbacks_wizard.present_destructive_confirm", return_value=777) as m_prompt:
        assert commands.handle_callback("letgo:s1") == "letgo_confirm_prompt"
        m_prompt.assert_called_once()
        assert m_prompt.call_args.kwargs["confirm_callback"] == "letgo_confirm:s1"
    with mock.patch("fleet.notify.execute_confirmed_let_go", return_value=True) as m_exec:
        assert commands.handle_callback("letgo_confirm:s1") == "letgo"
        m_exec.assert_called_once_with("s1")

    with (
        mock.patch("fleet.notify.cancel_let_go_autoclose") as m_cancel,
        mock.patch("fleet.core.commands._send_telegram", return_value=True),
    ):
        assert commands.handle_callback("abort:s1") == "abort"
        m_cancel.assert_called_once_with("s1")


def test_fix4_resume_keeps_reopened_topic_status():
    captured = {}

    def fake_get_or_create(sess, icon="", suffix=""):
        captured["icon"] = icon
        captured["suffix"] = suffix
        return 777

    with (
        mock.patch("fleet.notify.telegram_transmit_allowed", return_value=True),
        mock.patch("fleet.notify.bind_resumed_topic"),
        mock.patch("fleet.notify.get_session_origin", return_value="vps"),
        mock.patch("fleet.notify.set_session_origin"),
        mock.patch("fleet.notify.get_or_create_forum_topic", side_effect=fake_get_or_create),
        mock.patch("fleet.notify._sync_tg_topic_file"),
        mock.patch("fleet.notify._ensure_topic_registry"),
        mock.patch("fleet.notify._load_params_meta_for_card", return_value={"id": "abc12345"}),
        mock.patch("fleet.notify.send_telegram", return_value=100),
    ):
        ok = notify.announce_session_started("r32-attach-test", "", resumed_from="orig-123")

    assert ok is True
    assert captured == {"icon": "🔄", "suffix": "Reopened"}


def test_fix5_busy_tick_defers_thought_until_topic_ready():
    sess_state = {}
    with (
        mock.patch("fleet.core.watcher._emit_approval_status", return_value=False),
        mock.patch("fleet.core.watcher._emit_plan_status", return_value=True) as m_plan,
        mock.patch("fleet.core.watcher._emit_processing_feedback"),
        mock.patch("fleet.notify.dedicated_topic_id", return_value=None),
    ):
        watcher._busy_tick("new-sess", sess_state, {"sha": "abc"}, "", "hi", 100.0)
        m_plan.assert_not_called()

    with (
        mock.patch("fleet.core.watcher._emit_approval_status", return_value=False),
        mock.patch("fleet.core.watcher._emit_plan_status", return_value=True) as m_plan,
        mock.patch("fleet.core.watcher._emit_processing_feedback"),
        mock.patch("fleet.notify.dedicated_topic_id", return_value=999),
    ):
        watcher._busy_tick("new-sess", sess_state, {"sha": "abc"}, "", "hi", 101.0)
        m_plan.assert_called_once()
        assert sess_state.get("topic_ready") is True


def test_params_card_differentiates_new_vs_resumed():
    new_card = cards.format_params_card("s1", {"engine": "goose", "status": "running", "id": "abc12345"})
    resumed_card = cards.format_params_card(
        "s1", {"engine": "goose", "status": "running", "id": "abc12345", "resumed_from": "abc12345"}
    )
    assert "- launch: `new`" in new_card
    assert "- launch: `resumed`" in resumed_card


def test_slash_command_deletes_user_command_message():
    with (
        mock.patch("fleet.notify.delete_telegram_message") as m_del,
        mock.patch("fleet.core.commands.handle_sessions_query", return_value="sessions: 0"),
    ):
        res = commands.handle_slash("sessions", "", message_id=9876, thread_id=1)
    assert res == "sessions: 0"
    m_del.assert_called_once_with(9876)


def test_remove_inactive_topics_keeps_running_and_posts_rich_recap(tmp_path, monkeypatch):
    from fleet.core import commands
    from fleet import notify as notify_mod

    monkeypatch.setattr(commands, "_guide_msg_id_path", lambda: tmp_path / "arouter-fleet.guide_msg_id")

    removed = []
    sent = []
    monkeypatch.setattr(commands, "get_running_sessions", lambda: [{"session": "live-1"}])
    monkeypatch.setattr("router.process.list_active_tmux_sessions", lambda: {"live-1": 1.0})
    monkeypatch.setattr("fleet.get_running_sessions", lambda: [{"session": "live-1"}], raising=False)
    monkeypatch.setattr(
        notify_mod,
        "load_topics_registry",
        lambda: {
            "topics": {
                "live-1": {"session": "live-1", "state": "working"},
                "dead-1": {"session": "dead-1", "state": "closed"},
                "already-purged": {"session": "already-purged", "state": "purged"},
            }
        },
    )
    monkeypatch.setattr(notify_mod, "delete_forum_topic", lambda s: removed.append(s) or True)
    monkeypatch.setattr(
        notify_mod,
        "session_user_and_ready_excerpts",
        lambda s: ("Explain Sagrada Familia spires", "Eighteen towers represent key figures."),
    )
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: sent.append((a, k)) or True)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: sent.append((a, k)) or True, raising=False)

    res = commands.handle_slash("remove_inactive_topics", "")
    assert res == "remove_inactive_topics: 1"
    assert removed == ["dead-1"]
    assert len(sent) == 2
    assert "#General Guide" in sent[1][0][2]
    body = sent[0][0][2]
    assert "Removed 1 inactive forum topic." in body
    assert "`dead-1` •" in body
    assert "👤 last request" in body
    assert "Sagrada Familia" in body
    assert "✅ last ready" in body
    cmd_names = [c["command"] for c in commands._BOT_COMMANDS]
    assert "remove_inactive_topics" in cmd_names
    assert "remove_all_topics" in cmd_names
    assert "delete_unactive_topics" not in cmd_names
    assert "delete_all_topics" not in cmd_names


def test_killed_and_inactive_cards_show_no_last_ready_when_empty():
    from fleet import cards

    k_card = cards.format_killed_topic_closed_card(
        "demo-sess", user="do work", ready="", display_label_fn=lambda s: s
    )
    assert k_card.startswith("`demo-sess` •\nremoved after killed 🛑")
    assert "👤 last request" in k_card
    assert "☑️ no last ready" in k_card

    i_card = cards.format_inactive_topic_purged_card(
        "demo-sess", user="do work", ready="all done", inactive_seconds=7200.0, display_label_fn=lambda s: s
    )
    assert "2.0h inactivity" in i_card
    assert "✅ last ready" in i_card


def test_manual_attach_bypasses_l2_suppression(monkeypatch):
    from fleet import notify as notify_mod

    monkeypatch.setattr(notify_mod, "get_topic_record", lambda s: {"manual_attach": False})
    assert notify_mod.telegram_transmit_allowed("worker-L2") is False

    monkeypatch.setattr(notify_mod, "get_topic_record", lambda s: {"manual_attach": True})
    assert notify_mod.telegram_transmit_allowed("worker-L2") is True
def test_removal_card_headers_buttons_and_balanced_truncation():
    from fleet import cards
    from fleet.transports.telegram import keyboards

    kb = keyboards.build_purged_topic_keyboard("r33-clamp-off", "abc12345")
    btn_texts = [b["text"] for row in kb for b in row]
    assert btn_texts == ["▶️ resume", "📜 log"]

    inact = cards.format_inactive_topic_purged_card(
        "r33-clamp-off",
        user="check status",
        ready="A" * 700 + " `unclosed_id_1234567890 " + "B" * 700,
        inactive_seconds=23.2 * 3600,
        display_label_fn=lambda s: s,
    )
    assert inact.startswith("`r33-clamp-off` •\nremoved after 23.2h inactivity 🧹")
    assert inact.count("`") % 2 == 0

    letgo = cards.format_let_go_topic_closed_card(
        "r33-clamp-off",
        user="check status",
        ready="done",
        display_label_fn=lambda s: s,
    )
    assert letgo.startswith("`r33-clamp-off` •\nremoved after letting it go 💨")
def test_log_callback_from_removed_topic_sends_to_general(monkeypatch):
    from fleet.core import commands
    from fleet import notify as notify_mod

    sent_docs = []
    monkeypatch.setattr(notify_mod, "dedicated_topic_id", lambda s: None)
    monkeypatch.setattr(
        commands,
        "_tg_hook",
        lambda name, default: (
            (lambda target, path, caption="", extra=None: sent_docs.append((target, caption, extra)) or True)
            if name == "send_telegram_document"
            else default
        ),
    )

    res = commands.handle_callback("log:r35-ux-letgo:24389cc6")
    assert res == "log"
    assert len(sent_docs) == 1
    assert sent_docs[0][0] == commands.FLEET_SESSION_NAME
    assert sent_docs[0][2] == {"mode": "system"}


def test_reopen_callback_uses_reopened_status_and_clean_recap(monkeypatch):
    from fleet.core import commands
    from fleet import notify as notify_mod

    created = []
    sent = []
    monkeypatch.setattr(notify_mod, "cancel_kill_autoclose", lambda s: None)
    monkeypatch.setattr(notify_mod, "upsert_topic_record", lambda *a, **k: {})
    monkeypatch.setattr(
        notify_mod,
        "get_or_create_forum_topic",
        lambda s, icon="⏳", suffix="vibing": created.append((s, icon, suffix)) or 999,
    )
    monkeypatch.setattr(notify_mod, "update_forum_topic_status", lambda *a, **k: True)
    monkeypatch.setattr(
        notify_mod,
        "session_user_and_ready_excerpts",
        lambda s: ("What is the capital of Catalonia?", "Barcelona."),
    )
    monkeypatch.setattr(
        commands,
        "_tg_hook",
        lambda name, default: (
            (lambda sess, sha, body, extra=None: sent.append((sess, body, extra)) or True)
            if name == "_send_telegram"
            else default
        ),
    )

    monkeypatch.setattr(
        commands,
        "_sessions_topic_meta",
        lambda s, sha="": {"session": s, "thread_id": 999, "state": "working", "open": True, "sha": sha},
    )
    monkeypatch.setattr(commands, "_topic_deeplink", lambda tid: f"https://t.me/c/123456/{tid}")

    res = commands.handle_callback("reopen:r35-ux-letgo:24389cc6")
    assert res == "reopen"
    assert created == [("r35-ux-letgo", "🔄", "Reopened")]
    assert len(sent) == 5
    assert "is reopened" in sent[2][1]
    assert "#General Guide" in sent[4][1]
    assert "Session parameters" in sent[0][1]
    assert "Barcelona." in sent[1][1]
    assert "Harmonizing" not in sent[1][1]
    assert sent[3][0] == commands.FLEET_SESSION_NAME
    assert sent[3][1].startswith("▶️ Resumed `r35-ux-letgo`")
    assert sent[3][2]["keyboard"][0][0]["text"] == "↗️ open r35-ux-letgo"


def test_remove_all_topics_uses_remove_wording(monkeypatch):
    from fleet.core import commands
    from fleet import notify as notify_mod

    sent = []
    monkeypatch.setattr(notify_mod, "delete_all_forum_topics", lambda include_kept=True: [101, 102])
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: sent.append(a) or True)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: sent.append(a) or True, raising=False)

    res = commands.handle_slash("remove_all_topics", "")
    assert res == "remove_all_topics: 2"
    assert len(sent) >= 1
    assert sent[0][2].startswith("🗑️ All 2 topics have been removed.")


def test_removed_inactive_summary_chunks_split_cleanly_on_topic_boundaries():
    from fleet import cards

    entries = [
        {
            "session": f"topic-{i}",
            "user": f"Explain topic {i} with `code_{i}`",
            "ready": ("Detail " * 60) + f"`span_{i}`",
        }
        for i in range(5)
    ]
    chunks = cards.format_removed_inactive_summary_chunks(
        entries,
        display_label_fn=lambda s: s,
        max_chars=900,
    )
    assert len(chunks) >= 2
    assert chunks[0].startswith("🧹 Removed 5 inactive forum topics.")
    joined = "\n".join(chunks)
    for i in range(5):
        assert f"`topic-{i}` •" in joined
    for ch in chunks:
        assert ch.count("`") % 2 == 0
