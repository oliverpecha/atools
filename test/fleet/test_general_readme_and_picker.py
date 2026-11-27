import pytest
from types import SimpleNamespace

from fleet import cards
from fleet.core import commands
from fleet.transports.telegram import keyboards, route_telegram_update


@pytest.fixture(autouse=True)
def _isolate_guide_msg_id(tmp_path, monkeypatch):
    from fleet import timeouts

    from fleet import notify as notify_mod

    monkeypatch.setattr(commands, "_guide_msg_id_path", lambda: tmp_path / "arouter-fleet.guide_msg_id")
    monkeypatch.setattr(notify_mod, "_session_meta_dir", lambda: tmp_path)
    monkeypatch.setattr(timeouts, "TIMERS_CONFIG_PATH", tmp_path / "timers.json")



def test_general_readme_card_and_buttons():
    text = cards.format_general_readme_card()
    kb = keyboards.build_general_readme_keyboard()
    assert "#General Guide" in text
    assert len(kb) == 4
    assert [row[0]["text"] for row in kb] == ["📚 readme", "⚙️ options", "📋 sessions", "⚡ start"]
    assert [row[0]["callback_data"] for row in kb] == ["readme:guide", "readme:options", "sessions:open", "new:start"]


def test_clear_in_general_posts_and_pins_readme(monkeypatch):
    from fleet import notify as notify_mod

    sent = []
    pinned = []
    monkeypatch.setattr(notify_mod, "clear_forum_topic_messages", lambda sess, extra_ids=None: 5)
    monkeypatch.setattr(notify_mod, "delete_telegram_message", lambda mid: True)
    monkeypatch.setattr(notify_mod, "pin_telegram_message", lambda mid: pinned.append(mid) or True)
    monkeypatch.setattr("fleet.pin_telegram_message", lambda mid: pinned.append(mid) or True, raising=False)
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: sent.append((a, k)) or 777)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: sent.append((a, k)) or 777, raising=False)

    res = commands.handle_slash("clear", "", message_id=123, thread_id=1)
    assert res == "clear: 5"
    assert len(sent) == 1
    assert "#General Guide" in sent[0][0][2]
    assert pinned == []


def test_interactive_start_session_picker_flow(monkeypatch):
    sent = []
    edited = []
    spawned_cmds = []

    monkeypatch.setattr(
        commands,
        "_load_router_engines_cfg",
        lambda: {
            "goose": {"cheap": "nvidia:mistral", "balanced": "gemini-3.8-flash", "smart": "gemini-3.8-flash"},
            "cursor": {"cheap": "auto", "balanced": "cursor-grok-4.6-medium", "smart": "grok-4.7-xhigh-fast"},
        },
    )
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: sent.append((a, k)) or 501)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: sent.append((a, k)) or 501, raising=False)
    monkeypatch.setattr("fleet.notify.edit_telegram_message", lambda mid, txt, keyboard=None: edited.append((mid, txt, keyboard)) or True)
    monkeypatch.setattr("fleet.edit_telegram_message", lambda mid, txt, keyboard=None: edited.append((mid, txt, keyboard)) or True, raising=False)
    monkeypatch.setattr("fleet.notify.delete_telegram_message", lambda mid: True)
    monkeypatch.setattr("fleet.notify.remember_user_prompt", lambda s, p: True)
    monkeypatch.setattr("fleet.notify.send_chat_action", lambda s, action="typing": True)
    monkeypatch.setattr(
        commands.subprocess,
        "run",
        lambda argv, **k: spawned_cmds.append(argv) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )

    # Step 1: start session -> engine picker
    assert commands.handle_callback("new:start") == "new:start"
    assert "Starting New Session" in sent[0][0][2]
    assert "budget" in sent[0][0][2]

    # Expert mode -> Step 2/4 engine picker
    assert commands.handle_callback("new:mode:expert", message_id=501) == "new:mode:expert"
    assert "Step 2/4" in edited[0][1]

    # Step 2/4: pick goose -> Step 3/4 tier picker
    assert commands.handle_callback("new:eng:goose", message_id=501) == "new:eng:goose"
    assert "Step 3/4" in edited[1][1]

    # Step 3/4: pick cheap -> Step 4/4 label wait
    assert commands.handle_callback("new:tier:goose:cheap", message_id=501) == "new:tier:goose:cheap"
    assert "Step 4/4" in edited[2][1]
    assert commands.has_pending_general_launch() is True

    # Step 4/4: send label in General -> spawns idle session with --label barcelona-dusk --engine goose cheap
    monkeypatch.setattr("fleet.transports.telegram._configured_chat_id", lambda: "-1001")
    monkeypatch.setattr("fleet._configured_chat_id", lambda: "-1001", raising=False)
    res = route_telegram_update(
        {
            "message": {
                "message_id": 600,
                "chat": {"id": -1001},
                "text": "barcelona-dusk",
            }
        }
    )
    assert res == "spawned goose/cheap:barcelona-dusk"
    assert commands.has_pending_general_launch() is False
    assert "--label" in spawned_cmds[0]
    assert "barcelona-dusk" in spawned_cmds[0]
    assert "--engine" in spawned_cmds[0]
    assert "goose" in spawned_cmds[0]
    assert "cheap" in spawned_cmds[0]


def test_readme_options_and_cancel(monkeypatch):
    sent = []
    deleted = []
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: sent.append((a, k)) or 601)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: sent.append((a, k)) or 601, raising=False)
    monkeypatch.setattr("fleet.notify.delete_telegram_message", lambda mid: deleted.append(mid) or True)

    assert commands.handle_callback("readme:options") == "readme:options"
    assert "Options ⚙️" in sent[0][0][2]

    assert commands.handle_callback("fleetopt:close", message_id=601) == "fleetopt:close"
    assert deleted == [601]


def test_readme_show_sessions_does_not_delete_readme_card(monkeypatch):
    deleted = []
    panels_sent = []
    monkeypatch.setattr("fleet.notify.delete_telegram_message", lambda mid: deleted.append(mid) or True)
    monkeypatch.setattr("fleet.notify.is_sessions_panel_message", lambda mid: False)
    monkeypatch.setattr(commands, "send_sessions_card", lambda page=None, needle=None, view="auto": panels_sent.append((page, needle, view)) or "sessions: 0")

    # 1. sessions:open from README never deletes message_id
    assert commands.handle_callback("sessions:open", message_id=7488) == "sessions"
    assert deleted == []
    assert len(panels_sent) == 1

    # 2. Even sessions:all from a non-panel message refuses to delete message_id
    assert commands.handle_callback("sessions:all", message_id=7488) == "sessions"
    assert deleted == []


def test_starred_card_and_dynamic_unstar_in_options(monkeypatch):
    state = {"keep": False}
    sent = []
    edited_kb = []

    def fake_set_keep(sess):
        state["keep"] = not state["keep"]
        return True

    monkeypatch.setattr("fleet.notify.set_topic_keep", fake_set_keep)
    monkeypatch.setattr("fleet.notify.get_topic_record", lambda s: {"keep": state["keep"]})
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: sent.append((a, k)) or True)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: sent.append((a, k)) or True, raising=False)
    monkeypatch.setattr(
        "fleet.notify.edit_telegram_reply_markup",
        lambda mid, keyboard=None: edited_kb.append(keyboard) or True,
    )
    monkeypatch.setattr(
        "fleet.edit_telegram_reply_markup",
        lambda mid, keyboard=None: edited_kb.append(keyboard) or True,
        raising=False,
    )

    # Star -> no footer, "won't be removed"
    assert commands.handle_callback("star:gaudi-L1") == "star"
    assert sent[0][0][2] == "⭐ `gaudi` won't be removed"
    assert "footer" not in (sent[0][1].get("extra") or {})

    # Options while starred -> shows "unstar ☆"
    assert commands.handle_callback("opts:gaudi-L1:abc12345", message_id=900) == "opts"
    opts_texts_starred = [b["text"] for row in edited_kb[0] for b in row]
    assert "unstar ☆" in opts_texts_starred
    assert "star ⭐️" not in opts_texts_starred

    # Unstar -> subject to timed removal, keep=False
    assert commands.handle_callback("star:gaudi-L1") == "star"
    assert state["keep"] is False
    assert sent[1][0][2] == "☆ `gaudi` is subject to timed removal"
    assert "footer" not in (sent[1][1].get("extra") or {})

    # Options while unstarred -> shows "star ⭐️"
    assert commands.handle_callback("opts:gaudi-L1:abc12345", message_id=900) == "opts"
    opts_texts_unstarred = [b["text"] for row in edited_kb[1] for b in row]
    assert "star ⭐️" in opts_texts_unstarred
    assert "unstar ☆" not in opts_texts_unstarred


def test_starred_topic_preserved_on_timeout_and_remove_inactive(tmp_path, monkeypatch):
    from fleet import notify as notify_mod

    monkeypatch.setattr(notify_mod, "_session_meta_dir", lambda: tmp_path)
    monkeypatch.setattr(notify_mod, "_load_notify_cfg", lambda: {"telegram": {"bot_token": "tok", "chat_id": "-1001"}})
    monkeypatch.setattr(notify_mod, "is_session_killed", lambda s: False)
    monkeypatch.setattr(notify_mod, "get_topic_record", lambda s: {"keep": True, "state": "ready", "thread_id": 55})

    status_updates = []
    sent = []
    monkeypatch.setattr(
        notify_mod,
        "update_forum_topic_status",
        lambda s, icon="", suffix="", cfg=None: status_updates.append((s, icon, suffix)) or True,
    )
    monkeypatch.setattr(notify_mod, "send_telegram", lambda *a, **k: sent.append((a, k)) or True)

    # Timeout exit_code=124 on a starred topic -> keeps ⭐️ starred, sends no Hijacked card
    assert notify_mod.notify_session_finished("starred-sess", exit_code=124) is True
    assert status_updates == [("starred-sess", "⭐️", "starred")]
    assert sent == []

    # /remove_inactive_topics also skips starred topics
    removed = []
    monkeypatch.setattr(commands, "get_running_sessions", lambda: [])
    monkeypatch.setattr("router.process.list_active_tmux_sessions", lambda: {})
    monkeypatch.setattr("fleet.get_running_sessions", lambda: [], raising=False)
    monkeypatch.setattr(
        notify_mod,
        "load_topics_registry",
        lambda: {
            "topics": {
                "starred-sess": {"session": "starred-sess", "state": "ready", "keep": True},
                "unstarred-sess": {"session": "unstarred-sess", "state": "closed", "keep": False},
            }
        },
    )
    monkeypatch.setattr(notify_mod, "delete_forum_topic", lambda s: removed.append(s) or True)
    monkeypatch.setattr(notify_mod, "session_user_and_ready_excerpts", lambda s: ("hi", "ok"))
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: True)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: True, raising=False)

    res = commands.handle_slash("remove_inactive_topics", "")
    assert res == "remove_inactive_topics: 1"
    assert removed == ["unstarred-sess"]


def test_remove_inactive_zero_has_clean_copy_and_ttl(monkeypatch):
    from fleet import notify as notify_mod

    sent = []
    monkeypatch.setattr(commands, "get_running_sessions", lambda: [])
    monkeypatch.setattr("router.process.list_active_tmux_sessions", lambda: {})
    monkeypatch.setattr("fleet.get_running_sessions", lambda: [], raising=False)
    monkeypatch.setattr(notify_mod, "load_topics_registry", lambda: {"topics": {}})
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: sent.append((a, k)) or 701)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: sent.append((a, k)) or 701, raising=False)

    res = commands.handle_slash("remove_inactive_topics", "")
    assert res == "remove_inactive_topics: 0"
    assert len(sent) == 1
    assert sent[0][0][2] == "No inactive topics to remove."
    assert sent[0][1]["extra"]["ttl_s"] == 10.0


def test_remove_inactive_options_picker_resumes_and_deletes_picker(monkeypatch):
    from fleet import notify as notify_mod

    sent = []
    deleted = []
    reopened = []
    monkeypatch.setattr(commands, "get_running_sessions", lambda: [])
    monkeypatch.setattr("router.process.list_active_tmux_sessions", lambda: {})
    monkeypatch.setattr("fleet.get_running_sessions", lambda: [], raising=False)
    monkeypatch.setattr(
        notify_mod,
        "load_topics_registry",
        lambda: {"topics": {"apollo-11": {"session": "apollo-11", "state": "closed", "sha": "abcd1234"}}},
    )
    monkeypatch.setattr(notify_mod, "delete_forum_topic", lambda s: True)
    monkeypatch.setattr(notify_mod, "session_user_and_ready_excerpts", lambda s: ("Moon landing year?", "1969."))
    monkeypatch.setattr(notify_mod, "delete_telegram_message", lambda mid: deleted.append(mid) or True)
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: sent.append((a, k)) or 702)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: sent.append((a, k)) or 702, raising=False)

    res = commands.handle_slash("remove_inactive_topics", "")
    assert res == "remove_inactive_topics: 1"
    kb = sent[0][1]["extra"]["keyboard"]
    assert kb[0][0]["text"] == "options"
    cb_data = kb[0][0]["callback_data"]
    assert cb_data.startswith("remopts:")

    # Recap + bumped Guide were sent
    assert len(sent) == 2
    assert "#General Guide" in sent[1][0][2]

    # Click options -> posts numbered resume picker with 30s TTL (no extra Guide bump)
    assert commands.handle_callback(cb_data) == cb_data
    assert len(sent) == 3
    picker_text = sent[2][0][2]
    picker_extra = sent[2][1]["extra"]
    assert "Resume Removed Session" in picker_text
    assert "apollo-11" in picker_text
    assert picker_extra["ttl_s"] == 30.0
    pick_cb = picker_extra["keyboard"][0][0]["callback_data"]
    assert pick_cb.startswith("remgo:")

    # Click 1 -> deletes picker and delegates to reopen:apollo-11:abcd1234
    orig_cb = commands.handle_callback

    def spy_cb(data, message_id=None, thread_id=None):
        if data.startswith("reopen:"):
            reopened.append(data)
            return "reopen"
        return orig_cb(data, message_id=message_id, thread_id=thread_id)

    monkeypatch.setattr(commands, "handle_callback", spy_cb)
    assert orig_cb(pick_cb, message_id=702) == "reopen"
    assert deleted == [702]
    assert reopened == ["reopen:apollo-11:abcd1234"]


def test_fleet_options_includes_explanation_and_ttl(monkeypatch):
    sent = []
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: sent.append((a, k)) or 703)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: sent.append((a, k)) or 703, raising=False)

    assert commands.handle_callback("readme:options") == "readme:options"
    body = sent[0][0][2]
    extra = sent[0][1]["extra"]
    assert "clear General" in body
    assert "remove inactive topics" in body
    assert "remove all topics" in body
    assert extra["ttl_s"] == 30.0


def test_readme_guide_swaps_buttons_in_place_and_posts_selected_card(monkeypatch):
    edited_kb = []
    edited_msg = []
    sent = []
    bumped = []
    monkeypatch.setattr(
        "fleet.notify.edit_telegram_reply_markup",
        lambda mid, keyboard=None: edited_kb.append((mid, keyboard)) or True,
    )
    monkeypatch.setattr(
        "fleet.edit_telegram_reply_markup",
        lambda mid, keyboard=None: edited_kb.append((mid, keyboard)) or True,
        raising=False,
    )
    monkeypatch.setattr(
        "fleet.notify.edit_telegram_message",
        lambda mid, txt, keyboard=None: edited_msg.append((mid, txt, keyboard)) or True,
    )
    monkeypatch.setattr(
        "fleet.edit_telegram_message",
        lambda mid, txt, keyboard=None: edited_msg.append((mid, txt, keyboard)) or True,
        raising=False,
    )
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: sent.append((a, k)) or 704)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: sent.append((a, k)) or 704, raising=False)
    monkeypatch.setattr(commands, "_load_guide_msg_id", lambda: 888)
    monkeypatch.setattr(commands, "bump_general_guide", lambda: bumped.append(True) or 705)

    assert commands.handle_callback("readme:guide", message_id=888) == "readme:guide"
    assert edited_kb[0][0] == 888
    assert [r[0]["text"] for r in edited_kb[0][1]] == [
        "🗂️ topics readme",
        "🎨 modes readme",
        "🎓 expert readme",
        "🛠️ engines readme",
        "🤖 tiers readme",
        "📋 sessions readme",
        "◀️ back",
    ]

    # Clicking from Guide posts a transient card with remaining 3 readmes + back, and does NOT bump Guide
    assert commands.handle_callback("readme:card:topics", message_id=888) == "readme:card:topics"
    assert "Topics 🗂️" in sent[0][0][2]
    assert sent[0][1]["extra"]["ttl_s"] == 40.0
    assert [r[0]["text"] for r in sent[0][1]["extra"]["keyboard"]] == [
        "🎨 modes readme",
        "🎓 expert readme",
        "🛠️ engines readme",
        "🤖 tiers readme",
        "📋 sessions readme",
        "◀️ back",
    ]
    assert bumped == []

    # Clicking a remaining readme from the transient card (704) edits it in-place
    assert commands.handle_callback("readme:card:engines", message_id=704) == "readme:card:engines"
    assert edited_msg[0][0] == 704
    assert "🛠️ Engines" in edited_msg[0][1]
    assert [r[0]["text"] for r in edited_msg[0][2]] == [
        "🗂️ topics readme",
        "🎨 modes readme",
        "🎓 expert readme",
        "🤖 tiers readme",
        "📋 sessions readme",
        "◀️ back",
    ]

    assert commands.handle_callback("readme:back", message_id=888) == "readme:back"
    assert [r[0]["text"] for r in edited_kb[1][1]] == ["📚 readme", "⚙️ options", "📋 sessions", "⚡ start"]


def test_finalize_killed_topics_animates_countdown_bar_before_expiry(monkeypatch):
    from fleet import notify as notify_mod

    edited = []
    monkeypatch.setattr(
        notify_mod,
        "load_topics_registry",
        lambda: {
            "topics": {
                "anim-sess": {
                    "session": "anim-sess",
                    "state": "letting_go",
                    "close_kind": "letgo",
                    "kill_close_at": 108.0,
                    "autoclose_msg_id": 910,
                    "sha": "abc12345",
                }
            }
        },
    )
    monkeypatch.setattr(
        notify_mod,
        "edit_telegram_message",
        lambda mid, txt, keyboard=None: edited.append((mid, txt, keyboard)) or True,
    )

    assert notify_mod.finalize_killed_topics(now=104.0) == []
    assert len(edited) == 1
    assert edited[0][0] == 910
    assert "4s" in edited[0][1]
    assert "▓▓▓░░░░░" in edited[0][1]


def test_pending_general_prompt_always_deletes_picker_and_prompt_on_timeout(monkeypatch):
    deleted = []
    monkeypatch.setattr("fleet.notify.delete_telegram_message", lambda mid: deleted.append(mid) or True)
    commands._PENDING_LAUNCH.clear()
    commands._PENDING_LAUNCH.update({"engine": "goose", "tier": "cheap", "ts": 9999999999.0, "msg_id": 801})

    def boom(*a, **k):
        raise TimeoutError("timed out")

    monkeypatch.setattr(commands.subprocess, "run", boom)
    res = commands.handle_pending_general_prompt("How many pyramids?", message_id=802)
    assert res.startswith("spawn failed goose/cheap:")
    assert deleted == [801, 802]


def test_killed_before_ready_does_not_leak_thought_as_last_ready(tmp_path, monkeypatch):
    from fleet import debrief, notify as notify_mod

    monkeypatch.setattr("fleet.state.session_meta_dir", lambda: tmp_path)
    monkeypatch.setattr(notify_mod, "is_session_killed", lambda s: True)
    monkeypatch.setattr(
        "sessions.reader.get_session_turn_telemetry",
        lambda s: {
            "last_user_msg": "How many pyramids?",
            "last_role": "assistant",
            "last_msg": "Thinking about Egyptian pyramids...",
        },
    )
    user, ready = debrief.session_user_and_ready_excerpts("killed-early-sess")
    assert user == "How many pyramids?"
    assert ready == ""


def test_fleet_timeouts_does_not_fallback_to_arouter_config_and_env_wins(tmp_path, monkeypatch):
    import json
    from fleet import timeouts

    cfg_path = tmp_path / "arouter-config.json"
    cfg_path.write_text(
        json.dumps({"fleet": {"timeouts": {"kill_autoclose_s": 99.0}}}),
        encoding="utf-8",
    )
    timers_p = tmp_path / "timers.json"
    timeouts.write_default_timers_file(timers_p, overwrite=True)

    monkeypatch.setattr(timeouts, "ROUTER_CONFIG_PATH", cfg_path)
    monkeypatch.setattr(timeouts, "TIMERS_CONFIG_PATH", timers_p)
    monkeypatch.delenv("ATOOLS_FLEET_KILL_AUTOCLOSE_S", raising=False)

    # arouter-config.json is ignored as a fallback file; timers.json default (8.0) applies
    t1 = timeouts.load_fleet_timeouts()
    assert t1.kill_autoclose_s == 10.0

    # Env override still takes highest precedence
    monkeypatch.setenv("ATOOLS_FLEET_KILL_AUTOCLOSE_S", "5.0")
    t2 = timeouts.load_fleet_timeouts()
    assert t2.kill_autoclose_s == 5.0

def test_fleet_options_all_three_destructive_actions_require_confirmation(monkeypatch):
    kb = keyboards.build_general_options_keyboard()
    cbs = [row[0]["callback_data"] for row in kb]
    assert cbs == [
        "fleetopt:clear_confirm",
        "fleetopt:remove_inactive_confirm",
        "fleetopt:remove_all_confirm",
        "fleetopt:close",
    ]

    edited = []
    monkeypatch.setattr(
        "fleet.notify.edit_telegram_message",
        lambda mid, txt, keyboard=None: edited.append((mid, txt, keyboard)) or True,
    )
    monkeypatch.setattr(
        "fleet.edit_telegram_message",
        lambda mid, txt, keyboard=None: edited.append((mid, txt, keyboard)) or True,
        raising=False,
    )

    assert commands.handle_callback("fleetopt:clear_confirm", message_id=911) == "fleetopt:clear_confirm"
    assert "Clear #General?" in edited[0][1]
    assert edited[0][2][0][0]["callback_data"] == "fleetopt:clear"

    assert commands.handle_callback("fleetopt:remove_inactive_confirm", message_id=911) == "fleetopt:remove_inactive_confirm"
    assert "Remove inactive topics?" in edited[1][1]
    assert edited[1][2][0][0]["callback_data"] == "fleetopt:remove_inactive"

    assert commands.handle_callback("fleetopt:remove_all_confirm", message_id=911) == "fleetopt:remove_all_confirm"
    assert "Remove all forum topics?" in edited[2][1]
    assert edited[2][2][0][0]["callback_data"] == "fleetopt:remove_all"


def test_countdown_ticks_once_per_second_and_dedups_same_second(monkeypatch):
    from fleet import notify as notify_mod

    state = {
        "session": "tick-sess",
        "state": "letting_go",
        "close_kind": "letgo",
        "kill_close_at": 108.0,
        "autoclose_msg_id": 920,
        "autoclose_last_sec": 8,
        "autoclose_total_s": 8.0,
        "sha": "abc12345",
    }
    edited = []
    monkeypatch.setattr(notify_mod, "load_topics_registry", lambda: {"topics": {"tick-sess": dict(state)}})
    monkeypatch.setattr(
        notify_mod,
        "upsert_topic_record",
        lambda sess, **fields: state.update(fields) or dict(state),
    )
    monkeypatch.setattr(
        notify_mod,
        "edit_telegram_message",
        lambda mid, txt, keyboard=None: edited.append((mid, txt)) or True,
    )

    # At 100.2s -> ceil(7.8)=8 and 101.2s -> ceil(6.8)=7: skipped under 2s Telegram-safe step
    assert notify_mod.finalize_killed_topics(now=100.2) == []
    assert notify_mod.finalize_killed_topics(now=101.2) == []
    assert edited == []

    # At 102.1s -> ceil(5.9)=6 -> edits to 6s
    assert notify_mod.finalize_killed_topics(now=102.1) == []
    assert len(edited) == 1
    assert "6s" in edited[0][1]
    assert "▓▓▓▓▓▓░░" in edited[0][1]

    # At 103.2s -> ceil(4.8)=5 -> skipped until 4s
    assert notify_mod.finalize_killed_topics(now=103.2) == []
    assert len(edited) == 1

    # At 104.1s -> ceil(3.9)=4 -> edits to 4s
    assert notify_mod.finalize_killed_topics(now=104.1) == []
    assert len(edited) == 2
    assert "4s" in edited[1][1]
    assert "▓▓▓▓░░░░" in edited[1][1]

    # At 106.1s -> ceil(1.9)=2 -> edits to 2s
    assert notify_mod.finalize_killed_topics(now=106.1) == []
    assert len(edited) == 3
    assert "2s" in edited[2][1]
    assert "▓▓░░░░░░" in edited[2][1]


def test_grouped_timers_json_all_25_keys_comments_hot_reload_and_error_handling(tmp_path, monkeypatch):
    import json
    import os
    import pytest
    from fleet import timeouts

    timers_p = tmp_path / "timers.json"
    monkeypatch.setattr(timeouts, "TIMERS_CONFIG_PATH", timers_p)
    timeouts._FILE_CACHE.clear()
    timeouts._LAST_GOOD_OVERRIDES.clear()
    timeouts._REPORTED_ERRORS.clear()

    timeouts.write_default_timers_file(timers_p, overwrite=True)
    text = timers_p.read_text(encoding="utf-8")
    assert "// Countdown before a killed/let-go topic is deleted" in text
    raw = json.loads(timeouts.strip_json_comments(text))
    assert list(raw.keys()) == ["ui", "daemon", "transport"]
    assert sum(len(v) for v in raw.values()) == 25

    # Edit grouped values (keeping // comments) and bump mtime -> hot-reloads immediately
    edited_text = text.replace('"fleet_options_ttl_s": 30.0', '"fleet_options_ttl_s": 42.0')
    edited_text = edited_text.replace('"daemon_loop_sleep_s": 2.0', '"daemon_loop_sleep_s": 1.5')
    edited_text = edited_text.replace('"spawn_cmd_timeout_s": 60.0', '"spawn_cmd_timeout_s": 90.0')
    timers_p.write_text(edited_text, encoding="utf-8")
    st = timers_p.stat()
    os.utime(timers_p, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))

    loaded = timeouts.load_fleet_timeouts()
    assert loaded.fleet_options_ttl_s == 42.0
    assert loaded.daemon_loop_sleep_s == 1.5
    assert loaded.spawn_cmd_timeout_s == 90.0

    # commands.handle_callback("readme:options") picks up the hot-reloaded 42s TTL
    sent = []
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: sent.append((a, k)) or 705)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: sent.append((a, k)) or 705, raising=False)
    commands.handle_callback("readme:options")
    assert sent[0][1]["extra"]["ttl_s"] == 42.0

    # Malformed JSON: strict mode raises TimersConfigError; live mode keeps last-good (42.0) and reports once
    reported = []
    monkeypatch.setattr(timeouts, "_ERROR_REPORTER", lambda p, m: reported.append((p, m)))
    timers_p.write_text("{ broken json", encoding="utf-8")
    st2 = timers_p.stat()
    os.utime(timers_p, ns=(st2.st_atime_ns, st2.st_mtime_ns + 5_000_000_000))

    with pytest.raises(timeouts.TimersConfigError):
        timeouts.validate_timers_file(timers_p)

    kept = timeouts.load_fleet_timeouts()
    assert kept.fleet_options_ttl_s == 42.0  # preserved last-known-good instead of silent reset to 30.0
    assert len(reported) == 1
    assert "line 1" in reported[0][1]

    # Repeated tick with same broken file does not spam the reporter
    timeouts.load_fleet_timeouts()
    assert len(reported) == 1


def test_autoclose_clock_starts_after_card_delivery_and_has_no_racing_ttl(monkeypatch):
    from fleet import notify as notify_mod

    clock = {"t": 1000.0}
    records = {}
    sent_extras = []

    monkeypatch.setattr(notify_mod.time, "time", lambda: clock["t"])
    monkeypatch.setattr(notify_mod, "update_forum_topic_status", lambda *a, **k: True)
    monkeypatch.setattr(notify_mod, "mark_session_killed", lambda s: None)
    monkeypatch.setattr(notify_mod, "get_topic_record", lambda s: records.get(s))
    monkeypatch.setattr(
        notify_mod,
        "upsert_topic_record",
        lambda s, **f: records.setdefault(s, {}).update(f) or dict(records[s]),
    )

    def slow_send(sess, sha, text, extra=None):
        sent_extras.append(extra or {})
        # Simulate 2.5s network delivery latency
        clock["t"] += 2.5
        return 999

    monkeypatch.setattr(notify_mod, "send_telegram", slow_send)

    assert notify_mod.begin_telegram_kill("slow-net-sess", sha="deadbeef") is True
    # No racing ttl_s on the countdown card itself
    assert "ttl_s" not in sent_extras[0]
    # Full 8.0s starts AFTER send_telegram returned at t=1002.5 -> kill_close_at == 1010.5
    assert records["slow-net-sess"]["kill_close_at"] == 1012.5
    assert records["slow-net-sess"]["autoclose_msg_id"] == 999
    assert records["slow-net-sess"]["autoclose_last_sec"] == 10


def test_options_card_formatting_and_ephemeral_bar_ticks(tmp_path, monkeypatch):
    from fleet import notify as notify_mod

    opt_text = cards.format_general_options_card()
    assert opt_text.startswith("Options ⚙️\n")
    assert "──────" in opt_text
    assert "- 🧽 clear General:" in opt_text
    assert "- 🧹 remove inactive topics:" in opt_text
    assert "- 🗑 remove all topics:" in opt_text

    # Register a 40s ephemeral bar and verify block-step edits + deletion at 40s
    edited = []
    deleted = []
    monkeypatch.setattr(notify_mod, "_session_meta_dir", lambda: tmp_path)
    monkeypatch.setattr(
        notify_mod,
        "edit_telegram_message",
        lambda mid, txt, keyboard=None: edited.append((mid, txt, keyboard)) or True,
    )
    monkeypatch.setattr(
        notify_mod,
        "delete_telegram_message",
        lambda mid: deleted.append(mid) or True,
    )

    notify_mod.register_ephemeral_bar(
        501,
        base_text="Sessions 📋",
        total_s=40.0,
        keyboard=[[{"text": "1", "callback_data": "go:1"}]],
        kind="panel",
        now=1000.0,
    )

    # At +1s (39s left -> still 8 blocks): no edit
    notify_mod.finalize_ephemeral_messages(now=1001.0)
    assert edited == []

    # At +5s (35s left -> 7 blocks): 1 edit with 7/8 bar
    notify_mod.finalize_ephemeral_messages(now=1005.0)
    assert len(edited) == 1
    assert "▓▓▓▓▓▓▓░" in edited[0][1]
    assert "35s" in edited[0][1]

    # At +20s (20s left -> 4 blocks): 2nd edit with 4/8 bar
    notify_mod.finalize_ephemeral_messages(now=1020.0)
    assert len(edited) == 2
    assert "▓▓▓▓░░░░" in edited[1][1]
    assert "20s" in edited[1][1]

    # At +40.5s: deleted
    assert notify_mod.finalize_ephemeral_messages(now=1040.5) == [501]
    assert deleted == [501]


def test_opening_second_readme_from_guide_deletes_previous_readme_card(monkeypatch):
    sent = []
    deleted = []
    next_mid = iter([801, 802])
    commands._ACTIVE_README_MSG_ID = 0
    commands._save_guide_msg_id(700)

    monkeypatch.setattr(
        commands,
        "_send_telegram",
        lambda *a, **k: sent.append((a, k)) or next(next_mid),
    )
    monkeypatch.setattr(
        "fleet._send_telegram",
        lambda *a, **k: sent.append((a, k)) or next(next_mid),
        raising=False,
    )
    reverted = []
    monkeypatch.setattr(
        "fleet.notify.delete_telegram_message",
        lambda mid: deleted.append(mid) or True,
    )
    monkeypatch.setattr(
        "fleet.notify.edit_telegram_reply_markup",
        lambda mid, keyboard=None: reverted.append((mid, keyboard)) or True,
    )

    # First readme card opened from Guide (message_id=700) -> mid=801 & Guide buttons revert
    assert commands.handle_callback("readme:card:topics", message_id=700) == "readme:card:topics"
    assert deleted == []
    assert commands._ACTIVE_README_MSG_ID == 801
    assert len(reverted) == 1 and reverted[0][0] == 700
    assert reverted[0][1] == keyboards.build_general_readme_keyboard()

    # Second readme card opened from Guide (message_id=700) -> deletes 801, posts 802 & reverts again
    assert commands.handle_callback("readme:card:engines", message_id=700) == "readme:card:engines"
    assert deleted == [801]
    assert commands._ACTIVE_README_MSG_ID == 802
    assert len(reverted) == 2 and reverted[1][0] == 700


def test_reopen_callback_bumps_general_guide(monkeypatch):
    bumped = []
    sent = []
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: sent.append((a, k)) or 901)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: sent.append((a, k)) or 901, raising=False)
    monkeypatch.setattr(commands, "bump_general_guide", lambda: bumped.append(True) or 902)
    monkeypatch.setattr("fleet.notify.cancel_kill_autoclose", lambda s: True)
    monkeypatch.setattr("fleet.notify.upsert_topic_record", lambda *a, **k: {})
    monkeypatch.setattr("fleet.notify.get_or_create_forum_topic", lambda *a, **k: 77)
    monkeypatch.setattr("fleet.notify.update_forum_topic_status", lambda *a, **k: True)
    monkeypatch.setattr("fleet.notify.session_user_and_ready_excerpts", lambda s: ("hi", "ok"))
    monkeypatch.setattr(commands, "_sessions_topic_meta", lambda s, sha: {"thread_id": 77})
    monkeypatch.setattr(commands, "_topic_deeplink", lambda tid: "https://t.me/c/1/77")

    assert commands.handle_callback("reopen:demo-sess:abc12345") == "reopen"
    assert bumped == [True]
    assert any("▶️ Resumed" in a[2] for a, _ in sent)


def test_goose_scrolled_pane_injects_live_and_flushes_pending_and_blocks_submitted_draft(monkeypatch):
    """Cross-layer seam test: handle_swipe_reply -> real inject_live_reply -> real GoosePaneAdapter."""
    from types import SimpleNamespace
    from router.engines import pane as pane_mod
    from router.engines import tmux_io as tmux_io_mod
    from fleet.core import watcher as watcher_mod

    # 24-line scrolled Goose pane: startup banner scrolled off, old spinner still in scrollback
    scrolled_idle_pane = "\n".join([
        "◒  Buffering brilliance...  (Ctrl+C to interrupt)",
        "Here is your random fact from the subsession.",
        "  ━━╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌ 9% 12k/128k",
        "> Enter to send · Ctrl+J newline",
    ])
    assert pane_mod.pane_looks_idle_at_followup(scrolled_idle_pane, engine="goose") is True
    assert pane_mod.pane_looks_idle_at_followup(scrolled_idle_pane) is True

    # Resumed Goose pane with submitted prompt must NOT be treated as idle
    submitted_pane = "\n".join([
        "    __( O)>  ● resuming · nvidia mistralai/mistral-large-4-1t-a52b",
        "     L L     goose is ready",
        "  ━━╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌ 9% 12k/128k",
        "> Continue the task",
    ])
    assert pane_mod.pane_looks_idle_at_followup(submitted_pane, engine="goose") is False

    # Stub only tmux I/O & Telegram delivery — keep real inject_live_reply & pane adapters!
    tmux_calls = []
    monkeypatch.setattr(tmux_io_mod.shutil, "which", lambda cmd: "/usr/bin/tmux")
    monkeypatch.setattr(tmux_io_mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(
        tmux_io_mod.subprocess,
        "run",
        lambda args, **kw: tmux_calls.append(list(args)) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(watcher_mod, "_session_engine", lambda s: "goose")
    monkeypatch.setattr("fleet._session_engine", lambda s: "goose", raising=False)
    monkeypatch.setattr("fleet._is_goose_session", watcher_mod._is_goose_session, raising=False)
    monkeypatch.setattr(commands, "_is_goose_session", watcher_mod._is_goose_session)
    monkeypatch.setattr(commands, "_session_alive_for_inject", lambda s: True)
    monkeypatch.setattr("fleet._session_alive_for_inject", lambda s: True, raising=False)
    monkeypatch.setattr(commands, "capture_pane", lambda s: scrolled_idle_pane)
    monkeypatch.setattr("fleet.capture_pane", lambda s: scrolled_idle_pane, raising=False)
    monkeypatch.setattr(commands, "inject_live_reply", tmux_io_mod.inject_live_reply)
    monkeypatch.setattr("fleet.inject_live_reply", tmux_io_mod.inject_live_reply, raising=False)
    monkeypatch.setattr(commands, "_set_topic_phase", lambda *a, **k: None)
    monkeypatch.setattr("fleet._set_topic_phase", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: 999)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: 999, raising=False)
    commands._WATCH_STATE.pop("synth-goose-L1", None)

    # 1. Live reply injects directly via tmux send-keys (synthetic SHA, never real session)
    res = commands.handle_swipe_reply("synth-goose-L1", "deadbeef", "fix long flags", message_id=None)
    assert res == "live"
    assert any("-l" in c and "fix long flags" in c for c in tmux_calls)
    assert any(c[-1] == "C-m" for c in tmux_calls)

    # 2. Busy/submitted Goose pane queues instead of injecting, then flushes once scrolled idle returns
    tmux_calls.clear()
    monkeypatch.setattr(commands, "capture_pane", lambda s: submitted_pane)
    monkeypatch.setattr("fleet.capture_pane", lambda s: submitted_pane, raising=False)
    res_q = commands.handle_swipe_reply("synth-goose-L1", "deadbeef", "second followup", message_id=None)
    assert res_q == "queued"
    assert tmux_calls == []

    monkeypatch.setattr(commands, "capture_pane", lambda s: scrolled_idle_pane)
    monkeypatch.setattr("fleet.capture_pane", lambda s: scrolled_idle_pane, raising=False)
    st = commands._WATCH_STATE["synth-goose-L1"]
    assert commands._flush_pending_followup("synth-goose-L1", st, sha="deadbeef") is True
    assert any("-l" in c and "second followup" in c for c in tmux_calls)
    assert "pending_followups" not in st

def test_cursor_session_with_goose_text_in_pane_is_not_misclassified_as_goose(monkeypatch):
    from fleet.core import watcher as watcher_mod

    monkeypatch.setattr(watcher_mod, "_session_engine", lambda s: "cursor")
    # Cursor pane viewing watcher.py/pane.py source containing Goose banner strings
    cursor_pane = 'if "G O O S E" in pt or "__( O)>" in pt:\n    return True\n→ Add a follow-up\n'
    assert watcher_mod._is_goose_session("cursor-sess", cursor_pane) is False

    # Explicit goose metadata still classifies as goose even with scrolled pane
    monkeypatch.setattr(watcher_mod, "_session_engine", lambda s: "goose")
    assert watcher_mod._is_goose_session("goose-sess", "plain output\n> Enter to send") is True


def test_fleet_pytest_blocks_unmocked_live_tmux_and_arouter_calls():
    import subprocess
    import pytest

    with pytest.raises(RuntimeError, match="blocked under test/fleet pytest"):
        subprocess.run(["tmux", "list-sessions"], check=False)
    with pytest.raises(RuntimeError, match="blocked under test/fleet pytest"):
        subprocess.run(["/root/atools/bin/arouter", "fleet", "status"], check=False)


def test_telegram_slash_tier_normalizes_smart_punctuation_and_forwards_all_arouter_flags(monkeypatch):
    from types import SimpleNamespace

    captured_argv = []
    remembered = []

    def fake_run(argv, **kw):
        captured_argv.append(list(argv))
        return SimpleNamespace(
            returncode=0,
            stdout=(
                "🚀 [arouter] Detached session 'count-l1' spawned (canonical ID: deadbeef12345678).\n"
                "📋 [arouter] Prompt: spawn a l2 — with prose dash\n"
            ),
            stderr="",
        )

    monkeypatch.setattr(commands.subprocess, "run", fake_run)
    monkeypatch.setattr("fleet.notify.remember_user_prompt", lambda s, p: remembered.append((s, p)))
    monkeypatch.setattr("fleet.notify.send_chat_action", lambda *a, **k: True)

    res = commands.handle_slash(
        "cheap",
        "—label count-l1 —engine goose —future-flag 42 “spawn a l2 — with prose dash”",
    )
    assert res == "spawned cheap:count-l1"
    assert len(captured_argv) == 1
    argv = captured_argv[0]
    assert argv[1:3] == ["--detach", "--name"]
    assert argv[4] == "cheap"
    assert argv[5:] == [
        "--label",
        "count-l1",
        "--engine",
        "goose",
        "--future-flag",
        "42",
        "spawn a l2 — with prose dash",
    ]
    assert remembered == [("count-l1", "spawn a l2 — with prose dash")]


def test_non_expert_mode_skip_spawns_configured_engine_and_model(monkeypatch):
    from types import SimpleNamespace

    edited = []
    spawned = []
    monkeypatch.setattr(commands, "edit_telegram_message", lambda *a, **k: edited.append((a, k)) or True, raising=False)
    monkeypatch.setattr("fleet.notify.edit_telegram_message", lambda *a, **k: edited.append((a, k)) or True)
    monkeypatch.setattr("fleet.notify.delete_telegram_message", lambda mid: True)
    monkeypatch.setattr("fleet.notify.send_chat_action", lambda *a, **k: True)
    monkeypatch.setattr(
        commands.subprocess,
        "run",
        lambda argv, **kw: spawned.append(list(argv)) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )

    assert commands.handle_callback("new:mode:lunch", message_id=701) == "new:mode:lunch"
    assert "Step 2/2" in edited[0][0][1]
    res = commands.handle_callback("new:skip", message_id=701)
    assert res.startswith("spawned goose/smart:tg-lunch-")
    assert "--engine" in spawned[0] and "goose" in spawned[0]
    assert "--model" in spawned[0] and "gemini-3.8-flash" in spawned[0]


def test_wizard_spawn_posts_open_topic_url_banner(monkeypatch):
    from types import SimpleNamespace

    sent = []
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: sent.append((a, k)) or 810)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: sent.append((a, k)) or 810, raising=False)
    monkeypatch.setattr(commands, "edit_telegram_message", lambda *a, **k: True, raising=False)
    monkeypatch.setattr("fleet.notify.edit_telegram_message", lambda *a, **k: True)
    monkeypatch.setattr("fleet.notify.delete_telegram_message", lambda mid: True)
    monkeypatch.setattr("fleet.notify.send_chat_action", lambda *a, **k: True)
    monkeypatch.setattr(commands, "_sessions_topic_meta", lambda s, sha="": {"thread_id": 7920, "sha": "1620a35d", "open": True})
    monkeypatch.setattr(commands, "_topic_deeplink", lambda tid: f"https://t.me/c/12345/{tid}")
    monkeypatch.setattr(
        commands.subprocess,
        "run",
        lambda argv, **kw: SimpleNamespace(
            returncode=0,
            stdout="🚀 [arouter] Detached session 'Give-a-go' spawned (canonical ID: 1620a35d19554e53).\n",
            stderr="",
        ),
    )

    assert commands.handle_callback("new:mode:pennies", message_id=750) == "new:mode:pennies"
    res = commands.handle_pending_general_prompt("Give-a-go", message_id=751)
    assert res == "spawned cursor/cheap:Give-a-go"
    assert len(sent) == 1
    assert "Give-a-go" in sent[0][0][2]
    kb = sent[0][1]["extra"]["keyboard"]
    assert kb[0][0]["url"] == "https://t.me/c/12345/7920"


def test_active_session_without_sha_is_excluded_from_inactive_history():
    from sessions.cli import take_recent_main_history

    records = [
        {"uuid": "1620a35d", "full_id": "1620a35d19554e53", "label": "Give-a-go", "session": "Give-a-go"},
        {"uuid": "deadbeef", "full_id": "deadbeef00000000", "label": "Give-a-go-old", "session": "Give-a-go-old"},
    ]
    filtered = take_recent_main_history(records, {"give-a-go"}, limit=None)
    assert [r["label"] for r in filtered] == ["Give-a-go-old"]


def test_cursor_initial_empty_placeholder_is_ready_for_inject():
    from router.engines.pane import composer_ready_for_inject

    pane = (
        "  Cursor Agent\n"
        "  v2026.11.22-e9042b2\n"
        "  Tip: Type ? in the prompt bar to show in-app hints.\n"
        "  → Plan, search, build anything\n"
        "  Grok 4.6 Medium                                                  Auto-review\n"
        "  ~/atools · wip/arouter_v2\n"
    )
    assert composer_ready_for_inject(pane, engine="cursor") is True


def test_slash_acheap_posts_8s_countdown_open_banner(monkeypatch):
    from types import SimpleNamespace

    sent = []
    bars = []
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: sent.append((a, k)) or 901)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: sent.append((a, k)) or 901, raising=False)
    monkeypatch.setattr("fleet.notify.remember_user_prompt", lambda s, p: None)
    monkeypatch.setattr("fleet.notify.send_chat_action", lambda *a, **k: True)
    monkeypatch.setattr("fleet.notify.register_ephemeral_bar", lambda *a, **k: bars.append((a, k)))
    monkeypatch.setattr(commands, "_sessions_topic_meta", lambda s, sha="": {"thread_id": 7950, "sha": "e548b497", "open": True})
    monkeypatch.setattr(commands, "_topic_deeplink", lambda tid: f"https://t.me/c/12345/{tid}")
    monkeypatch.setattr(
        commands.subprocess,
        "run",
        lambda argv, **kw: SimpleNamespace(
            returncode=0,
            stdout=(
                "🚀 [arouter] Detached session 'a-label-example' spawned (canonical ID: e548b49700000000).\n"
                "📋 [arouter] Prompt: give example of music instruments\n"
            ),
            stderr="",
        ),
    )

    res = commands.handle_slash("acheap", "--label a-label-example give example of music instruments")
    assert res == "spawned cheap:a-label-example"
    assert len(sent) == 1
    assert "Auto-close" in sent[0][0][2]
    assert "8s" in sent[0][0][2]
    assert sent[0][1]["extra"]["keyboard"][0][0]["url"] == "https://t.me/c/12345/7950"
    assert len(bars) == 1 and bars[0][1]["total_s"] == 8.0


def test_idle_topic_started_phase_and_prompt_card_cleanup(tmp_path, monkeypatch):
    from fleet import notify
    from fleet.core import watcher
    monkeypatch.setattr(notify, "_session_meta_dir", lambda: tmp_path)
    monkeypatch.setattr(notify, "telegram_transmit_allowed", lambda s: True)
    topics, sent, deleted, phases = [], [], [], []
    monkeypatch.setattr(notify, "get_or_create_forum_topic", lambda s, icon="⏳", suffix="vibing", **k: topics.append((s, icon, suffix)) or 9901)
    monkeypatch.setattr(notify, "_sync_tg_topic_file", lambda s, tid: None)
    monkeypatch.setattr(notify, "_ensure_topic_registry", lambda s, tid, state="working": None)
    monkeypatch.setattr(notify, "_load_params_meta_for_card", lambda s: {"id": "abcdef12", "engine": "cursor", "model": "auto"})
    monkeypatch.setattr(notify, "send_telegram", lambda *a, **k: (sent.append(a[2]), 500 + len(sent) - 1)[1])
    monkeypatch.setattr(notify, "delete_telegram_message", lambda mid: deleted.append(mid) or True)
    assert notify.announce_session_started("tg-pennies-1", prompt="") is True
    assert topics == [("tg-pennies-1", "⚡️", "Started")]
    assert len(sent) == 2 and "Ready for your prompt" in sent[1]
    _fake_phase = lambda s, st, icon, suffix: phases.append((icon, suffix)) or True
    monkeypatch.setattr(watcher, "_set_topic_phase", _fake_phase)
    monkeypatch.setattr("fleet._set_topic_phase", _fake_phase, raising=False)
    watcher._emit_processing_feedback("tg-pennies-1", {}, 100.0)
    assert phases == []
    assert notify.clear_awaiting_prompt_card("tg-pennies-1") is True and deleted == []
    monkeypatch.setattr(watcher, "_emit_typing", lambda *a, **k: None)
    watcher._emit_processing_feedback("tg-pennies-1", {}, 101.0)
    assert phases == [("⏳", "vibing")]


def test_modes_and_expert_readme_moved_under_readme_submenu(monkeypatch):
    from fleet.transports.telegram.keyboards import build_general_readme_submenu_keyboard

    # Start launcher card no longer includes modes readme button
    _, start_kb = commands._build_mode_picker()
    start_cbs = [btn["callback_data"] for row in start_kb for btn in row]
    assert "new:modes_readme" not in start_cbs

    # README submenu includes both modes and expert readme
    sub_kb = build_general_readme_submenu_keyboard()
    sub_cbs = [btn["callback_data"] for row in sub_kb for btn in row]
    assert "readme:card:modes" in sub_cbs
    assert "readme:card:expert" in sub_cbs

    sent = []
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: sent.append((a[2], k)) or 910)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: sent.append((a[2], k)) or 910, raising=False)
    monkeypatch.setattr("fleet.notify.register_ephemeral_bar", lambda *a, **k: None)
    monkeypatch.setattr(commands, "_load_guide_msg_id", lambda: 100)

    assert commands.handle_callback("readme:card:modes", message_id=100) == "readme:card:modes"
    assert "Modes 🎨" in sent[-1][0]
    assert commands.handle_callback("readme:card:expert", message_id=100) == "readme:card:expert"
    assert "Expert 🎓" in sent[-1][0] and "--label" in sent[-1][0] and "/acheap" in sent[-1][0]


def test_live_screen_card_30s_autodelete_and_inplace_refresh(monkeypatch):
    sent = []
    edited = []
    bars = []
    captures = ["first pane snapshot", "updated pane snapshot"]

    monkeypatch.setattr(commands, "capture_pane", lambda s: captures.pop(0))
    monkeypatch.setattr("fleet.capture_pane", lambda s: captures.pop(0), raising=False)
    monkeypatch.setattr(commands, "extract_pane_answer", lambda p: p)
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: sent.append((a, k)) or 880)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: sent.append((a, k)) or 880, raising=False)
    monkeypatch.setattr("fleet.notify.edit_telegram_message", lambda mid, txt, keyboard=None: edited.append((mid, txt, keyboard)) or True)
    monkeypatch.setattr("fleet.edit_telegram_message", lambda mid, txt, keyboard=None: edited.append((mid, txt, keyboard)) or True, raising=False)
    monkeypatch.setattr("fleet.notify.register_ephemeral_bar", lambda *a, **k: bars.append((a, k)))

    # Initial live card posts once with 30s TTL, countdown bar, and refresh button
    assert commands.handle_callback("screen:my-sess:abc12345", message_id=700) == "screen"
    assert len(sent) == 1
    assert len(edited) == 0
    extra = sent[0][1]["extra"]
    assert extra["ttl_s"] == 30.0
    assert "first pane snapshot" in sent[0][0][2]
    assert extra["keyboard"][0][0]["callback_data"] == "screen_refresh:my-sess:abc12345"
    assert len(bars) == 1 and bars[0][0] == (880,) and bars[0][1]["total_s"] == 30.0

    # Refresh edits message 880 in-place and resets the 30s timer without sending a new card
    assert commands.handle_callback("screen_refresh:my-sess:abc12345", message_id=880) == "screen_refresh"
    assert len(sent) == 1
    assert len(edited) == 1
    assert edited[0][0] == 880
    assert "updated pane snapshot" in edited[0][1]
    assert edited[0][2][0][0]["callback_data"] == "screen_refresh:my-sess:abc12345"
    assert len(bars) == 2 and bars[1][0] == (880,) and bars[1][1]["total_s"] == 30.0


def test_prompt_card_and_live_card_route_to_session_topic_and_live_auto_ticks(tmp_path, monkeypatch):
    import time
    from fleet import notify
    from fleet.transports.telegram import ephemeral
    from router import empty_turn_guard

    # 1) Prompt-wait card gets message_thread_id=tid (never #General)
    monkeypatch.setattr(notify, "_session_meta_dir", lambda: tmp_path)
    monkeypatch.setattr(notify, "telegram_transmit_allowed", lambda s: True)
    monkeypatch.setattr(notify, "get_or_create_forum_topic", lambda s, icon="⏳", suffix="vibing", **k: 8009)
    monkeypatch.setattr(notify, "_sync_tg_topic_file", lambda s, tid: None)
    monkeypatch.setattr(notify, "_ensure_topic_registry", lambda s, tid, state="working": None)
    monkeypatch.setattr(notify, "_load_params_meta_for_card", lambda s: {"id": "0af4e976", "engine": "goose", "model": "gemini-3.8-flash"})
    sent_notify = []
    monkeypatch.setattr(notify, "send_telegram", lambda *a, **k: (sent_notify.append((a, k)), 600 + len(sent_notify))[1])
    assert notify.announce_session_started("Big-or-small-spent", prompt="") is True
    assert sent_notify[1][1]["extra"]["message_thread_id"] == 8009

    # 2) Live screen card routes to dedicated topic and auto-refreshes pane on ephemeral tick
    sent_live = []
    monkeypatch.setattr("fleet.notify.dedicated_topic_id", lambda s: 8009 if s == "Big-or-small-spent" else None)
    snaps = ["pane tick 0", "pane tick 1"]
    monkeypatch.setattr(commands, "capture_pane", lambda s: snaps.pop(0))
    monkeypatch.setattr("fleet.capture_pane", lambda s: snaps.pop(0), raising=False)
    monkeypatch.setattr(commands, "extract_pane_answer", lambda p: p)
    monkeypatch.setattr(commands, "_send_telegram", lambda *a, **k: sent_live.append((a, k)) or 777)
    monkeypatch.setattr("fleet._send_telegram", lambda *a, **k: sent_live.append((a, k)) or 777, raising=False)
    monkeypatch.setattr("fleet.notify._session_meta_dir", lambda: tmp_path)

    assert commands.handle_callback("screen:Big-or-small-spent:0af4e976", message_id=700) == "screen"
    assert sent_live[0][1]["extra"]["message_thread_id"] == 8009
    assert "pane tick 0" in sent_live[0][0][2]

    edits = []
    ephemeral.finalize_ephemeral_messages(
        now=time.time() + 10.0,
        meta_dir_fn=lambda: tmp_path,
        react_fn=lambda *a, **k: True,
        delete_fn=lambda *a, **k: True,
        edit_fn=lambda mid, txt, keyboard=None: edits.append((mid, txt, keyboard)) or True,
    )
    assert len(edits) == 1 and edits[0][0] == 777
    assert "pane tick 1" in edits[0][1]

    # 3) empty_turn_guard ignores fresh 0-token Goose startup banner (in 0, out 0)
    fresh_goose_pane = (
        "goose is ready\n"
        "Cost: $0.0000 USD (0 tokens: in 0, out 0)\n"
        "> Enter to send · Ctrl+J newline\n"
    )
    assert empty_turn_guard._looks_empty_turn_idle(fresh_goose_pane) == ""
    real_empty_turn = (
        "Cost: $0.0012 USD (120 tokens: in 120, out 0)\n"
        "> Enter to send · Ctrl+J newline\n"
    )
    assert empty_turn_guard._looks_empty_turn_idle(real_empty_turn) != ""


def test_thought_card_has_live_button_and_watcher_skips_idle_startup_ready(tmp_path, monkeypatch):
    from fleet import notify
    from fleet.core import watcher

    # 1) Thought (pretool) status card includes a 'live' button
    sent_status = []
    monkeypatch.setattr("fleet.notify.send_telegram", lambda *a, **k: sent_status.append((a, k)) or 901)
    monkeypatch.setattr("fleet.state.outbox_has", lambda *a, **k: False)
    monkeypatch.setattr("fleet.state.outbox_record", lambda *a, **k: None)
    monkeypatch.setattr("fleet.state.turn_already_notified", lambda *a, **k: False)
    ok = watcher._emit_status_card(
        "Gemini-what",
        "Checking repository files...",
        {},
        {"sha": "deadbeef", "user_turns": 1},
        "pretool",
        "evt-1",
    )
    assert ok is True
    kb = sent_status[0][1]["extra"]["keyboard"]
    assert kb == [[{"text": "live", "callback_data": "screen:Gemini-what:deadbeef"}]]

    # 2) Watcher suppresses false Ready turn 1 while session is awaiting initial prompt
    monkeypatch.setattr(notify, "_session_meta_dir", lambda: tmp_path)
    notify._record_awaiting_prompt_card("Gemini-what", 555)
    monkeypatch.setattr(watcher, "reconcile_forum_topics", lambda **k: None)
    monkeypatch.setattr(watcher, "get_running_sessions", lambda: [{"session": "Gemini-what", "engine": "goose", "prompt": ""}])
    monkeypatch.setattr(
        watcher,
        "capture_pane",
        lambda s: "goose is ready\n⏳ loading extensions in background...\n> Enter to send\n",
    )
    monkeypatch.setattr(watcher, "_get_telemetry", lambda s, **k: {"sha": "deadbeef", "user_turns": 0, "last_role": ""})
    state = {}
    notified = watcher.watch_turns_once(now=1000.0, state=state)
    assert notified == []
    assert notify.is_awaiting_initial_prompt("Gemini-what") is True


def test_edit_telegram_message_falls_back_to_plain_text_on_html_error():
    from fleet.transports.telegram import api as tg_api

    calls = []

    def fake_post(url, body, headers, timeout=5.0):
        import json
        payload = json.loads(body.decode("utf-8"))
        calls.append(payload)
        if payload.get("parse_mode") == "HTML":
            raise RuntimeError("HTTP 400: can't parse entities")
        return b'{"ok": true}'

    kb = [[{"text": "🔄 refresh", "callback_data": "screen_refresh:s:1"}]]
    ok = tg_api.edit_telegram_message(
        999,
        "📺 **Live Screen**\n__( O)> <raw>",
        keyboard=kb,
        cfg={"telegram": {"token": "t", "chat_id": "1"}},
        cfg_loader=lambda: {},
        creds_fn=lambda c: ("tok", "123"),
        md_to_html_fn=lambda t: "<b>bad <raw></b>",
        post_fn=fake_post,
    )
    assert ok is True
    assert len(calls) == 2
    assert calls[0]["parse_mode"] == "HTML"
    assert "parse_mode" not in calls[1]
    assert calls[1]["reply_markup"] == {"inline_keyboard": kb}
